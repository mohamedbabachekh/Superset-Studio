"""Short calendar labels + rail label wrap. usage: dry|apply"""
import json, sys
from superset.app import create_app
app = create_app()
NAV = '.dashboard-component-tabs > .ant-tabs > .ant-tabs-nav'
RAIL_OLD = f"  {NAV} .ant-tabs-tab .anchor-link-container {{ display: none !important; }}\n}}"
RAIL_NEW = (f"  {NAV} .ant-tabs-tab .anchor-link-container {{ display: none !important; }}\n"
            f"  {NAV} .ant-tabs-tab-btn {{ width: 100%; }}\n"
            f"  {NAV} .ant-tabs-tab-btn, {NAV} .ant-tabs-tab-btn * {{ white-space: normal !important; overflow-wrap: anywhere; }}\n}}")
def lp(name, lid, kind, show_label, color, opacity=""):
    return {"name": name, "annotationType": kind, "sourceType": "NATIVE", "value": lid, "show": True, "showLabel": show_label,
            "overrides": {"time_range": None}, "style": "dashed", "opacity": opacity, "width": 1, "showMarkers": False, "hideLine": False,
            "color": color, "titleColumn": "", "descriptionColumns": [], "timeColumn": "", "intervalEndColumn": ""}
with app.app_context():
    from superset import db
    from superset.models.annotations import Annotation, AnnotationLayer
    from superset.models.slice import Slice
    from superset.models.dashboard import Dashboard
    L = {l.name: l for l in db.session.query(AnnotationLayer).filter(AnnotationLayer.name.like("Calendrier Maroc%"))}
    rel, nat, per = L["Calendrier Maroc · fêtes religieuses"], L["Calendrier Maroc · jours fériés nationaux"], L["Calendrier Maroc · périodes"]
    moved = 0
    for layer in (rel, nat, per):
        for a in db.session.query(Annotation).filter_by(layer_id=layer.id):
            if a.long_descr:
                a.json_metadata = json.dumps({"note": a.long_descr}, ensure_ascii=False); a.long_descr = ""; moved += 1
    print("notes moved from description to json_metadata:", moved)
    can = None
    for a in db.session.query(Annotation).filter_by(layer_id=per.id):
        if a.short_descr.startswith("CAN"): can = a
        else:
            new = str(a.start_dttm.year) + (" estimé" if "estimé" in a.short_descr else "")
            print(f"  Ramadan {a.start_dttm.date()}: « {a.short_descr} » → « {new} »"); a.short_descr = new
    print(f"layer {per.id} renamed « {per.name} » → « Calendrier Maroc · Ramadan »"); per.name = "Calendrier Maroc · Ramadan"; per.descr = "Mois de Ramadan au Maroc. 2025-2026 officiels, 2027 estimé."
    ev = AnnotationLayer(name="Calendrier Maroc · grands événements", descr="Grands événements au Maroc (sport, etc.)."); db.session.add(ev); db.session.flush()
    print(f"new layer {ev.id} « {ev.name} »; CAN {can.start_dttm.date()} → {can.end_dttm.date()} moved there, title « au Maroc »")
    can.layer_id = ev.id; can.short_descr = "au Maroc"
    s = db.session.query(Slice).get(13665); p = json.loads(s.params)
    p["annotation_layers"] = [lp("", rel.id, "EVENT", True, "#5B6472"), lp("Jour férié", nat.id, "EVENT", False, "#8A93A3"),
                              lp("Ramadan", per.id, "INTERVAL", True, "#8A93A3", "opacityLow"), lp("CAN 2025", ev.id, "INTERVAL", True, "#8A93A3", "opacityLow")]
    print("chart 13665 layer names → ['' (religieuses, label seul), 'Jour férié' (survol), 'Ramadan', 'CAN 2025']")
    d = db.session.query(Dashboard).get(472)
    assert d.css.count(RAIL_OLD) == 1
    print("CSS (in @media max-width 1199px):\n+" + RAIL_NEW.splitlines()[1] + "\n+" + RAIL_NEW.splitlines()[2])
    if sys.argv[1] == "apply":
        d.css = d.css.replace(RAIL_OLD, RAIL_NEW); s.params = json.dumps(p, ensure_ascii=False); s.query_context = None
        db.session.commit(); print("APPLIED")
    else:
        db.session.rollback(); print("DRY")
