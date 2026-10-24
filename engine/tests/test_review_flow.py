"""The three steps a person is shown, and the gates the engine keeps under them (ADR 0026).

Draft → In review → Live: a developer commits; a reviewer approves for UAT, and the version is in UAT in the
same call; the same reviewer approves for PROD, which certifies and publishes nothing; a release manager
publishes. Nobody who made a version decides on it, the PROD approver does not publish it, and every refusal
is in the audit trail with the reason the Studio shows beside the button it left out.

No Superset and no git here: a Superset that keeps what it is told, and a repository that only counts. What
is held to account is the lifecycle and the policy engine themselves.
"""
from __future__ import annotations

import dataclasses
import hashlib
import io
import typing
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from aibi import models
from aibi.audit import AuditLog
from aibi.lifecycle import Lifecycle, LifecycleError, VersionConflict, asset_version
from aibi.models import Approval, ProjectVersion, RunRecord, ValidationReport, contributors_of, step
from aibi.pipeline import Pipeline
from aibi.planner import DeterministicParser, new_steps
from aibi.policy_engine import DECISIONS, STATE_CODES, PolicyEngine, PolicyError
from aibi.registry import Registry
from aibi.store import Store
from aibi.tools import ToolContext, Toolbox

PROJECT = "cem-qoe"
SPEC = {
    "dashboard": {"id": PROJECT, "template": "executive", "title": "CEM QoE Overview", "version": "1.0.0"},
    "filters": ["date"],
    "components": [
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
        {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
         "dataset": "cem.qoe_daily"},
    ]}
MARKS = ("published", "certified_by", "certification_details", "is_managed_externally")


def _export(title: str = "CEM QoE Overview") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("export/metadata.yaml", yaml.safe_dump({"version": "1.0.0"}))
        archive.writestr("export/dashboards/cem.yaml", yaml.safe_dump({"dashboard_title": title, "slug": "cem"}))
        archive.writestr("export/charts/kpi.yaml", yaml.safe_dump({"slice_name": "QoE", "viz_type": "big_number"}))
    return buffer.getvalue()


class FakeSuperset:
    """One dashboard and its charts, and every mark written on them."""

    def __init__(self):
        self.dashboard: dict[str, Any] = {"id": 42}
        self.charts: dict[int, dict[str, Any]] = {7: {"id": 7}}
        self.bundle = _export()

    def version(self): return "6.1.0"
    def get_dashboard(self, dashboard_id): return self.dashboard if dashboard_id == 42 else None
    def export_dashboard(self, dashboard_id): return self.bundle
    def update_dashboard(self, dashboard_id, body): self.dashboard.update(body)
    def update_chart(self, chart_id, body): self.charts[chart_id].update(body)


class FakeGit:
    def __init__(self, root: Path):
        self.root = root
        self.commits: list[str] = []
        self.tags: list[str] = []
        self.dbt = SimpleNamespace(git=lambda *args, **kw: "d" * 40)

    def project_dir(self, project_id: str) -> Path:
        folder = self.root / project_id
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def commit_project(self, project_id: str, message: str) -> str:
        self.commits.append(message)
        return f"{len(self.commits):040d}"

    def tag_project(self, project_id: str, version: str, suffix: str, message: str) -> str:
        name = f"{project_id}/v{version}" + (f"-{suffix}" if suffix else "")
        self.tags.append(name)
        return name


