"""Who may ask the engine what, by which token — and how a decision taken in Superset is held to a person.

Superset holds two tokens (ADR 0011, ADR 0026). The gateway token reaches what a developer DOES and never a
decision; the decision token reaches approve, send back and publish, and nothing else, not even a save. A
decision from Superset is then held to the account Superset named (pinned), to that person's password where
it reaches the audience (a fresh sign-in, five failures in fifteen minutes and the next is refused), and to
one run at a time. Every attempt is on the record, with the channel, the version and the package, and never
with the password.

These go through the API itself, as ASGI, because the token check, the channel and the refusals on record
are the API's. The engine's image carries no HTTP client for tests (httpx), so `_Client` speaks ASGI to the
app directly. The service is a stand-in: no Superset, no git, no BI engine.
"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from aibi import main
from aibi.audit import AuditLog
from aibi.copilot import Copilot
from aibi.dashboard_agent import DashboardAgent
from aibi.models import Approval, DashboardSpec, ProjectVersion
from aibi.stepup import StepUp
from aibi.store import Store

CLI, GATEWAY, DECISION = "cli-token-0123456789", "gateway-token-0123456789", "decision-token-0123456789"
PASSWORD = "the-reviewers-own-password"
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
SHA = "ab" * 32


def _version(status: str = "READY_FOR_REVIEW", approvals: tuple[Approval, ...] = ()) -> ProjectVersion:
    return ProjectVersion(project_id="cem-qoe", version="1.0.0", status=status, created_by="dev.user",
                          request_id="req", validation={"passed": True}, approvals=list(approvals),
                          dataset_versions={"cem.qoe_daily": "1.0"}, metric_versions={"cem.qoe_score": "1.0"},
                          package={"file": "cem-qoe-1.0.0.ssbi", "sha256": SHA})


class Lifecycle:
    """The lifecycle's decision calls, recorded. `hold` keeps a publication running until it is set."""

    def __init__(self, store: Store):
        self.store = store
        self.calls: list[dict] = []
        self.hold = threading.Event()
        self.hold.set()

    def promote(self, identity, project_id, target, comment, confirm, request_id, **named):
        self.calls.append({"act": "promote", "user": identity.user, "target": target, **named})
        record = self.store.latest_version(project_id)
        record.move("UAT" if target == "UAT" else "APPROVED_FOR_PROD", by=identity.user)
        self.store.save_version(record)
        return record

    def reject(self, identity, project_id, comment, request_id, **named):
        self.calls.append({"act": "reject", "user": identity.user, "comment": comment, **named})
        record = self.store.latest_version(project_id)
        record.move("DRAFT", by=identity.user, note=comment)
        self.store.save_version(record)
        return record

    def publish(self, identity, project_id, version, sha256, target="PROD", **named):
        self.calls.append({"act": "publish", "user": identity.user, "version": version, "sha256": sha256, **named})
        self.hold.wait(10)
        record = self.store.latest_version(project_id)
        record.move("PROD", by="system")
        self.store.save_version(record)
        return record

    def drift(self, record):
        return None

    def specification_at(self, project_id, version):
        return DashboardSpec(**SPEC)


