"""Bring dashboards exported from another Superset (e.g. .46) into this one, REPLACING what is already here.

Superset's own import (UI or `superset import-dashboards`) overwrites the dashboard but leaves an existing chart or
dataset untouched (overwrite=False is hard-coded for them), so edits made to charts on the source never arrive.
This script runs the same import with charts and datasets overwritten too. Connections are NOT overwritten: an
export carries no password, and this server keeps its own.

Before importing it exports every dashboard of the zip that already exists here (same uuid) to
/app/superset_home/before-import-<stamp>.zip, and it keeps each existing dashboard's roles, owners and tags.

Run inside the Superset container:
  docker cp export.zip $C:/tmp/in.zip
  docker exec -i -e ZIP=/tmp/in.zip $C python - < import-dashboards-overwrite.py            # dry run
  docker exec -i -e ZIP=/tmp/in.zip -e APPLY=1 $C python - < import-dashboards-overwrite.py # import
"""
import io
import os
import time
import zipfile

import yaml
from flask import g

from superset.app import create_app

ZIP, APPLY = os.environ["ZIP"], os.environ.get("APPLY") == "1"
app = create_app()
with app.test_request_context():
    from superset import security_manager as sm
    from superset.commands.dashboard.export import ExportDashboardsCommand
    from superset.commands.dashboard.importers.v1 import ImportDashboardsCommand
    import superset.commands.dashboard.importers.v1 as v1
    from superset.extensions import db
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard

    U, R = sm.user_model, sm.role_model
    g.user = (db.session.query(U).join(U.roles).filter(R.name == "Admin", U.active.is_(True)).order_by(U.id).first())

    with zipfile.ZipFile(ZIP) as z:
        contents = {}
        for n in z.namelist():
            if n.endswith(".yaml"):
                contents[n.split("/", 1)[1]] = z.read(n).decode()
    dashes = {n: yaml.safe_load(t) for n, t in contents.items() if n.startswith("dashboards/")}
    dbs = {n: yaml.safe_load(t) for n, t in contents.items() if n.startswith("databases/")}
    nchart = sum(n.startswith("charts/") for n in contents)
    nds = sum(n.startswith("datasets/") for n in contents)

    existing = {}
    for n, c in dashes.items():
        d = db.session.query(Dashboard).filter_by(uuid=c["uuid"]).one_or_none()
        existing[c["uuid"]] = d
        print(f"RESULT dashboard « {c['dashboard_title']} » slug={c.get('slug')}:",
              f"REPLACES #{d.id} (roles {[r.name for r in d.roles]})" if d else "NEW")
    for n, c in dbs.items():
        here = db.session.query(Database).filter_by(uuid=c["uuid"]).one_or_none()
        print(f"RESULT connection « {c['database_name']} »:",
              f"exists here as « {here.database_name} » (kept as is)" if here else "MISSING here — would be created WITHOUT password")
    print(f"RESULT {nchart} charts, {nds} datasets in the file (replaced if they exist here)")
    if not APPLY:
        raise SystemExit("RESULT dry run only (APPLY=1 to import)")

    keep = {}
    olds = [d for d in existing.values() if d]
    # also back up every dashboard here that shows a chart the file will overwrite
    from superset.models.slice import Slice
    chart_uuids = [yaml.safe_load(t)["uuid"] for n, t in contents.items() if n.startswith("charts/")]
    touched = (db.session.query(Dashboard).join(Dashboard.slices).filter(Slice.uuid.in_(chart_uuids)).distinct().all())
    olds += [d for d in touched if d not in olds]
    print("RESULT dashboards here whose charts get replaced:", sorted(d.id for d in touched))
    if olds:
        stamp = time.strftime("%Y%m%d-%H%M")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as out:
            for name, f in ExportDashboardsCommand([d.id for d in olds]).run():
                out.writestr(f"before_import/{name}", f())
        path = f"/app/superset_home/before-import-{stamp}.zip"
        open(path, "wb").write(buf.getvalue())
        print("RESULT backup of the dashboards replaced:", path)
        for d in olds:
            keep[str(d.uuid)] = (list(d.roles), list(d.owners), [t.name for t in getattr(d, "tags", []) if t.type.name == "custom"])

    real_chart, real_ds = v1.import_chart, v1.import_dataset
    v1.import_chart = lambda config, overwrite=False, **kw: real_chart(config, overwrite=True, **kw)
    v1.import_dataset = lambda config, overwrite=False, **kw: real_ds(config, overwrite=True, **kw)
    try:
        ImportDashboardsCommand(contents, overwrite=True).run()
    finally:
        v1.import_chart, v1.import_dataset = real_chart, real_ds

    for c in dashes.values():
        d = db.session.query(Dashboard).filter_by(uuid=c["uuid"]).one()
        if c["uuid"] in keep:
            roles, owners, tags = keep[c["uuid"]]
            d.roles = roles
            d.owners = owners or d.owners
            if tags:
                from superset.daos.tag import TagDAO
                from superset.tags.models import ObjectType
                TagDAO.create_custom_tagged_objects(ObjectType.dashboard, d.id, tags)
        db.session.commit()
        print(f"RESULT #{d.id} « {d.dashboard_title} » /superset/dashboard/{d.slug or d.id}/ —",
              f"{len(d.slices)} charts, roles {[r.name for r in d.roles]}, published={d.published}")