class Kit(SimpleNamespace):
    """The lifecycle, its store and audit trail, and the people of rbac.yaml."""

    def who(self, user: str):
        return self.policy.identify(user)

    def version(self, number: str = "1.0.0", status: str = "READY_FOR_REVIEW", created_by: str = "dev.user",
                contributors=("dev.user",), datasets=None, approvals=()) -> ProjectVersion:
        """A committed version with its package on disk, as the commit leaves it."""
        packages = self.lifecycle.packages_dir
        packages.mkdir(parents=True, exist_ok=True)
        path = packages / f"{PROJECT}-{number}.ssbi"
        path.write_bytes(f"package of {number}".encode())
        record = ProjectVersion(
            project_id=PROJECT, version=number, status=status, created_by=created_by,
            contributors=list(contributors), request_id="r-commit", git_commit="a" * 40, title="CEM QoE Overview",
            superset_asset_version=asset_version(self.superset.bundle), dashboard={"id": 42},
            validation={"passed": True, "checks": 12, "failures": 0, "warnings": 0},
            dataset_versions=datasets or {"cem.qoe_daily": "1.0"}, metric_versions={"cem.qoe_score": "1.0"},
            package={"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "version": number},
            approvals=list(approvals))
        self.store.save_version(record)
        return record

    def sha(self, number: str = "1.0.0") -> str:
        return self.store.get_version(PROJECT, number).package["sha256"]

    def refusals(self) -> list[dict[str, Any]]:
        return [r for r in self.audit.read(limit=10_000) if r["outcome"] == "refused"]


def _kit(registry: Registry, tmp_path: Path) -> Kit:
    policy = PolicyEngine(registry)
    store = Store(tmp_path / "state.sqlite")
    audit = AuditLog(tmp_path / "audit")
    superset = FakeSuperset()
    git = FakeGit(tmp_path / "projects")
    tools = Toolbox(registry=registry, policy=policy, gateway=None, dbt=None, git=git, superset=superset,
                    store=store, audit=audit, visual=None, state_dir=tmp_path, bi_database_name="BI",
                    bi_database_uri="", superset_public_url="", dbt_dev_schema="bi_dev")
    # what the BI engine grants is the same as what SharpSight does, unless a test says otherwise
    tools.access_differences = lambda body: []
    lifecycle = Lifecycle(tools, tmp_path / "exports")
    probes = {"problems": []}
    lifecycle.who_gets_in = lambda project: {"probes": {"(no role)": "refused"}, "problems": list(probes["problems"])}
    store.save_project(PROJECT, {"project_id": PROJECT, "tenant": "default", "spec": SPEC, "spec_valid": True,
                                 "engine": {"dashboard": {"id": 42}, "charts": {"kpi_1": {"id": 7}}}}, "now")
    return Kit(policy=policy, store=store, audit=audit, superset=superset, git=git, tools=tools,
               lifecycle=lifecycle, probes=probes)


@pytest.fixture()
def kit(registry, tmp_path) -> Kit:
    return _kit(registry, tmp_path)


def _commit(kit: Kit) -> ProjectVersion:
    """dev.user submits a draft that dev.user and dev.user alone saved: store_version, the commit, In review."""
    kit.store.save_project(PROJECT, {**kit.store.get_project(PROJECT),
                                     "draft": {"spec": SPEC, "saved_by": "dev.user", "saved_by_history": ["dev.user"]}},
                           "now")
    ctx = ToolContext(identity=kit.who("dev.user"), request_id="r-commit", ai_model="none", project_id=PROJECT)
    report = ValidationReport()
    report.add("specification", "slots exist", "pass", PROJECT)
    record = kit.lifecycle.store_version(ctx, {"prompt": "commit"}, report, [], [])
    record = kit.lifecycle.commit_version(ctx, record)
    record = kit.lifecycle.mark_ready(ctx, record)
    # the package as the commit cuts it, without git: the file and its checksum
    path = kit.lifecycle.packages_dir / f"{PROJECT}-{record.version}.ssbi"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"the committed folder, zipped")
    record.package = {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    kit.store.save_version(record)
    return record


# ── the road, end to end ────────────────────────────────────────────────────────────────────────────────────
def test_draft_to_prod_takes_three_people_and_each_step_is_what_it_says(kit):
    record = _commit(kit)
    assert record.created_by == "dev.user" and record.contributors == ["dev.user"]
    assert step(record, latest=record.version) == {"step": "In review", "step_detail": "Waiting for a reviewer",
                                                    "gate": "READY_FOR_REVIEW"}
    sha = record.package["sha256"]
    reviewer, manager = kit.who("lead.reviewer"), kit.who("release.manager")

    # Approve for UAT: approved, and in UAT by system, in the same call
    record = kit.lifecycle.promote(reviewer, PROJECT, "UAT", "", False, "r1", version="1.0.0", sha256=sha)
    assert record.status == "UAT"
    assert [(h.status, h.by) for h in record.history[-2:]] == [("APPROVED_FOR_UAT", "lead.reviewer"), ("UAT", "system")]
    assert step(record)["step"] == "Live · UAT"

    # Approve for PROD: it stops there, and nothing is certified or published
    record = kit.lifecycle.promote(reviewer, PROJECT, "PROD", "checked in UAT", True, "r2", version="1.0.0",
                                   sha256=sha)
    assert record.status == "APPROVED_FOR_PROD"
    assert not any(kit.superset.dashboard.get(mark) for mark in MARKS)
    assert not any(kit.superset.charts[7].get(mark) for mark in MARKS)
    assert step(record) == {"step": "Live · UAT", "gate": "APPROVED_FOR_PROD",
                            "step_detail": "approved for PROD by lead.reviewer, waiting to be published"}

    # Publish: the marks, the probes, PROD
    record = kit.lifecycle.publish(manager, PROJECT, "1.0.0", sha, "PROD", request_id="r3")
    assert record.status == "PROD" and step(record)["step"] == "Live · PROD"
    assert kit.superset.dashboard["published"] is True and kit.superset.dashboard["is_managed_externally"] is True
    assert kit.superset.dashboard["certified_by"] == "lead.reviewer (SharpSight)"
    assert "published by release.manager" in kit.superset.dashboard["certification_details"]
    assert kit.superset.charts[7]["certified_by"] == "lead.reviewer (SharpSight)"
    assert [(a.target, a.decision, a.by) for a in record.approvals] == [
        ("UAT", "approved", "lead.reviewer"), ("PROD", "approved", "lead.reviewer"),
        ("PROD", "published", "release.manager")]
    assert all(a.sha256 == sha and a.policy["four_eyes_for_prod"] is True for a in record.approvals)
    assert f"{PROJECT}/v1.0.0-prod" in kit.git.tags and f"{PROJECT}/v1.0.0-uat" in kit.git.tags
    reached = kit.audit.read(action="promotion:PROD")
    assert len(reached) == 1 and reached[0]["deployment"]["approved_by"] == "lead.reviewer"
    assert reached[0]["sha256"] == sha and reached[0]["version"] == "1.0.0"
    assert kit.audit.verify()["ok"]


def test_a_probe_that_disagrees_withdraws_the_version_to_uat(kit):
    kit.version(status="APPROVED_FOR_PROD", approvals=[Approval(target="PROD", decision="approved",
                                                                 by="lead.reviewer")])
    kit.probes["problems"] = ["an account with no SharpSight role got dashboard → 200, data → 200"]
    with pytest.raises(LifecycleError, match="published and withdrawn again"):
        kit.lifecycle.publish(kit.who("release.manager"), PROJECT, "1.0.0", kit.sha(), "PROD")
    record = kit.store.get_version(PROJECT, "1.0.0")
    assert record.status == "UAT" and record.history[-1].by == "system"
    assert kit.superset.dashboard["published"] is False and kit.superset.dashboard["certified_by"] == ""
    assert kit.superset.charts[7]["certified_by"] == ""
    refused = kit.refusals()[-1]
    assert refused["action"] == "publish:PROD" and "withdrawn" in refused["detail"]["reason"]
    assert kit.audit.verify()["ok"]


# ── nobody who made it decides on it ────────────────────────────────────────────────────────────────────────
def test_the_requester_is_refused_at_every_decision_on_their_own_version(kit):
    dev = kit.who("dev.user")
    kit.version()
    with pytest.raises(PolicyError, match="bi.approve_uat"):
        kit.lifecycle.promote(dev, PROJECT, "UAT", "", False, "r", version="1.0.0", sha256=kit.sha())
    kit.version(status="UAT")
    with pytest.raises(PolicyError, match="bi.approve_prod"):
        kit.lifecycle.promote(dev, PROJECT, "PROD", "ok", True, "r", version="1.0.0", sha256=kit.sha())
    kit.version(status="APPROVED_FOR_PROD", approvals=[Approval(target="PROD", decision="approved",
                                                                 by="lead.reviewer")])
    with pytest.raises(PolicyError, match="bi.publish"):
        kit.lifecycle.publish(dev, PROJECT, "1.0.0", kit.sha(), "PROD")
    # and a reviewer who submitted a version is refused on it, holding the capability: the rule is about the
    # version, not the role
    reviewer_made_it = kit.version(status="READY_FOR_REVIEW", created_by="lead.reviewer", contributors=())
    with pytest.raises(PolicyError, match="lead.reviewer submitted version 1.0.0: a second person"):
        kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "UAT", "", False, "r", version="1.0.0",
                              sha256=reviewer_made_it.package["sha256"])
    refused = kit.refusals()
    assert [r["action"] for r in refused] == ["approval:UAT", "approval:PROD", "publish:PROD", "approval:UAT"]
    assert all(r["detail"]["reason"] and r["user"] for r in refused)


