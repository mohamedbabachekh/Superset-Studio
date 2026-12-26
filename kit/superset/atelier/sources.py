"""The sources, and what can be seen in them.

A source is NOT configured here. It is a Superset database connection, created the usual way in
Paramètres ▸ Connexions de bases de données, with its credentials in Superset's own encrypted store. This
module only looks at what is already connected and asks it what relations it holds — so there is exactly one
place where a password lives, and it is not ours.

Everything here is read-only introspection. Nothing in this module writes to a source.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import inspect, text

log = logging.getLogger("sharpsight.atelier")

# Schemas no client has any business browsing, whatever the source. A belt beside the braces: the real
# control is that only an explicitly published relation is ever readable.
HIDDEN_SCHEMAS = {
    "information_schema", "pg_catalog", "pg_toast", "sys", "mysql", "performance_schema",
    "INFORMATION_SCHEMA", "db_owner", "db_accessadmin", "guest",
}

# A type name we are willing to call a number, whatever the backend calls it.
NUMERIC = re.compile(r"int|numeric|decimal|real|double|float|money|bigint|smallint", re.I)
TEMPORAL = re.compile(r"date|time|timestamp", re.I)


def get_database(database_id: int):
    from superset.extensions import db
    from superset.models.core import Database

    return db.session.query(Database).filter_by(id=int(database_id)).one_or_none()


def list_databases() -> list[dict]:
    """Every connection Superset holds. The Atelier does not care which, and never creates one."""
    from superset.extensions import db
    from superset.models.core import Database

    out = []
    for d in db.session.query(Database).order_by(Database.database_name).all():
        out.append({
            "id": d.id,
            "name": d.database_name,
            "backend": getattr(d, "backend", None),
            "kind": kind_of(getattr(d, "backend", None)),
        })
    return out


#: What a Superset backend is called in the interface. The key is SQLAlchemy's dialect name, which comes
#: off the stored URL and needs no connection — ten of this dev kit's eighteen connections point at a host
#: this machine cannot reach, so anything that had to connect first would hang the page instead of
#: grouping it.
KINDS = {
    "postgresql": "PostgreSQL",
    "oracle": "Oracle",
    "mssql": "SQL Server",
    "mysql": "MySQL",
    "mariadb": "MySQL",
    "yacht": "CEM",
    "hive": "Hive",
    "sparksql": "Spark",
    "sqlite": "SQLite",
}


def kind_of(backend: str | None) -> str:
    return KINDS.get((backend or "").lower(), (backend or "Autre").title())


def kinds() -> dict[int, str]:
    """Connection id to the family it belongs to, for grouping and filtering."""
    return {d["id"]: d["kind"] for d in list_databases()}


def engine_for(database):
    """Superset changed this call's shape across versions; accept either."""
    maker = database.get_sqla_engine
    result = maker()
    if hasattr(result, "__enter__"):      # 3.x+ returns a context manager
        return result
    class _Wrap:                           # older versions return the engine itself
        def __enter__(self_inner):
            return result
        def __exit__(self_inner, *a):
            return False
    return _Wrap()


def list_schemas(database_id: int) -> list[str]:
    database = get_database(database_id)
    if database is None:
        return []
    with engine_for(database) as engine:
        names = inspect(engine).get_schema_names()
    return sorted(n for n in names if n not in HIDDEN_SCHEMAS)


def list_relations(database_id: int, schema: str) -> list[dict]:
    """Views first, then tables. Both can be published — but a view is the unit we recommend, because a
    table has no place to put the joins and the naming a client needs."""
    database = get_database(database_id)
    if database is None or schema in HIDDEN_SCHEMAS:
        return []
    with engine_for(database) as engine:
        insp = inspect(engine)
        views = set(insp.get_view_names(schema=schema))
        tables = set(insp.get_table_names(schema=schema)) - views
    out = [{"name": n, "kind": "view"} for n in sorted(views)]
    out += [{"name": n, "kind": "table"} for n in sorted(tables)]
    return out


