import json, sys
from superset.app import create_app
app = create_app()
WANT = {"CHART-47002": 2, "CHART-47001": 2, "CHART-47003": 2, "CHART-47004": 3, "CHART-47005": 3}
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472)
    open("/tmp/d472-position-before-layout-20261214.json", "w").write(d.position_json)
    pos = json.loads(d.position_json)
    row = pos["ROW-3"]["children"]
    assert row == ["CHART-47002", "CHART-47001", "CHART-47003", "CHART-47004", "CHART-47005"], row
    for c in row:
        m = pos[c]["meta"]
        print(c, m["chartId"], "width", m["width"], "->", WANT[c], "| height", m["height"], "-> 20")
        m["width"] = WANT[c]; m["height"] = 20
    assert sum(pos[c]["meta"]["width"] for c in row) == 12
    if sys.argv[1] == "apply":
        d.position_json = json.dumps(pos, ensure_ascii=False); db.session.commit(); print("APPLIED")
    else:
        db.session.rollback(); print("DRY")