def test_a_contributor_is_refused_and_so_is_the_prod_approver_as_publisher(kit):
    kit.version(contributors=("dev.user", "lead.reviewer"))
    with pytest.raises(PolicyError, match="lead.reviewer saved a draft of version 1.0.0"):
        kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "UAT", "", False, "r", version="1.0.0",
                              sha256=kit.sha())
    kit.version(status="APPROVED_FOR_PROD", contributors=("dev.user", "release.manager"),
                approvals=[Approval(target="PROD", decision="approved", by="lead.reviewer")])
    with pytest.raises(PolicyError, match="release.manager saved a draft"):
        kit.lifecycle.publish(kit.who("release.manager"), PROJECT, "1.0.0", kit.sha(), "PROD")
    # the PROD approver as publisher: a person holding both capabilities, which rbac.yaml gives nobody
    manager = kit.who("release.manager")
    both = dataclasses.replace(manager, user="lead.reviewer", capabilities=manager.capabilities | {"bi.approve_prod"})
    kit.version(status="APPROVED_FOR_PROD", approvals=[Approval(target="PROD", decision="approved",
                                                                 by="lead.reviewer")])
    with pytest.raises(PolicyError, match="lead.reviewer approved version 1.0.0 for PROD: another person"):
        kit.lifecycle.publish(both, PROJECT, "1.0.0", kit.sha(), "PROD")
    assert len(kit.refusals()) == 3 and all(r["detail"]["reason"] for r in kit.refusals())


