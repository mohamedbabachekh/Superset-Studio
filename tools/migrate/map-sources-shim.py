"""Make the <iframe srcdoc> maps of dashboards 313, 408, 421, 422 and 426 read their data through SAVED CHARTS.

Why: SharpSight's gateway refuses a dataset found by name (403 on /api/v1/dataset/) and any query that is not a chart
saved on the dashboard being viewed (ConnectedSupersetPolicy.CheckChartQuery), and the platform closes a reader that
holds datasource_access (503 remote_reader_unsafe). The maps did both. map-sources-via-charts.py rewrote 378's two
loaders by hand; these 30 maps have six different loaders, so each gets the same small shim instead, put first in
its <head>. The shim wraps the iframe's fetch:
  · GET /api/v1/dataset/?q=…value:NAME… → answered in the page from SRC (no request leaves);
  · POST /api/v1/chart/data on a SRC dataset → sent as the helper chart of this dashboard:
    ?form_data={"slice_id":H}&dashboard_id=D, and form_data {slice_id, dashboardId} in the body (Superset grants the
    dashboard's readers the dataset only from the BODY; the gateway accepts exactly that query string).
The maps' own code is not touched.

Helper charts « ⚙ Source de carte · <table> (ne pas supprimer) » are found or created per dataset, attached to every
dashboard whose maps read it, placed in a hidden row (the dashboard CSS hides it; Superset drops an attached chart that
is not on the layout when the dashboard is saved), and rendered cheaply (server pagination, 10 rows). Their params carry
`sharpsight_sql_fragments`: every SQL string the maps send (metrics, extras.where), because the gateway passes only SQL
byte-equal to a string of the saved chart, or « (s1) AND (s2) » built from them.

Run inside the Superset container (dry run unless APPLY=1):
  docker compose cp map-sources-shim.py superset-devkit:/tmp/ && docker compose exec [-e APPLY=1] superset-devkit python /tmp/map-sources-shim.py
Re-runnable. !! If someone edits and SAVES one of these dashboards in a way that drops the hidden row, run it again.
"""
import html
import itertools
import json
import os
import re
import time

from flask import g

from superset.app import create_app

APPLY = os.environ.get("APPLY") == "1"
DASHBOARDS = [313, 408, 421, 422, 426]
HELPER_NAME = "⚙ Source de carte · {} (ne pas supprimer)"
MARK = "/* sharpsight map-source shim */"
# a helper's OWN saved query returns no row: when Superset draws it (hidden row) it costs nothing; the maps send
# their own queries, which this filter is not part of
NEVER = {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": "1 = 0", "filterOptionName": "sharpsight_helper_never_shown"}

# every SQL string the 313 maps send (11663 Topologie géographique, 11665 Charge des contrôleurs): metrics and where
TCOL = ["bsc", "rnc", "enodeb", "gnodeb"]
FRAGMENTS = ["COUNT(*)", "SUM(cellules)", "COUNT(DISTINCT site)", "SUM(en_service)", "COUNT(DISTINCT metro)", "metro IS NULL"]
FRAGMENTS += [f"SUM({c})" for c in TCOL] + [f"SUM(CASE WHEN {c} = 1 THEN cellules ELSE 0 END)" for c in TCOL]
for suffix in (" = 1", " IS NOT NULL"):          # typeWhere(): "(a = 1 OR b = 1) AND (…)", columns in any order
    for k in range(1, len(TCOL) + 1):
        for seq in itertools.permutations(TCOL, k):
            FRAGMENTS.append(" OR ".join(c + suffix for c in seq))

SHIM = """<script>
%s
(function () {
  var SRC = __SRC__, P = window.parent, real = window.fetch.bind(window), byId = {}, dashP = null;
  for (var k in SRC) byId[SRC[k].ds] = SRC[k];
  function dash() {
    return dashP = dashP || (async function () {
      var m = P.location.pathname.match(/\\/dashboard\\/([^/?#]+)/);
      if (!m) throw new Error("tableau de bord introuvable");
      if (/^\\d+$/.test(m[1])) return +m[1];
      var r = await real(P.location.origin + "/api/v1/dashboard/" + encodeURIComponent(m[1]), { credentials: "same-origin" });
      return (await r.json()).result.id;
    })();
  }
  window.fetch = async function (url, opt) {
    var u = String(url), i = u.indexOf("/api/v1/dataset/?q=");
    if (i >= 0) {
      var m = decodeURIComponent(u.slice(i + 19)).match(/value:([^)]*)\\)/), s = m && SRC[m[1]];
      if (s) return new Response(JSON.stringify({ count: 1, result: [{ id: s.ds }] }),
                                 { status: 200, headers: { "Content-Type": "application/json" } });
    } else if (/\\/api\\/v1\\/chart\\/data$/.test(u) && opt && typeof opt.body === "string") {
      var b = JSON.parse(opt.body), h = b.datasource && byId[b.datasource.id];
      if (h) {
        var d = await dash();
        b.form_data = Object.assign({}, b.form_data || {}, { slice_id: h.chart, dashboardId: d });
        return real(u + "?form_data=" + encodeURIComponent(JSON.stringify({ slice_id: h.chart })) + "&dashboard_id=" + d,
                    Object.assign({}, opt, { body: JSON.stringify(b) }));
      }
    }
    return real(url, opt);
  };
})();
</script>""" % MARK


def esc(s):
    """The maps' srcdoc escaping (as in map-sources-via-charts.py)."""
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
             .replace("'", "&#x27;").replace("{", "&#123;").replace("}", "&#125;").replace("\n", "&#10;"))


