"""What the Studio is told a person may decide, and the versions it shows them (ADR 0026).

The principle: a control is shown only when the engine would accept it, and the reason is printed in words
when it would not. So the payload's may_* flags and their sentences must come from the rules that judge the
click (policy_engine.explain), for the person asking and the version they would decide on — and the versions
must carry what a decision names: the package file and its sha256.

The service these tests give `aibi.main` is a stand-in holding only what the Studio's payload reads.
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
from aibi.models import Approval, DashboardSpec, ProjectVersion, StatusChange
from aibi.store import Store

SPEC = {
    "dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
    "filters": ["date"],
    "components": [
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
        {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
         "dataset": "cem.qoe_daily", "title": "QoE over time"},
    ]}
PROJECT = {"project_id": "cem-qoe", "title": "CEM QoE", "template": "executive", "tenant": "default",
           "created_by": "dev.user", "spec": SPEC, "spec_valid": True,
           "engine": {"dashboard": {"id": 7, "url": "http://localhost:3002/superset/dashboard/7/"},
                      "charts": {"kpi_1": {"id": 11}, "trend_1": {"id": 12}}}}


def _version(number: str, status: str = "READY_FOR_REVIEW", contributors: tuple[str, ...] = (),
             approvals: tuple[Approval, ...] = ()) -> ProjectVersion:
    return ProjectVersion(
        project_id="cem-qoe", version=number, status=status, created_by="dev.user", request_id=f"req-{number}",
        contributors=list(contributors), approvals=list(approvals),
        history=[StatusChange(status="READY_FOR_REVIEW", by="sharpsight-ai", note="checks passed")],
        validation={"passed": True, "checks": 160, "failures": 0, "warnings": 0},
        dataset_versions={"cem.qoe_daily": "1.0"}, metric_versions={"cem.qoe_score": "1.0"},
        package={"file": f"cem-qoe-{number}.ssbi", "sha256": number.replace(".", "") * 16,
                 "packaged_at": "2026-10-24T00:00:00+00:00"})


@pytest.fixture()
def service(registry, policy, semantic, tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.save_project("cem-qoe", json.loads(json.dumps(PROJECT)), "2026-10-24T00:00:00Z")
    dashboards = DashboardAgent(registry, policy, semantic)
    # what each version specified, as git would give it back: 1.1.0 retitled a chart of 1.0.0
    retitled = json.loads(json.dumps(SPEC))
    retitled["components"][1]["title"] = "QoE, day by day"
    specs = {"1.0.0": DashboardSpec(**SPEC), "1.1.0": DashboardSpec(**retitled)}
    stand_in = SimpleNamespace(
        registry=registry, policy=policy, store=store, audit=AuditLog(tmp_path / "audit", []),
        tools=SimpleNamespace(dashboards=dashboards, semantic=semantic),
        copilot=Copilot(registry, policy, dashboards),
        lifecycle=SimpleNamespace(specification_at=lambda project_id, version: specs[version]),
        pictures=SimpleNamespace(taken=lambda project_id: None), targets={})
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


def _who(policy, user: str):
    return policy.identify(user)


def test_a_reviewer_may_approve_a_version_in_review_and_edits_nothing(service, policy):
    service.store.save_version(_version("1.0.0"))
    payload = main.studio("cem-qoe", _who(policy, "lead.reviewer"))
    project = payload["project"]
    assert project["step"] == "In review" and project["step_detail"] == "Waiting for a reviewer"
    assert project["gate"] == "READY_FOR_REVIEW" and project["sha256"] == "100" * 16
    assert project["may_approve_uat"] is True and project["may_reject"] is True
    assert "approve_uat" not in project["why_not"]
    # no editing control at all, and one sentence saying why
    assert project["may_edit"] is False and project["may_save"] is False and project["may_submit"] is False
    assert "bi.generate" in project["why_not"]["edit"]
    # what is not this step's: PROD needs the version in UAT, and publishing is the release manager's
    assert project["may_approve_prod"] is False and "UAT" in project["why_not"]["approve_prod"]
    assert project["may_publish"] is False and "bi.publish" in project["why_not"]["publish"]


def test_the_requester_is_told_another_reviewer_must_approve(service, policy):
    """dev.user lacks bi.approve_uat too, but the sentence they read is the one that would stay true if they
    held it: they submitted this version, so a second person decides on it."""
    service.store.save_version(_version("1.0.0"))
    dev = _who(policy, "dev.user")
    project = main.studio("cem-qoe", dev)["project"]
    assert project["may_approve_uat"] is False
    said = project["why_not"]["approve_uat"]
    assert "submitted version 1.0.0" in said and "second person" in said
    assert said == main._explain(dev, "approve_uat", service.store.latest_version("cem-qoe"))
    assert project["may_edit"] is True


def test_someone_who_saved_the_draft_does_not_decide_on_the_version(service, policy):
    service.store.save_version(_version("1.0.0", contributors=("lead.reviewer",)))
    project = main.studio("cem-qoe", _who(policy, "lead.reviewer"))["project"]
    assert project["may_approve_uat"] is False and "saved a draft" in project["why_not"]["approve_uat"]


def test_the_versions_carry_the_package_a_decision_names(service, policy):
    """The package is read where the lifecycle writes it — `file` — so Export and every decision have the
    name and the checksum to bind to. An older version still in review is shown superseded."""
    service.store.save_version(_version("1.0.0"))
    service.store.save_version(_version("1.1.0", contributors=("dev.user",)))
    payload = main.studio("cem-qoe", _who(policy, "lead.reviewer"))
    versions = {v["version"]: v for v in payload["versions"]}
    assert versions["1.1.0"]["package"] == "cem-qoe-1.1.0.ssbi" and versions["1.1.0"]["sha256"] == "110" * 16
    assert versions["1.1.0"]["step"] == "In review" and versions["1.1.0"]["superseded_by"] is None
    assert versions["1.0.0"]["superseded_by"] == "1.1.0" and versions["1.0.0"]["step"].startswith("Superseded")
    assert versions["1.1.0"]["contributors"] == ["dev.user"]
    assert versions["1.1.0"]["history"][0]["status"] == "READY_FOR_REVIEW"
    assert versions["1.1.0"]["validation"] == {"passed": True, "checks": 160, "failures": 0, "warnings": 0}
    # what changed, against the version before it — none went Live yet
    changed = payload["what_changed"]
    assert changed["of"] == "1.1.0" and changed["against"] == "1.0.0" and changed["live"] is False
    assert any("QoE, day by day" in line for line in changed["changes"]), changed


def test_what_changed_is_against_the_last_version_its_audience_saw(service, policy):
    live = _version("1.0.0", status="UAT_FAILED")
    live.history.append(StatusChange(status="UAT", by="system"))
    service.store.save_version(live)
    service.store.save_version(_version("1.1.0"))
    changed = main.studio("cem-qoe", _who(policy, "lead.reviewer"))["what_changed"]
    assert changed["against"] == "1.0.0" and changed["live"] is True


def test_the_release_manager_may_publish_what_another_approved_for_prod(service, policy):
    approved = _version("1.0.0", status="APPROVED_FOR_PROD", approvals=(
        Approval(target="UAT", decision="approved", by="lead.reviewer"),
        Approval(target="PROD", decision="approved", by="lead.reviewer")))
    service.store.save_version(approved)
    manager = main.studio("cem-qoe", _who(policy, "release.manager"))
    assert manager["project"]["may_publish"] is True and manager["project"]["step"] == "Live · UAT"
    assert "waiting to be published" in manager["project"]["step_detail"]
    prod = next(t for t in manager["publish_targets"] if t["name"] == "PROD")
    assert prod["may_publish"] is True and prod["why_not"] is None
    reviewer = main.studio("cem-qoe", _who(policy, "lead.reviewer"))["project"]
    assert reviewer["may_publish"] is False and "bi.publish" in reviewer["why_not"]["publish"]


def test_the_projects_list_says_whose_turn_it_is(service, policy):
    service.store.save_version(_version("1.0.0"))
    mine = main.projects(_who(policy, "lead.reviewer"))[0]
    assert mine["awaiting"] == "approve_uat" and mine["waiting_on_you"] is True
    assert mine["step"] == "In review" and mine["sha256"] == "100" * 16
    theirs = main.projects(_who(policy, "dev.user"))[0]
    assert theirs["awaiting"] is None and theirs["waiting_on_you"] is False


def test_the_mode_comes_back_in_the_payload(service, policy, tmp_path):
    service.preferences = main.Preferences(tmp_path / "preferences.json")
    reviewer = _who(policy, "lead.reviewer")
    service.store.save_version(_version("1.0.0"))
    assert main.studio("cem-qoe", reviewer)["viewer"]["studio_mode"] == "analyst"
    assert main.set_my_preferences(main.PreferencesBody(studio_mode="engineer"), reviewer)["studio_mode"] == "engineer"
    assert main.studio("cem-qoe", reviewer)["viewer"]["studio_mode"] == "engineer"
    # per person: someone else's choice is not theirs
    assert main.my_preferences(_who(policy, "dev.user"))["studio_mode"] == "analyst"
