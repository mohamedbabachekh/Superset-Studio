"""Two published CEM charts the re-audit found wrong, put right through Superset's REST API (ADR 0027).

    python tools/v1/fix_prod_charts.py              says what it would change, changes nothing (the default)
    python tools/v1/fix_prod_charts.py --apply      changes it, then reads both charts back and checks them

  chart 906  « QoE Score by region », the map on CEM QoE Overview (dashboard 117). It read a draft copy of the
             mart in schema bi_dev, built by dbt for one project and 20 days stale, while the charts beside it
             read the governed mart. It is pointed at bi.mart_cem_qoe_daily, which now carries region_iso itself.
  chart 976  « QoE score today », on CEM audit Overview (dashboard 132). It showed 4.18, the 90-day weighted
             mean, under a title that says today; the latest day is 4.21. It becomes a headline number over a
             daily series, which Superset draws as the value of the LATEST day, and its title says « latest
             day », since the data ends the day before the kit was started. With --title-only it keeps its
             90-day value and only its title changes, to say so.

It signs in as the engine's own Superset account (AIBI_SUPERSET_USER, sharpsight-ai by default), which owns both
charts and the mart's dataset, with AIBI_SUPERSET_PASSWORD from the environment or from the kit's .env. Nothing
else is touched: no dashboard layout, no other chart, no database. Before anything is changed, both charts are
saved whole to a JSON file in the system's temporary folder, and the file is named, so the change can be undone
by hand. Run twice, it says the charts are already right and changes nothing.

Run it after bootstrap.sql has built the mart with region_iso (`bash ai-bi.sh start`): the map is drawn from
that column, and the dataset's column list is refreshed here if Superset has not seen it yet.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import requests

MART_SCHEMA, MART_TABLE = "bi", "mart_cem_qoe_daily"
MAP_CHART, MAP_DASHBOARD = 906, 117
KPI_CHART, KPI_DASHBOARD = 976, 132
KPI_TITLE_LATEST = "QoE score, latest day"
KPI_TITLE_PERIOD = "QoE score, last 90 days"
METRIC = "cem__qoe_score"
REPO = Path(__file__).resolve().parents[2]


class Refused(Exception):
    """A state the script will not act on; the message says what was found."""


# ── configuration ─────────────────────────────────────────────────────────────────────────────────────────────
def _dotenv() -> dict[str, str]:
    """The kit's .env, read as plain KEY=value lines: compose's own interpolation is not needed for the two
    values used here, and the file is never printed."""
    found: dict[str, str] = {}
    path = REPO / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                found[key.strip()] = value.strip()
    return found


def _setting(name: str, default: Optional[str] = None) -> Optional[str]:
    return os.environ.get(name) or _dotenv().get(name) or default


# ── Superset ──────────────────────────────────────────────────────────────────────────────────────────────────
class Superset:
    def __init__(self, base: str, user: str, password: str):
        self.base = base.rstrip("/")
        self.http = requests.Session()
        r = self.http.post(f"{self.base}/api/v1/security/login", timeout=30,
                           json={"username": user, "password": password, "provider": "db", "refresh": False})
        if r.status_code != 200:
            raise Refused(f"Superset refused the sign-in of {user} (HTTP {r.status_code})")
        self.http.headers["Authorization"] = "Bearer " + r.json()["access_token"]
        token = self.http.get(f"{self.base}/api/v1/security/csrf_token/", timeout=30).json()["result"]
        self.http.headers.update({"X-CSRFToken": token, "Referer": self.base})

    def get(self, path: str, **params: Any) -> dict[str, Any]:
        r = self.http.get(f"{self.base}{path}", params=params or None, timeout=120)
        if r.status_code != 200:
            raise Refused(f"GET {path} answered HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def put(self, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        r = self.http.put(f"{self.base}{path}", json=body, timeout=120)
        if r.status_code not in (200, 201):
            raise Refused(f"PUT {path} answered HTTP {r.status_code}: {r.text[:300]}")
        return r.json() if r.text else {}

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        r = self.http.post(f"{self.base}{path}", json=body, timeout=120)
        if r.status_code != 200:
            raise Refused(f"POST {path} answered HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def chart(self, chart_id: int) -> dict[str, Any]:
        return self.get(f"/api/v1/chart/{chart_id}")["result"]

    def mart_dataset(self, database_id: int) -> dict[str, Any]:
        q = (f"(filters:!((col:table_name,opr:eq,value:{MART_TABLE}),(col:schema,opr:eq,value:{MART_SCHEMA})),"
             f"columns:!(id,table_name,schema,database.id),page_size:20)")
        found = [d for d in self.get("/api/v1/dataset/", q=q)["result"]
                 if (d.get("database") or {}).get("id") == database_id]
        if len(found) != 1:
            raise Refused(f"expected one dataset {MART_SCHEMA}.{MART_TABLE} on database {database_id}, "
                          f"found {len(found)}")
        return self.get(f"/api/v1/dataset/{found[0]['id']}")["result"]


# ── what each chart should become ─────────────────────────────────────────────────────────────────────────────
def _on_dashboard(chart: dict[str, Any], dashboard_id: int) -> None:
    on = [d["id"] for d in chart.get("dashboards") or []]
    if dashboard_id not in on:
        raise Refused(f"chart {chart['id']} is on dashboards {on}, not on {dashboard_id}: not the chart audited")


def _repointed(chart: dict[str, Any], dataset_id: int) -> dict[str, Any]:
    """The same chart over another dataset: its params and saved query name the dataset in three places."""
    params = json.loads(chart.get("params") or "{}")
    params["datasource"] = f"{dataset_id}__table"
    body: dict[str, Any] = {"datasource_id": dataset_id, "datasource_type": "table",
                            "params": json.dumps(params)}
    if chart.get("query_context"):
        context = json.loads(chart["query_context"])
        context["datasource"] = {"id": dataset_id, "type": "table"}
        if isinstance(context.get("form_data"), dict):
            context["form_data"]["datasource"] = f"{dataset_id}__table"
        # The map is drawn from its params (a legacy chart type), but its saved query, the one the chart's
        # /data route answers with, grouped by nothing and gave one country-wide number: it is given the map's
        # entity, so that the route returns what the map draws, one row per region.
        entity = params.get("entity")
        for query in context.get("queries") or []:
            if entity and not query.get("columns"):
                query["columns"] = [entity]
        body["query_context"] = json.dumps(context)
    return body


def _latest_day(chart: dict[str, Any], time_column: str) -> dict[str, Any]:
    """The headline number over a daily series. Superset's « Big Number with Trendline » shows the value of the
    last point of the series, which here is the latest day, and still answers the dashboard's filters. The
    query is the one its chart plugin sends: the time column as the x-axis at a one-day grain, pivoted on it."""
    params = json.loads(chart.get("params") or "{}")
    params.update(viz_type="big_number", x_axis=time_column, time_grain_sqla="P1D", show_trend_line=True,
                  start_y_axis_at_zero=False, aggregation="LAST_VALUE", rolling_type="None",
                  compare_lag="", compare_suffix="")
    params.pop("granularity_sqla", None)
    filters = [{"col": f["subject"], "op": f["operator"], "val": f.get("comparator")}
               for f in params.get("adhoc_filters") or []
               if f.get("expressionType") == "SIMPLE" and f.get("subject")]
    dataset_id = int(str(params["datasource"]).split("__")[0])
    context = {
        "datasource": {"id": dataset_id, "type": "table"}, "force": False,
        "queries": [{
            "filters": filters, "extras": {"having": "", "where": ""}, "applied_time_extras": {},
            "columns": [{"timeGrain": "P1D", "columnType": "BASE_AXIS", "sqlExpression": time_column,
                         "label": time_column, "expressionType": "SQL"}],
            "metrics": [params["metric"]], "annotation_layers": [], "series_limit": 0, "order_desc": True,
            "url_params": {}, "custom_params": {}, "custom_form_data": {},
            "post_processing": [
                {"operation": "pivot", "options": {"index": [time_column], "columns": [],
                                                   "aggregates": {params["metric"]: {"operator": "mean"}},
                                                   "drop_missing_columns": True}},
                {"operation": "flatten"},
            ],
        }],
        "form_data": {**params, "slice_id": chart["id"], "force": False, "result_format": "json",
                      "result_type": "full"},
        "result_format": "json", "result_type": "full",
    }
    return {"slice_name": KPI_TITLE_LATEST, "viz_type": "big_number", "params": json.dumps(params),
            "query_context": json.dumps(context)}


def _changes(before: dict[str, Any], body: dict[str, Any]) -> list[str]:
    said = []
    for key, value in body.items():
        if key in ("params", "query_context"):
            old = json.loads(before.get(key) or "{}")
            new = json.loads(value)
            keys = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
            said.append(f"{key}: " + (", ".join(f"{k} {json.dumps(old.get(k))} → {json.dumps(new.get(k))}"
                                                 if k not in ("queries", "form_data") else f"{k} rebuilt"
                                                 for k in keys) or "unchanged"))
        elif before.get(key) != value:
            said.append(f"{key}: {json.dumps(before.get(key))} → {json.dumps(value)}")
    return said


# ── reading back ──────────────────────────────────────────────────────────────────────────────────────────────
def _scalar(superset: Superset, dataset_id: int, sql: str, where: str = "") -> Any:
    """One number from the dataset, asked through Superset's own query API, as a chart asks."""
    body = {"datasource": {"id": dataset_id, "type": "table"}, "force": True, "result_format": "json",
            "result_type": "full", "queries": [{
                "columns": [], "row_limit": 1, "extras": {"where": where, "having": ""},
                "metrics": [{"expressionType": "SQL", "sqlExpression": sql, "label": "value"}]}]}
    rows = superset.post("/api/v1/chart/data", body)["result"][0]["data"]
    return rows[0]["value"] if rows else None