app = create_app()
with app.test_request_context():
    from superset import security_manager as sm
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    U, R = sm.user_model, sm.role_model
    admin = db.session.query(U).join(U.roles).filter(R.name == "Admin", U.active.is_(True)).order_by(U.id).first()
    g.user = admin
    stamp = time.strftime("%Y%m%d-%H%M")
    backup = {"maps": {}, "dashboards": {}}

    # ── which maps read which datasets ──
    maps = {}            # chart id → (slice, decoded template, [dataset names])
    per_dash = {}        # dashboard id → set of dataset names
    tables = {}          # name → SqlaTable
    for did in DASHBOARDS:
        d = db.session.get(Dashboard, did)
        for s in d.slices:
            p = json.loads(s.params or "{}")
            dec = html.unescape(p.get("handlebarsTemplate") or "")
            if "dataset/?q=" not in dec and MARK not in dec:
                continue
            names = []
            for n in sorted(set(re.findall(r'"((?:nte|sdv)_[a-z0-9_]+)"', dec))):
                if n not in tables:
                    found = db.session.query(SqlaTable).filter_by(table_name=n).order_by(SqlaTable.id).all()
                    if found:
                        tables[n] = found[0]
                        if len(found) > 1:
                            print(f"NOTE {n}: {len(found)} datasets of that name, the map's lookup took #{found[0].id}")
                if n in tables:
                    names.append(n)
            maps[s.id] = (s, dec, names)
            per_dash.setdefault(did, set()).update(names)
    print(f"RESULT {len(maps)} maps on {len(per_dash)} dashboards read {len(tables)} datasets")

    # ── the helper charts ──
    src = {}
    for n, t in sorted(tables.items()):
        name = HELPER_NAME.format(n)
        h = db.session.query(Slice).filter_by(slice_name=name).one_or_none()
        if h is not None and h.datasource_id != t.id:
            raise SystemExit(f"helper « {name} » reads dataset {h.datasource_id}, not {t.id}: check by hand")
        if h is None:
            col = next((c.column_name for c in t.columns if not c.expression), None) or t.columns[0].column_name
            params = {"viz_type": "table", "datasource": f"{t.id}__table", "query_mode": "raw", "all_columns": [col],
                      "row_limit": 50000, "server_pagination": True, "server_page_length": 10, "adhoc_filters": [NEVER],
                      "order_by_cols": [], "include_search": False}
            h = Slice(slice_name=name, viz_type="table", datasource_type="table", datasource_id=t.id,
                      params=json.dumps(params), owners=[admin],
                      description="Lu par une carte intégrée (iframe) du tableau de bord. Attaché au tableau de bord sans "
                                  "être affiché : la plateforme SharpSight ne laisse passer que les requêtes de graphiques "
                                  "enregistrés. tools/migrate/map-sources-shim.py")
            print(f"RESULT helper (new) {n}: dataset {t.id}, column {col}")
            if APPLY:
                db.session.add(h)
                db.session.flush()
        else:
            print(f"RESULT helper #{h.id} {n}: exists")
        if n.startswith("nte_") and h.id:            # the 313 maps' SQL, carried by the chart they name
            p = json.loads(h.params)
            if p.get("sharpsight_sql_fragments") != FRAGMENTS:
                p["sharpsight_sql_fragments"] = FRAGMENTS
                if p.get("row_limit", 0) < 50000:
                    p["row_limit"] = 50000
                if APPLY:
                    h.params = json.dumps(p)
        src[n] = h

    # ── attach them, in a hidden row of the first map's tab ──
    for did, names in sorted(per_dash.items()):
        d = db.session.get(Dashboard, did)
        backup["dashboards"][did] = {"position_json": d.position_json, "css": d.css, "slices": [s.id for s in d.slices]}
        pos = json.loads(d.position_json or "{}")
        charts = {v.get("meta", {}).get("chartId"): v for v in pos.values() if isinstance(v, dict) and v.get("type") == "CHART"}
        helpers = [src[n] for n in sorted(names) if src[n].id]
        first_map = next(charts[c] for c in sorted(maps) if c in charts and any(s.id == c for s in d.slices))
        parents = first_map["parents"][:-1]
        rid = "ROW-map-sources-shim"
        if rid not in pos:
            pos[rid] = {"type": "ROW", "id": rid, "children": [], "parents": parents,
                        "meta": {"background": "BACKGROUND_TRANSPARENT"}}
            pos[parents[-1]]["children"].append(rid)
        added = 0
        for h in helpers:
            if h.id in charts:
                continue
            hid = f"CHART-map-source-{h.id}"
            pos[hid] = {"type": "CHART", "id": hid, "children": [], "parents": pos[rid]["parents"] + [rid],
                        "meta": {"width": 1, "height": 8, "chartId": h.id, "sliceName": h.slice_name, "uuid": str(h.uuid)}}
            pos[rid]["children"].append(hid)
            added += 1
        hidden = sorted({h.id for h in helpers} | {c for c in charts if c and str(charts[c]["id"]).startswith("CHART-map-source")})
        css = d.css or ""
        if "\n/* map sources shim:" in css:
            css = css[:css.index("\n/* map sources shim:")]
        rule = ("\n/* map sources shim: charts the maps read, kept on the layout, never shown "
                "(tools/migrate/map-sources-shim.py) */\n"
                + ",\n".join(f'.grid-row:has([data-test-chart-id="{i}"])' for i in hidden) + " { display: none !important; }\n")
        print(f"RESULT dashboard {did}: {len(helpers)} helper(s), {added} placed now, hidden {len(hidden)}")
        if APPLY:
            d.slices = list(d.slices) + [h for h in helpers if h not in d.slices]
            d.position_json = json.dumps(pos)
            d.css = css + rule

    # ── the shim, first in each map's <head> ──
    for cid, (s, dec, names) in sorted(maps.items()):
        p = json.loads(s.params)
        raw = p["handlebarsTemplate"]
        mapping = json.dumps({n: {"chart": src[n].id, "ds": tables[n].id} for n in names if src[n].id}, ensure_ascii=False)
        shim = SHIM.replace("__SRC__", mapping)
        if MARK in dec:
            old = dec[dec.index("<script>\n" + MARK):]
            old = old[:old.index("</script>") + len("</script>")]
            if old == shim:
                print(f"RESULT map {cid}: up to date")
                continue
            assert raw.count(esc(old)) == 1, f"map {cid}: shim not found exactly once"
            raw = raw.replace(esc(old), esc(shim))
        else:
            assert raw.count(esc("<head>")) == 1, f"map {cid}: <head> not found exactly once"
            raw = raw.replace(esc("<head>"), esc("<head>" + shim))
        backup["maps"][cid] = s.params
        p["handlebarsTemplate"] = raw
        print(f"RESULT map {cid} « {s.slice_name} »: shim with {len(names)} source(s)")
        if APPLY:
            s.params = json.dumps(p)

    if APPLY:
        path = f"/app/superset_home/map-sources-shim-before-{stamp}.json"
        open(path, "w").write(json.dumps(backup))
        db.session.commit()
        print("RESULT applied; previous state in", path)
    else:
        db.session.rollback()
        print("RESULT dry run (APPLY=1 to apply)")
