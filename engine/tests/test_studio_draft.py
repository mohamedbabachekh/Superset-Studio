"""The draft: the third state the Studio adds, and the rules around it.

A draft is what a person is editing — neither the committed version nor what Superset holds (the brief's
§50.2). It is kept with its project, it carries a token so two people cannot overwrite each other silently
(§50.3), it changes nothing in Superset by existing, and it becomes a version only through the pipeline that
every other commit goes through.

The service these tests give `aibi.main` is a stand-in holding only what these routes touch: the registry,
the store, the policy and an audit log. The end-to-end run is `bash ai-bi.sh demo` against the real things.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aibi import main
from aibi.audit import AuditLog
from aibi.copilot import Copilot
from aibi.dashboard_agent import DashboardAgent
from aibi.lifecycle import LifecycleError
from aibi.models import DashboardSpec
from aibi.store import Store

SPEC = {
    "dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
    "filters": ["date"],
    "components": [
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
        {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
         "dataset": "cem.qoe_daily"},
    ]}
PROJECT = {"project_id": "cem-qoe", "title": "CEM QoE", "template": "executive", "tenant": "default",
           "created_by": "dev.user", "spec": SPEC, "spec_valid": True,
           "engine": {"dashboard": {"id": 7, "url": "http://localhost:3002/superset/dashboard/7/"},
                      "charts": {"kpi_1": {"id": 11}, "trend_1": {"id": 12}}}}


@pytest.fixture()
def service(registry, policy, semantic, tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.save_project("cem-qoe", json.loads(json.dumps(PROJECT)), "2026-10-19T00:00:00Z")
    dashboards = DashboardAgent(registry, policy, semantic)
    stand_in = SimpleNamespace(
        registry=registry, policy=policy, store=store,
        audit=AuditLog(tmp_path / "audit", []),
        tools=SimpleNamespace(dashboards=dashboards),
        copilot=Copilot(registry, policy, dashboards),
        pictures=SimpleNamespace(taken=lambda project_id: None))
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


@pytest.fixture()
def dev(policy):
    return policy.identify("dev.user")


def _layout(spec: dict) -> dict:
    """The same specification, with a layout a person placed: the rows swapped — the one move the canvas
    offers on it (layout.allowed_moves), at the template's own widths and heights."""
    return {**spec, "layout": [
        {"row": "trend", "height": 44, "slots": [{"id": "trend_1", "width": 12}]},
        {"row": "kpis", "height": 16, "slots": [{"id": "kpi_1", "width": 12}]}]}


def test_the_studio_draws_the_version_until_there_is_a_draft(service, dev):
    payload = main.studio("cem-qoe", dev)
    assert payload["editing"] == "version" and payload["draft"] is None and payload["token"] == "none"
    assert payload["layout_of"] == "template"
    assert [row["row"] for row in payload["layout"]] == ["kpis", "trend", "breakdown"]
    assert payload["project"]["dashboard"].endswith("/dashboard/7/")
    assert payload["project"]["may_edit"] is True
    # the governance the drawer of the brief's section 19 shows, per chart, from the registry
    kpi = next(c for c in payload["components"] if c["slot"] == "kpi_1")
    assert kpi["governance"]["metric_certified"] is True and kpi["governance"]["dataset_owner"]
    assert kpi["section"] == "headline" and kpi["purpose"] == "kpi" and kpi["mandatory"] is True
    # and the template's constraints, which are what the canvas may rearrange
    assert payload["template"]["grid"]["columns"] == 12
    assert payload["template"]["min_slot_width"] == {"kpi": 2, "chart": 4}
    # the component library: every approved visualization, where it may go, and whether it can be drawn here
    library = {v["id"]: v for v in payload["visualizations"]}
    assert library["big_number"]["slots"] == ["kpi_1", "kpi_2", "kpi_3", "kpi_4"]
    assert library["line"]["purposes"] == ["trend"] and library["line"]["status"] == "available"
    assert any(v["status"] != "available" for v in payload["visualizations"]), (
        "the library must show what is approved but not installed, not hide it")
    # the filters it may carry: a column of a dataset it uses, in a role the template allows
    offered = {f["column"]: f for f in payload["filter_options"]}
    assert offered["date"]["used"] is True and offered["region"]["used"] is False
    assert all(f["role"] in payload["template"]["filters"]["allowed_roles"] for f in payload["filter_options"])
    # and who may open the dashboard this becomes
    assert "bi_developer" in payload["security"]["audience"]
    assert payload["security"]["classifications"] == ["internal"]
    # and the specification itself, which is what the workspace edits and sends back
    assert payload["spec"]["dashboard"]["id"] == "cem-qoe" and payload["spec"]["layout"] == []