def test_the_release_manager_approves_nothing_and_the_reviewer_publishes_nothing(kit):
    manager, reviewer = kit.who("release.manager"), kit.who("lead.reviewer")
    assert not {"bi.approve_uat", "bi.approve_prod"} & manager.capabilities and "bi.publish" in manager.capabilities
    assert {"bi.approve_uat", "bi.approve_prod"} <= reviewer.capabilities and "bi.publish" not in reviewer.capabilities
    kit.version()
    with pytest.raises(PolicyError, match="needs bi.approve_uat"):
        kit.lifecycle.promote(manager, PROJECT, "UAT", "", False, "r", version="1.0.0", sha256=kit.sha())
    assert kit.refusals()[-1]["outcome"] == "refused"


def test_a_refused_send_back_is_on_the_record(kit):
    kit.version()
    with pytest.raises(PolicyError, match="bi.reject"):
        kit.lifecycle.reject(kit.who("dev.user"), PROJECT, "not good", "r", version="1.0.0", sha256=kit.sha())
    refused = kit.refusals()[-1]
    assert refused["action"] == "reject" and "bi.reject" in refused["detail"]["reason"]
    record = kit.lifecycle.reject(kit.who("lead.reviewer"), PROJECT, "the map is empty", "r", version="1.0.0",
                                  sha256=kit.sha())
    assert record.status == "DRAFT"
    assert step(record) == {"step": "Draft", "step_detail": "Sent back by lead.reviewer: the map is empty",
                            "gate": "DRAFT"}


def test_sent_back_after_a_prod_approval_it_failed_uat(kit):
    kit.version(status="APPROVED_FOR_PROD", approvals=[Approval(target="PROD", decision="approved",
                                                                 by="lead.reviewer")])
    record = kit.lifecycle.reject(kit.who("release.manager"), PROJECT, "wrong week", "r", version="1.0.0",
                                  sha256=kit.sha())
    assert record.status == "UAT_FAILED" and step(record)["step"] == "Draft"
    assert step(record)["step_detail"] == "Sent back by release.manager: wrong week"


