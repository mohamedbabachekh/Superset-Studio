"""Calendar on/off on « Pic journalier »: clean copy of 13665 + nested tabs styled as an MD3 segmented button. usage: dry|apply"""
import json, sys, copy, uuid
from superset.app import create_app
app = create_app()
TOP = ".dashboard-component-tabs:not(.ant-tabs-tabpane .dashboard-component-tabs) > .ant-tabs"
SEG = ".ant-tabs-tabpane .dashboard-component-tabs > .ant-tabs"
CSS_ADD = f'''
/* Bascule « Calendrier Maroc » (Pic journalier) : onglets imbriqués présentés en bouton segmenté MD3, 40 px, contour --ol,
   segment choisi en secondary-container avec une coche. Le premier onglet (sans calendrier) est celui par défaut. */
{SEG} > .ant-tabs-nav {{ margin: 0 0 12px !important; }}
{SEG} > .ant-tabs-nav::before, {SEG} .ant-tabs-ink-bar, {SEG} .ant-tabs-nav-operations, {SEG} .anchor-link-container {{ display: none !important; }}
{SEG} .ant-tabs-nav-list {{ border: 1px solid var(--ol); border-radius: 20px; overflow: hidden; }}
{SEG} .ant-tabs-tab {{ margin: 0 !important; padding: 0 16px !important; height: 40px; border-left: 1px solid var(--ol) !important;
  background: transparent !important; transition: background .15s; }}
{SEG} .ant-tabs-tab:first-child {{ border-left: 0 !important; }}
{SEG} .ant-tabs-tab:hover {{ background: var(--c3) !important; }}
{SEG} .ant-tabs-tab.ant-tabs-tab-active {{ background: var(--sc) !important; }}
{SEG} .ant-tabs-tab-btn, {SEG} .ant-tabs-tab-btn * {{ font: 500 14px/1 var(--md-font) !important; color: var(--ink) !important; }}
{SEG} .ant-tabs-tab.ant-tabs-tab-active .ant-tabs-tab-btn {{ color: var(--onsc) !important; }}
{SEG} .ant-tabs-tab.ant-tabs-tab-active .ant-tabs-tab-btn::before {{ content: "✓"; margin-right: 8px; font-weight: 600; }}
'''
with app.app_context():
    from superset import db
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    from superset.models.annotations import Annotation
    d = db.session.query(Dashboard).get(472); src = db.session.query(Slice).get(13665)
    # 1. clean copy of 13665 (no annotation layers)
    p = json.loads(src.params); p["annotation_layers"] = []
    new = Slice(slice_name=src.slice_name, viz_type=src.viz_type, datasource_id=src.datasource_id, datasource_type=src.datasource_type,
                params=json.dumps(p, ensure_ascii=False), description=src.description, cache_timeout=src.cache_timeout)
    new.owners = list(src.owners); db.session.add(new); db.session.flush()
    print(f"new chart {new.id} « {new.slice_name} » = copy of 13665 without annotation_layers (same dataset, metrics, filters)")
    d.slices.append(new)
    # 2. layout: TAB-jour → ROW-18 + TABS (Sans calendrier: new chart | Avec calendrier Maroc: ROW-20 with 13665)
    pos = json.loads(d.position_json)
    tab = pos["TAB-jour"]; assert tab["children"] == ["ROW-18", "ROW-20"], tab["children"]
    base = tab["parents"] + ["TAB-jour"]
    old_chart = pos["ROW-20"]["children"]; assert len(old_chart) == 1; ch = pos[old_chart[0]]; assert ch["meta"]["chartId"] == 13665
    T, T1, T2, R1, C1 = "TABS-jourcal", "TAB-jour-sans", "TAB-jour-cal", "ROW-jour-sans", "CHART-47016"
    pos[T] = {"type": "TABS", "id": T, "children": [T1, T2], "parents": base, "meta": {}}
    pos[T1] = {"type": "TAB", "id": T1, "children": [R1], "parents": base + [T], "meta": {"text": "Sans calendrier", "defaultText": "Tab title", "placeholder": "Tab title"}}
    pos[T2] = {"type": "TAB", "id": T2, "children": ["ROW-20"], "parents": base + [T], "meta": {"text": "Avec calendrier Maroc", "defaultText": "Tab title", "placeholder": "Tab title"}}
    pos[R1] = {"type": "ROW", "id": R1, "children": [C1], "parents": base + [T, T1], "meta": {"background": "BACKGROUND_TRANSPARENT"}}
    pos[C1] = {"type": "CHART", "id": C1, "children": [], "parents": base + [T, T1, R1],
               "meta": {"chartId": new.id, "width": ch["meta"]["width"], "height": ch["meta"]["height"], "uuid": str(new.uuid), "sliceName": new.slice_name}}
    pos["ROW-20"]["parents"] = base + [T, T2]; ch["parents"] = base + [T, T2, "ROW-20"]
    tab["children"] = ["ROW-18", T]
    print("layout: TAB-jour [ROW-18, ROW-20] → [ROW-18, TABS « Sans calendrier » (chart", new.id, ") | « Avec calendrier Maroc » (ROW-20, chart 13665)]")
    # 3. filters: the copy must stay out of « Fenêtre 5 min » like 13665
    md = json.loads(d.json_metadata)
    for f in md.get("native_filter_configuration", []):
        ex = f.get("scope", {}).get("excluded", [])
        if 13665 in ex and new.id not in ex: ex.append(new.id); print(f"filter « {f['name']} »: excluded += {new.id}")
    # 4. CSS: drawer rules apply to the top-level tabs only; segmented button for nested tabs; rail words not cut mid-word
    css = d.css; n = css.count(".dashboard-component-tabs > .ant-tabs")
    css = css.replace(".dashboard-component-tabs > .ant-tabs", TOP)
    assert css.count("overflow-wrap: anywhere;") == 1; css = css.replace("overflow-wrap: anywhere;", "overflow-wrap: normal;")
    css = css.rstrip("\n") + "\n" + CSS_ADD
    print(f"CSS: {n} selectors « .dashboard-component-tabs > .ant-tabs » → « {TOP} »; rail: overflow-wrap anywhere → normal; + segmented button block:")
    print(CSS_ADD)
    # 5. shorter CAN label
    for a in db.session.query(Annotation).filter_by(short_descr="au Maroc"): a.short_descr = ""; print("CAN label « CAN 2025 - au Maroc » → « CAN 2025 »")
    if sys.argv[1] == "apply":
        json.dump({"css": d.css, "position_json": d.position_json, "json_metadata": d.json_metadata}, open("/tmp/d472-before-toggle-20261214.json", "w"), ensure_ascii=False)
        d.position_json = json.dumps(pos, ensure_ascii=False); d.json_metadata = json.dumps(md, ensure_ascii=False); d.css = css
        db.session.commit(); print("APPLIED, new chart", new.id)
    else:
        db.session.rollback(); print("DRY (the new chart id above is not kept)")
