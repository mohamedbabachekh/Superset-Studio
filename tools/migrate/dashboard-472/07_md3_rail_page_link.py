"""Dashboard 472: MD3 small fixes, card titles 16 px, icon rail < 1200 px, per-page link. usage: dry|apply"""
import json, sys, re, difflib
from superset.app import create_app
app = create_app()
H = '[data-test="slice-header"]'
NAV = '.dashboard-component-tabs > .ant-tabs > .ant-tabs-nav'
REPL = [
 ('.chart-header .ant-dropdown-trigger { display: inline-flex !important;', f'{H} .ant-dropdown-trigger {{ display: inline-flex !important;'),
 ('.chart-header .ant-dropdown-trigger:hover {', f'{H} .ant-dropdown-trigger:hover {{'),
 (f'{H} .header-title, {H} .header-title * {{ font: 500 18px/1.3 var(--md-font) !important;', f'{H} .header-title, {H} .header-title * {{ font: 500 16px/1.5 var(--md-font) !important;'),
 (f'{NAV} .ant-tabs-tab-btn :is(svg, .anticon, .anchor-link-container) {{ display: none !important; }}',
  f'{NAV} .ant-tabs-tab-btn :is(svg, .anticon):not(.anchor-link-container *) {{ display: none !important; }}'),
]
ADD = f'''
/* Tableaux MD3 : pas de lignes zébrées ni de trait vertical, seulement les séparateurs de lignes */
.dashboard-component-chart-holder table.table-striped tbody tr {{ background: transparent !important; }}
.dashboard-component-chart-holder table th, .dashboard-component-chart-holder table td {{ border-right: 0 !important; }}

/* Lien de la page : le bouton « Copier l'URL » de Superset, à droite de la destination, visible au survol */
{NAV} .ant-tabs-tab-btn .dragdroppable, {NAV} .ant-tabs-tab-btn .dragdroppable-tab {{ flex: 1; display: flex; align-items: center; }}
{NAV} .ant-tabs-tab .anchor-link-container {{ margin-left: auto; opacity: 0; transition: opacity .15s; }}
{NAV} .ant-tabs-tab:hover .anchor-link-container {{ opacity: 1; }}
{NAV} .ant-tabs-tab .anchor-link-container button {{ width: 32px; height: 32px; border-radius: 50%; color: inherit !important; }}
{NAV} .ant-tabs-tab .anchor-link-container button:hover {{ background: var(--c4) !important; }}

/* Sous 1200 px : le tiroir devient un rail d'icônes de 88 px, libellé court sous l'icône, comme la maquette */
@media (max-width: 1199px) {{
  .dashboard-content > .grid-container, [data-test="dashboard-content-wrapper"] .grid-container {{ margin-left: 108px !important; }}
  {NAV} {{ width: 88px; margin: 0 0 0 -108px !important; padding: 12px 6px !important; }}
  {NAV}::before {{ width: 40px; height: 40px; margin: 4px auto 14px; background-size: auto 40px; background-position: left center; }}
  {NAV}::after {{ display: none; }}
  {NAV} .ant-tabs-tab:first-child::after, {NAV} .ant-tabs-tab:nth-child(4)::after {{ display: none; }}
  {NAV} .ant-tabs-tab:first-child {{ margin-top: 0 !important; }}
  {NAV} .ant-tabs-tab:nth-child(4) {{ margin-top: 12px !important; }}
  {NAV} .ant-tabs-tab {{ flex-direction: column; justify-content: center !important; gap: 2px; min-height: 60px;
    padding: 6px 2px !important; border-radius: 16px !important; }}
  {NAV} .ant-tabs-tab-btn {{ flex: none; justify-content: center !important; text-align: center !important;
    font: 500 11.5px/1.2 var(--md-font) !important; }}
  {NAV} .ant-tabs-tab-btn .dragdroppable, {NAV} .ant-tabs-tab-btn .dragdroppable-tab {{ justify-content: center; }}
  {NAV} .ant-tabs-tab .anchor-link-container {{ display: none !important; }}
}}
'''
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472)
    old_css, old_pos = d.css, d.position_json
    css = old_css
    for a, b in REPL:
        assert css.count(a) == 1, ("not once", a[:70], css.count(a)); css = css.replace(a, b)
    css = css.rstrip("\n") + "\n" + ADD
    pos = json.loads(old_pos); changed = []
    for k, v in pos.items():
        if isinstance(v, dict) and v.get("type") == "MARKDOWN":
            c = v["meta"].get("code", ""); n = re.sub(r"(\d) %", "\\1\u00a0%", c)
            if n != c: v["meta"]["code"] = n; changed.append((k, c.count(" %") - n.count(" %")))
    for l in difflib.unified_diff(old_css.splitlines(), css.splitlines(), lineterm="", n=0): print(l)
    print("markdown blocks: « 9 % » → « 9\\u00a0% » (non-breaking space):", changed)
    if sys.argv[1] == "apply":
        json.dump({"css": old_css, "position_json": old_pos}, open("/tmp/d472-before-ux-20261214.json", "w"), ensure_ascii=False)
        d.css = css; d.position_json = json.dumps(pos, ensure_ascii=False); db.session.commit(); print("APPLIED")
    else:
        db.session.rollback(); print("DRY")
