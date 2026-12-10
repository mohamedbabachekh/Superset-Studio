"""Apply a planned change to the requester's live draft, in place, in seconds — and undo it the same way.

The pipeline (dbt, a screenshot, ten gates) took 120 s to show one changed word; a PUT of the changed chart
on its own id took 0.06-0.11 s and kept the layout and the filters (the re-audit of ADR 0027). So an apply
here does only what the change needs, through the REST adapter and nothing else:

  · each chart whose component changed is updated with ONE PUT on the same chart id — its title, params and
    saved query context together, so the frame never shows a weekly chart under a daily title;
  · a slot that gained a chart creates it and inserts its node in the layout; a dropped one is deleted with
    its node; a hidden one (parked in a hidden section) loses its node and keeps its chart, so it can return
    on the same id;
  · the layout and the native filters change only through the dashboard's `position_json` and
    `json_metadata`, and only when they changed — rows the change does not touch keep what a person did to
    them in Superset's own editor;
  · each changed chart is queried through `/api/v1/chart/data` the way it is on its dashboard, with the
    native filters' defaults rebuilt (a « select first item » resolved to its value), and the fast checks
    (aibi/fast_checks.py) read the answers.

No pipeline step and no screenshot run here: Submit runs the full checks. Undo is the caller applying the
previous specification through `apply()` again — same ids where the slot survived, the same uuid where a
deleted chart comes back.

The project's `engine.charts` record is updated IN the dict it is given (ids of created charts, an id cleared
for a deleted one); saving the project is the caller's, under the project's lock.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Optional

from . import fast_checks
from .chart_agent import ChartAgent
from .dashboard_agent import DashboardAgent
from .fast_checks import ChartRun, FastCheck
from .layout import chart_nodes, patch_position, remove_chart_nodes
from .layout import resolve as layout_in_force
from .models import ComponentSpec, DashboardSpec, TemplateDef
from .policy_engine import Identity, PolicyError
from .registry import RegistryError


class ApplyError(Exception):
    """An apply that cannot be done in place, said in a sentence; nothing was changed in Superset."""


@dataclass
class ApplyResult:
    changed_chart_ids: list[int] = field(default_factory=list)
    created_chart_ids: list[int] = field(default_factory=list)
    removed_chart_ids: list[int] = field(default_factory=list)
    hidden_chart_ids: list[int] = field(default_factory=list)
    checks: list[FastCheck] = field(default_factory=list)
    elapsed_ms: int = 0
    dashboard_updated: bool = False
    # where the time went, by step, for the 3-second budget
    timings_ms: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def as_dict(self) -> dict[str, Any]:
        body = asdict(self)
        body["passed"] = self.passed
        return body


@dataclass
class _Plan:
    changed: list[str] = field(default_factory=list)       # same chart id, new state
    created: list[str] = field(default_factory=list)       # a chart to create
    dropped: list[str] = field(default_factory=list)       # delete the chart and its node
    hidden: list[str] = field(default_factory=list)        # remove the node, keep the chart
    placed: list[str] = field(default_factory=list)        # needs a node it does not have


def _signature(component: ComponentSpec) -> tuple:
    """What a chart shows, for duplicate_chart: two components with the same signature draw the same thing."""
    options = component.options
    return (component.type, component.metric, component.dimension, component.dataset, options.time_grain,
            options.row_limit, options.sort, options.bins)


class InPlaceApplier:
    def __init__(self, superset: Any, charts: ChartAgent, dashboards: DashboardAgent,
                 today: Optional[date] = None):
        self.superset = superset
        self.charts = charts
        self.dashboards = dashboards
        self.registry = charts.registry
        self.policy = dashboards.policy
        self._today = today

    # ── what changed ────────────────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _parked(spec: DashboardSpec) -> dict[str, ComponentSpec]:
        return {p.slot: p for s in spec.sections if s.visibility == "hidden" for p in s.parked}

    def _looks(self, spec: DashboardSpec, template: TemplateDef) -> tuple:
        """What every chart's payload depends on beyond its own component: the series and the brand."""
        return (self.dashboards.scheme(spec, template),
                spec.theme.sequential_scheme or template.theme.sequential_scheme)

    def plan(self, before: DashboardSpec, after: DashboardSpec, records: dict[str, dict[str, Any]],
             template: TemplateDef, on_page: set[int]) -> _Plan:
        plan = _Plan()
        was = {**self._parked(before), **{c.slot: c for c in before.components}}
        restyled = self._looks(before, template) != self._looks(after, template)
        drawn = {c.slot for c in after.components}
        for component in after.components:
            chart_id = (records.get(component.slot) or {}).get("id")
            if chart_id is None:
                plan.created.append(component.slot)
                plan.placed.append(component.slot)
                continue
            if restyled or was.get(component.slot) != component:
                plan.changed.append(component.slot)
            if chart_id not in on_page:
                plan.placed.append(component.slot)
        parked = self._parked(after)
        for slot, record in records.items():
            if record.get("id") is None or slot in drawn:
                continue
            if slot in parked:
                if record["id"] in on_page:
                    plan.hidden.append(slot)
            else:
                plan.dropped.append(slot)
        return plan

    # ── the apply ───────────────────────────────────────────────────────────────────────────────────────────
    def apply(self, project: dict[str, Any], before: DashboardSpec, after: DashboardSpec,
              identity: Identity) -> ApplyResult:
        started = time.monotonic()
        timings: dict[str, int] = {}

        def lap(step: str, since: float) -> float:
            now = time.monotonic()
            timings[step] = timings.get(step, 0) + int((now - since) * 1000)
            return now

        engine = project.setdefault("engine", {})
        dashboard_id = (engine.get("dashboard") or {}).get("id")
        if not dashboard_id:
            raise ApplyError("this draft has no dashboard in Superset yet: it is generated first, then changed")
        if before.dashboard.template != after.dashboard.template:
            raise ApplyError(f"the template changes from {before.dashboard.template} to {after.dashboard.template}: "
                             "that is a regeneration of the dashboard, not a change in place")
        if before.dashboard.id != after.dashboard.id:
            raise ApplyError("the change names another dashboard than the draft it is applied to")
        template = self.registry.template(after.dashboard.template)
        records: dict[str, dict[str, Any]] = engine.setdefault("charts", {})
        datasets: dict[str, int] = engine.get("datasets") or {}

        # The governance net, before anything is written: every component of the result is one this person may
        # read and is cleared for, in a slot the template has, on a dataset Superset already holds.
        for component in after.components:
            self._admissible(component, template, datasets, identity)

        mark = time.monotonic()
        live = self.superset.get_dashboard(dashboard_id)
        if live is None:
            raise ApplyError(f"Superset has no dashboard #{dashboard_id} for this draft any more")
        position = json.loads(live.get("position_json") or "{}")
        metadata = json.loads(live.get("json_metadata") or "{}")
        mark = lap("read_dashboard", mark)

        plan = self.plan(before, after, records, template, set(chart_nodes(position)))
        result = ApplyResult()
        first_values: dict[tuple, Any] = {}

        def first_value(engine_dataset_id: int, column: str, ascending: bool) -> Any:
            key = (engine_dataset_id, column, ascending)
            if key not in first_values:
                first_values[key] = self.superset.first_value(engine_dataset_id, column, ascending)
            return first_values[key]

        scheme, sequential = self._looks(after, template)
        runs: dict[str, ChartRun] = {}
        names: dict[str, str] = {slot: (record.get("name") or slot) for slot, record in records.items()}

        # 1 · the charts: query each as its dashboard shows it, then one PUT (or POST) with what it now is
        for slot in [*plan.changed, *plan.created]:
            component = after.component(slot)
            dataset = self.registry.dataset(component.dataset)
            metric = self.registry.metric(component.metric)
            engine_dataset_id = datasets[dataset.id]
            record = records.get(slot) or {}
            chart_id = record.get("id")
            context = self.charts.query_context(component, dataset, metric, engine_dataset_id,
                                                dashboard=metadata, chart_id=chart_id, first_value=first_value)
            answer = self.superset.chart_data(context)
            mark = lap("query", mark)
            headline = parts = None
            if component.type == "big_number" and answer.get("data") and not answer.get("error"):
                value = (answer["data"][0] or {}).get(metric.key)
                headline = float(value) if isinstance(value, (int, float)) else None
            if self.registry.visualizations[component.type].needs.get("additive_metric") and not answer.get("error"):
                parts = int(answer.get("rowcount") or 0) or None
            payload = self.charts.payload(component, dataset, metric, engine_dataset_id, dashboard_id, template,
                                          scheme, sequential, project["project_id"], headline, parts)
            form = json.loads(payload["params"])
            saved = self.charts.saved_query_context(component, dataset, metric, engine_dataset_id, form)
            if chart_id is not None:
                self.superset.update_chart(chart_id, payload["slice_name"], payload["params"], saved,
                                           viz_type=payload["viz_type"], datasource_id=engine_dataset_id,
                                           datasource_type="table", description=payload["description"])
                result.changed_chart_ids.append(chart_id)
                uuid = record.get("uuid")
            else:
                if record.get("uuid"):
                    # the same chart, to anything outside that refers to it, when a slot's chart comes back
                    payload["uuid"] = record["uuid"]
                payload["query_context"] = json.dumps(saved, ensure_ascii=False)
                payload["query_context_generation"] = True
                chart_id = self.superset.create_chart(payload)
                uuid = record.get("uuid") or (self.superset.get_chart(chart_id) or {}).get("uuid")
                result.created_chart_ids.append(chart_id)
            records[slot] = {**record, "id": chart_id, "uuid": uuid, "name": payload["slice_name"],
                             "type": component.type, "engine_type": payload["viz_type"]}
            names[slot] = payload["slice_name"]
            mark = lap("write_charts", mark)
            query = context["queries"][0]
            runs[slot] = ChartRun(slot=slot, chart_id=chart_id, title=payload["slice_name"], kind=component.type,
                                  params=form, result=answer, dataset=dataset.id, schema=dataset.db_schema,
                                  time_range=query.get("time_range"), metric_key=metric.key,
                                  dimension=component.dimension, row_limit=component.options.row_limit,
                                  signature=_signature(component))

        # 2 · the dashboard: layout and filters, only where they changed
        drawn = {c.slot: {"id": records[c.slot]["id"], "name": names.get(c.slot, c.slot),
                          "uuid": records[c.slot].get("uuid")} for c in after.components}
        fresh = self.dashboards.layout(after, template, drawn)
        touched = self._rows_touched(before, after, template, plan)
        if touched is None or not position:
            new_position = fresh
        else:
            new_position = patch_position(position, fresh, touched, {s.id for s in template.section_list()})
        # A chart that leaves is taken off the page wherever it stands: a person may have dragged it to
        # another row than the specification's.
        new_position = remove_chart_nodes(new_position, [records[s]["id"] for s in [*plan.dropped, *plan.hidden]])
        generated = self.dashboards.native_filters(after, datasets, drawn, template)
        filters = self.dashboards.keep_live_filter_settings(after, generated,
                                                            metadata.get("native_filter_configuration") or [])
        update: dict[str, Any] = {}
        if new_position != position:
            update["position_json"] = json.dumps(new_position)
        if not self._same_filters(filters, metadata.get("native_filter_configuration") or []):
            update["json_metadata"] = json.dumps({**metadata, "native_filter_configuration": filters})
        if after.dashboard.title != live.get("dashboard_title"):
            update["dashboard_title"] = after.dashboard.title
        if after.theme.brand != before.theme.brand:
            update["css"] = self.dashboards.css(template, after.theme.brand)
        if update:
            self.superset.update_dashboard(dashboard_id, update)
            result.dashboard_updated = True
        mark = lap("write_dashboard", mark)

        # 3 · what left: deleted after the layout no longer draws it, so the frame never shows a missing chart
        for slot in plan.dropped:
            record = records[slot]
            self.superset.delete_chart(record["id"])
            result.removed_chart_ids.append(record["id"])
            # the record stays without its id: should the slot return, its chart returns with the same uuid
            records[slot] = {**record, "id": None}
        result.hidden_chart_ids = [records[slot]["id"] for slot in plan.hidden]
        mark = lap("remove_charts", mark)

        # 4 · the fast checks, on what changed, over what the dashboard now draws
        nodes = {node_id[len("CHART-"):]: node for node_id, node in new_position.items()
                 if isinstance(node, dict) and node.get("type") == "CHART" and node_id.startswith("CHART-")}
        for slot, run in runs.items():
            run.width = int((nodes.get(slot) or {}).get("meta", {}).get("width") or 0) or None
        every = [runs.get(c.slot) or ChartRun(slot=c.slot, chart_id=records[c.slot]["id"],
                                              title=names.get(c.slot, c.slot), kind=c.type, params={}, result={},
                                              dataset=c.dataset, signature=_signature(c))
                 for c in after.components]
        latest = self._latest(runs.values(), datasets)
        result.checks = fast_checks.run_all(list(runs.values()), every, latest, self._today_now())
        lap("checks", mark)
        result.timings_ms = timings
        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        return result

    # ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────
    def _today_now(self) -> date:
        return self._today or datetime.now(timezone.utc).date()

    def _admissible(self, component: ComponentSpec, template: TemplateDef, datasets: dict[str, int],
                    identity: Identity) -> None:
        slot = template.slots.get(component.slot)
        if slot is None:
            raise ApplyError(f"{template.id} has no slot {component.slot}")
        if component.type not in slot.accepts:
            raise ApplyError(f"slot {component.slot} accepts {', '.join(slot.accepts)}, not a {component.type}")
        if component.type not in self.registry.visualizations:
            raise ApplyError(f"« {component.type} » is not an approved visualization")
        metric = self.registry.metrics.get(component.metric)
        if metric is None:
            raise ApplyError(f"{component.metric} is not a governed metric")
        if not component.dataset:
            raise ApplyError(f"{component.slot} names no dataset: the specification is resolved before it is applied")
        try:
            dataset = self.policy.require_dataset(identity, component.dataset)
        except (PolicyError, RegistryError) as exc:
            raise ApplyError(str(exc)) from exc
        if not self.policy.cleared_for(identity, metric):
            raise ApplyError(f"{identity.user} is not cleared for {metric.id} ({metric.classification})")
        if dataset.id not in datasets:
            raise ApplyError(f"dataset {dataset.id} is not in Superset for this draft yet: regenerate it")

    @staticmethod
    def _rows_touched(before: DashboardSpec, after: DashboardSpec, template: TemplateDef,
                      plan: _Plan) -> Optional[set[str]]:
        """The layout rows an apply rewrites, or None when the rows were reordered and the layout is drawn
        again whole. A row is touched when its placement changed, or a chart joins or leaves it."""
        rows_before = {row.row: row for row in layout_in_force(before, template)}
        rows_after = {row.row: row for row in layout_in_force(after, template)}
        order_before = [r for r in rows_before if r in rows_after]
        order_after = [r for r in rows_after if r in rows_before]
        if order_before != order_after:
            return None
        touched = {name for name in {*rows_before, *rows_after} if rows_before.get(name) != rows_after.get(name)}
        moving = {*plan.placed, *plan.dropped, *plan.hidden}
        for rows in (rows_before, rows_after):
            touched |= {name for name, row in rows.items() if any(p.id in moving for p in row.slots)}
        # a section renamed, declared or hidden: its rows carry its header, so they are drawn again
        def said(spec: DashboardSpec) -> dict[str, tuple]:
            return {s.id: (s.title, s.visibility) for s in spec.sections}
        changed = {sid for sid in {*said(before), *said(after)} if said(before).get(sid) != said(after).get(sid)}
        touched |= {r for s in template.section_list() if s.id in changed for r in s.rows
                    if r in rows_before or r in rows_after}
        return touched

    @staticmethod
    def _same_filters(wanted: list[dict[str, Any]], live: list[dict[str, Any]]) -> bool:
        """The filters Superset holds already say what we would write: the same ids in the same order, and
        every key we write equal. Keys Superset adds of its own are not a difference."""
        if [f.get("id") for f in wanted] != [f.get("id") for f in live]:
            return False
        return all(all(one.get(key) == held.get(key) for key in one) for one, held in zip(wanted, live))

    def _latest(self, runs: Any, datasets: dict[str, int]) -> dict[str, Any]:
        """The newest date of each dataset a changed chart reads under a relative time filter — one small
        query per dataset, and only when the freshness question is asked at all."""
        today = self._today_now()
        latest: dict[str, Any] = {}
        for run in runs:
            if run.dataset in latest or fast_checks.window_start(run.time_range, today) is None:
                continue
            dataset = self.registry.dataset(run.dataset)
            if dataset.time_column and run.dataset in datasets:
                latest[run.dataset] = self.superset.latest_value(datasets[run.dataset], dataset.time_column)
        return latest
