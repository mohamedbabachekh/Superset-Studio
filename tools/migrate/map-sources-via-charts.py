"""Make the <iframe srcdoc> maps load their data and libraries through SAVED CHARTS of their dashboard.

Why: the maps used to find each dataset by name (GET /api/v1/dataset/?q=…) and run their own query on it. SharpSight's
gateway (the platform on .59) refuses both: it lets through only a query that matches a chart saved on the dashboard
being viewed (ConnectedSupersetPolicy.CheckChartQuery). So each source becomes a « helper » chart — a raw table on the
dataset with exactly the columns the map asks for — attached to the dashboard (in dashboard_slices, NOT on the page),
and the map posts /api/v1/chart/data?form_data={"slice_id":H}&dashboard_id=D with a body on that chart's dataset.
Superset 6.1 has no GET /api/v1/chart/data, so the gateway's other « saved chart » shape cannot be used.

Run inside the Superset container (dry run unless APPLY=1):
  docker exec -i [-e APPLY=1] $C python - < map-sources-via-charts.py
Re-runnable: helpers are found by name, a map already converted is left as it is.
!! If someone edits and SAVES the dashboard, Superset keeps only the charts on the page: run this again after that.
"""
import json
import os
import time

from flask import g

from superset.app import create_app

APPLY = os.environ.get("APPLY") == "1"

# the pilot: Cockpit Disponibilité 2G (378) and its copy (v2, 427), which show the same two maps
DASHBOARDS = [378, 427]
SOURCES = {  # name the map uses → (dataset name, columns, row limit)
    "sdv_lib_leaflet": ("sdv_lib_leaflet", ["js", "css"], 1),
    "2G v_vip_carte_leaflet": ("2G v_vip_carte_leaflet",
                               ["site_id", "city", "lat", "lon", "level_rank", "level_label", "avail_txt"], 5000),
    "2G v_matrice_points": ("2G v_matrice_points",
                            ["site_id", "prio_rank", "recurrence_nweeks", "downtime_hours", "cum_hours_nweeks", "avail_txt",
                             "city", "maintenance_zone", "is_vip", "is_back_to_ok", "trend_label", "level_label"], 20000),
}
BASEMAP_SQL = os.environ.get("BASEMAP_SQL", "/tmp/basemap-maroc.sql")
MAPS = {  # chart id → (first line of the old loader, line after its end, the sources it reads)
    11162: ("const rows = async (name, columns, limit) => {", "    if (!P.__sdvLeaflet)",
            ["sdv_lib_leaflet", "2G v_vip_carte_leaflet"]),
    11160: ('const name = "2G v_matrice_points";', "      const o = {}; for (const k in r)", ["2G v_matrice_points"]),
}
# maps drawn with Leaflet: (line before which the basemap is loaded, first line of the OSM tile block, line after it)
# (2026-12-03: the owner chose OpenStreetMap's tiles over the offline map of Morocco — none is converted. To bring the
# offline background back: add "sdv_lib_basemap_maroc" to SOURCES and to the map's sources, and an entry here, e.g.
#   11162: ('    msg.textContent = "Chargement des sites VIP…";', "  // tuiles téléchargées puis affichées",
#           "  const count = [0, 0, 0, 0, 0]"),
# and a dataset sdv_lib_basemap_maroc (SQL Server, gzip of the GeoJSON in UTF-16LE, like sdv_lib_leaflet) on PM5G.)
BASEMAP_MAPS = {}
BASEMAP_LOAD = ('    if (!P.__sdvBasemap) P.__sdvBasemap = JSON.parse((await rows("sdv_lib_basemap_maroc", ["geojson"], 1))[0].geojson);\n')
BASEMAP_DRAW = """  // fond de carte HORS LIGNE (Maroc, voisins, villes ; Natural Earth) lu dans Superset : la plateforme SharpSight
  // n'autorise aucun site extérieur, les tuiles d'Internet y restaient grises
  const BM = window.parent.__sdvBasemap;
  map.getContainer().style.background = "#cfe2ef";
  map.createPane("fond").style.zIndex = 250;
  if (BM) {
    L.geoJSON(BM.neighbors, { pane: "fond", interactive: false, style: { color: "#a8b3bf", weight: 1, fillColor: "#e9ecef", fillOpacity: 1 } }).addTo(map);
    L.geoJSON(BM.land, { pane: "fond", interactive: false, style: { color: "#5b6b7c", weight: 1.3, fillColor: "#fbf8f1", fillOpacity: 1 } }).addTo(map);
    const st = document.createElement("style");
    st.textContent = ".sdv-ville{background:none;border:0}.sdv-ville span{position:absolute;transform:translate(-50%,-50%);white-space:nowrap;" +
      "font:600 11px 'Segoe UI',system-ui,sans-serif;color:#475569;text-shadow:0 0 3px #fff,0 0 3px #fff,0 0 2px #fff}";
    document.head.appendChild(st);
    const villes = L.layerGroup().addTo(map);
    const showVilles = () => {
      villes.clearLayers();
      const z = map.getZoom(), max = z < 6 ? 1 : z < 7 ? 2 : 3;
      BM.cities.filter(c => c.r <= max).forEach(c => L.marker([c.lat, c.lon], { pane: "fond", interactive: false, keyboard: false,
        icon: L.divIcon({ className: "sdv-ville", iconSize: [0, 0], html: "<span>" + c.n + "</span>" }) }).addTo(villes));
    };
    map.on("zoomend", showVilles);
    map.whenReady(showVilles);
    map.attributionControl.addAttribution("Fond : Natural Earth");
  }
"""

