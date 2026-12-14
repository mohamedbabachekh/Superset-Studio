import json, sys, difflib
from superset.app import create_app
app = create_app()
H = '[data-test="slice-header"]'
R = [
 ('.chart-header .header-title, .chart-header .header-title span { font: 500 16px/1.4 var(--md-font) !important;',
  f'{H} .header-title, {H} .header-title * {{ font: 500 18px/1.3 var(--md-font) !important;'),
 ('.dashboard-component-chart-holder:has([itemprop~="tile"]) .chart-header { margin-bottom: 0 !important; }',
  f'.dashboard-component-chart-holder:has([itemprop~="tile"]) {H} {{ margin-bottom: 0 !important; }}'),
 ('.dashboard-component-chart-holder:has([itemprop~="tile"]) .chart-header .header-title,\n.dashboard-component-chart-holder:has([itemprop~="tile"]) .chart-header .header-title span {',
  f'.dashboard-component-chart-holder:has([itemprop~="tile"]) {H} .header-title,\n.dashboard-component-chart-holder:has([itemprop~="tile"]) {H} .header-title * {{'),
 ('.dashboard-component-chart-holder:has([itemprop~="hi"]) .chart-header .header-title,\n.dashboard-component-chart-holder:has([itemprop~="hi"]) .chart-header .header-title span,',
  f'.dashboard-component-chart-holder:has([itemprop~="hi"]) {H} .header-title,\n.dashboard-component-chart-holder:has([itemprop~="hi"]) {H} .header-title *,'),
]
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472)
    css = d.css
    open("/tmp/d472-css-before-titlefix-20261214.css", "w").write(css)
    new = css
    for a, b in R:
        assert new.count(a) == 1, ("not exactly once", a[:60], new.count(a))
        new = new.replace(a, b)
    for l in difflib.unified_diff(css.splitlines(), new.splitlines(), lineterm="", n=0):
        print(l)
    if sys.argv[1] == "apply":
        d.css = new; db.session.commit(); print("APPLIED")
    else:
        db.session.rollback(); print("DRY")