def test_a_draft_is_kept_shown_and_thrown_away_without_touching_superset(service, dev):
    answer = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    assert answer["problems"] == [] and answer["layout_of"] == "specification"
    token = answer["token"]

    payload = main.studio("cem-qoe", dev)
    assert payload["editing"] == "draft" and payload["token"] == token
    assert payload["draft"]["saved_by"] == "dev.user"
    assert [row["row"] for row in payload["layout"]] == ["trend", "kpis"]
    # what Superset holds is untouched: the project's own specification still has no layout
    assert service.store.get_project("cem-qoe")["spec"] == SPEC

    assert main.discard_draft("cem-qoe", dev) == {"discarded": True, "token": "none", "restored": None}
    assert main.studio("cem-qoe", dev)["editing"] == "version"
    assert main.discard_draft("cem-qoe", dev)["discarded"] is False


def test_a_save_against_an_older_draft_is_refused_not_merged(service, dev):
    """Two people with the page open: the second save is told to reload, and nothing is lost quietly."""
    first = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    with pytest.raises(main.HTTPException) as refused:
        main.save_draft("cem-qoe", main.Draft(spec=SPEC, token="none"), dev)
    assert refused.value.status_code == 409 and "saved by someone else" in refused.value.detail
    assert main.studio("cem-qoe", dev)["token"] == first["token"]


def test_a_draft_that_is_not_a_specification_is_refused(service, dev):
    with pytest.raises(main.HTTPException) as refused:
        main.save_draft("cem-qoe", main.Draft(spec={"dashboard": {"id": "cem-qoe"}}, token="none"), dev)
    assert refused.value.status_code == 422
    with pytest.raises(main.HTTPException) as other:
        main.save_draft("cem-qoe", main.Draft(spec={**SPEC, "dashboard": {**SPEC["dashboard"], "id": "something"}},
                                              token="none"), dev)
    assert other.value.status_code == 422 and "not another" in other.value.detail


def test_validate_reads_the_draft_and_says_what_is_wrong_with_it(service, dev):
    main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    assert main.validate_draft("cem-qoe", dev)["summary"]["passed"] is True
    # a layout the template does not allow: a KPI narrower than its minimum
    narrow = {**_layout(SPEC)}
    narrow["layout"] = [{"row": "kpis", "height": 20, "slots": [{"id": "kpi_1", "width": 1}]},
                        {"row": "trend", "height": 40, "slots": [{"id": "trend_1", "width": 12}]}]
    main.save_draft("cem-qoe", main.Draft(spec=narrow, token=main.studio("cem-qoe", dev)["token"]), dev)
    report = main.validate_draft("cem-qoe", dev)
    assert report["of"] == "draft" and report["summary"]["passed"] is False
    assert any("a kpi needs 2" in problem for problem in report["problems"])


def test_a_draft_whose_layout_the_template_refuses_is_not_committed(service, dev):
    impossible = {**SPEC, "layout": [{"row": "kpis", "height": 20, "slots": [{"id": "kpi_1", "width": 1}]},
                                     {"row": "trend", "height": 40, "slots": [{"id": "trend_1", "width": 12}]}]}
    main.save_draft("cem-qoe", main.Draft(spec=impossible, token="none"), dev)
    with pytest.raises(LifecycleError) as refused:
        main.commit_draft("cem-qoe", main.Commit(), None, dev)
    assert "not one the template allows" in str(refused.value)


def test_a_project_with_no_draft_has_nothing_to_commit(service, dev):
    with pytest.raises(LifecycleError) as refused:
        main.commit_draft("cem-qoe", main.Commit(), None, dev)
    assert "no draft to commit" in str(refused.value)


def test_a_person_without_the_capability_edits_nothing(service, policy):
    """Who may do what is the registry's rule (governance/registry/security/rbac.yaml), applied to the person Superset
    says is signed in — the Studio asks the engine, and the engine decides."""
    from aibi.policy_engine import PolicyError
    reviewer = policy.identify("lead.reviewer")
    assert main.studio("cem-qoe", reviewer)["project"]["may_edit"] is False
    with pytest.raises(PolicyError):
        main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), reviewer)