@pytest.fixture()
def service(registry, policy, semantic, tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.save_project("cem-qoe", json.loads(json.dumps(PROJECT)), "2026-10-24T00:00:00Z")
    store.save_version(_version())
    dashboards = DashboardAgent(registry, policy, semantic)
    pinned = {("lead.reviewer", "sharpsight_bi_reviewer"), ("release.manager", "sharpsight_bi_release_manager")}
    passwords = {"lead.reviewer": PASSWORD, "release.manager": PASSWORD}
    stand_in = SimpleNamespace(
        settings=SimpleNamespace(api_token=CLI, superset_gateway_token=GATEWAY, superset_decision_token=DECISION),
        registry=registry, policy=policy, store=store,
        audit=AuditLog(tmp_path / "audit", [CLI, GATEWAY, DECISION]),
        tools=SimpleNamespace(dashboards=dashboards, semantic=semantic),
        copilot=Copilot(registry, policy, dashboards), lifecycle=Lifecycle(store),
        pictures=SimpleNamespace(taken=lambda project_id: None),
        people=SimpleNamespace(why_not_pinned=lambda user, role: None if (user, role) in pinned
                               else f"{user} does not hold {role} in the BI engine"),
        stepup=StepUp(lambda user, password: passwords.get(user) == password),
        preferences=main.Preferences(tmp_path / "preferences.json"),
        busy=threading.Lock(), parser=SimpleNamespace(name="deterministic"), targets={},
        deployer=SimpleNamespace(refusal=lambda record, target, gate: None))
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


class _Answer:
    def __init__(self, status: int, body: bytes):
        self.status_code, self.text = status, body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


class _Client:
    """One request at a time, straight into the ASGI app: the middleware, the routes, the handlers."""

    def __init__(self, app):
        self.app = app

    def request(self, method: str, path: str, json: dict | None = None, headers: dict | None = None) -> _Answer:
        body = b"" if json is None else _dumps(json).encode()
        raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        if json is not None:
            raw.append((b"content-type", b"application/json"))
        raw.append((b"content-length", str(len(body)).encode()))
        where, _, query = path.partition("?")
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
                 "scheme": "http", "path": where, "raw_path": where.encode(), "query_string": query.encode(),
                 "root_path": "", "headers": raw, "client": ("test", 1), "server": ("test", 80)}
        messages: list[dict] = []
        given = False

        async def receive():
            nonlocal given
            if not given:
                given = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        asyncio.run(self.app(scope, receive, send))
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        return _Answer(status, b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body"))

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def put(self, path, **kw):
        return self.request("PUT", path, **kw)


_dumps = json.dumps


@pytest.fixture()
def client(service):
    return _Client(main.app)


def _as(token: str, user: str) -> dict:
    return {"Authorization": f"Bearer {token}", "X-SharpSight-User": user}


APPROVE = "/projects/cem-qoe/versions/1.0.0/decisions/approve"
REJECT = "/projects/cem-qoe/versions/1.0.0/decisions/reject"
PUBLISH = "/projects/cem-qoe/versions/1.0.0/publish"


def _trail(service) -> list[dict]:
    return service.audit.read(limit=1000)


# ── which token reaches what ────────────────────────────────────────────────────────────────────────────────
def test_the_gateway_token_reaches_no_decision(client, service):
    for path, body in ((APPROVE, {"target": "UAT", "sha256": SHA}), (REJECT, {"sha256": SHA, "comment": "no"}),
                       (PUBLISH, {"target": "PROD", "sha256": SHA, "step_up": PASSWORD})):
        answer = client.post(path, json=body, headers=_as(GATEWAY, "lead.reviewer"))
        assert answer.status_code == 403, (path, answer.text)
        assert "decision token" in answer.json()["detail"]
    assert service.lifecycle.calls == []
    refused = [r for r in _trail(service) if r["outcome"] == "refused"]
    assert len(refused) == 3 and {r["channel"] for r in refused} == {"Superset"}
    assert {r["detail"]["route"].split(" ")[1] for r in refused} == {r for _, r in main.SUPERSET_DECIDE}


def _acting_routes():
    """Every route that asks who is calling, with its placeholders filled in."""
    def asks_who(dependant) -> bool:
        return any(d.call in (main.caller, main.reader, main.factory) or asks_who(d) for d in dependant.dependencies)
    for route in main.app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None or not asks_who(dependant):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            path = (route.path.replace("{project_id}", "cem-qoe").replace("{version}", "1.0.0")
                    .replace("{kind}", "metric").replace("{id}", "cem.qoe_score"))
            yield method, route.path, path.replace("{", "").replace("}", "")


def test_the_decision_token_reaches_the_three_decisions_and_nothing_else(client, service):
    tried = 0
    for method, route, path in _acting_routes():
        if (method, route) in main.SUPERSET_DECIDE:
            continue
        answer = client.request(method, path, json={}, headers=_as(DECISION, "lead.reviewer"))
        assert answer.status_code == 403, (method, route, answer.status_code, answer.text[:200])
        assert "decision token" in answer.json()["detail"]
        tried += 1
    assert tried > 40, "every other route is tried"
    # a save, in particular: the decision token edits nothing
    saved = client.put("/projects/cem-qoe/draft", json={"spec": SPEC, "token": "none"},
                       headers=_as(DECISION, "dev.user"))
    assert saved.status_code == 403 and "draft" not in service.store.get_project("cem-qoe")
    assert main.SUPERSET_DECIDE.isdisjoint(main.SUPERSET_MAY)
    assert ("POST", "/projects/{project_id}/versions/{version}/deploy") not in main.SUPERSET_MAY


def test_a_body_naming_a_user_is_not_who_decides(client, service):
    """The person is the one Superset signed in — the header its backend writes from g.user. A field in the
    body that names someone else is not read."""
    answer = client.post(APPROVE, json={"target": "UAT", "sha256": SHA, "user": "release.manager",
                                        "by": "release.manager", "comment": "looks right"},
                         headers=_as(DECISION, "lead.reviewer"))
    assert answer.status_code == 200, answer.text
    assert service.lifecycle.calls[0]["user"] == "lead.reviewer"
    assert service.lifecycle.calls[0]["channel"] == "Superset" and service.lifecycle.calls[0]["sha256"] == SHA
    assert answer.json()["status"] == "UAT" and answer.json()["step"] == "Live · UAT"


# ── what a decision from Superset is held to ────────────────────────────────────────────────────────────────
def test_a_stale_version_or_package_is_refused_and_recorded(client, service):
    stale = client.post(APPROVE, json={"target": "UAT", "sha256": "cd" * 32}, headers=_as(DECISION, "lead.reviewer"))
    assert stale.status_code == 409 and "changed since you opened it" in stale.json()["detail"]
    missing = client.post(APPROVE, json={"target": "UAT"}, headers=_as(DECISION, "lead.reviewer"))
    assert missing.status_code == 409
    newer = _version()
    newer.version = "1.1.0"
    service.store.save_version(newer)
    old = client.post(APPROVE, json={"target": "UAT", "sha256": SHA}, headers=_as(DECISION, "lead.reviewer"))
    assert old.status_code == 409 and "superseded by 1.1.0" in old.json()["detail"]
    assert service.lifecycle.calls == []
    refused = [r for r in _trail(service) if r["action"] == "approval:UAT"]
    assert [r["outcome"] for r in refused] == ["refused"] * 3 and refused[0]["version"] == "1.0.0"


def test_an_account_the_engine_did_not_pin_is_refused(client, service):
    service.people.why_not_pinned = lambda user, role: f"{user}'s account is not the one its roles were granted to"
    answer = client.post(APPROVE, json={"target": "UAT", "sha256": SHA}, headers=_as(DECISION, "lead.reviewer"))
    assert answer.status_code == 403 and "not the one its roles were granted to" in answer.json()["error"]
    assert service.lifecycle.calls == []
    record = _trail(service)[-1]
    assert record["outcome"] == "refused" and record["detail"]["code"] == "not_pinned"


def test_the_requester_cannot_approve_even_from_superset(client, service):
    answer = client.post(APPROVE, json={"target": "UAT", "sha256": SHA}, headers=_as(DECISION, "dev.user"))
    assert answer.status_code == 403 and "submitted version 1.0.0" in answer.json()["error"]
    assert service.lifecycle.calls == []


def test_a_wrong_password_is_refused_recorded_without_it_and_the_sixth_is_locked_out(client, service):
    service.store.save_version(_version("UAT", approvals=(Approval(target="UAT", decision="approved",
                                                                   by="lead.reviewer"),)))
    body = {"target": "PROD", "sha256": SHA, "confirm": True, "comment": "checked in UAT", "step_up": "guess"}
    for attempt in range(5):
        answer = client.post(APPROVE, json=body, headers=_as(DECISION, "lead.reviewer"))
        assert answer.status_code == 401, (attempt, answer.text)
    sixth = client.post(APPROVE, json=body, headers=_as(DECISION, "lead.reviewer"))
    assert sixth.status_code == 429 and "Nothing was decided" in sixth.json()["detail"]
    # locked: even the right password waits now
    right = client.post(APPROVE, json={**body, "step_up": PASSWORD}, headers=_as(DECISION, "lead.reviewer"))
    assert right.status_code == 429
    assert service.lifecycle.calls == []
    refused = [r for r in _trail(service) if r["action"] == "approval:PROD"]
    assert [r["detail"]["step_up"] for r in refused] == ["failed"] * 5 + ["locked"] * 2
    trail = (service.audit.path).read_text(encoding="utf-8")
    assert "guess" not in trail and PASSWORD not in trail


def test_the_right_password_approves_for_prod(client, service):
    service.store.save_version(_version("UAT", approvals=(Approval(target="UAT", decision="approved",
                                                                   by="lead.reviewer"),)))
    answer = client.post(APPROVE, json={"target": "PROD", "sha256": SHA, "confirm": True,
                                        "comment": "checked in UAT", "step_up": PASSWORD},
                         headers=_as(DECISION, "lead.reviewer"))
    assert answer.status_code == 200, answer.text
    assert service.lifecycle.calls[0]["step_up"] == "passed" and answer.json()["status"] == "APPROVED_FOR_PROD"
    # what the lifecycle is told is that the step-up passed, never the password itself
    assert PASSWORD not in json.dumps(service.lifecycle.calls)


def test_a_send_back_needs_a_comment_and_says_who(client, service):
    empty = client.post(REJECT, json={"sha256": SHA, "comment": " "}, headers=_as(DECISION, "lead.reviewer"))
    assert empty.status_code == 409 and "comment" in empty.json()["error"]
    sent = client.post(REJECT, json={"sha256": SHA, "comment": "the map reads a dev table"},
                       headers=_as(DECISION, "lead.reviewer"))
    assert sent.status_code == 200 and sent.json()["step"] == "Draft"
    assert service.lifecycle.calls[0]["user"] == "lead.reviewer"


# ── publishing: a run, one at a time ────────────────────────────────────────────────────────────────────────
def test_two_publications_at_once_give_one_run_and_one_conflict(client, service):
    service.store.save_version(_version("APPROVED_FOR_PROD", approvals=(
        Approval(target="UAT", decision="approved", by="lead.reviewer"),
        Approval(target="PROD", decision="approved", by="lead.reviewer"))))
    service.lifecycle.hold.clear()                     # the first publication runs until it is let go
    body = {"target": "PROD", "sha256": SHA, "step_up": PASSWORD}
    first = client.post(PUBLISH, json=body, headers=_as(DECISION, "release.manager"))
    second = client.post(PUBLISH, json=body, headers=_as(DECISION, "release.manager"))
    service.lifecycle.hold.set()
    assert first.status_code == 202 and first.json()["run_id"], first.text
    assert second.status_code == 409 and "one at a time" in second.json()["detail"]
    worker = next((t for t in threading.enumerate() if t.name == f"run-{first.json()['run_id']}"), None)
    if worker is not None:
        worker.join(timeout=10)
    run = client.get(f"/runs/{first.json()['run_id']}", headers=_as(GATEWAY, "release.manager")).json()
    assert run["status"] == "succeeded" and run["quality_gate"] == "PROD"
    assert service.lifecycle.calls[0]["channel"] == "Superset" and service.lifecycle.calls[0]["sha256"] == SHA
    both = [r for r in _trail(service) if r["action"] == "publish:PROD"]
    assert [r["outcome"] for r in both] == ["accepted", "refused"]
    assert {r["channel"] for r in both} == {"Superset"} and {r["sha256"] for r in both} == {SHA}


def test_the_reviewer_who_approved_for_prod_does_not_publish(client, service):
    service.store.save_version(_version("APPROVED_FOR_PROD", approvals=(
        Approval(target="PROD", decision="approved", by="lead.reviewer"),)))
    answer = client.post(PUBLISH, json={"target": "PROD", "sha256": SHA, "step_up": PASSWORD},
                         headers=_as(DECISION, "lead.reviewer"))
    assert answer.status_code == 403 and "bi.publish" in answer.json()["error"]


# ── the command line, and what reading needs ───────────────────────────────────────────────────────────────
def test_deploying_needs_bi_publish_and_a_refusal_says_which_way_it_came(client, service):
    answer = client.post("/projects/cem-qoe/versions/1.0.0/deploy", json={"target": "run", "gate": "UAT"},
                         headers=_as(CLI, "dev.user"))
    assert answer.status_code == 403 and "bi.publish" in answer.json()["error"]
    record = _trail(service)[-1]
    assert record["action"] == "deployment:run" and record["outcome"] == "refused"
    assert record["channel"] == "command line" and record["version"] == "1.0.0"
    manager = client.post("/projects/cem-qoe/versions/1.0.0/deploy", json={"target": "run", "gate": "UAT"},
                          headers=_as(CLI, "release.manager"))
    # past the capability: refused for having no such target, not for bi.generate
    assert manager.status_code == 409 and "no deployment target" in manager.json()["error"]


def test_someone_who_only_reads_dashboards_is_not_shown_review_material(client, service):
    for path in ("/projects/cem-qoe/studio", "/projects/cem-qoe/report"):
        answer = client.get(path, headers=_as(GATEWAY, "cem.analyst"))
        assert answer.status_code == 403 and "Data models page" in answer.json()["error"], path
    assert client.get("/projects/cem-qoe/studio", headers=_as(GATEWAY, "lead.reviewer")).status_code == 200


def test_the_mode_is_kept_by_the_engine_through_superset_s_token(client, service):
    put = client.put("/me/preferences", json={"studio_mode": "engineer"}, headers=_as(GATEWAY, "dev.user"))
    assert put.status_code == 200 and put.json()["studio_mode"] == "engineer"
    assert client.get("/me/preferences", headers=_as(GATEWAY, "dev.user")).json()["studio_mode"] == "engineer"
    assert client.put("/me/preferences", json={"studio_mode": "admin"},
                      headers=_as(GATEWAY, "dev.user")).status_code == 422


def test_the_registry_is_reloaded_from_the_command_line_only(client, service):
    answer = client.post("/registry/reload", headers=_as(GATEWAY, "release.manager"))
    assert answer.status_code == 403
    assert client.post("/registry/reload", headers=_as(CLI, "dev.user")).status_code == 403    # access.manage


# ── the step-up's counter ───────────────────────────────────────────────────────────────────────────────────
def test_five_failures_lock_for_fifteen_minutes_and_no_longer():
    from aibi.stepup import StepUpError
    now = [0.0]
    step = StepUp(lambda user, password: password == PASSWORD, clock=lambda: now[0])
    for _ in range(5):
        with pytest.raises(StepUpError) as wrong:
            step.check("lead.reviewer", "guess")
        assert wrong.value.status == 401
    with pytest.raises(StepUpError) as locked:
        step.check("lead.reviewer", PASSWORD)
    assert locked.value.status == 429
    # another person is not locked by someone else's guesses
    step.check("release.manager", PASSWORD)
    now[0] += 15 * 60 + 1
    step.check("lead.reviewer", PASSWORD)
    assert step.failures("lead.reviewer") == 0


def test_a_superset_that_cannot_answer_is_not_counted_as_a_wrong_password():
    from aibi.stepup import StepUpError
    from aibi.superset_adapter import SupersetError

    def down(user, password):
        raise SupersetError("connection refused")
    step = StepUp(down)
    for _ in range(7):
        with pytest.raises(StepUpError) as unavailable:
            step.check("lead.reviewer", PASSWORD)
        assert unavailable.value.status == 502
    assert step.failures("lead.reviewer") == 0


# ── the registry read again, and the tiles not taken under a run ───────────────────────────────────────────
def test_a_registry_that_loads_is_swapped_in_and_one_that_does_not_is_not(client, service, registry_copy, tmp_path):
    service.settings.registry_dir = registry_copy
    service.settings.state_dir = tmp_path / "state"
    service.settings.dbt_prod_state_dir = tmp_path / "no-dbt"
    held = service.registry
    answer = client.post("/registry/reload", headers=_as(CLI, "release.manager"))
    assert answer.status_code == 200, answer.text
    assert answer.json()["after"]["metrics"] == len(held.metrics) and service.registry is held
    # a metric file that does not load: refused with the reason, and the registry in force is untouched
    broken = next((registry_copy / "metrics").glob("*.yaml"))
    broken.write_text("id: [this is not a metric\n", encoding="utf-8")
    before = dict(held.metrics)
    refused = client.post("/registry/reload", headers=_as(CLI, "release.manager"))
    assert refused.status_code == 422 and "not reloaded" in refused.json()["detail"]
    assert held.metrics == before
    assert [r["outcome"] for r in service.audit.read(action="registry:reload")] == ["ok", "refused"]


def test_no_tiles_are_taken_while_a_run_holds_the_engine(client, service):
    service.pictures.cut = lambda project_id, dashboard_id, charts: {"taken": True}
    assert service.busy.acquire(blocking=False)
    try:
        answer = client.post("/projects/cem-qoe/pictures", headers=_as(GATEWAY, "dev.user"))
    finally:
        service.busy.release()
    assert answer.status_code == 409 and "half made" in answer.json()["detail"]
    assert client.post("/projects/cem-qoe/pictures", headers=_as(GATEWAY, "dev.user")).json() == {"taken": True}
