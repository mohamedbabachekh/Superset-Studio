import json, sys
from superset.app import create_app
app = create_app()
ADD = '''
/* Barre de filtres masquée : les valeurs par défaut s'appliquent toujours (Fenêtre 5 min = ±7 jours). */
[data-test="filter-bar-horizontal"], .filter-bar-horizontal { display: none !important; }
/* Tuiles : la boîte du plugin Handlebars sans marge interne ni défilement */
.dashboard-component-chart-holder:has([itemprop~="tile"]) .dashboard-chart div:has([itemprop~="tile"]) { padding: 0 !important; overflow: hidden !important; }
'''
OLD = " Le filtre Période s'applique à tout le tableau sauf aux indicateurs du haut."
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472)
    json.dump({"css": d.css, "position_json": d.position_json}, open("/tmp/d472-before-bar-20261214.json", "w"), ensure_ascii=False)
    pos = json.loads(d.position_json)
    code = pos["MARKDOWN-2"]["meta"]["code"]
    assert code.count(OLD) == 1
    pos["MARKDOWN-2"]["meta"]["code"] = code.replace(OLD, "")
    print(repr(pos["MARKDOWN-2"]["meta"]["code"][-120:]))
    if sys.argv[1] == "apply":
        d.css = d.css.rstrip("\n") + "\n" + ADD
        d.position_json = json.dumps(pos, ensure_ascii=False)
        db.session.commit(); print("APPLIED")