def describe(database_id: int, schema: str, name: str) -> dict:
    """The columns of one relation, already turned into a sensible default configuration: the label is the
    column name until someone improves it, a numeric column is offered the aggregates that make sense for
    it, and a dimension is offered none.

    `sum` is NOT offered by default on a column whose name looks like a score, a rate or an average —
    summing those is the commonest way a self-service tool produces a confident wrong number. Whoever
    publishes the view can still add it; they just have to mean it.
    """
    database = get_database(database_id)
    if database is None or schema in HIDDEN_SCHEMAS:
        return {"columns": []}
    with engine_for(database) as engine:
        insp = inspect(engine)
        raw = insp.get_columns(name, schema=schema)
        kind = "view" if name in set(insp.get_view_names(schema=schema)) else "table"
        estimate = _estimate(engine, schema, name)

    return {"kind": kind, "columns": shape_columns(raw), "row_estimate": estimate}


def shape_columns(raw) -> list[dict]:
    """Turn a driver's column descriptions into the Atelier's default configuration. Shared by a relation
    we inspected and by a SELECT an analyst wrote, so both arrive configured the same way."""
    looks_ratio = re.compile(r"(_pct|_rate|_ratio|score|avg_|_avg|moyenne|taux)", re.I)
    cols = []
    for c in raw:
        tname = str(c.get("type", ""))
        if NUMERIC.search(tname):
            ctype = "number"
            aggs = ["avg", "min", "max"] if looks_ratio.search(c["name"]) else ["sum", "avg", "min", "max"]
        elif TEMPORAL.search(tname):
            ctype, aggs = "date", []
        else:
            ctype, aggs = "string", []
        cols.append({
            "name": c["name"],
            "type": ctype,
            "db_type": tname,
            "label": c["name"],
            "decimals": 2 if ctype == "number" and not re.search(r"int", tname, re.I) else 0,
            "unit": None, "scale": None, "note": None,
            "aggs": aggs,
            "hidden": False,
        })
    return cols


def describe_sql(database_id: int, sql: str) -> dict:
    """The columns an analyst's SELECT produces.

    It is run with a limit of zero rows, inside a transaction that is rolled back, and on PostgreSQL in
    a read-only transaction the server itself enforces. The statement has already been through
    `compiler.check_definition`; this is the second lock, not the first, because a parser that is sure a
    statement only reads is still a parser.
    """
    from .compiler import HARD_TIMEOUT_MS, Refused

    database = get_database(database_id)
    if database is None:
        raise Refused("Cette source n\u2019existe plus dans Superset.", 400)
    with engine_for(database) as engine:
        backend = engine.dialect.name
        wrapped = f"select * from (\n{sql}\n) ss_src where 1 = 0"   # no AS: Oracle refuses it
        try:
            with engine.connect() as conn:
                trans = conn.begin()
                try:
                    if backend == "postgresql":
                        conn.execute(text("set transaction read only"))
                        # A definition is described before anybody has vouched for it, so it is the one
                        # statement that most needs a deadline.
                        conn.execute(text(f"set local statement_timeout = {HARD_TIMEOUT_MS}"))
                    result = conn.execute(text(wrapped))
                    dbapi = engine.dialect.dbapi
                    cursor = getattr(result, "cursor", None)
                    described = getattr(cursor, "description", None) if cursor else None
                    if described:
                        names = _type_names(conn, backend, dbapi, described)
                        raw = [{"name": c[0], "type": n} for c, n in zip(described, names)]
                    else:
                        raw = [{"name": k, "type": "TEXT"} for k in result.keys()]
                    estimate = _plan_rows(conn, backend, sql)
                finally:
                    trans.rollback()
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: a definition would not run: %s", exc)
            raise Refused(f"La source refuse cette requête. {exc}".strip()[:300], 400)
    if not raw:
        raise Refused("Cette requête ne renvoie aucune colonne.", 400)
    return {"kind": "sql", "columns": shape_columns(raw), "row_estimate": estimate}


def _plan_rows(conn, backend: str, sql: str) -> int | None:
    """What the planner expects this query to return, so « exiger un calcul au-delà de » has a number to
    compare against. Only PostgreSQL is asked, and a refusal costs nothing: the field is hidden when the
    answer is unknown rather than silently never triggering."""
    if backend != "postgresql":
        return None
    try:
        plan = conn.execute(text(f"explain (format json) {sql}")).scalar()
    except Exception as exc:  # noqa: BLE001
        log.info("atelier: no row estimate for this definition: %s", exc)
        return None
    if isinstance(plan, str):
        import json as _json
        try:
            plan = _json.loads(plan)
        except ValueError:
            return None
    try:
        return int(plan[0]["Plan"]["Plan Rows"])
    except Exception:  # noqa: BLE001
        return None


