"""Read-only snapshot of dashboard 472 and its Calendrier Maroc layers."""
import json
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    from superset.models.annotations import Annotation, AnnotationLayer
    d = db.session.query(Dashboard).get(472)
    out = {"dashboard": {"id": d.id, "slug": d.slug, "title": d.dashboard_title, "css": d.css,
                         "position_json": json.loads(d.position_json), "json_metadata": json.loads(d.json_metadata)},
           "charts": [{"id": s.id, "name": s.slice_name, "viz_type": s.viz_type, "datasource": f"{s.datasource_id}__{s.datasource_type}",
                       "params": json.loads(s.params)} for s in sorted(d.slices, key=lambda s: s.id)],
           "annotation_layers": []}
    for l in db.session.query(AnnotationLayer).filter(AnnotationLayer.name.like("Calendrier Maroc%")).order_by(AnnotationLayer.id):
        out["annotation_layers"].append({"id": l.id, "name": l.name, "descr": l.descr, "annotations": [
            {"start": str(a.start_dttm.date()), "end": str(a.end_dttm.date()), "title": a.short_descr,
             "note": json.loads(a.json_metadata or "{}").get("note", "")} for a in db.session.query(Annotation).filter_by(layer_id=l.id).order_by(Annotation.start_dttm)]})
    json.dump(out, open("/tmp/dashboard-472-snapshot.json", "w"), ensure_ascii=False, indent=1)
    print("charts", len(out["charts"]), "layers", [(l["id"], len(l["annotations"])) for l in out["annotation_layers"]])