def test_the_token_changes_with_the_draft_and_not_otherwise(service, dev):
    first = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)["token"]
    again = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token=first), dev)["token"]
    assert again == first
    changed = main.save_draft("cem-qoe", main.Draft(spec=SPEC, token=again), dev)["token"]
    assert changed != first and changed != "none"


def _commit_while(service, dev, monkeypatch, during) -> None:
    """Commit the draft through a pipeline that only calls `during` — what a person does while it runs —
    and wait for the commit's own thread to finish."""
    import threading
    monkeypatch.setattr(service, "busy", threading.Lock(), raising=False)
    monkeypatch.setattr(service, "parser", SimpleNamespace(name="deterministic"), raising=False)

    def execute(run, identity, edited):  # noqa: ANN001
        during()
        return SimpleNamespace(status="succeeded")
    monkeypatch.setattr(service, "pipeline", SimpleNamespace(execute=execute), raising=False)
    answer = main.commit_draft("cem-qoe", main.Commit(), main.Response(), dev)
    worker = next(t for t in threading.enumerate() if t.name == f"run-{answer['run_id']}")
    worker.join(timeout=10)
    assert not worker.is_alive()


def test_a_commit_throws_away_the_draft_it_committed(service, dev, monkeypatch):
    main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    _commit_while(service, dev, monkeypatch, lambda: None)
    assert "draft" not in service.store.get_project("cem-qoe")
    assert main.studio("cem-qoe", dev)["editing"] == "version"


def test_a_draft_saved_while_the_commit_runs_is_kept(service, dev, monkeypatch):
    """The commit is of the draft as it was when it was asked for. One saved while the pipeline runs is
    newer work, and the end of the commit must not throw it away."""
    first = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    newer = {**_layout(SPEC), "layout": [
        {"row": "kpis", "height": 24, "slots": [{"id": "kpi_1", "width": 4}]},
        {"row": "trend", "height": 40, "slots": [{"id": "trend_1", "width": 12}]}]}

    def save_newer() -> None:
        main.save_draft("cem-qoe", main.Draft(spec=newer, token=first["token"]), dev)
    _commit_while(service, dev, monkeypatch, save_newer)
    kept = service.store.get_project("cem-qoe").get("draft")
    assert kept is not None and kept["spec"]["layout"][0]["height"] == 24
    assert main.studio("cem-qoe", dev)["editing"] == "draft"


# ── a save is the check (ADR 0026) ──────────────────────────────────────────────────────────────────────────
def test_a_save_answers_with_the_report_a_validation_gives(service, dev):
    """There is no separate Validate: a save returns the level-1 report, in the very shape of
    POST draft/validate, so the Studio has one way to show it."""
    saved = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    asked = main.validate_draft("cem-qoe", dev)
    assert set(saved["validation"]) == set(asked) == {"of", "summary", "checks", "problems"}
    assert saved["validation"]["summary"] == asked["summary"] and saved["validation"]["of"] == "draft"
    assert saved["validation"]["summary"]["passed"] is True
    # and the draft remembers what its last save found, for the save-state button after a reload
    checked = main.studio("cem-qoe", dev)["draft"]["checked"]
    assert checked["passed"] is True and checked["problems"] == 0


def test_a_mandatory_chart_taken_off_is_reported_at_save_time(service, dev):
    """Not ninety seconds later by the commit: the save itself says the mandatory slot is empty, and
    Submit for review is then refused with the reason in words."""
    without = {**SPEC, "components": [c for c in SPEC["components"] if c["slot"] != "kpi_1"]}
    saved = main.save_draft("cem-qoe", main.Draft(spec=without, token="none"), dev)
    report = saved["validation"]
    assert report["summary"]["passed"] is False
    failed = [c for c in report["checks"] if c["status"] == "fail"]
    assert any(c["name"] == "mandatory slots filled" and "kpi_1" in c.get("detail", "") for c in failed), failed
    project = main.studio("cem-qoe", dev)["project"]
    assert project["may_submit"] is False and "fix them before submitting" in project["why_not"]["submit"]