# ── a decision is about what was shown ──────────────────────────────────────────────────────────────────────
def test_a_stale_package_or_an_older_version_is_refused_naming_the_latest(kit):
    old = kit.version("1.0.0")
    kit.version("1.1.0")
    reviewer = kit.who("lead.reviewer")
    with pytest.raises(VersionConflict, match="latest version, 1.1.0") as conflict:
        kit.lifecycle.promote(reviewer, PROJECT, "UAT", "", False, "r", version="1.0.0",
                              sha256=old.package["sha256"])
    assert "changed since you opened it" in str(conflict.value)
    with pytest.raises(VersionConflict, match="the latest version is 1.1.0"):
        kit.lifecycle.promote(reviewer, PROJECT, "UAT", "", False, "r", version="1.1.0", sha256="0" * 64)
    with pytest.raises(VersionConflict, match="1.1.0"):
        kit.lifecycle.reject(reviewer, PROJECT, "nope", "r", version="1.0.0", sha256=old.package["sha256"])
    refused = kit.refusals()
    assert [r["version"] for r in refused] == ["1.0.0", "1.1.0", "1.0.0"]
    assert all("1.1.0" in r["detail"]["reason"] for r in refused)
    assert kit.store.get_version(PROJECT, "1.1.0").status == "READY_FOR_REVIEW"


def test_an_older_version_in_review_reads_superseded_and_no_gate_was_added(kit):
    old = kit.version("1.0.0")
    kit.version("1.1.0")
    assert step(old, latest="1.1.0")["step"] == "Superseded by 1.1.0"
    assert step(old, latest="1.1.0")["gate"] == "READY_FOR_REVIEW"
    assert set(typing.get_args(models.Gate)) == {"DRAFT", "AI_GENERATED", "VALIDATING", "VALIDATION_FAILED",
                                                 "READY_FOR_REVIEW", "APPROVED_FOR_UAT", "UAT", "UAT_FAILED",
                                                 "APPROVED_FOR_PROD", "PROD"}
    assert set(models.STEP) == set(typing.get_args(models.Gate))
    assert kit.policy.explain(kit.who("lead.reviewer"), "approve_uat", old, latest="1.1.0") == (
        "version 1.0.0 was superseded by 1.1.0: only the latest version is decided on")


def test_the_steps_people_are_shown():
    assert step(None) == {"step": "Draft", "step_detail": "", "gate": None}
    assert step(None, attempt="VALIDATING")["step_detail"] == "Checking…"
    assert step(None, problems=2)["step_detail"] == "Checks found 2 problems"
    assert step(None, problems=1)["step_detail"] == "Checks found 1 problem"
    failed = ProjectVersion(project_id="p", version="1.0.0", created_by="u", request_id="r", status="UAT_FAILED")
    failed.move("UAT_FAILED", by="system", note="its package is missing")
    assert step(failed)["step_detail"] == "Sent back by system: its package is missing"
    assert {models.STEP[g] for g in ("APPROVED_FOR_UAT", "UAT", "APPROVED_FOR_PROD")} == {"Live · UAT"}


# ── the rules are not settings ──────────────────────────────────────────────────────────────────────────────
def test_four_eyes_false_changes_nothing_and_is_audited(registry_copy, tmp_path):
    path = registry_copy / "policies.yaml"
    policies = yaml.safe_load(path.read_text(encoding="utf-8"))
    policies["deployment"]["four_eyes_for_prod"] = False
    path.write_text(yaml.safe_dump(policies), encoding="utf-8")
    kit = _kit(Registry(registry_copy, generated_dir=tmp_path / "generated"), tmp_path)
    kit.version(status="UAT", created_by="lead.reviewer", contributors=())
    with pytest.raises(PolicyError, match="second person"):
        kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "PROD", "ok", True, "r", version="1.0.0",
                              sha256=kit.sha())
    kit.version(status="UAT")
    record = kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "PROD", "checked", True, "r2",
                                   version="1.0.0", sha256=kit.sha())
    assert record.approvals[-1].policy["four_eyes_for_prod"] is True
    assert "four_eyes_for_prod" in record.approvals[-1].policy["overrides_ignored"][0]
    ignored = kit.audit.read(action="policy:override_ignored")
    assert ignored and "cannot be switched off" in ignored[-1]["detail"]["ignored"][0]
    approval = kit.audit.read(action="approval:PROD")[-1]
    assert approval["outcome"] == "ok" and approval["detail"]["policy"]["four_eyes_for_prod"] is True


