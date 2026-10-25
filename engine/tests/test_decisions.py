"""Approve and Request changes: bound to what the person was shown, taken one at a time, and by someone else
(ADR 0027, S4, S5 and the self-approval setting).

A decision names the version and the sha256 of its package. The engine refuses it (409) when that is no longer
the latest version and its package — an approval once applied the latest version, whatever the reviewer saw.
It runs under the project's lock, so two decisions on one project are never taken at once. And by default
whoever asked for the dashboard does not approve it; policies.yaml's approval.allow_self_approval lets them,
and such an approval is recorded as one.

The lifecycle here is the real one; what it would ask the BI engine (the dashboard's drift, its access) is
answered as unchanged, and git as done.
"""
from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aibi import identity as assertions
from aibi import main
from aibi.audit import AuditLog
from aibi.lifecycle import Lifecycle
from aibi.models import ProjectVersion, UserDef
from aibi.store import Store

KEY = "k" * 48
CLI, GATEWAY = "cli-token-0123456789", "gateway-token-0123456789"
APPROVE, REJECT = "/projects/cem-qoe/approve", "/projects/cem-qoe/reject"
SPEC = {"dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
        "components": [{"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score",
                        "dataset": "cem.qoe_daily"}]}


def _version(lifecycle: Lifecycle, version: str, content: bytes) -> ProjectVersion:
    lifecycle.packages_dir.mkdir(parents=True, exist_ok=True)
    name = f"cem-qoe-{version}.ssbi"
    (lifecycle.packages_dir / name).write_bytes(content)
    return ProjectVersion(project_id="cem-qoe", version=version, created_by="dev.user", request_id="r",
                          status="READY_FOR_REVIEW", validation={"passed": True}, dashboard={"id": 7},
                          git_commit="c0ffee", package={"file": name, "sha256": hashlib.sha256(content).hexdigest()})