def _type_names(conn, backend: str, dbapi, described) -> list[str]:
    """Turn a cursor's column descriptions into type NAMES the Atelier's rules can match on.

    A cursor describes a column with a numeric CODE, not a name: PostgreSQL answers 25 for text and 1700
    for numeric, and feeding those to the rules that look for « int » made every column of a written view
    a string — no aggregates offered, and `sum` over a number refused as if it were a label.

    Two ways to resolve a code, in order of how much they actually know:

    1. ASK THE DATABASE. PostgreSQL stores every type's name in pg_type, so one cheap lookup gives the
       exact answer. This is not an optimisation; it is the only complete one. The DBAPI route below gets
       `date` wrong and `timestamptz` not at all (measured 2026-12-26: 1184 matches none of psycopg2's
       type objects), and both are ordinary columns in the data this layer reports on.
    2. ASK THE DRIVER. Every DBAPI driver publishes NUMBER, DATETIME and STRING objects that compare
       equal to the codes they cover, and psycopg2 adds DATE and TIME. That is the portable fallback for
       a backend we have no lookup for.
    """
    codes = [c[1] for c in described]
    if backend == "postgresql":
        try:
            rows = conn.execute(text("select oid, typname from pg_type where oid = any(:o)"),
                                {"o": [int(c) for c in codes]}).fetchall()
            found = {int(r[0]): str(r[1]) for r in rows}
            if found:
                return [found.get(int(c), "text") for c in codes]
        except Exception:  # noqa: BLE001
            log.warning("atelier: pg_type lookup failed; falling back to the driver's type objects")
    return [_by_driver(dbapi, c) for c in codes]


def _by_driver(dbapi, type_code) -> str:
    extensions = getattr(dbapi, "extensions", None)
    pairs = ((dbapi, "NUMBER", "NUMERIC"), (dbapi, "DATETIME", "TIMESTAMP"),
             (extensions, "DATE", "DATE"), (extensions, "TIME", "TIME"))
    for module, attribute, name in pairs:
        try:
            obj = getattr(module, attribute, None) if module is not None else None
            if obj is not None and obj == type_code:
                return name
        except Exception:  # noqa: BLE001
            continue
    return "TEXT"


def _estimate(engine, schema: str, name: str):
    """A cheap row estimate. Exact counts on a large relation are exactly the query we are trying to stop
    people running, so we ask the planner instead and accept that it is approximate."""
    try:
        with engine.connect() as conn:
            if engine.dialect.name != "postgresql":
                return None
            # A TABLE carries its own estimate in pg_class.
            row = conn.execute(text("""
                select c.reltuples::bigint, c.relkind
                from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where n.nspname = :s and c.relname = :t
            """), {"s": schema, "t": name}).fetchone()
            if row and row[1] == "r" and row[0] is not None and row[0] >= 0:
                return int(row[0])

            # A VIEW does not: reltuples is 0 or -1 for one, so the guard that refuses a detailed extract
            # over a huge relation would never fire — the hole being that the guard matters MOST for views,
            # since a view is what we publish (measured 2026-12-21: estimate None on both published views).
            # Ask the planner instead. EXPLAIN runs nothing; it only costs a plan.
            quoted = f"{quote(engine, schema)}.{quote(engine, name)}"
            plan = conn.execute(text(f"explain (format json) select * from {quoted}")).scalar()
            if isinstance(plan, str):
                import json as _json
                plan = _json.loads(plan)
            if plan:
                rows = plan[0]["Plan"]["Plan Rows"]
                return int(rows)
            return None
    except Exception as exc:  # noqa: BLE001 — an estimate is a nicety, never a reason to fail
        log.debug("atelier: no row estimate for %s.%s (%s)", schema, name, exc)
        return None


def quote(engine, identifier: str) -> str:
    """Quote an identifier the way this backend wants it. The identifier has already been matched against
    the published configuration; this is about mixed case and reserved words, not about safety."""
    return engine.dialect.identifier_preparer.quote(identifier)


# Kept so a caller outside this module never reaches for an underscore.
_engine = engine_for