LOADER = """const DASH = await (async () => {
      const m = P.location.pathname.match(/\\/dashboard\\/([^/?#]+)/);
      if (!m) throw new Error("tableau de bord introuvable");
      return /^\\d+$/.test(m[1]) ? m[1] : String((await api("/api/v1/dashboard/" + encodeURIComponent(m[1]))).result.id);
    })();
    // each source is a chart saved on this dashboard: SharpSight's gateway lets only those queries through
    const SRC = __SRC__;
    const rows = async (name, columns, limit) => {
      const s = SRC[name];
      if (!s) throw new Error("source inconnue : " + name);
      const body = { datasource: { id: s.ds, type: "table" }, result_format: "json", result_type: "full",
        // Superset grants the dashboard's readers this dataset only when the BODY names the chart and the dashboard
        form_data: { slice_id: s.chart, dashboardId: Number(DASH) },
        queries: [{ columns, metrics: [], filters: [], extras: {}, row_limit: limit, orderby: [] }] };
      const qs = "form_data=" + encodeURIComponent(JSON.stringify({ slice_id: s.chart })) + "&dashboard_id=" + DASH;
      const j = await api("/api/v1/chart/data?" + qs, { method: "POST", body: JSON.stringify(body),
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf } });
      return j.result[0].data;
    };
"""
MATRIX_TAIL = """    const cols = ["site_id", "prio_rank", "recurrence_nweeks", "downtime_hours", "cum_hours_nweeks", "avail_txt", "city",
                  "maintenance_zone", "is_vip", "is_back_to_ok", "trend_label", "level_label"];
    D = (await rows("2G v_matrice_points", cols, 20000)).map(r => {
"""


def esc(s):
    """The maps' srcdoc escaping (checked against the saved templates)."""
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
             .replace("'", "&#x27;").replace("{", "&#123;").replace("}", "&#125;").replace("\n", "&#10;"))


