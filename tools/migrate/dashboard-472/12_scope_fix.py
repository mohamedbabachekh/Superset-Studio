"""Fix of 11: the top-level tabs also sit inside an .ant-tabs-tabpane, so scope by .dashboard-component-tabs nesting instead.
Run as applied on 2026-12-14 12:04 (backup ~/d472-css-before-scopefix-20261214.css on .119)."""
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472); css = d.css
    open("/tmp/d472-css-before-scopefix-20261214.css", "w").write(css)
    A = ".dashboard-component-tabs:not(.ant-tabs-tabpane .dashboard-component-tabs) > .ant-tabs"
    B = ".ant-tabs-tabpane .dashboard-component-tabs > .ant-tabs"
    na, nb = css.count(A), css.count(B)
    css = css.replace(A, ".dashboard-component-tabs:not(.dashboard-component-tabs .dashboard-component-tabs) > .ant-tabs")
    css = css.replace(B, ".dashboard-component-tabs .dashboard-component-tabs > .ant-tabs")
    d.css = css; db.session.commit(); print("drawer selectors fixed:", na, "| button selectors fixed:", nb)
