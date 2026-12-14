"""Dashboard 472: tiles as in the mockup, monthly table latest first, bar stack order.
usage: python apply472.py dry|apply|restore <bars: sum|keep> [backup.json]"""
import json, sys, copy, difflib
from superset.app import create_app
app = create_app()
MODE, BARS = sys.argv[1], sys.argv[2]
BK = sys.argv[3] if len(sys.argv) > 3 else "/tmp/d472-before-tiles-20261214.json"
NX = "day_date > CAST(GETDATE() AS DATE) AND day_date <= DATEADD(month, 12, CAST(GETDATE() AS DATE))"
LS = "day_date > DATEADD(month, -12, CAST(GETDATE() AS DATE)) AND day_date <= CAST(GETDATE() AS DATE)"
def m(label, sql):
    return {"expressionType": "SQL", "sqlExpression": sql, "label": label, "hasCustomLabel": True, "optionName": "metric_t472_" + label}
def peak(col, win):
    return [m("v", f"COALESCE(FORMAT(MAX(CASE WHEN {win} THEN {col} END), 'N0', 'fr-FR'), N'–')"),
            m("s", f"COALESCE(FORMAT(CAST(SUBSTRING(MAX(CASE WHEN {win} AND {col} IS NOT NULL THEN CONCAT(STR({col}, 14, 3), CONVERT(char(10), day_date, 23)) END), 15, 10) AS DATE), 'MMMM yyyy', 'fr-FR'), N'')")]
def tpl(unit, hi=False):
    u = f"<small>{unit}</small>" if unit else ""
    return ("{{#each data}}<div itemprop=\"tile" + (" hi" if hi else "") + "\"><span itemprop=\"t-v\">{{v}}" + u +
            "</span><span itemprop=\"t-s\">{{s}}</span></div>{{/each}}")
def tile(ds, metrics, unit, hi=False):
    return {"datasource": ds, "viz_type": "handlebars", "color_scheme": "supersetColors", "annotation_layers": [],
            "query_mode": "aggregate", "groupby": [], "metrics": metrics, "percent_metrics": [], "all_columns": [],
            "adhoc_filters": [], "row_limit": 1, "order_desc": True, "handlebarsTemplate": tpl(unit, hi), "styleTemplate": ""}
PV = f"MAX(CASE WHEN {NX} THEN prevision_max_gbps END)"
RV = f"MAX(CASE WHEN {LS} THEN reel_max_gbps END)"
TPA = f"CASE WHEN {LS} THEN CAST(tp_par_attache AS FLOAT) END"
ATT = f"CASE WHEN {LS} THEN CAST(attaches_total AS FLOAT) END"
TILES = {
 13658: ("Pic prévu, 12 prochains mois", tile("4046__table", peak("prevision_max_gbps", NX), "Gbit/s", hi=True)),
 13657: ("Pic réel, 12 derniers mois", tile("4046__table", peak("reel_max_gbps", LS), "Gbit/s")),
 13659: ("Croissance attendue du pic", tile("4046__table", [
     m("v", f"COALESCE(FORMAT(100.0 * ({PV} / NULLIF({RV}, 0) - 1), '+0.0;-0.0;0.0', 'fr-FR') + NCHAR(160) + N'%', N'–')"),
     m("s", f"COALESCE(FORMAT({PV}, 'N0', 'fr-FR') + N' contre ' + FORMAT({RV}, 'N0', 'fr-FR'), N'')")], "")),
 13660: ("Débit par attaché au pic", tile("4047__table", [
     m("v", f"COALESCE(FORMAT(AVG({TPA}), 'N2', 'fr-FR'), N'–')"),
     m("s", f"COALESCE(N'moyenne, de ' + FORMAT(MIN({TPA}), 'N2', 'fr-FR') + N' à ' + FORMAT(MAX({TPA}), 'N2', 'fr-FR'), N'')")], "Mbit/s")),
 13661: ("Attachés au pic", tile("4047__table", [
     m("v", f"COALESCE(FORMAT(AVG({ATT}) / 1e6, 'N1', 'fr-FR'), N'–')"),
     m("s", f"COALESCE(N'moyenne, de ' + FORMAT(MIN({ATT}) / 1e6, 'N1', 'fr-FR') + N' à ' + FORMAT(MAX({ATT}) / 1e6, 'N1', 'fr-FR') + NCHAR(160) + N'M', N'')")], "M")),
}
CSS_ADD = r'''
/* Tuiles d'indicateurs (Handlebars) comme la maquette : titre du graphique en libellé 13 px, valeur 30 px,
   unité et légende en dessous ; la première tuile en primary-container. */
.dashboard-component-chart-holder:has([itemprop~="tile"]) { padding: 12px 16px 10px !important; }
.dashboard-component-chart-holder:has([itemprop~="tile"]) .chart-header { margin-bottom: 0 !important; }
.dashboard-component-chart-holder:has([itemprop~="tile"]) .chart-header .header-title,
.dashboard-component-chart-holder:has([itemprop~="tile"]) .chart-header .header-title span { font: 400 13px/1.25 var(--md-font) !important;
  color: var(--ink2) !important; }
[itemprop~="tile"] { display: grid; gap: 2px; font-family: var(--md-font); color: var(--ink); }
[itemprop="t-v"] { font: 600 30px/1.15 var(--md-font); letter-spacing: -.01em; font-variant-numeric: tabular-nums; white-space: nowrap; }
[itemprop="t-v"] small { font: 500 14px var(--md-font); opacity: .8; margin-left: 4px; }
[itemprop="t-s"] { font: 400 13px/1.4 var(--md-font); color: var(--ink2); }
.dashboard-component-chart-holder:has([itemprop~="hi"]) { background: var(--pc) !important; border-color: transparent !important; }
.dashboard-component-chart-holder:has([itemprop~="hi"]) .chart-header .header-title,
.dashboard-component-chart-holder:has([itemprop~="hi"]) .chart-header .header-title span,
.dashboard-component-chart-holder:has([itemprop~="hi"]) [itemprop] { color: var(--onpc) !important; }

/* Tableaux : une cellule vide affiche « – » au lieu de N/A */
.dashboard-component-chart-holder .dt-is-null { font-size: 0 !important; }
.dashboard-component-chart-holder .dt-is-null::after { content: "–"; font-size: 14px; color: var(--ink2); }
'''
def table_params(p):
    p = copy.deepcopy(p)
    p["groupby"] = [{"expressionType": "SQL", "sqlExpression": "FORMAT(day_date, 'MMM yyyy', 'fr-FR')", "label": "Mois"}]
    p["temporal_columns_lookup"] = {}
    p.pop("time_grain_sqla", None)
    p["order_desc"] = True
    return p