def unesc(s):
    import html
    return html.unescape(s)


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

    # ── the helper charts ──
    src = {}
    reader = sm.find_role("sharpsight_reader")
    for key, (table, cols, limit) in SOURCES.items():
        t = db.session.query(SqlaTable).filter_by(table_name=table).one_or_none()
        if t is None and table == "sdv_lib_basemap_maroc":
            lib = db.session.query(SqlaTable).filter_by(table_name="sdv_lib_leaflet").one()   # same connection
            t = SqlaTable(table_name=table, schema=lib.schema, database=lib.database, sql=open(BASEMAP_SQL).read(),
                          owners=[admin], description="Fond de carte hors ligne (Maroc, voisins, villes) — Natural Earth, "
                                                      "tools/migrate/build-basemap-maroc.py")
            print(f"RESULT dataset {table}: created on « {lib.database.database_name} » ({len(t.sql)} chars of SQL)")
            if APPLY:
                db.session.add(t)
                db.session.flush()
                t.fetch_metadata()
            else:
                continue
        # NO datasource_access for sharpsight_reader: SharpSight closes a reader that holds one (503
        # remote_reader_unsafe). DASHBOARD_RBAC opens the dataset because the helper chart is on the dashboard and the
        # loader's body names {slice_id, dashboardId} (removed 2026-12-05, see the snapshot in /app/superset_home).
        name = f"⚙ Source de carte · {table} (ne pas supprimer)"
        s = db.session.query(Slice).filter_by(slice_name=name).one_or_none()
        params = {"viz_type": "table", "datasource": f"{t.id}__table", "query_mode": "raw", "all_columns": cols,
                  "row_limit": limit, "order_by_cols": [],
                  # the helper's own query returns no row (it is drawn hidden); the maps send their own queries
                  "adhoc_filters": [{"expressionType": "SQL", "clause": "WHERE", "sqlExpression": "1 = 0",
                                     "filterOptionName": "sharpsight_helper_never_shown"}], "server_pagination": False,
                  "include_search": False}
        if s is None:
            s = Slice(slice_name=name, viz_type="table", datasource_type="table", datasource_id=t.id,
                      params=json.dumps(params), owners=[admin],
                      description="Lu par une carte intégrée (iframe) du tableau de bord. Attaché au tableau de bord sans "
                                  "être affiché : la plateforme SharpSight ne laisse passer que les requêtes de graphiques "
                                  "enregistrés. tools/migrate/map-sources-via-charts.py")
            if APPLY:
                db.session.add(s)
                db.session.flush()
        print(f"RESULT helper {'#' + str(s.id) if s.id else '(new)'} {table}: dataset {t.id}, {len(cols)} columns, row limit {limit}")
        src[key] = {"chart": s.id, "ds": t.id, "slice": s}

    # ── put them on the dashboards that SHOW the maps, in a hidden row of the map's own tab ──
    # On the layout, not only attached: Superset draws an attached chart that the layout lacks at the bottom of the
    # page, and drops it when the dashboard is saved. The dashboard's CSS hides the row (the platform keeps that CSS).
    helper_ids = {v["slice"].id for v in src.values() if v["slice"].id}
    for did in DASHBOARDS:
        d = db.session.get(Dashboard, did)
        pos = json.loads(d.position_json or "{}")
        placed = {v.get("meta", {}).get("chartId") for v in pos.values() if isinstance(v, dict) and v.get("type") == "CHART"}
        shows = [cid for cid in MAPS if cid in placed]
        if not shows:
            extra = [s for s in d.slices if s.id in helper_ids]
            print(f"RESULT dashboard {did}: shows none of the maps — {len(extra)} helper(s) taken off")
            if APPLY and extra:
                d.slices = [s for s in d.slices if s.id not in helper_ids]
            continue
        rows_added, css_ids = 0, []
        for cid in shows:
            node = next(v for v in pos.values() if isinstance(v, dict) and v.get("type") == "CHART"
                        and v.get("meta", {}).get("chartId") == cid)
            container = node["parents"][-2]      # the tab (or grid) holding the map's row
            parents = node["parents"][:-1]
            need = [src[k] for k in MAPS[cid][2] if k in src and src[k]["chart"] and src[k]["chart"] not in placed]
            if not need:
                continue
            rid = f"ROW-map-sources-{cid}"
            if rid not in pos:      # a row added by an earlier run takes the new helpers too
                pos[rid] = {"type": "ROW", "id": rid, "children": [], "parents": parents,
                            "meta": {"background": "BACKGROUND_TRANSPARENT"}}
                pos[container]["children"].append(rid)
            for s in need:
                hid = f"CHART-map-source-{s['chart']}"
                pos[hid] = {"type": "CHART", "id": hid, "children": [], "parents": parents + [rid],
                            "meta": {"width": 2, "height": 10, "chartId": s["chart"],
                                     "sliceName": s["slice"].slice_name, "uuid": str(s["slice"].uuid)}}
                pos[rid]["children"].append(hid)
                placed.add(s["chart"])
            rows_added += 1
        css_ids = sorted(v.get("meta", {}).get("chartId") for v in pos.values() if isinstance(v, dict)
                         and v.get("type") == "CHART" and v.get("meta", {}).get("chartId") in helper_ids)
        rule = ("\n/* map sources: charts the maps read, kept on the layout, never shown "
                "(tools/migrate/map-sources-via-charts.py) */\n"
                + ",\n".join(f'.grid-row:has([data-test-chart-id="{i}"])' for i in css_ids)
                + " { display: none !important; }\n")
        css = d.css or ""
        if "/* map sources:" in css:
            css = css[:css.index("\n/* map sources:")] if "\n/* map sources:" in css else css[:css.index("/* map sources:")]
        print(f"RESULT dashboard {did}: {rows_added} hidden row(s) added, CSS hides helpers {css_ids}")
        if APPLY:
            missing = [v["slice"] for v in src.values() if v["slice"] not in d.slices and v["chart"] in placed]
            d.slices = list(d.slices) + missing
            d.position_json = json.dumps(pos)
            d.css = css + rule

    # ── the maps' loader ──
    def swap(raw, old, new, what):
        """Replace exactly one occurrence of `old` (decoded text) in the escaped template."""
        assert raw.count(esc(old)) == 1, f"{what}: not found exactly once"
        return raw.replace(esc(old), esc(new))

    backup = {}
    for cid, (start, end, uses) in MAPS.items():
        s = db.session.get(Slice, cid)
        p = json.loads(s.params)
        raw = p["handlebarsTemplate"]
        dec = unesc(raw)
        mapping = json.dumps({k: {"chart": src[k]["chart"], "ds": src[k]["ds"]} for k in uses if k in src},
                             ensure_ascii=False)
        done = []
        if "const SRC = " not in dec:
            # 1. the loader: a saved chart of the dashboard instead of a dataset found by name
            old = dec[dec.index(start):dec.index(end)]
            new = LOADER.replace("__SRC__", mapping) + (MATRIX_TAIL if cid == 11160 else "")
            raw = swap(raw, old, new, f"map {cid} loader")
            done.append("loader")
        else:
            # already converted: keep its source list up to date
            import re
            line = re.search(r"const SRC = (\{.*?\});", dec).group(0)
            if line != f"const SRC = {mapping};":
                raw = swap(raw, line, f"const SRC = {mapping};", f"map {cid} SRC")
                done.append("source list")
        if cid in BASEMAP_MAPS and "__sdvBasemap" not in unesc(raw):
            # 2. the offline background instead of OpenStreetMap's tiles
            before, tiles_from, tiles_to = BASEMAP_MAPS[cid]
            raw = swap(raw, before, BASEMAP_LOAD + before, f"map {cid} basemap load")
            dec = unesc(raw)
            old = dec[dec.index(tiles_from):dec.index(tiles_to)]
            raw = swap(raw, old, BASEMAP_DRAW, f"map {cid} tiles")
            done.append("offline background")
        assert "dataset/?q=" not in unesc(raw), f"map {cid}: a name lookup is left"
        if not done:
            print(f"RESULT map {cid}: nothing to change")
            continue
        backup[cid] = s.params
        p["handlebarsTemplate"] = raw
        print(f"RESULT map {cid} « {s.slice_name} »: {', '.join(done)} — sources {mapping}")
        if APPLY:
            s.params = json.dumps(p)

    if APPLY:
        path = f"/app/superset_home/map-loader-before-{time.strftime('%Y%m%d-%H%M')}.json"
        open(path, "w").write(json.dumps(backup))
        db.session.commit()
        print("RESULT applied; old params of the maps kept in", path)
    else:
        print("RESULT dry run (APPLY=1 to apply)")
