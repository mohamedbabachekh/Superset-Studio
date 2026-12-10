"""Put back the datasets « delete-unused » removed although an embedded app still asks for them BY NAME.

Handlebars charts that hold an <iframe srcdoc> app (the NTE and « Disponibilité 2G » maps) look their data and their
JavaScript libraries up by dataset name (/api/v1/dataset/?q=…): no chart points at those datasets, so they looked
unused, and dataset-audit.py delete-unused (2026-12-01 19:11) deleted 109 of them. This recreates every deleted
dataset whose name a Handlebars chart still contains, from the list the delete wrote first (name, connection,
schema, SQL), and reads its columns. Datasets that already exist are left alone; run it as often as you like.

  C=sharpsight-superset-devkit-superset-devkit-1
  docker exec -i $C python - [list.csv] < restore-referenced-datasets.py      # default: the 2026-12-01 19:11 list
"""
import csv
import html
import sys

from flask import g

from superset.app import create_app

csv.field_size_limit(sys.maxsize)
LIST = sys.argv[1] if len(sys.argv) > 1 else "/app/superset_home/unused-deleted-20261201-1911.csv"

app = create_app()
with app.test_request_context():
    from superset import security_manager as sm
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.core import Database
    from superset.models.slice import Slice

    U, R = sm.user_model, sm.role_model
    admin = (db.session.query(U).join(U.roles).filter(R.name == "Admin", U.active.is_(True))
             .order_by(U.id).first())
    g.user = admin
    rows = {r["name"]: r for r in csv.DictReader(open(LIST, encoding="utf-8")) if r["what"] == "dataset"}
    existing = {n for (n,) in db.session.query(SqlaTable.table_name)}
    texts = [html.unescape(p or "") for (p,) in db.session.query(Slice.params).filter(Slice.viz_type == "handlebars")]
    want = [r for n, r in rows.items() if n not in existing and len(n) > 3 and any(n in t for t in texts)]
    print(f"{len(want)} deleted datasets are still named by a Handlebars chart: recreating them")
    dbs = {d.database_name: d for d in db.session.query(Database)}
    done, no_meta = 0, []
    for r in want:
        database = dbs.get(r["connection"])
        if database is None:
            print(f"  skipped {r['name']}: its connection « {r['connection']} » no longer exists")
            continue
        ds = SqlaTable(table_name=r["name"], database=database, schema=r["schema"] or None,
                       sql=r["sql_or_params"] or None, owners=[admin])
        db.session.add(ds)
        db.session.flush()
        try:
            ds.fetch_metadata()
        except Exception as ex:  # noqa: BLE001 — the dataset is still worth having; its columns come on first use
            no_meta.append(f"{r['name']}: {str(ex).splitlines()[0][:120]}")
        db.session.commit()
        done += 1
    print(f"{done} recreated; {len(no_meta)} without columns (their SQL did not run now)")
    for m in no_meta[:20]:
        print("  ", m)
    print("datasets now:", db.session.query(SqlaTable).count())