@pytest.fixture()
def engine(registry, policy, tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.save_project("cem-qoe", {"project_id": "cem-qoe", "title": "CEM QoE", "tenant": "default",
                                   "created_by": "dev.user", "spec": SPEC, "engine": {"dashboard": {"id": 7}}},
                       "2026-10-25T00:00:00Z")
    audit = AuditLog(tmp_path / "audit")
    committed: list[str] = []
    git = SimpleNamespace(project_dir=lambda project_id: tmp_path / "projects" / project_id,
                          commit_project=lambda project_id, message: committed.append(message) or "c0ffee",
                          tag_project=lambda project_id, version, gate, message: f"{project_id}/v{version}-{gate}")
    (tmp_path / "projects" / "cem-qoe").mkdir(parents=True)
    tools = SimpleNamespace(store=store, registry=registry, policy=policy, git=git, superset=None, audit=audit,
                            state_dir=tmp_path, access_differences=lambda project: [])
    lifecycle = Lifecycle(tools, tmp_path / "exports")
    lifecycle.drift = lambda record: None                     # the dashboard in the BI engine is as validated
    store.save_version(_version(lifecycle, "1.0.0", b"PK version one"))
    stand_in = SimpleNamespace(
        settings=SimpleNamespace(api_token=CLI, superset_gateway_token=GATEWAY, assertion_key=KEY),
        registry=registry, policy=policy, store=store, audit=audit, lifecycle=lifecycle, committed=committed)
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


def _client() -> TestClient:
    return TestClient(main.app, raise_server_exceptions=False)


def _cli(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {CLI}", "X-SharpSight-User": user}


def _superset(user: str, path: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {GATEWAY}", assertions.HEADER: assertions.mint(KEY, user, "POST", path)}


def _shown(engine, version: str = "1.0.0") -> dict[str, str]:
    record = engine.store.get_version("cem-qoe", version)
    return {"version": record.version, "sha256": record.package["sha256"]}


def _since(engine, before: int) -> list[dict]:
    return engine.audit.read(limit=2000)[before:]


def test_a_reviewer_approves_the_version_and_package_shown_from_the_studio(engine):
    answer = _client().post(APPROVE, headers=_superset("lead.reviewer", APPROVE),
                            json={**_shown(engine), "comment": "the numbers match"})
    assert answer.status_code == 200, answer.text
    record = engine.store.get_version("cem-qoe", "1.0.0")
    assert record.status == "UAT"
    approval = record.approvals[-1]
    assert (approval.by, approval.version, approval.sha256, approval.channel, approval.self_approval) == (
        "lead.reviewer", "1.0.0", _shown(engine)["sha256"], "superset", False)
    [approved] = [r for r in engine.audit.read(limit=2000) if r["action"] == "approval:UAT"]
    assert approved["channel"] == "superset" and approved["detail"]["self_approval"] is False
    assert approved["deployment"]["sha256"] == _shown(engine)["sha256"]


def test_a_stale_sha256_is_refused_with_409_and_nothing_is_decided(engine):
    before = len(engine.audit.read(limit=2000))
    answer = _client().post(APPROVE, headers=_cli("lead.reviewer"),
                            json={"version": "1.0.0", "sha256": "0" * 64, "comment": "looks fine"})
    assert answer.status_code == 409, answer.text
    assert "not the package that was shown" in answer.json()["error"]
    assert engine.store.get_version("cem-qoe", "1.0.0").status == "READY_FOR_REVIEW"
    refused = [r for r in _since(engine, before) if r["outcome"] == "refused"]
    assert [(r["action"], r["user"], r["channel"]) for r in refused] == [("promotion:UAT", "lead.reviewer", "cli")]


def test_an_older_version_is_refused_with_409(engine):
    shown = _shown(engine)
    engine.store.save_version(_version(engine.lifecycle, "1.1.0", b"PK version two"))
    answer = _client().post(APPROVE, headers=_cli("lead.reviewer"), json={**shown, "comment": "v1 was fine"})
    assert answer.status_code == 409, answer.text
    assert "superseded by 1.1.0" in answer.json()["error"]
    assert engine.store.get_version("cem-qoe", "1.1.0").status == "READY_FOR_REVIEW"
    # the latest version, named with its own package, is what may be approved
    answer = _client().post(APPROVE, headers=_cli("lead.reviewer"), json={**_shown(engine, "1.1.0")})
    assert answer.status_code == 200, answer.text


def test_a_malformed_decision_is_a_422_before_anything_is_looked_at(engine):
    for body in ({"version": "1.0.0"}, {"sha256": "a" * 64}, {"version": "1.0.0", "sha256": "not-a-checksum"}):
        assert _client().post(APPROVE, headers=_cli("lead.reviewer"), json=body).status_code == 422


def _a_team_of_one(registry) -> None:
    """dev.user, who asks for dashboards, also holds the reviewer's role — the kit's team of one."""
    registry.rbac.users["dev.user"] = UserDef(type="human", tenant="default", roles=["bi_developer", "bi_reviewer"])


def test_the_requester_does_not_approve_their_own_dashboard_by_default(engine, registry):
    assert registry.policies["approval"]["allow_self_approval"] is False
    # as rbac.yaml has it, dev.user may not approve anything
    assert _client().post(APPROVE, headers=_cli("dev.user"), json=_shown(engine)).status_code == 403
    _a_team_of_one(registry)
    before = len(engine.audit.read(limit=2000))
    answer = _client().post(APPROVE, headers=_superset("dev.user", APPROVE), json=_shown(engine))
    assert answer.status_code == 403, answer.text
    assert answer.json()["code"] == "self_approval"
    refused = [r for r in _since(engine, before) if r["outcome"] == "refused"]
    assert [(r["user"], r["channel"], r["detail"]["code"]) for r in refused] == [
        ("dev.user", "superset", "self_approval")]
    assert engine.store.get_version("cem-qoe", "1.0.0").status == "READY_FOR_REVIEW"


def test_with_self_approval_allowed_it_succeeds_and_is_recorded_as_one(engine, registry):
    _a_team_of_one(registry)
    registry.policies["approval"]["allow_self_approval"] = True
    answer = _client().post(APPROVE, headers=_superset("dev.user", APPROVE), json=_shown(engine))
    assert answer.status_code == 200, answer.text
    record = engine.store.get_version("cem-qoe", "1.0.0")
    assert record.status == "UAT"
    assert record.approvals[-1].self_approval is True and record.approvals[-1].by == "dev.user"
    [approved] = [r for r in engine.audit.read(limit=2000) if r["action"] == "approval:UAT"]
    assert approved["detail"]["self_approval"] is True


def test_the_draft_s_owner_is_a_requester_too(engine, registry):
    project = engine.store.get_project("cem-qoe")
    project["draft"] = {"spec": SPEC, "saved_at": "2026-10-25T00:00:00Z", "saved_by": "lead.reviewer"}
    engine.store.save_project("cem-qoe", project, "2026-10-25T00:00:01Z")
    answer = _client().post(APPROVE, headers=_cli("lead.reviewer"), json=_shown(engine))
    assert answer.status_code == 403 and answer.json()["code"] == "self_approval"


def test_two_approvals_at_once_give_one_approval_and_one_409(engine):
    """The second is refused while the first holds the project's lock — and, coming after, is refused as a
    decision already taken: never applied twice, never read as a bigger one."""
    slow = engine.lifecycle.drift

    def drift(record):
        time.sleep(0.5)
        return slow(record)

    engine.lifecycle.drift = drift
    shown, answers = _shown(engine), []

    def approve() -> None:
        answers.append(_client().post(APPROVE, headers=_superset("lead.reviewer", APPROVE), json=shown))

    threads = [threading.Thread(target=approve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(a.status_code for a in answers) == [200, 409], [a.text for a in answers]
    record = engine.store.get_version("cem-qoe", "1.0.0")
    assert [a.decision for a in record.approvals] == ["approved"]
    # after it, the same decision again is a 409 too: the version is no longer in review
    assert _client().post(APPROVE, headers=_superset("lead.reviewer", APPROVE), json=shown).status_code == 409


def test_an_approval_waits_for_nothing_while_another_change_holds_the_project(engine):
    main.PROJECT_LOCKS.take("cem-qoe", "a generation")
    try:
        answer = _client().post(APPROVE, headers=_cli("lead.reviewer"), json=_shown(engine))
    finally:
        main.PROJECT_LOCKS.release("cem-qoe")
    assert answer.status_code == 409 and "busy" in answer.json()["detail"]
    assert engine.store.get_version("cem-qoe", "1.0.0").status == "READY_FOR_REVIEW"


def test_requesting_changes_is_bound_and_needs_a_comment(engine):
    assert _client().post(REJECT, headers=_superset("lead.reviewer", REJECT),
                          json={**_shown(engine), "comment": ""}).status_code == 409
    stale = _client().post(REJECT, headers=_superset("lead.reviewer", REJECT),
                           json={"version": "1.0.0", "sha256": "1" * 64, "comment": "the map is wrong"})
    assert stale.status_code == 409
    answer = _client().post(REJECT, headers=_superset("lead.reviewer", REJECT),
                            json={**_shown(engine), "comment": "the map is wrong"})
    assert answer.status_code == 200, answer.text
    record = engine.store.get_version("cem-qoe", "1.0.0")
    assert record.status == "DRAFT"
    assert (record.approvals[-1].decision, record.approvals[-1].sha256) == ("rejected", _shown(engine)["sha256"])
    refusals = [r for r in engine.audit.read(limit=2000) if r["outcome"] == "refused"]
    assert len(refusals) == 2 and {r["channel"] for r in refusals} == {"superset"}


def test_from_the_studio_a_version_in_uat_is_not_taken_on_to_prod(engine):
    record = engine.store.get_version("cem-qoe", "1.0.0")
    record.move("UAT", by="system")
    engine.store.save_version(record)
    # from the Studio, approving a version already approved is a decision already taken
    answer = _client().post(APPROVE, headers=_superset("release.manager", APPROVE), json=_shown(engine))
    assert answer.status_code == 409, answer.text
    assert engine.store.get_version("cem-qoe", "1.0.0").status == "UAT"
