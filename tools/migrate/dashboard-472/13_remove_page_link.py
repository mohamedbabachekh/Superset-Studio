"""Undo the « link per page » part of 07 at the user's request: hide Superset's « Copier l'URL » button in the drawer again.
Run as applied on 2026-12-14 (backup ~/d472-css-before-nolink-20261214.css on .119)."""
from superset.app import create_app
app = create_app()
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472); css = d.css
    open("/tmp/d472-css-before-nolink-20261214.css", "w").write(css)
    a = ":is(svg, .anticon):not(.anchor-link-container *) { display: none !important; }"
    assert css.count(a) == 1; css = css.replace(a, ":is(svg, .anticon, .anchor-link-container) { display: none !important; }")
    i = css.index("/* Lien de la page"); j = css.index("/* Sous 1200 px")
    css = css[:i] + css[j:]
    d.css = css; db.session.commit(); print("APPLIED")
