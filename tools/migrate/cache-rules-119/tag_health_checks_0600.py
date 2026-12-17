"""Owner, 2026-12-15: « for all check reports change the refresh to before, like 06:00 ». Tags the seven
« Health Check » dashboards refresh:06:00 (read by devkit_refresh.py; their Oracle, SQL Server and CEM charts at 06:00).

    docker cp tag_health_checks_0600.py sharpsight-superset-devkit-superset-devkit-1:/tmp/
    docker exec sharpsight-superset-devkit-superset-devkit-1 python /tmp/tag_health_checks_0600.py dry|apply
Undo: delete the tagged_object rows of tag refresh:06:00 for these dashboards.
"""
import sys

from superset.app import create_app

DASHBOARDS = [331, 365, 373, 375, 417, 423, 424]
TAG = "refresh:06:00"

app = create_app()
with app.app_context():
    from superset.extensions import db
    from superset.models.dashboard import Dashboard
    from superset.tags.models import ObjectType, Tag, TaggedObject, TagType

    apply = sys.argv[1:] == ["apply"]
    tag = db.session.query(Tag).filter_by(name=TAG).one_or_none()
    print("tag", TAG, "exists" if tag else "to create (custom)")
    if tag is None and apply:
        tag = Tag(name=TAG, type=TagType.custom)
        db.session.add(tag)
        db.session.flush()
    for i in DASHBOARDS:
        d = db.session.get(Dashboard, i)
        others = [t.name for t in d.tags if t.name.lower().startswith("refresh:")]
        has = tag is not None and db.session.query(TaggedObject).filter_by(
            tag_id=tag.id, object_id=i, object_type=ObjectType.dashboard).count()
        print(i, d.dashboard_title, "| refresh tags now:", others or "none", "|", "already tagged" if has else "add")
        if apply and not has:
            db.session.add(TaggedObject(tag_id=tag.id, object_id=i, object_type=ObjectType.dashboard))
    if apply:
        db.session.commit()
        print("committed")
    else:
        print("dry run: nothing written")