def _day(value: Any) -> Optional[str]:
    """A day as Superset's JSON gives it back: an ISO string, or a number of seconds (an SQL expression's
    result) or of milliseconds (a temporal column) since 1970."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return time.strftime("%Y-%m-%d", time.gmtime(seconds))
    return str(value)[:10]


def read_back(superset: Superset, mart: dict[str, Any], kpi_mode: str) -> list[str]:
    problems: list[str] = []
    latest = _day(_scalar(superset, mart["id"], "MAX(date)"))

    chart = superset.chart(MAP_CHART)
    chart_ds = json.loads(chart["params"]).get("datasource")
    data = superset.get(f"/api/v1/chart/{MAP_CHART}/data/", force="true")["result"][0]
    rows = data.get("data") or []
    print(f"  chart {MAP_CHART}: datasource {chart_ds} ({MART_SCHEMA}.{MART_TABLE} is {mart['id']}__table), "
          f"{len(rows)} region rows")
    if chart_ds != f"{mart['id']}__table":
        problems.append(f"chart {MAP_CHART} still reads {chart_ds}")
    if len(rows) != 16 or any(r.get("region_iso") is None for r in rows):
        problems.append(f"chart {MAP_CHART} returned {len(rows)} regions, 16 with a code expected")
    # the map has no time axis: its range is the dataset's, which must reach the mart's latest day
    last = _day(_scalar(superset, mart["id"], "MAX(date)", "region_iso IS NOT NULL"))
    print(f"  chart {MAP_CHART}: its rows run to {last}; the mart's latest day is {latest}")
    if last != latest:
        problems.append(f"chart {MAP_CHART}'s data stops at {last}, the mart at {latest}")

    chart = superset.chart(KPI_CHART)
    expected = _scalar(superset, mart["id"], "SUM(qoe_score * active_users) / NULLIF(SUM(active_users), 0)",
                       f"date = '{latest}'" if kpi_mode == "latest" else "")
    data = superset.get(f"/api/v1/chart/{KPI_CHART}/data/", force="true")["result"][0]
    rows = data.get("data") or []
    if kpi_mode == "latest":
        stamps = [r.get("date") for r in rows]
        last_row = max(rows, key=lambda r: r.get("date") or 0) if rows else {}
        shown = last_row.get(METRIC)
        day = _day(last_row.get("date")) if stamps else None
    else:
        shown, day = (rows[0].get(METRIC) if rows else None), "the whole period"
    print(f"  chart {KPI_CHART}: « {chart['slice_name']} », {chart['viz_type']}, shows {shown} for {day}; "
          f"the metric on {latest if kpi_mode == 'latest' else 'every day'} is {expected}")
    if shown is None or expected is None or abs(float(shown) - float(expected)) > 1e-9:
        problems.append(f"chart {KPI_CHART} shows {shown}, {expected} expected")
    if kpi_mode == "latest" and day != latest:
        problems.append(f"chart {KPI_CHART}'s last point is {day}, not the latest day {latest}")
    return problems


# ── the run ───────────────────────────────────────────────────────────────────────────────────────────────────
def main(argv: Optional[list[str]] = None) -> int:
    # A Windows console writes in its own code page, which has no « or →: the report is UTF-8 everywhere.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="change the charts (without it: say what would change)")
    parser.add_argument("--title-only", action="store_true",
                        help=f"leave chart {KPI_CHART}'s value as it is and retitle it « {KPI_TITLE_PERIOD} »")
    parser.add_argument("--superset", default=_setting("AIBI_SUPERSET_PUBLIC_URL", "http://127.0.0.1:3002"))
    parser.add_argument("--user", default=_setting("AIBI_SUPERSET_USER", "sharpsight-ai"))
    args = parser.parse_args(argv)
    password = _setting("AIBI_SUPERSET_PASSWORD")
    if not password:
        print("AIBI_SUPERSET_PASSWORD is neither in the environment nor in the kit's .env", file=sys.stderr)
        return 2
    kpi_mode = "period" if args.title_only else "latest"

    try:
        superset = Superset(args.superset, args.user, password)
        map_chart, kpi_chart = superset.chart(MAP_CHART), superset.chart(KPI_CHART)
        _on_dashboard(map_chart, MAP_DASHBOARD)
        _on_dashboard(kpi_chart, KPI_DASHBOARD)
        current = superset.get(f"/api/v1/dataset/{map_chart['datasource_id']}")["result"]
        mart = superset.mart_dataset(current["database"]["id"])
        print(f"chart {MAP_CHART} « {map_chart['slice_name']} » reads dataset {current['id']} = "
              f"{current['schema']}.{current['table_name']}")
        print(f"chart {KPI_CHART} « {kpi_chart['slice_name']} » is a {kpi_chart['viz_type']}")

        plans: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        if map_chart["datasource_id"] != mart["id"]:
            plans.append((MAP_CHART, map_chart, _repointed(map_chart, mart["id"])))
        if kpi_mode == "latest" and kpi_chart["viz_type"] != "big_number":
            time_column = mart.get("main_dttm_col") or "date"
            plans.append((KPI_CHART, kpi_chart, _latest_day(kpi_chart, time_column)))
        elif kpi_mode == "period" and kpi_chart["slice_name"] != KPI_TITLE_PERIOD:
            plans.append((KPI_CHART, kpi_chart, {"slice_name": KPI_TITLE_PERIOD}))

        for chart_id, before, body in plans:
            print(f"\nplanned for chart {chart_id}:")
            for line in _changes(before, body):
                print("  " + line)
        if not plans:
            print("\nboth charts are already right: nothing to change")

        columns = {c["column_name"] for c in mart.get("columns") or []}
        if "region_iso" not in columns:
            print(f"\ndataset {mart['id']} ({MART_SCHEMA}.{MART_TABLE}) does not list region_iso yet: "
                  f"its columns are refreshed from the table before the map is pointed at it")

        if not args.apply:
            print("\ndry run: nothing was changed. Run with --apply to make these changes.")
            return 0

        if "region_iso" not in columns:
            superset.put(f"/api/v1/dataset/{mart['id']}/refresh")
            mart = superset.get(f"/api/v1/dataset/{mart['id']}")["result"]
            if "region_iso" not in {c["column_name"] for c in mart.get("columns") or []}:
                raise Refused(f"{MART_SCHEMA}.{MART_TABLE} has no column region_iso: bootstrap.sql builds it; "
                              f"start the kit with `bash ai-bi.sh start` first")
        if plans:
            saved = Path(tempfile.gettempdir()) / f"fix_prod_charts.before.{time.strftime('%Y%m%dT%H%M%S')}.json"
            saved.write_text(json.dumps({str(c): copy.deepcopy(b) for c, b, _ in plans}, ensure_ascii=False,
                                        indent=2), encoding="utf-8")
            print(f"\nthe charts as they were are saved in {saved}")
            for chart_id, _, body in plans:
                superset.put(f"/api/v1/chart/{chart_id}", body)
                print(f"chart {chart_id} updated")

        print("\nread back:")
        problems = read_back(superset, mart, kpi_mode)
    except Refused as exc:
        print(f"\nstopped: {exc}", file=sys.stderr)
        return 1
    if problems:
        print("\nNOT RIGHT:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    print("\nboth charts read back as intended")
    return 0


if __name__ == "__main__":
    sys.exit(main())