def bars_params(p):
    p = copy.deepcopy(p)
    if BARS == "sum":
        p["sort_series_type"] = "sum"; p["sort_series_ascending"] = False
    return p
def show(name, a, b):
    if a == b: return
    print(f"--- {name}")
    for l in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0):
        if not l.startswith(("---", "+++")): print(l)
def pj(x): return json.dumps(x, indent=1, ensure_ascii=False, sort_keys=True)
with app.app_context():
    from superset import db
    from superset.models.slice import Slice
    from superset.models.dashboard import Dashboard
    d = db.session.query(Dashboard).get(472)
    ids = list(TILES) + [13663, 13670]
    sl = {s.id: s for s in db.session.query(Slice).filter(Slice.id.in_(ids))}
    if MODE == "restore":
        b = json.load(open(BK))
        for k, v in b["slices"].items():
            s = sl[int(k)]; s.slice_name, s.viz_type, s.params, s.query_context = v["slice_name"], v["viz_type"], v["params"], v["query_context"]
        d.position_json, d.css = b["position_json"], b["css"]
        db.session.commit(); print("restored from", BK); sys.exit(0)
    backup = {"slices": {i: {"slice_name": s.slice_name, "viz_type": s.viz_type, "params": s.params, "query_context": s.query_context} for i, s in sl.items()},
              "position_json": d.position_json, "css": d.css}
    for i, (name, params) in TILES.items():
        s = sl[i]
        show(f"chart {i} name", s.slice_name, name)
        show(f"chart {i} type", s.viz_type, "handlebars")
        show(f"chart {i} params", pj(json.loads(s.params)), pj(params))
        s.slice_name, s.viz_type, s.params, s.query_context = name, "handlebars", json.dumps(params, ensure_ascii=False), None
    for i, f in ((13663, table_params), (13670, bars_params)):
        s = sl[i]; old = json.loads(s.params); new = f(old)
        show(f"chart {i} params", pj(old), pj(new))
        if new != old: s.params, s.query_context = json.dumps(new, ensure_ascii=False), None
    pos = json.loads(d.position_json); old_pos = copy.deepcopy(pos)
    row = pos["ROW-3"]["children"]
    assert row[:2] == ["CHART-47001", "CHART-47002"], row
    row[0], row[1] = row[1], row[0]
    pos["CHART-47002"]["meta"]["width"], pos["CHART-47001"]["meta"]["width"] = 3, 2
    for c in row:
        meta = pos[c]["meta"]; meta["height"] = 18; meta["sliceName"] = TILES[meta["chartId"]][0]
    show("dashboard 472 layout (ROW-3 only)", pj({k: old_pos[k] for k in ["ROW-3"] + row}), pj({k: pos[k] for k in ["ROW-3"] + row}))
    new_css = d.css.rstrip("\n") + "\n" + CSS_ADD
    show("dashboard 472 css", d.css, new_css)
    if MODE == "apply":
        json.dump(backup, open(BK, "w"), ensure_ascii=False)
        d.position_json, d.css = json.dumps(pos, ensure_ascii=False), new_css
        db.session.commit(); print("APPLIED; backup", BK)
    else:
        db.session.rollback(); print("DRY RUN, nothing written")