def test_every_approval_record_carries_the_policy_values(kit):
    kit.version()
    record = kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "UAT", "", False, "r", version="1.0.0",
                                   sha256=kit.sha())
    assert record.approvals[-1].policy == kit.policy.policy_values()
    assert kit.audit.read(action="approval:UAT")[-1]["detail"]["policy"] == kit.policy.policy_values()
    assert not kit.audit.read(action="policy:override_ignored")


def test_prod_reads_only_governed_certified_data(with_generated, tmp_path):
    kit = _kit(with_generated, tmp_path)
    generated = with_generated.dataset("cem.cem_qoe__qoe_daily_region_iso")
    kit.version(status="UAT", datasets={"cem.qoe_daily": "1.0", generated.id: "0.1"})
    with pytest.raises(PolicyError) as refused:
        kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "PROD", "checked", True, "r", version="1.0.0",
                              sha256=kit.sha())
    assert refused.value.code == "ungoverned" and generated.relation in str(refused.value)
    assert generated.relation.startswith("bi_dev.")
    kit.version(status="UAT", datasets={"cem.qoe_site_daily": "1.0"})
    with pytest.raises(PolicyError, match="dataset cem.qoe_site_daily: not certified"):
        kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "PROD", "checked", True, "r", version="1.0.0",
                              sha256=kit.sha())
    # UAT is not held to it: a generated model is tested there before anyone governs it
    kit.version(status="READY_FOR_REVIEW", datasets={generated.id: "0.1"})
    kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "UAT", "", False, "r", version="1.0.0",
                          sha256=kit.sha())
    assert [r["detail"]["reason"] for r in kit.refusals()][0].startswith("PROD reads only governed")


# ── explain() is the act's own reason ───────────────────────────────────────────────────────────────────────
STATUSES = ("DRAFT", "VALIDATION_FAILED", "READY_FOR_REVIEW", "APPROVED_FOR_UAT", "UAT", "UAT_FAILED",
            "APPROVED_FOR_PROD", "PROD")
PEOPLE = ("dev.user", "lead.reviewer", "release.manager", "cem.analyst")


def _act(kit: Kit, action: str, user: str) -> None:
    who, sha = kit.who(user), kit.sha()
    if action == "approve_uat":
        kit.lifecycle.promote(who, PROJECT, "UAT", "", False, "r", version="1.0.0", sha256=sha)
    elif action == "approve_prod":
        kit.lifecycle.promote(who, PROJECT, "PROD", "checked in UAT", True, "r", version="1.0.0", sha256=sha)
    elif action == "publish":
        kit.lifecycle.publish(who, PROJECT, "1.0.0", sha, "PROD")
    else:
        kit.lifecycle.reject(who, PROJECT, "please look again", "r", version="1.0.0", sha256=sha)


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("user", PEOPLE)
@pytest.mark.parametrize("action", sorted(DECISIONS))
def test_explain_says_exactly_what_the_act_answers(registry, tmp_path, action, user, status):
    kit = _kit(registry, tmp_path)
    record = kit.version(status=status, approvals=[Approval(target="PROD", decision="approved", by="lead.reviewer")]
                         if status == "APPROVED_FOR_PROD" else [])
    if status == "VALIDATION_FAILED":
        record.validation = {"passed": False}
        kit.store.save_version(record)
    said = kit.policy.explain(kit.who(user), action, record)
    try:
        _act(kit, action, user)
        answered = None
    except (LifecycleError, PolicyError) as exc:
        answered = str(exc)
        # the refusals about where the version stands are 409s, the others 403s; the words are the same
        code = getattr(kit.policy.judge(kit.who(user), action, record), "code", None)
        assert isinstance(exc, LifecycleError) == (code in STATE_CODES)
        assert kit.refusals()[-1]["detail"]["reason"] == answered
    assert said == answered


