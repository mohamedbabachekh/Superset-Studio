"""Apply in place: one PUT on the same chart id, the layout touched only where the change is, and an undo that
puts back exactly what was there.

The BI engine here is the real `SupersetAdapter` with its HTTP replaced by a recorder (`_request`) and a data
fixture (`chart_data`), so what is held to account is the sequence of calls the adapter really sends: the
re-audit measured 0.06-0.11 s for a PUT of the changed chart, and 120 s for the pipeline it replaces. The
3-second bar on the running kit is measured by the wave's test agents, not here.
"""
from __future__ import annotations

import copy
import json
from datetime import date
from typing import Any

import pytest

from aibi.apply import ApplyError, InPlaceApplier
from aibi.chart_agent import ChartAgent
from aibi.models import DashboardSpec, SectionSpec
from aibi.superset_adapter import SupersetAdapter

ENGINE_DATASET = 30
FIRST_DAY = 1790467200000          # 2026-09-27, as Superset answers a date: milliseconds since the epoch
TODAY = date(2026, 9, 28)

BASE = {
    "dashboard": {"id": "cem-qoe-overview", "template": "executive", "title": "CEM QoE Overview"},
    "filters": ["date"],
    "components": [
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.active_users", "dataset": "cem.qoe_daily"},
        {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
         "dataset": "cem.qoe_daily"},
        {"slot": "distribution_1", "type": "histogram", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
        {"slot": "ranking_1", "type": "bar", "metric": "cem.qoe_score", "dimension": "region",
         "dataset": "cem.qoe_daily", "options": {"row_limit": 5}},
    ]}


class RecordingSuperset(SupersetAdapter):
    """Superset as the adapter sees it: every request recorded, charts and one dashboard kept in memory."""

    def __init__(self) -> None:
        super().__init__("http://superset.test", "sharpsight-engine", "-")
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[tuple[str, str, Any]] = []
        self.charts: dict[int, dict[str, Any]] = {}
        self.dashboards: dict[int, dict[str, Any]] = {}
        self.queries: list[dict[str, Any]] = []
        self._next = 500

    def _request(self, method: str, path: str, *, expect=(200, 201), raw=False, **kwargs: Any) -> Any:
        self.calls.append((method, path))
        body = kwargs.get("json")
        self.bodies.append((method, path, copy.deepcopy(body)))
        parts = path.strip("/").split("/")          # api v1 chart <id>
        kind, ident = parts[2], (parts[3] if len(parts) > 3 else "")
        if kind == "chart":
            if method == "POST":
                self._next += 1
                self.charts[self._next] = {"id": self._next, "uuid": f"uuid-{self._next}", **body}
                return {"id": self._next}
            if method == "PUT":
                self.charts[int(ident)].update(body)
                return {}
            if method == "DELETE":
                self.charts.pop(int(ident), None)
                return {}
            return {"result": copy.deepcopy(self.charts[int(ident)])}
        if kind == "dashboard":
            if method == "PUT":
                self.dashboards[int(ident)].update(body)
                return {}
            if method == "GET":
                return {"result": copy.deepcopy(self.dashboards[int(ident)])}
        raise AssertionError(f"the apply called {method} {path}, which an apply has no reason to call")

    def chart_data(self, query_context: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("POST", "/api/v1/chart/data"))
        self.queries.append(copy.deepcopy(query_context))
        query = query_context["queries"][0]
        columns = query.get("columns") or []
        if query.get("row_limit") == 1 and columns and not query.get("metrics"):
            data = [{columns[0]: FIRST_DAY}]                    # the first value a select filter lists
        elif any(isinstance(m, dict) and m.get("label") == "latest" for m in query.get("metrics") or []):
            data = [{"latest": "2026-09-27"}]
        elif query.get("metrics") == ["cem__active_users"]:
            # the KPI of the re-audit: 3900 over every day, 50 on the day the dashboard opens on
            on_first_day = any(f.get("col") == "date" and f.get("op") == "IN" and f.get("val") == [FIRST_DAY]
                               for f in query.get("filters") or [])
            data = [{"cem__active_users": 50 if on_first_day else 3900}]
        elif "region" in columns:
            data = [{"region": "Oriental", "cem__qoe_score": 4.2}, {"region": "Souss-Massa", "cem__qoe_score": 4.1}]
        else:
            data = [{"date": FIRST_DAY, "cem__qoe_score": 4.15}]
        return {"http_status": 200, "duration_ms": 3, "bytes": 10, "error": None, "rowcount": len(data),
                "data": data, "columns": list(data[0]), "query": "SELECT … FROM bi.mart_cem_qoe_daily"}

    def written(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p in self.calls if m in ("POST", "PUT", "DELETE") and p != "/api/v1/chart/data"]


@pytest.fixture()
def dev(policy):
    return policy.identify("dev.user")


@pytest.fixture()
def charts(registry) -> ChartAgent:
    return ChartAgent(registry)


@pytest.fixture()
def built(registry, charts, dashboards):
    """A draft as the generation leaves it: its charts and its dashboard in Superset, its project record."""
    superset = RecordingSuperset()
    spec = DashboardSpec(**copy.deepcopy(BASE))
    template = registry.template("executive")
    project = {"project_id": "cem-qoe", "engine": {"dashboard": {"id": 7}, "datasets": {"cem.qoe_daily": ENGINE_DATASET},
                                                   "charts": {}}}
    for component in spec.components:
        payload = charts.payload(component, registry.dataset(component.dataset), registry.metric(component.metric),
                                 ENGINE_DATASET, 7, template, dashboards.scheme(spec, template),
                                 template.theme.sequential_scheme, "cem-qoe")
        superset._next += 1
        superset.charts[superset._next] = {"id": superset._next, "uuid": f"uuid-{superset._next}", **payload}
        project["engine"]["charts"][component.slot] = {"id": superset._next, "uuid": f"uuid-{superset._next}",
                                                       "name": payload["slice_name"], "type": component.type}
    drawn = {slot: {"id": r["id"], "name": r["name"], "uuid": r["uuid"]}
             for slot, r in project["engine"]["charts"].items()}
    filters = dashboards.native_filters(spec, {"cem.qoe_daily": ENGINE_DATASET}, drawn, template)
    superset.dashboards[7] = {"id": 7, "dashboard_title": spec.dashboard.title,
                              "position_json": json.dumps(dashboards.layout(spec, template, drawn)),
                              "json_metadata": json.dumps(dashboards.json_metadata(spec, template, filters))}
    return superset, project, spec


def _applier(superset, charts, dashboards) -> InPlaceApplier:
    return InPlaceApplier(superset, charts, dashboards, today=TODAY)


def _with(spec: DashboardSpec, slot: str, **changes: Any) -> DashboardSpec:
    after = spec.model_copy(deep=True)
    component = after.component(slot)
    for key, value in changes.items():
        if key == "options":
            component.options = component.options.model_copy(update=value)
        else:
            setattr(component, key, value)
    return after


def _position(superset) -> dict:
    return json.loads(superset.dashboards[7]["position_json"])


# ── change_grain: one PUT, same id, nothing else written ────────────────────────────────────────────────────
def test_change_grain_is_one_put_on_the_same_chart_with_title_and_params_together(built, charts, dashboards, dev):
    superset, project, spec = built
    trend_id = project["engine"]["charts"]["trend_1"]["id"]
    superset.calls.clear()
    after = _with(spec, "trend_1", options={"time_grain": "P1W"})

    result = _applier(superset, charts, dashboards).apply(project, spec, after, dev)

    assert superset.written() == [("PUT", f"/api/v1/chart/{trend_id}")]
    assert not any(m == "POST" and p.startswith("/api/v1/dashboard") for m, p in superset.calls)
    assert not any("screenshot" in p or "thumbnail" in p for _, p in superset.calls)
    sent = next(b for m, p, b in superset.bodies if m == "PUT")
    assert sent["slice_name"] == "QoE Score, weekly trend"
    assert json.loads(sent["params"])["time_grain_sqla"] == "P1W"
    assert json.loads(sent["query_context"])["form_data"]["time_grain_sqla"] == "P1W"
    # the chart was re-queried at its new grain
    axis = next(q for q in superset.queries if q["queries"][0].get("metrics") == ["cem__qoe_score"]
                and q["queries"][0]["columns"] and isinstance(q["queries"][0]["columns"][0], dict))
    assert axis["queries"][0]["columns"][0]["timeGrain"] == "P1W"
    assert result.changed_chart_ids == [trend_id] and result.created_chart_ids == [] == result.removed_chart_ids
    assert result.dashboard_updated is False and result.elapsed_ms >= 0
    assert [c.name for c in result.checks][0] == "rows_no_error" and result.checks[0].status == "pass"
    assert project["engine"]["charts"]["trend_1"]["id"] == trend_id


def test_an_unchanged_specification_writes_nothing(built, charts, dashboards, dev):
    superset, project, spec = built
    superset.calls.clear()
    result = _applier(superset, charts, dashboards).apply(project, spec, spec.model_copy(deep=True), dev)
    assert superset.written() == [] and result.changed_chart_ids == []


# ── remove: drop deletes the chart and its node; hide keeps the chart ──────────────────────────────────────
def test_drop_deletes_one_chart_and_its_layout_node(built, charts, dashboards, dev):
    superset, project, spec = built
    ranking = project["engine"]["charts"]["ranking_1"]
    superset.calls.clear()
    after = spec.model_copy(deep=True)
    after.components = [c for c in after.components if c.slot != "ranking_1"]

    result = _applier(superset, charts, dashboards).apply(project, spec, after, dev)

    deletes = [c for c in superset.written() if c[0] == "DELETE"]
    assert deletes == [("DELETE", f"/api/v1/chart/{ranking['id']}")]
    # the layout lost its node first, so the frame never draws a chart that is gone
    assert superset.written().index(("PUT", "/api/v1/dashboard/7")) < superset.written().index(deletes[0])
    position = _position(superset)
    assert "CHART-ranking_1" not in position and "ROW-breakdown" not in position
    assert "ROW-breakdown" not in position["GRID_ID"]["children"]
    assert result.removed_chart_ids == [ranking["id"]]
    assert project["engine"]["charts"]["ranking_1"]["id"] is None
    assert project["engine"]["charts"]["ranking_1"]["uuid"] == ranking["uuid"]
    # the filter no longer names a chart that is gone
    config = json.loads(superset.dashboards[7]["json_metadata"])["native_filter_configuration"]
    assert all(ranking["id"] not in f["chartsInScope"] for f in config)


def test_hide_removes_the_node_and_keeps_the_chart(built, charts, dashboards, dev):
    superset, project, spec = built
    ranking = project["engine"]["charts"]["ranking_1"]
    superset.calls.clear()
    after = spec.model_copy(deep=True)
    parked = after.component("ranking_1")
    after.components = [c for c in after.components if c.slot != "ranking_1"]
    after.sections = [SectionSpec(id="breakdown", visibility="hidden", parked=[parked])]

    result = _applier(superset, charts, dashboards).apply(project, spec, after, dev)

    assert not any(m == "DELETE" for m, _ in superset.written())
    assert "CHART-ranking_1" not in _position(superset) and ranking["id"] in superset.charts
    assert result.hidden_chart_ids == [ranking["id"]] and result.removed_chart_ids == []
    assert project["engine"]["charts"]["ranking_1"]["id"] == ranking["id"]


# ── add: a new slot creates its chart and inserts its node; other rows keep what a person did ───────────────
def test_a_new_slot_creates_a_chart_and_inserts_its_node_only(built, charts, dashboards, dev):
    superset, project, spec = built
    position = _position(superset)
    position["CHART-kpi_1"]["meta"]["width"] = 5                  # resized by a person in Superset's editor
    superset.dashboards[7]["position_json"] = json.dumps(position)
    superset.calls.clear()
    after = spec.model_copy(deep=True)
    after.components.append(after.component("kpi_1").model_copy(update={"slot": "kpi_2",
                                                                       "metric": "cem.degraded_users"}))

    result = _applier(superset, charts, dashboards).apply(project, spec, after, dev)

    assert [c for c in superset.written() if c[0] == "POST"] == [("POST", "/api/v1/chart/")]
    created = result.created_chart_ids[0]
    position = _position(superset)
    assert position["CHART-kpi_2"]["meta"]["chartId"] == created
    assert position["ROW-kpis"]["children"] == ["CHART-kpi_1", "CHART-kpi_2"]
    # the row the chart joined is drawn again; the rows it did not join are left as Superset held them
    assert position["CHART-trend_1"] == json.loads(json.dumps(dashboards.layout(
        spec, dashboards.registry.template("executive"),
        {s: {"id": r["id"], "name": r["name"], "uuid": r["uuid"]} for s, r in project["engine"]["charts"].items()
         if s != "kpi_2"})))["CHART-trend_1"]
    assert project["engine"]["charts"]["kpi_2"]["id"] == created
    assert superset.charts[created]["dashboards"] == [7] and "query_context" in superset.charts[created]


# ── undo: re-applying the previous specification restores it byte for byte ─────────────────────────────────
def test_apply_then_undo_restores_the_original_params_byte_for_byte(built, charts, dashboards, dev):
    superset, project, spec = built
    trend_id = project["engine"]["charts"]["trend_1"]["id"]
    original = copy.deepcopy(superset.charts[trend_id])
    original_position = superset.dashboards[7]["position_json"]
    applier = _applier(superset, charts, dashboards)
    after = _with(spec, "trend_1", options={"time_grain": "P1W"}, type="area")

    applier.apply(project, spec, after, dev)
    assert superset.charts[trend_id]["params"] != original["params"]
    applier.apply(project, after, spec, dev)

    assert superset.charts[trend_id]["params"] == original["params"]
    assert superset.charts[trend_id]["slice_name"] == original["slice_name"]
    assert superset.charts[trend_id]["viz_type"] == original["viz_type"]
    assert superset.dashboards[7]["position_json"] == original_position
    assert project["engine"]["charts"]["trend_1"]["id"] == trend_id


# ── the dashboard's own filters: a « select first item » is resolved, so the KPI reads 50, not 3900 ──────────
def _first_item_filter(kpi_id: int) -> dict[str, Any]:
    return {"id": "NATIVE_FILTER-jour", "name": "Jour", "type": "NATIVE_FILTER", "filterType": "filter_select",
            "targets": [{"datasetId": ENGINE_DATASET, "column": {"name": "date"}}],
            "controlValues": {"defaultToFirstItem": True, "sortAscending": False, "multiSelect": False},
            "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
            "cascadeParentIds": [], "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "chartsInScope": [kpi_id], "tabsInScope": []}


def test_query_context_carries_the_first_value_of_a_first_item_filter(registry, charts, built):
    superset, project, spec = built
    kpi_id = project["engine"]["charts"]["kpi_1"]["id"]
    dashboard = {"json_metadata": json.dumps({"native_filter_configuration": [_first_item_filter(kpi_id)]})}
    asked = []

    def first(dataset_id: int, column: str, ascending: bool) -> Any:
        asked.append((dataset_id, column, ascending))
        return FIRST_DAY
    component = spec.component("kpi_1")
    context = charts.query_context(component, registry.dataset("cem.qoe_daily"), registry.metric("cem.active_users"),
                                   ENGINE_DATASET, dashboard=dashboard, chart_id=kpi_id, first_value=first)
    assert {"col": "date", "op": "IN", "val": [FIRST_DAY]} in context["queries"][0]["filters"]
    assert asked == [(ENGINE_DATASET, "date", False)]
    # a chart out of the filter's scope is not filtered by it
    other = charts.query_context(component, registry.dataset("cem.qoe_daily"), registry.metric("cem.active_users"),
                                 ENGINE_DATASET, dashboard=dashboard, chart_id=kpi_id + 1000, first_value=first)
    assert all(f.get("op") != "IN" for f in other["queries"][0]["filters"])


def test_the_kpi_is_requeried_with_its_dashboard_default_and_reads_50(built, charts, dashboards, dev):
    superset, project, spec = built
    kpi_id = project["engine"]["charts"]["kpi_1"]["id"]
    metadata = json.loads(superset.dashboards[7]["json_metadata"])
    metadata["native_filter_configuration"].append(_first_item_filter(kpi_id))
    superset.dashboards[7]["json_metadata"] = json.dumps(metadata)
    superset.calls.clear()
    after = _with(spec, "kpi_1", title="Utilisateurs actifs")

    result = _applier(superset, charts, dashboards).apply(project, spec, after, dev)

    kpi_query = next(q for q in superset.queries if q["queries"][0].get("metrics") == ["cem__active_users"])
    assert {"col": "date", "op": "IN", "val": [FIRST_DAY]} in kpi_query["queries"][0]["filters"]
    assert result.changed_chart_ids == [kpi_id] and result.checks[0].status == "pass"
    # the filter a person added in Superset is still there, with its « first item », after the apply
    kept = json.loads(superset.dashboards[7]["json_metadata"])["native_filter_configuration"]
    assert any(f["id"] == "NATIVE_FILTER-jour" and f["controlValues"]["defaultToFirstItem"] for f in kept)
    # and Superset was not asked to write the dashboard: its filters already said what they say
    assert ("PUT", "/api/v1/dashboard/7") not in superset.written()


def test_the_applier_reads_50_where_the_chart_alone_reads_3900(built, charts, dashboards, dev, registry):
    superset, project, spec = built
    kpi_id = project["engine"]["charts"]["kpi_1"]["id"]
    component, dataset, metric = spec.component("kpi_1"), registry.dataset("cem.qoe_daily"), registry.metric(
        "cem.active_users")
    alone = superset.chart_data(charts.query_context(component, dataset, metric, ENGINE_DATASET))
    on_dashboard = superset.chart_data(charts.query_context(
        component, dataset, metric, ENGINE_DATASET, chart_id=kpi_id, first_value=superset.first_value,
        dashboard={"json_metadata": json.dumps({"native_filter_configuration": [_first_item_filter(kpi_id)]})}))
    assert alone["data"] == [{"cem__active_users": 3900}]
    assert on_dashboard["data"] == [{"cem__active_users": 50}]


# ── refused before anything is written ──────────────────────────────────────────────────────────────────────
def test_an_unregistered_metric_or_another_template_writes_nothing(built, charts, dashboards, dev):
    superset, project, spec = built
    superset.calls.clear()
    with pytest.raises(ApplyError, match="not a governed metric"):
        _applier(superset, charts, dashboards).apply(project, spec, _with(spec, "kpi_1", metric="cem.churn"), dev)
    other = spec.model_copy(deep=True)
    other.dashboard.template = "management"
    with pytest.raises(ApplyError, match="regeneration"):
        _applier(superset, charts, dashboards).apply(project, spec, other, dev)
    with pytest.raises(ApplyError, match="accepts"):
        _applier(superset, charts, dashboards).apply(project, spec, _with(spec, "trend_1", type="pie"), dev)
    assert superset.written() == []


def test_apply_result_carries_the_contract_fields(built, charts, dashboards, dev):
    superset, project, spec = built
    result = _applier(superset, charts, dashboards).apply(project, spec, _with(spec, "kpi_1", title="KPI"), dev)
    body = result.as_dict()
    assert {"changed_chart_ids", "created_chart_ids", "removed_chart_ids", "checks", "elapsed_ms"} <= set(body)
    assert [c["name"] for c in body["checks"]] == ["rows_no_error", "title_period_matches_filter", "schema_is_bi",
                                                   "data_fresh_for_relative_filter", "topn_nulls_last",
                                                   "labels_not_truncated", "duplicate_chart"]
    assert all(c["sentence"] for c in body["checks"])
