"""Oracle data landed in Postgres once a night, for a dataset too slow to query chart by chart (owner, 2026-12-08).

Dataset 3725 (« kpivoix_ville_carte_j1_v1 », dashboard 426 « KPIs Voix par Ville J-1 ») was a virtual Oracle dataset
whose view takes ~7 minutes per read; its 67 different chart queries made 8 of the night pass's hours. Now its Oracle
SQL (landing/<name>.sql) runs ONCE, here, and the result is written to the Dev kit store (Postgres, schema
oracle_landing); the dataset reads that table. The SQL is the dataset's own, unchanged: TRUNC(SYSDATE) gives J-1 as
it did when the refresher read it at 00:30.

Runs inside superset-refresh-api (Superset's own connections, password included, and python-oracledb):
    docker compose exec -T superset-refresh-api python /app/pythonpath/oracle_landing.py            # all landings
    docker compose exec -T superset-refresh-api python /app/pythonpath/oracle_landing.py --retry    # only those not
                                                                                                    # landed today
From user-set's crontab on .119 (UTC clock): 06:00 UTC = 07:00 Casablanca, with the daily Oracle run (owner,
2026-12-08: the refresh starts at 07:00), retries at 07:00 and 09:00 UTC.

A load is written to <table>__new and swapped in one transaction: a failed or empty read leaves yesterday's table in
place. The outcome goes to health.sync_state (part « landing:<name> »), and the charts that read the dataset are
handed to the refresher's « re-query now » (« ds:<id> »: that dataset only, not the rest of its dashboard, which
may still read Oracle) so they are cached at once. On 2026-12-08 its 67 chart queries took 11 s from Postgres.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import time
from pathlib import Path

HERE = Path(os.environ.get("ORACLE_LANDING_DIR", "/app/landing"))

LANDINGS = {
    "kpivoix_ville_carte_j1": {
        "source": "Oracle New",              # Superset connection the SQL runs on
        "sql": "kpivoix_ville_carte_j1.sql",  # the dataset's Oracle SQL as it was on 2026-12-08
        "target": "Dev kit store",           # Superset connection written to (Postgres « devkit »)
        "schema": "oracle_landing",
        "table": "kpivoix_ville_carte_j1",
        "dataset": 3725,                     # its charts re-queried by the refresher once the table is swapped
        "min_rows": 50,                      # fewer means Oracle had not finished J-1: keep yesterday's
    },
}
NOW_KEY = "devkit_refresh:now"


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}", flush=True)


def note(engine, part: str, info: str) -> None:  # noqa: ANN001
    from sqlalchemy import text
    with engine.begin() as c:
        c.execute(text("insert into health.sync_state (part, at, info) values (:p, now(), :i) "
                       "on conflict (part) do update set at = excluded.at, info = excluded.info"),
                  {"p": part, "i": info[:500]})


def landed_recently(engine, part: str, hours: int = 8) -> bool:  # noqa: ANN001
    """A success within the last `hours` (not « today »: .119's clock is UTC, and a load near midnight Casablanca
    falls on the day before there)."""
    from sqlalchemy import text
    with engine.connect() as c:
        row = c.execute(text("select at > now() - make_interval(hours => :h) as fresh, info from health.sync_state "
                             "where part = :p"), {"p": part, "h": hours}).first()
    return bool(row and row.fresh and not str(row.info).startswith("ÉCHEC"))


def write_table(tgt, s: str, t: str, df) -> None:  # noqa: ANN001
    """Written through the driver: this pandas does not take Superset's SQLAlchemy 1.4 engine for to_sql
    (« 'Engine' object has no attribute 'cursor' », 2026-12-08). One transaction: create <t>__new, fill, swap, so
    readers see yesterday's table until the commit and today's after it."""
    import pandas as pd
    from psycopg2.extras import execute_values

    def pg_type(col: str) -> str:
        return {"f": "double precision", "i": "bigint", "M": "timestamp", "b": "boolean"}.get(df[col].dtype.kind, "text")

    cols = list(df.columns)
    rows = [tuple(None if pd.isna(v) else (v.to_pydatetime() if hasattr(v, "to_pydatetime") else v) for v in r)
            for r in df.itertuples(index=False, name=None)]
    with tgt.get_sqla_engine() as eng:
        raw = eng.raw_connection()
        try:
            cur = raw.cursor()
            cur.execute(f'create schema if not exists "{s}"')
            cur.execute(f'drop table if exists "{s}"."{t}__new"')
            cur.execute(f'create table "{s}"."{t}__new" (' + ", ".join(f'"{c}" {pg_type(c)}' for c in cols) + ")")
            execute_values(cur, f'insert into "{s}"."{t}__new" (' + ", ".join(f'"{c}"' for c in cols) + ") values %s",
                           rows, page_size=1000)
            cur.execute(f'drop table if exists "{s}"."{t}"')
            cur.execute(f'alter table "{s}"."{t}__new" rename to "{t}"')
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            raw.close()


def land(name: str, spec: dict, meta_engine, refresh: bool = True) -> None:  # noqa: ANN001
    import pandas as pd
    from sqlalchemy import text
    from superset import db
    from superset.models.core import Database

    part = f"landing:{name}"
    t0 = time.time()
    src = db.session.query(Database).filter_by(database_name=spec["source"]).one()
    tgt = db.session.query(Database).filter_by(database_name=spec["target"]).one()
    sql = (HERE / spec["sql"]).read_text(encoding="utf-8").strip().rstrip(";")
    try:
        with src.get_sqla_engine() as eng, eng.connect() as c:
            cur = c.exec_driver_sql(sql)
            df = pd.DataFrame(cur.fetchall(), columns=[k.lower() for k in cur.keys()])
        read_s = time.time() - t0
        # Oracle NUMBER arrives as Decimal, which pandas would write as text: every number becomes double precision,
        # the same type every night whatever the day's values (JSON gives 1.0 to the charts as 1)
        import decimal
        for col in df.columns:
            vals = df[col].dropna()
            if len(vals) and all(isinstance(v, (decimal.Decimal, int, float)) for v in vals):
                df[col] = pd.to_numeric(df[col]).astype(float)
        if len(df) < spec["min_rows"]:
            raise RuntimeError(f"{len(df)} ligne(s) lue(s), moins de {spec['min_rows']} : J-1 pas encore complet ?")
        write_table(tgt, spec["schema"], spec["table"], df)
        days = sorted({str(v)[:10] for v in df.get("date_time", pd.Series(dtype=object)).dropna().unique()})
        info = (f"{len(df)} lignes, lecture Oracle {read_s:.0f} s, total {time.time() - t0:.0f} s"
                + (f", jours {', '.join(days)}" if days else ""))
        note(meta_engine, part, info)
        log(f"{name}: {info}")
    except Exception as exc:  # noqa: BLE001
        note(meta_engine, part, f"ÉCHEC : {str(exc)[:300]}")
        log(f"{name}: FAILED after {time.time() - t0:.0f} s: {exc}")
        raise
    # the refresher re-queries the dashboards now, from the table just written
    if not refresh:
        return
    try:
        import redis
        r = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"])
        r.sadd(NOW_KEY, f"ds:{spec['dataset']}")
        log(f"{name}: dataset {spec['dataset']}'s charts handed to the refresher")
    except Exception as exc:  # noqa: BLE001
        log(f"{name}: refresher not told ({exc}); its next pass will do it")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="landings to run (default: all)")
    ap.add_argument("--retry", action="store_true", help="skip what landed in the last 8 hours")
    ap.add_argument("--no-refresh", action="store_true", help="do not hand the dashboards to the refresher")
    a = ap.parse_args()
    names = a.names or list(LANDINGS)
    unknown = [n for n in names if n not in LANDINGS]
    if unknown:
        sys.exit(f"unknown landing(s): {unknown}; known: {list(LANDINGS)}")

    from superset.app import create_app
    app = create_app()
    failed = 0
    with app.app_context():
        from sqlalchemy import text
        from superset import db
        meta = db.engine
        with meta.connect() as lock:
            # one run at a time (cron and a manual run must not land the same table together)
            if not lock.execute(text("select pg_try_advisory_lock(hashtext('oracle_landing'))")).scalar():
                log("another run holds the lock: nothing done")
                return 0
            for n in names:
                if a.retry and landed_recently(meta, f"landing:{n}"):
                    log(f"{n}: already landed in the last 8 hours")
                    continue
                try:
                    land(n, LANDINGS[n], meta, refresh=not a.no_refresh)
                except Exception:  # noqa: BLE001
                    failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