def test_every_save_is_kept_by_name_and_becomes_the_version_s_contributors(service, dev):
    """The draft keeps a history of who saved it: the commit copies it onto the version, and nobody on it
    may then decide on that version."""
    from dataclasses import replace
    other = replace(dev, user="second.developer")
    first = main.save_draft("cem-qoe", main.Draft(spec=_layout(SPEC), token="none"), dev)
    second = main.save_draft("cem-qoe", main.Draft(spec=SPEC, token=first["token"]), other)
    draft = service.store.get_project("cem-qoe")["draft"]
    assert [entry["by"] for entry in draft["saved_by_history"]] == ["dev.user", "second.developer"]
    assert draft["saved_by"] == "second.developer"
    assert second["contributors"] == draft["contributors"] == ["dev.user", "second.developer"]
    # the token is of the specification only: who saved it does not make a save conflict with itself
    assert main.save_draft("cem-qoe", main.Draft(spec=SPEC, token=second["token"]), dev)["token"] == second["token"]


def test_discarding_after_a_refused_commit_puts_the_committed_specification_back(service, dev, monkeypatch):
    """A refused commit leaves its specification on the project (tools.save_dashboard_spec writes it before
    the gates refuse it). Discarding the draft then shows the version again, not the refused commit."""
    from aibi.models import ProjectVersion
    record = ProjectVersion(project_id="cem-qoe", version="1.0.0", status="READY_FOR_REVIEW", created_by="dev.user",
                            request_id="r", validation={"passed": True},
                            package={"file": "cem-qoe-1.0.0.ssbi", "sha256": "a" * 64})
    service.store.save_version(record)
    committed = DashboardSpec(**SPEC)
    monkeypatch.setattr(service, "lifecycle", SimpleNamespace(specification_at=lambda pid, v: committed),
                        raising=False)
    refused = json.loads(json.dumps(SPEC))
    refused["dashboard"]["title"] = "What the refused commit wrote"
    body = service.store.get_project("cem-qoe")
    body["spec"], body["spec_valid"] = refused, False
    body["draft"] = {"spec": refused, "saved_at": "2026-10-24T00:00:00Z", "saved_by": "dev.user"}
    service.store.save_project("cem-qoe", body, "2026-10-24T00:00:00Z")

    answer = main.discard_draft("cem-qoe", dev)
    assert answer == {"discarded": True, "token": "none", "restored": "1.0.0"}
    kept = service.store.get_project("cem-qoe")
    assert kept["spec"]["dashboard"]["title"] == "CEM QoE Overview" and kept["spec_valid"] is True
    assert main.studio("cem-qoe", dev)["project"]["dashboard_title"] == "CEM QoE Overview"
    # nothing moves when the project already holds its version's specification
    assert main.discard_draft("cem-qoe", dev)["restored"] is None
    discards = service.audit.read(action="draft:discard")
    assert discards[0]["version"] == "1.0.0" and discards[0]["detail"]["restored_specification_of"] == "1.0.0"


def test_the_canvas_is_given_the_template_s_grid_and_only_the_moves_visual_qa_accepts(service, dev):
    payload = main.studio("cem-qoe", dev)
    grid = {row["row"]: row for row in payload["template"]["layout_grid"]}
    assert [s["id"] for s in grid["kpis"]["slots"]] == ["kpi_1", "kpi_2", "kpi_3", "kpi_4"]
    assert grid["trend"]["height"] == 44 and grid["kpis"]["section"] == "headline"
    # « Remove chart » only where the slot may be empty, and the sentence where it may not
    assert payload["may_be_empty"]["kpi_1"] is False and "mandatory" in payload["empty_refusal"]["kpi_1"]
    assert next(c for c in payload["components"] if c["slot"] == "kpi_1")["may_be_empty"] is False
    # no width, height or park move is offered today: the rows' order, and nothing visual QA refuses
    assert payload["allowed_moves"] and {m["move"] for m in payload["allowed_moves"]} <= {"order_rows", "order_in_row",
                                                                                       "reset_layout", "move_row"}
    assert payload["viewer"] == {"user": "dev.user", "roles": ["bi_developer"], "studio_mode": "analyst"}
    # a project with no version is a Draft, and no decision is offered on it
    assert payload["project"]["step"] == "Draft" and payload["versions"] == []
    assert payload["project"]["may_approve_uat"] is False and payload["project"]["may_publish"] is False
