"""Who a call through Superset is for: the signed assertion, and nothing else (ADR 0027, S2).

Superset's token says the caller is Superset. Until ADR 0027 the person was the `X-SharpSight-User` header
beside it, so anything holding the token could act as anyone. Now the extension signs, per person and per
call, `X-SharpSight-Assertion: v1.<payload>.<mac>` (aibi/identity.py), and the engine believes that alone: the
header is ignored, and a call without a valid assertion is a 401 on the record. The command line keeps its
header — it is the break-glass path — and every call it makes is on the record as `channel=cli`.

The service these tests give `aibi.main` is a stand-in holding what the Studio's read touches, and a real
audit trail.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aibi import identity as assertions
from aibi import main
from aibi.audit import AuditLog
from aibi.copilot import Copilot
from aibi.store import Store

KEY = "k" * 48
CLI, GATEWAY = "cli-token-0123456789", "gateway-token-0123456789"
STUDIO = "/projects/cem-qoe/studio"
SPEC = {"dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
        "components": [{"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score",
                        "dataset": "cem.qoe_daily"}]}


@pytest.fixture()
def engine(registry, policy, dashboards, tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.save_project("cem-qoe", {"project_id": "cem-qoe", "title": "CEM QoE", "tenant": "default",
                                   "created_by": "dev.user", "spec": SPEC, "engine": {}}, "2026-10-25T00:00:00Z")
    stand_in = SimpleNamespace(
        settings=SimpleNamespace(api_token=CLI, superset_gateway_token=GATEWAY, assertion_key=KEY),
        registry=registry, policy=policy, store=store, audit=AuditLog(tmp_path / "audit"),
        tools=SimpleNamespace(dashboards=dashboards), copilot=Copilot(registry, policy, dashboards),
        pictures=SimpleNamespace(taken=lambda project_id: None))
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


def _client() -> TestClient:
    return TestClient(main.app, raise_server_exceptions=False)


def _through_superset(assertion: str | None, **more: str) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {GATEWAY}", **more}
    if assertion is not None:
        headers[assertions.HEADER] = assertion
    return headers


def _records(engine, since: int) -> list[dict]:
    return engine.audit.read(limit=2000)[since:]


def test_the_gateway_with_a_valid_assertion_acts_as_the_person_it_proves(engine):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(STUDIO, headers=_through_superset(assertions.mint(KEY, "dev.user", "GET", STUDIO)))
    assert answer.status_code == 200, answer.text
    assert answer.json()["project"]["may_edit"] is True                 # dev.user generates; a reviewer does not
    read = [r for r in _records(engine, before) if r["action"] == "read:studio"]
    assert [(r["user"], r["channel"], r["route"]) for r in read] == [("dev.user", "superset", f"GET {STUDIO}")]


def test_the_user_header_beside_a_valid_assertion_is_ignored(engine):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(STUDIO, headers=_through_superset(assertions.mint(KEY, "dev.user", "GET", STUDIO),
                                                             **{"X-SharpSight-User": "lead.reviewer"}))
    assert answer.status_code == 200, answer.text
    assert answer.json()["project"]["may_edit"] is True                 # still dev.user: lead.reviewer may not edit
    assert {r["user"] for r in _records(engine, before)} == {"dev.user"}


@pytest.mark.parametrize("why,assertion", [
    ("none", None),
    ("expired", lambda: assertions.mint(KEY, "dev.user", "GET", STUDIO, ts=int(time.time()) - 70)),
    ("another route", lambda: assertions.mint(KEY, "dev.user", "GET", "/projects")),
    ("another method", lambda: assertions.mint(KEY, "dev.user", "POST", STUDIO)),
    ("a bad MAC", lambda: assertions.mint("not-the-key" * 4, "dev.user", "GET", STUDIO)),
    ("not even the format", lambda: "dev.user"),
])
def test_without_a_valid_assertion_superset_s_token_is_a_401_on_the_record(engine, why, assertion):
    before = len(engine.audit.read(limit=2000))
    made = assertion() if callable(assertion) else assertion
    answer = _client().get(STUDIO, headers=_through_superset(made, **{"X-SharpSight-User": "dev.user"}))
    assert answer.status_code == 401, (why, answer.text)
    records = _records(engine, before)
    assert len(records) == 1, (why, records)
    refused = records[0]
    assert (refused["action"], refused["outcome"], refused["channel"]) == ("access:refused", "refused", "superset")
    assert refused["route"] == f"GET {STUDIO}" and refused["detail"]["status"] == 401
    assert refused["detail"]["reason"]
    # nobody was believed: the record's user is not the one the header or the payload claimed
    assert refused["user"] == "anonymous"
    assert engine.audit.verify()["ok"]


def test_a_forged_assertion_s_claimed_user_is_on_the_record_as_claimed_only(engine):
    before = len(engine.audit.read(limit=2000))
    forged = assertions.mint("guessed-key" * 4, "lead.reviewer", "GET", STUDIO)
    assert _client().get(STUDIO, headers=_through_superset(forged)).status_code == 401
    [refused] = _records(engine, before)
    assert refused["user"] == "anonymous" and refused["detail"]["claimed_user"] == "lead.reviewer"


def test_only_the_user_header_through_superset_is_a_401(engine):
    """The live probe of ADR 0027's acceptance: Superset's token and `X-SharpSight-User: admin`, nothing else."""
    answer = _client().get("/projects", headers=_through_superset(None, **{"X-SharpSight-User": "admin"}))
    assert answer.status_code == 401


def test_with_no_key_configured_no_assertion_is_believed(engine):
    engine.settings.assertion_key = ""
    answer = _client().get(STUDIO, headers=_through_superset(assertions.mint("", "dev.user", "GET", STUDIO)))
    assert answer.status_code == 401
    assert "AIBI_ASSERTION_KEY" in answer.json()["detail"]


def test_the_command_line_names_its_user_and_every_call_is_on_the_record_as_cli(engine):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(STUDIO, headers={"Authorization": f"Bearer {CLI}", "X-SharpSight-User": "dev.user"})
    assert answer.status_code == 200, answer.text
    records = _records(engine, before)
    assert [r["action"] for r in records] == ["cli:call", "read:studio"]
    # the channel reaches the record the route writes, not only the one the door writes
    assert {(r["user"], r["channel"], r["route"]) for r in records} == {("dev.user", "cli", f"GET {STUDIO}")}


def test_an_unknown_user_on_the_command_line_is_a_403_on_the_record(engine):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(STUDIO, headers={"Authorization": f"Bearer {CLI}", "X-SharpSight-User": "mallory"})
    assert answer.status_code == 403
    [refused] = _records(engine, before)
    assert (refused["user"], refused["channel"], refused["detail"]["code"]) == ("mallory", "cli", "unknown_user")


def test_no_token_is_a_401_on_the_record(engine):
    before = len(engine.audit.read(limit=2000))
    assert _client().get(STUDIO).status_code == 401
    [refused] = _records(engine, before)
    assert refused["outcome"] == "refused" and refused["detail"]["status"] == 401


# ── the format itself: the contract with the extension's backend ──────────────────────────────────────────
def test_the_assertion_is_v1_payload_mac_over_the_payload_as_sent():
    made = assertions.mint(KEY, "dev.user", "get", "/projects", ts=1_800_000_000)
    version, payload, mac = made.split(".")
    assert version == "v1" and "=" not in payload + mac
    body = json.loads(assertions._unb64(payload))
    assert body == {"u": "dev.user", "ts": 1_800_000_000, "m": "GET", "p": "/projects"}
    import hashlib
    import hmac
    assert assertions._unb64(mac) == hmac.new(KEY.encode(), payload.encode(), hashlib.sha256).digest()
    assert assertions.verify(made, KEY, "GET", "/projects", now=1_800_000_000) == "dev.user"


def test_it_is_good_for_sixty_seconds_with_five_of_skew_either_way():
    made = assertions.mint(KEY, "dev.user", "GET", "/projects", ts=1_000)
    for now in (1_000 - 5, 1_000, 1_000 + 65):
        assert assertions.verify(made, KEY, "GET", "/projects", now=now) == "dev.user"
    for now in (1_000 - 6, 1_000 + 66):
        with pytest.raises(assertions.AssertionInvalid):
            assertions.verify(made, KEY, "GET", "/projects", now=now)


def test_a_padded_segment_is_read_too():
    made = assertions.mint(KEY, "lead.reviewer", "POST", "/projects/x/approve", ts=1_000)
    version, payload, mac = made.split(".")
    padded = ".".join((version, payload, mac + "=" * (-len(mac) % 4)))
    assert assertions.verify(padded, KEY, "POST", "/projects/x/approve", now=1_000) == "lead.reviewer"
