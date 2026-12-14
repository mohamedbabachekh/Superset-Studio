"""Calendrier Maroc as 3 native annotation layers, shown on chart 13665. usage: dry|apply"""
import json, sys, datetime as dt
from superset.app import create_app
app = create_app()
D = dt.datetime.fromisoformat
NAT = [("01-01", "Nouvel an"), ("01-11", "Manifeste de l'Indépendance"), ("01-14", "Nouvel an amazigh"), ("05-01", "Fête du Travail"),
       ("07-30", "Fête du Trône"), ("08-14", "Allégeance Oued Eddahab"), ("08-20", "Révolution du Roi et du Peuple"),
       ("08-21", "Fête de la Jeunesse"), ("11-06", "Marche verte"), ("11-18", "Fête de l'Indépendance")]
nat = [(f"{y}-{md}", n, "fixe") for y in (2025, 2026, 2027) for md, n in NAT] + [("2026-10-31", "Fête de l'Unité", "fixe, depuis 2026"), ("2027-10-31", "Fête de l'Unité", "fixe")]
REL = [("2025-03-31", "Aïd al-Fitr", "officiel, 2 jours"), ("2025-06-07", "Aïd al-Adha", "officiel, 2 jours"), ("2025-06-27", "1er Moharram", "officiel"), ("2025-09-05", "Aïd al-Mawlid", "officiel, 2 jours"),
       ("2026-03-20", "Aïd al-Fitr", "officiel, 2 jours"), ("2026-05-27", "Aïd al-Adha", "2 jours, une seule source"), ("2026-06-17", "1er Moharram", "officiel"), ("2026-08-25", "Aïd al-Mawlid", "officiel, 2 jours"),
       ("2027-03-10", "Aïd al-Fitr (estimé)", "estimé ±1 jour, à corriger à l'annonce des Habous"), ("2027-05-16", "Aïd al-Adha (estimé)", "estimé ±1 jour, à corriger à l'annonce des Habous"),
       ("2027-06-06", "1er Moharram (estimé)", "estimé ±1 jour, à corriger à l'annonce des Habous"), ("2027-08-15", "Aïd al-Mawlid (estimé)", "estimé ±1 jour, à corriger à l'annonce des Habous")]
PER = [("2025-03-02", "2025-03-30", "Ramadan", "officiel"), ("2026-02-19", "2026-03-19", "Ramadan", "officiel"),
       ("2027-02-09", "2027-03-09", "Ramadan (estimé)", "estimé ±1 jour"), ("2025-12-21", "2026-01-18", "CAN 2025 au Maroc", "Coupe d'Afrique des nations")]
LAYERS = [("Calendrier Maroc · fêtes religieuses", "Aïd al-Fitr, Aïd al-Adha, 1er Moharram, Aïd al-Mawlid (Maroc). 2025-2026 officiels, 2027 estimés.", [(a, a, n, x) for a, n, x in REL]),
          ("Calendrier Maroc · jours fériés nationaux", "Jours fériés civils fixes du Maroc, 2025-2027.", [(a, a, n, x) for a, n, x in nat]),
          ("Calendrier Maroc · périodes", "Ramadan et grands événements (CAN 2025).", PER)]
def layer_param(name, lid, kind, show_label, color, opacity):
    return {"name": name, "annotationType": kind, "sourceType": "NATIVE", "value": lid, "show": True, "showLabel": show_label,
            "overrides": {"time_range": None}, "style": "dashed", "opacity": opacity, "width": 1, "showMarkers": False, "hideLine": False,
            "color": color, "titleColumn": "", "descriptionColumns": [], "timeColumn": "", "intervalEndColumn": ""}
with app.app_context():
    from superset import db
    from superset.models.annotations import Annotation, AnnotationLayer
    from superset.models.slice import Slice
    for name, descr, rows in LAYERS:
        print(f"LAYER « {name} » — {len(rows)} annotations")
        for a, b, n, x in rows: print(f"   {a}{' → ' + b if b != a else ''}  {n}  ({x})")
    s = db.session.query(Slice).get(13665); p = json.loads(s.params)
    print("chart 13665 annotation_layers before:", p.get("annotation_layers"))
    if sys.argv[1] != "apply":
        print("chart 13665 annotation_layers after: [religious EVENT showLabel=true #5B6472, national EVENT showLabel=false (hover) #8A93A3, periods INTERVAL showLabel=true #8A93A3 opacityLow]"); sys.exit(0)
    open("/tmp/s13665-before-cal-20261214.json", "w").write(json.dumps({"params": s.params, "query_context": s.query_context}))
    ids = []
    for name, descr, rows in LAYERS:
        assert not db.session.query(AnnotationLayer).filter_by(name=name).count(), name
        L = AnnotationLayer(name=name, descr=descr); db.session.add(L); db.session.flush(); ids.append(L.id)
        for a, b, n, x in rows:
            db.session.add(Annotation(layer_id=L.id, start_dttm=D(a), end_dttm=D(b), short_descr=n, long_descr=x))
    p["annotation_layers"] = [layer_param("Fêtes religieuses", ids[0], "EVENT", True, "#5B6472", ""),
                              layer_param("Jours fériés nationaux", ids[1], "EVENT", False, "#8A93A3", ""),
                              layer_param("Ramadan et CAN", ids[2], "INTERVAL", True, "#8A93A3", "opacityLow")]
    s.params = json.dumps(p, ensure_ascii=False); s.query_context = None
    db.session.commit(); print("APPLIED layers", ids); print(json.dumps(p["annotation_layers"], ensure_ascii=False))
