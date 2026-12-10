"""One-off (2026-12-08, owner: option C): dataset 3725 reads the landed table instead of Oracle.

Through Superset's own models, not SQL: changing a dataset's connection renames its permission
« [Oracle New].[kpivoix_ville_carte_j1_v1](id:3725) » in place, so every role that could read it still can, and the
charts' permissions follow. Same dataset id: the 33 charts, dashboard 426 and the map helpers do not change.
The 12 metrics written in Oracle SQL (NUMBER(20,6), LISTAGG … WITHIN GROUP, TO_CHAR) are rewritten for Postgres.

Undo: ~/dataset-3725-before-landing-20261208.json on .119 holds the dataset, its columns and metrics as they were.
    docker compose exec -T superset-refresh-api python /app/landing/repoint-3725.py metrics-pg.json [--apply]
"""
import json
import sys

from superset.app import create_app

DATASET = 3725
TARGET = "Dev kit store"
SQL = "SELECT * FROM oracle_landing.kpivoix_ville_carte_j1"

app = create_app()
with app.app_context():
    from superset import db
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    apply = "--apply" in sys.argv
    ds = db.session.get(SqlaTable, DATASET)
    tgt = db.session.query(Database).filter_by(database_name=TARGET).one()
    print("before:", ds.database.database_name, "| perm", ds.perm, "| metrics", len(ds.metrics), "| columns", len(ds.columns))
    if ds.database_id == tgt.id:
        sys.exit("already on the target connection")

    # every metric must run on the landed table before anything is saved
    with tgt.get_sqla_engine() as eng, eng.connect() as c:
        for m in spec["all"]:
            c.exec_driver_sql(f"SELECT {m['expr'].replace('%', '%%')} FROM oracle_landing.kpivoix_ville_carte_j1")
    print("all", len(spec["all"]), "metric expressions run on the landed table")

    by_id = {u["id"]: u["expr"] for u in spec["updates"]}
    for m in ds.metrics:
        if m.id in by_id:
            m.expression = by_id[m.id]
    ds.database = tgt
    ds.schema = None
    ds.sql = SQL
    if not apply:
        db.session.rollback()
        print("dry run: nothing saved (add --apply)")
        sys.exit(0)
    db.session.commit()
    ds = db.session.get(SqlaTable, DATASET)
    res = ds.fetch_metadata()   # column types from the Postgres table; names, labels and metrics kept
    db.session.commit()
    print("after:", ds.database.database_name, "| perm", ds.perm, "| sync", res)
