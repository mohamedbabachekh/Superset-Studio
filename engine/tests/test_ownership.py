"""The requester owns their draft (ADR 0027).

Superset 6.1 checks a dashboard's owners before its roles and before its publish flag: a draft owned by the
service account alone answered 404 to the person who asked for it. A generation therefore makes the requester
an owner, with the service account, and reads the owners back. These tests hold that to account against a
fake Superset that answers the REST calls the adapter makes — the adapter's own code runs, only the HTTP is
replaced.
"""
from __future__ import annotations

import json
from typing import Any, Optional

import prison
import pytest

from aibi.audit import AuditLog
from aibi.models import DashboardSpec, RunRecord, ValidationReport
from aibi.pipeline import Pipeline, _Gates, _Steps
from aibi.planner import new_steps
from aibi.superset_adapter import SupersetAdapter
from aibi.tools import Toolbox, ToolContext, ToolError

SERVICE = "sharpsight-service"
ACCOUNTS = {"dev.user": 7, "lead.reviewer": 9, SERVICE: 1, "east.analyst": 12}
DASHBOARD = 152
TITLE = "CEM QoE Overview"


class FakeSuperset(SupersetAdapter):
    """Superset's REST API, as far as owners and editors go. `keep` decides which owners a PUT really keeps,
    so a write that does not take can be played."""

    def __init__(self, keep=lambda ids: ids, accounts: Optional[dict[str, int]] = None):
        super().__init__("http://superset.test", SERVICE, "unused")
        self.accounts = dict(ACCOUNTS if accounts is None else accounts)
        self.keep = keep
        self.owners: list[int] = [ACCOUNTS[SERVICE]]
        self.changed_by: Optional[int] = None
        self.charts: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, Any]] = []

    def login(self) -> None:                         # no network: there is nobody to sign in to
        self._session = object()                     # type: ignore[assignment]

    def _request(self, method: str, path: str, *, expect=(200, 201), raw=False, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        self.calls.append((method, path, body))
        query = prison.loads(kwargs["params"]["q"]) if kwargs.get("params") else {}
        if method == "GET" and path == "/api/v1/security/users/":
            wanted = next((f["value"] for f in query.get("filters", []) if f["col"] == "username"), None)
            found = [{"id": i, "username": n, "active": True} for n, i in sorted(self.accounts.items())
                     if wanted is None or n == wanted]
            return {"result": found, "count": len(found)}
        if path == f"/api/v1/dashboard/{DASHBOARD}":
            if method == "PUT":
                if "owners" in body:
                    self.owners = sorted(self.keep(list(body["owners"])))
                return {}
            return {"result": {"id": DASHBOARD, "dashboard_title": TITLE,
                               "owners": [{"id": i} for i in self.owners],
                               "changed_by": {"id": self.changed_by} if self.changed_by else None}}
        if method == "GET" and path == "/api/v1/chart/":
            assert query["filters"] == [{"col": "dashboards", "opr": "rel_m_m", "value": DASHBOARD}]
            assert "changed_by.id" in query["columns"]
            return {"result": self.charts, "count": len(self.charts)}
        raise AssertionError(f"the fake Superset was not expecting {method} {path}")

    def owner_writes(self) -> list[list[int]]:
        return [b["owners"] for m, p, b in self.calls if m == "PUT" and b and "owners" in b]


class FakeStore:
    def __init__(self):
        self.projects: dict[str, dict[str, Any]] = {}
        self.runs: list[RunRecord] = []

    def get_project(self, project_id):
        return json.loads(json.dumps(self.projects[project_id])) if project_id in self.projects else None

    def save_project(self, project_id, body, _when):
        self.projects[project_id] = json.loads(json.dumps(body))

    def save_run(self, run):
        self.runs.append(run)

    def latest_version(self, project_id):
        return None


def _project(store: FakeStore) -> None:
    spec = DashboardSpec(dashboard={"id": "cem-qoe-overview", "template": "executive", "title": TITLE},
                         components=[{"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score",
                                      "dataset": "cem.qoe_daily"}])
    store.projects["cem-qoe"] = {"project_id": "cem-qoe", "tenant": "default", "title": "CEM QoE",
                                 "spec": spec.model_dump(), "spec_valid": True,
                                 "engine": {"dashboard": {"id": DASHBOARD, "slug": "cem-qoe-overview"},
                                            "datasets": {"cem.qoe_daily": 5},
                                            "charts": {"kpi_1": {"id": 901}, "trend_1": {"id": 902}}}}


def _toolbox(registry, policy, tmp_path, superset: FakeSuperset, store: FakeStore) -> Toolbox:
    return Toolbox(registry=registry, policy=policy, gateway=None, git=None, superset=superset, store=store,
                   audit=AuditLog(tmp_path / "audit"), visual=None, state_dir=tmp_path, bi_database_name="BI",
                   bi_database_uri="", superset_public_url="http://superset.test")


def _ctx(policy, user="dev.user") -> ToolContext:
    return ToolContext(identity=policy.identify(user), request_id="req-own", ai_model="none", project_id="cem-qoe")


# ── the adapter ─────────────────────────────────────────────────────────────────────────────────────────────
def test_the_owners_are_written_and_read_back_by_the_adapter():
    superset = FakeSuperset()
    assert superset.username == SERVICE
    assert superset.set_dashboard_owners(DASHBOARD, [7, 1, 7]) == [1, 7]
    assert superset.owner_writes() == [[1, 7]]                          # once each, in order
    assert ("GET", f"/api/v1/dashboard/{DASHBOARD}", None) in superset.calls   # and read back after the PUT
    assert superset.dashboard_owner_ids(DASHBOARD) == [1, 7]
    assert superset.account_id("dev.user") == 7 and superset.account_id("nobody") is None


def test_editors_are_read_from_the_chart_list_by_user_id():
    """A chart's own GET does not carry `changed_by` in 6.1; the list does, filtered on the dashboard."""
    superset = FakeSuperset()
    superset.changed_by = 7
    superset.charts = [{"id": 901, "slice_name": "QoE", "changed_by": {"id": 7}},
                       {"id": 902, "slice_name": "Trend", "changed_by": {"id": 1}},
                       {"id": 903, "slice_name": "Never edited", "changed_by": None}]
    assert superset.editors(DASHBOARD) == {"dashboard": 7, "charts": {901: 7, 902: 1, 903: None}}


# ── the tool ────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_requester_and_the_service_account_own_the_draft(registry, policy, tmp_path):
    superset, store = FakeSuperset(), FakeStore()
    _project(store)
    done = _toolbox(registry, policy, tmp_path, superset, store).set_superset_owners(_ctx(policy))
    assert superset.owner_writes() == [[ACCOUNTS[SERVICE], ACCOUNTS["dev.user"]]]
    assert done == {"dashboard": DASHBOARD, "owners": ["dev.user", SERVICE], "owner_ids": [1, 7]}
    assert store.projects["cem-qoe"]["engine"]["dashboard"]["owners"] == ["dev.user", SERVICE]


def test_the_assigned_reviewer_owns_it_too_when_the_policy_names_one(registry, policy, tmp_path):
    registry.policies["review"] = {"assigned_reviewer": "lead.reviewer"}
    superset, store = FakeSuperset(), FakeStore()
    _project(store)
    done = _toolbox(registry, policy, tmp_path, superset, store).set_superset_owners(_ctx(policy))
    assert superset.owner_writes() == [[1, 7, 9]]
    assert done["owners"] == ["dev.user", "lead.reviewer", SERVICE]


def test_a_read_back_that_drops_the_requester_is_a_failure_naming_the_dashboard(registry, policy, tmp_path):
    superset, store = FakeSuperset(keep=lambda ids: [i for i in ids if i != ACCOUNTS["dev.user"]]), FakeStore()
    _project(store)
    with pytest.raises(ToolError) as refused:
        _toolbox(registry, policy, tmp_path, superset, store).set_superset_owners(_ctx(policy))
    said = str(refused.value)
    assert f"« {TITLE} » (#{DASHBOARD})" in said
    assert f"reads back {SERVICE}" in said and "dev.user would get a 404 on their own draft" in said
    assert "owners" not in store.projects["cem-qoe"]["engine"]["dashboard"]


def test_a_requester_with_no_superset_account_is_said_not_guessed(registry, policy, tmp_path):
    superset, store = FakeSuperset(accounts={SERVICE: 1}), FakeStore()
    _project(store)
    with pytest.raises(ToolError, match=r"the requester dev.user has no account in Superset"):
        _toolbox(registry, policy, tmp_path, superset, store).set_superset_owners(_ctx(policy))
    assert superset.owner_writes() == []                      # nothing written on a half-known list


def test_who_edited_the_draft_is_named_by_account_without_the_service(registry, policy, tmp_path):
    superset, store = FakeSuperset(), FakeStore()
    _project(store)
    superset.changed_by = 1
    superset.charts = [{"id": 901, "changed_by": {"id": 7}}, {"id": 902, "changed_by": {"id": 1}},
                       {"id": 950, "changed_by": {"id": 44}}]
    found = _toolbox(registry, policy, tmp_path, superset, store).superset_editors(store.projects["cem-qoe"])
    assert found == {"dashboard": None, "charts": {"chart #950": "Superset user #44", "kpi_1": "dev.user"},
                     "people": ["Superset user #44", "dev.user"]}


# ── the step of a generation ────────────────────────────────────────────────────────────────────────────────
class _Stop(Exception):
    """Ends the run after the ownership step: what comes later needs a real BI engine."""


class _Building(Toolbox):
    """The toolbox of a generation up to its owners, against the fake Superset: the specification is valid,
    the assets exist, and the next step stops the run."""

    def save_dashboard_spec(self, ctx, **_):
        return ValidationReport()

    def apply_specification(self, ctx):
        return {"dashboard": {"id": DASHBOARD}, "datasets": {"cem.qoe_daily": 5}, "charts": {}, "filters": 0}

    def get_dashboard_data(self, ctx, **_):
        raise _Stop()


def _generate(registry, policy, tmp_path, superset: FakeSuperset) -> tuple[RunRecord, FakeStore]:
    store = FakeStore()
    _project(store)
    tools = _Building(registry=registry, policy=policy, gateway=None, git=None, superset=superset, store=store,
                      audit=AuditLog(tmp_path / "audit"), visual=None, state_dir=tmp_path, bi_database_name="BI",
                      bi_database_uri="", superset_public_url="")
    pipeline = Pipeline(tools, lifecycle=None, parser=None)
    run = RunRecord(id="run-own", request_id="req-own", user="dev.user", prompt="…", ai_model="none",
                    steps=new_steps())
    ctx = _ctx(policy)
    gates = _Gates(run, ctx, tools)
    gates.open("cem-qoe")
    spec = DashboardSpec(**store.projects["cem-qoe"]["spec"])
    try:
        pipeline._build(run, ctx, _Steps(run, store), [], gates, project_id="cem-qoe", requirement=None,
                        template=registry.template("executive"), metrics=[], spec=spec)
    except _Stop:
        pass
    return run, store


def _step(run: RunRecord, key: str):
    return next(s for s in run.steps if s.key == key)


def test_a_generation_as_dev_user_makes_dev_user_an_owner_and_reads_it_back(registry, policy, tmp_path):
    superset = FakeSuperset()
    run, _ = _generate(registry, policy, tmp_path, superset)
    owners = _step(run, "set_dashboard_owners")
    assert owners.status == "done", owners.error
    assert superset.owner_writes() == [[ACCOUNTS[SERVICE], ACCOUNTS["dev.user"]]]
    assert owners.summary == {"dashboard": DASHBOARD, "owners": ["dev.user", SERVICE], "read_back": [1, 7]}
    # it comes after the assets exist and before anything reads the dashboard
    assert _step(run, "create_superset_assets").status == "done"
    assert _step(run, "retrieve_dashboard_data").status == "failed"          # the fake's stop, nothing else


def test_a_read_back_without_the_requester_fails_the_step_with_a_sentence(registry, policy, tmp_path):
    superset = FakeSuperset(keep=lambda ids: [i for i in ids if i != ACCOUNTS["dev.user"]])
    store = FakeStore()
    _project(store)
    tools = _Building(registry=registry, policy=policy, gateway=None, git=None, superset=superset, store=store,
                      audit=AuditLog(tmp_path / "audit"), visual=None, state_dir=tmp_path, bi_database_name="BI",
                      bi_database_uri="", superset_public_url="")
    run = RunRecord(id="run-own", request_id="req-own", user="dev.user", prompt="…", ai_model="none",
                    steps=new_steps())
    ctx = _ctx(policy)
    gates = _Gates(run, ctx, tools)
    gates.open("cem-qoe")
    with pytest.raises(ToolError):
        Pipeline(tools, lifecycle=None, parser=None)._build(
            run, ctx, _Steps(run, store), [], gates, project_id="cem-qoe", requirement=None,
            template=registry.template("executive"), metrics=[], spec=DashboardSpec(**store.projects["cem-qoe"]["spec"]))
    failed = _step(run, "set_dashboard_owners")
    assert failed.status == "failed"
    assert f"dashboard « {TITLE} » (#{DASHBOARD})" in failed.error and "404 on their own draft" in failed.error
    assert _step(run, "retrieve_dashboard_data").status == "pending"          # nothing after a failure