# ── New dashboard: planned and composed, kept as a draft ────────────────────────────────────────────────────
PROMPT = ("Create a CEM QoE dashboard using the CEM Executive template. Use QoE Score and Active Users. "
          "Show daily trend and regional ranking. Add Date and Region filters.")


def _pipeline(kit: Kit, registry: Registry) -> Pipeline:
    return Pipeline(kit.tools, kit.lifecycle, DeterministicParser(registry))


def _run(user: str) -> RunRecord:
    return RunRecord(id="run1", request_id="req1", user=user, prompt=PROMPT, ai_model="none", steps=new_steps())


def test_a_new_dashboard_as_a_draft_leaves_no_version_and_the_planned_spec(registry, tmp_path):
    kit = _kit(registry, tmp_path)
    kit.store.delete_project(PROJECT)
    run = _pipeline(kit, registry).execute(_run("dev.user"), kit.who("dev.user"), as_draft=True)
    assert run.status == "succeeded", run.error
    project_id = run.project_id
    assert kit.store.latest_version(project_id) is None and run.version is None
    planned = next(s for s in run.steps if s.key == "generate_specification").summary["specification"]
    body = kit.store.get_project(project_id)
    assert body["draft"]["spec"] == planned and body["spec"] == planned
    assert body["draft"]["saved_by"] == "dev.user" and contributors_of(body["draft"]) == ["dev.user"]
    assert body["attempt"]["status"] == "DRAFT"
    skipped = {s.key for s in run.steps if s.status == "skipped" and "kept as a draft" in s.summary.get("reason", "")}
    assert {"create_superset_assets", "store_version", "git_commit"} <= skipped
    assert not kit.git.commits and kit.audit.read(action="draft:generated")
    # a second one does not replace somebody's draft
    again = _pipeline(kit, registry).execute(_run("dev.user"), kit.who("dev.user"), as_draft=True)
    assert again.status == "failed" and "already has a draft" in again.error


def test_generate_without_as_draft_goes_on_to_the_build(registry, tmp_path, monkeypatch):
    kit = _kit(registry, tmp_path)
    kit.store.delete_project(PROJECT)
    pipeline = _pipeline(kit, registry)
    built = []
    monkeypatch.setattr(pipeline, "_build", lambda *args, **kw: built.append(kw["spec"]))
    run = pipeline.execute(_run("dev.user"), kit.who("dev.user"))
    assert run.status == "succeeded" and len(built) == 1
    assert "draft" not in kit.store.get_project(run.project_id)
    assert not any("kept as a draft" in (s.summary or {}).get("reason", "") for s in run.steps)


# ── what was recorded before keeps reading ──────────────────────────────────────────────────────────────────
def test_records_from_before_the_three_steps_read_back(kit):
    kit.audit.record(action="promotion:PROD", user="release.manager", request_id="old", actor="human",
                     project_id=PROJECT, deployment={"target": "PROD", "version": "0.9.0", "tag": "cem-qoe/v0.9.0-prod"})
    kit.audit.record(action="promotion:UAT", user="lead.reviewer", request_id="old", actor="human",
                     project_id=PROJECT, outcome="rejected", deployment={"target": "UAT", "version": "0.9.0"})
    older = ProjectVersion(**{"project_id": PROJECT, "version": "0.9.0", "status": "PROD", "created_by": "dev.user",
                              "request_id": "old", "approvals": [{"target": "PROD", "decision": "approved",
                                                                  "by": "release.manager", "comment": "ok"}]})
    assert older.contributors == [] and older.approvals[0].policy == {} and older.approvals[0].sha256 == ""
    assert step(older)["step"] == "Live · PROD"
    record = _commit(kit)
    kit.lifecycle.promote(kit.who("lead.reviewer"), PROJECT, "UAT", "", False, "r", version=record.version,
                          sha256=record.package["sha256"])
    promotions = [r for r in kit.audit.read(limit=10_000) if r["action"].startswith("promotion:")]
    assert [r["request_id"] for r in promotions][:2] == ["old", "old"] and len(promotions) == 3
    assert kit.audit.verify()["ok"]
