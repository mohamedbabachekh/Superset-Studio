"""The re-audit's probes, as tests: what was cut from the service account's render reaches nobody it would show
more than Superset shows them, on any channel, and every refusal and every read is on the record (ADR 0027,
S1 and S7). And the routes nothing called are gone.

guest.user (no dataset) and east.analyst (three regions of sixteen) once downloaded a 418,398-byte package and a
134 KB screenshot showing all sixteen. A package, a version's screenshot and a tile now obey one rule — the
tile rule, `_sees_the_picture` — through Superset and on the command line alike.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aibi import identity as assertions
from aibi import main
from aibi.audit import AuditLog
from aibi.models import ProjectVersion
from aibi.store import Store

KEY = "k" * 48
CLI, GATEWAY = "cli-token-0123456789", "gateway-token-0123456789"
SPEC = {"dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
        "components": [{"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score",
                        "dataset": "cem.qoe_daily"}]}
PACKAGE = "/projects/cem-qoe/versions/1.0.0/package"
SCREENSHOT = "/projects/cem-qoe/versions/1.0.0/screenshot"
TILE = "/projects/cem-qoe/picture/kpi_1"


@pytest.fixture()
def engine(registry, policy, tmp_path: Path, monkeypatch):
    """A full-row project — every region, as the service account renders it — with a package, a screenshot
    committed in its version, and a tile."""
    store = Store(tmp_path / "control-plane.sqlite")
    store.save_project("cem-qoe", {"project_id": "cem-qoe", "title": "CEM QoE", "tenant": "default",
                                   "created_by": "dev.user", "spec": SPEC,
                                   "engine": {"dashboard": {"id": 7}, "datasets": {"cem.qoe_daily": 3},
                                              "charts": {"kpi_1": {"id": 11}}}}, "2026-10-25T00:00:00Z")
    package = tmp_path / "cem-qoe-1.0.0.ssbi"
    package.write_bytes(b"PK every region of sixteen")
    store.save_version(ProjectVersion(project_id="cem-qoe", version="1.0.0", created_by="dev.user", request_id="r",
                                      status="READY_FOR_REVIEW", validation={"passed": True},
                                      package={"file": package.name, "sha256": "a" * 64}))
    tile = tmp_path / "kpi_1.png"
    tile.write_bytes(b"\x89PNG every row")
    # the version's commit, tagged as the lifecycle tags it, with the screenshot visual QA took
    repo = tmp_path / "projects"
    (repo / "cem-qoe" / "documentation").mkdir(parents=True)
    (repo / "cem-qoe" / "documentation" / "dashboard-desktop.png").write_bytes(b"\x89PNG all sixteen regions")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "safe.directory=*"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "v1"], ["tag", "cem-qoe/v1.0.0"]):
        subprocess.run(git + command, cwd=repo, check=True, capture_output=True)
    stand_in = SimpleNamespace(
        settings=SimpleNamespace(api_token=CLI, superset_gateway_token=GATEWAY, assertion_key=KEY),
        registry=registry, policy=policy, store=store, audit=AuditLog(tmp_path / "audit"),
        git=SimpleNamespace(projects=SimpleNamespace(path=repo)),
        lifecycle=SimpleNamespace(package_path=lambda record: package),
        pictures=SimpleNamespace(tile=lambda project_id, slot: tile))
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


def _client() -> TestClient:
    return TestClient(main.app, raise_server_exceptions=False)


def _cli(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {CLI}", "X-SharpSight-User": user}


def _superset(user: str, method: str, path: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {GATEWAY}", assertions.HEADER: assertions.mint(KEY, user, method, path)}


def _since(engine, before: int) -> list[dict]:
    return engine.audit.read(limit=2000)[before:]


def test_the_package_is_not_something_superset_may_ask_for():
    assert ("GET", "/projects/{project_id}/versions/{version}/package") not in main.SUPERSET_MAY
    assert not main.superset_may("GET", "/projects/{project_id}/versions/{version}/package")


@pytest.mark.parametrize("user", ["east.analyst", "guest.user"])
@pytest.mark.parametrize("path", [PACKAGE, SCREENSHOT, TILE])
def test_someone_the_render_would_show_more_than_superset_does_is_refused_on_the_command_line(engine, user, path):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(path, headers=_cli(user))
    assert answer.status_code == 403, answer.text
    assert answer.json()["code"] == "picture_denied"
    refused = [r for r in _since(engine, before) if r["outcome"] == "refused"]
    assert [(r["user"], r["channel"], r["route"], r["detail"]["code"]) for r in refused] == [
        (user, "cli", f"GET {path}", "picture_denied")]
    assert not any(r["action"].startswith("read:") for r in _since(engine, before))


@pytest.mark.parametrize("user", ["east.analyst", "guest.user"])
@pytest.mark.parametrize("path", [PACKAGE, SCREENSHOT, TILE])
def test_and_through_superset_with_their_own_assertion(engine, user, path):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(path, headers=_superset(user, "GET", path))
    assert answer.status_code == 403, answer.text
    refused = _since(engine, before)
    assert len(refused) == 1 and refused[0]["outcome"] == "refused"
    assert (refused[0]["user"], refused[0]["channel"], refused[0]["route"]) == (user, "superset", f"GET {path}")


def test_the_package_through_superset_is_refused_even_to_someone_who_sees_every_row(engine):
    """Superset's token does not reach the package at all (S1): the review card names its sha256 instead."""
    before = len(engine.audit.read(limit=2000))
    assert _client().get(PACKAGE, headers=_superset("dev.user", "GET", PACKAGE)).status_code == 403
    [refused] = _since(engine, before)
    assert (refused["user"], refused["channel"], refused["detail"]["status"]) == ("dev.user", "superset", 403)


