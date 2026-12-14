from superset.app import create_app
app = create_app()
OLD = '[data-test="filter-bar-horizontal"], .filter-bar-horizontal { display: none !important; }'
NEW = '[data-test="dashboard-header-wrapper"] [data-test="filter-bar"] { display: none !important; }'
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472)
    assert d.css.count(OLD) == 1
    d.css = d.css.replace(OLD, NEW); db.session.commit(); print("-" + OLD); print("+" + NEW)