@pytest.mark.parametrize("path,what,body", [(PACKAGE, "read:package", b"PK every region of sixteen"),
                                            (SCREENSHOT, "read:screenshot", b"\x89PNG all sixteen regions"),
                                            (TILE, "read:tile", b"\x89PNG every row")])
def test_someone_who_sees_every_row_reads_them_and_each_read_is_on_the_record(engine, path, what, body):
    before = len(engine.audit.read(limit=2000))
    answer = _client().get(path, headers=_cli("dev.user"))
    assert answer.status_code == 200, answer.text
    assert answer.content == body
    read = [r for r in _since(engine, before) if r["action"] == what]
    assert [(r["user"], r["channel"], r["route"], r["project_id"]) for r in read] == [
        ("dev.user", "cli", f"GET {path}", "cem-qoe")]


def test_the_tile_through_superset_is_read_by_the_audience_and_on_the_record(engine):
    before = len(engine.audit.read(limit=2000))
    assert _client().get(TILE, headers=_superset("cem.analyst", "GET", TILE)).status_code == 200
    [read] = _since(engine, before)
    assert (read["action"], read["user"], read["channel"]) == ("read:tile", "cem.analyst", "superset")


def test_reading_the_audit_trail_is_on_it(engine):
    before = len(engine.audit.read(limit=2000))
    assert _client().get("/audit", headers=_cli("lead.reviewer")).status_code == 200
    assert [(r["action"], r["user"], r["channel"]) for r in _since(engine, before)] == [
        ("cli:call", "lead.reviewer", "cli"), ("read:audit", "lead.reviewer", "cli")]
    before = len(engine.audit.read(limit=2000))
    assert _client().get("/audit", headers=_cli("dev.user")).status_code == 403
    assert [(r["action"], r["outcome"]) for r in _since(engine, before)] == [
        ("cli:call", "ok"), ("access:refused", "refused")]
    assert engine.audit.verify()["ok"]


def test_a_route_superset_may_not_ask_is_a_403_on_the_record(engine):
    before = len(engine.audit.read(limit=2000))
    assert _client().get("/audit", headers=_superset("lead.reviewer", "GET", "/audit")).status_code == 403
    [refused] = _since(engine, before)
    assert (refused["user"], refused["channel"], refused["detail"]["status"]) == ("lead.reviewer", "superset", 403)


@pytest.mark.parametrize("method,path", [
    ("POST", "/projects/cem-qoe/restore"), ("GET", "/projects/cem-qoe/versions/1.0.0/spec"),
    ("GET", "/projects/cem-qoe/versions/1.0.0/validation"), ("GET", "/runs"), ("GET", "/dimensions/region"),
    ("GET", "/templates/executive"), ("GET", "/tools"), ("POST", "/tools/run_sql"),
])
def test_the_routes_nothing_called_are_gone(engine, method, path):
    assert _client().request(method, path, headers=_cli("release.manager"), json={}).status_code == 404
