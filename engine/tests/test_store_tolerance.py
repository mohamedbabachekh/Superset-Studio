"""What the store reads back: a record written by another version of the engine must not take the engine down.

One stored version carried a field this branch's model refused (`contributors`, written by a paused branch),
and because the models forbid unknown keys, `GET /projects` answered 500 — and the SQL Lab panel and the
records copy went down with it (ADR 0027). A STORED record is now read with what this engine does not know
dropped and named in the log; a broken project is left out of the list, logged and counted, and the others
are still listed. What the engine BUILDS is still checked strictly.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from aibi import main
from aibi.models import DashboardSpec, ProjectVersion, RunRecord
from aibi.planner import new_steps
from aibi.store import SCHEMA_VERSION, Store


def _ask(app, method: str, path: str, headers: dict | None = None) -> tuple[int, bytes]:
    """One request, in process, straight to the ASGI app: the engine's image carries no HTTP client library
    for Starlette's TestClient, and this needs none. The app's lifespan is not run, so no service starts."""
    import asyncio

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
             "client": ("test", 1), "server": ("test", 80)}
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")

SPEC = {"dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
        "components": [{"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"}]}


def _project(project_id: str) -> dict:
    return {"project_id": project_id, "title": project_id, "template": "executive", "tenant": "default",
            "created_by": "dev.user", "spec": {**SPEC, "dashboard": {**SPEC["dashboard"], "id": project_id}}}


def _version(project_id: str = "cem-qoe", version: str = "1.0.0", **more) -> dict:
    record = ProjectVersion(project_id=project_id, version=version, created_by="dev.user", request_id="r",
                            title="CEM QoE Overview")
    return {**json.loads(record.model_dump_json()), **more}


def _put_raw(store: Store, table: str, values: tuple) -> None:
    """Write a row as another engine would have: past this store's own save, which stamps and checks."""
    with sqlite3.connect(store.path) as db:
        db.execute(f"insert or replace into {table} values ({', '.join('?' for _ in values)})", values)


def test_a_version_with_fields_this_engine_does_not_know_is_read_and_the_keys_are_named(tmp_path, caplog):
    store = Store(tmp_path / "s.sqlite")
    body = _version(contributors=[{"user": "east.analyst"}], dbt_commit="abc123")
    _put_raw(store, "versions", ("cem-qoe", "1.0.0", json.dumps(body), body["created_at"]))
    with caplog.at_level(logging.WARNING, logger="aibi.store"):
        found = store.get_version("cem-qoe", "1.0.0")
        assert store.latest_version("cem-qoe").version == "1.0.0"
        assert [v.version for v in store.list_versions("cem-qoe")] == ["1.0.0"]
    assert found is not None and found.title == "CEM QoE Overview"
    warned = [r.getMessage() for r in caplog.records if r.name == "aibi.store"]
    # one warning, naming both keys — and not repeated on every read of the same record
    assert len(warned) == 1, warned
    assert "'contributors'" in warned[0] and "'dbt_commit'" in warned[0] and "ProjectVersion" in warned[0]


def test_a_key_unknown_inside_a_nested_record_is_dropped_too(tmp_path, caplog):
    store = Store(tmp_path / "s.sqlite")
    body = _version(history=[{"status": "READY_FOR_REVIEW", "by": "sharpsight-ai", "at": "2026-10-01T00:00:00+00:00",
                              "note": "", "decision_token": "x"}],
                    approvals=[{"target": "UAT", "decision": "approved", "by": "lead.reviewer",
                                "at": "2026-10-02T00:00:00+00:00", "step_up": True}])
    _put_raw(store, "versions", ("cem-qoe", "1.0.0", json.dumps(body), body["created_at"]))
    with caplog.at_level(logging.WARNING, logger="aibi.store"):
        found = store.get_version("cem-qoe", "1.0.0")
    assert found.history[0].status == "READY_FOR_REVIEW" and found.approvals[0].by == "lead.reviewer"
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "'decision_token'" in text and "'step_up'" in text


def test_a_record_of_the_older_shape_is_still_read_as_it_meant(tmp_path):
    """`state` and `review_status` are not fields any more; the version's own reader turns them into a gate,
    so they must reach it rather than be dropped as unknown."""
    store = Store(tmp_path / "s.sqlite")
    body = _version()
    body.pop("status")
    body.update(state="UAT", review_status="READY_FOR_REVIEW")
    _put_raw(store, "versions", ("cem-qoe", "1.0.0", json.dumps(body), body["created_at"]))
    assert store.get_version("cem-qoe", "1.0.0").status == "UAT"


def test_a_run_with_an_unknown_key_is_read(tmp_path, caplog):
    store = Store(tmp_path / "s.sqlite")
    run = RunRecord(id="r1", request_id="q", user="dev.user", prompt="p", ai_model="none", steps=new_steps())
    body = {**json.loads(run.model_dump_json()), "mode": "fast"}
    body["steps"][0]["eta_ms"] = 10
    _put_raw(store, "runs", ("r1", None, json.dumps(body), run.started_at))
    with caplog.at_level(logging.WARNING, logger="aibi.store"):
        assert store.get_run("r1").id == "r1"
        assert [r.id for r in store.list_runs()] == ["r1"]
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "'mode'" in text and "'eta_ms'" in text


def test_every_record_written_carries_the_schema_version_and_one_without_reads_as_0(tmp_path):
    store = Store(tmp_path / "s.sqlite")
    store.save_project("cem-qoe", _project("cem-qoe"), "2026-10-24T00:00:00Z")
    store.save_version(ProjectVersion(**{k: v for k, v in _version().items() if k != "state"}))
    store.save_run(RunRecord(id="r1", request_id="q", user="dev.user", prompt="p", ai_model="none"))
    with sqlite3.connect(store.path) as db:
        rows = [json.loads(row[0]) for table in ("projects", "versions", "runs")
                for row in db.execute(f"select body from {table}")]
    assert [row["schema_version"] for row in rows] == [SCHEMA_VERSION] * 3 == [1] * 3
    assert store.get_version("cem-qoe", "1.0.0").schema_version == 1

    older = _version(version="1.1.0")
    older.pop("schema_version", None)
    _put_raw(store, "versions", ("cem-qoe", "1.1.0", json.dumps(older), older["created_at"]))
    _put_raw(store, "projects", ("old", json.dumps(_project("old")), "2026-01-01T00:00:00Z"))
    assert store.get_version("cem-qoe", "1.1.0").schema_version == 0
    assert store.get_project("old")["schema_version"] == 0


def test_what_the_engine_builds_is_still_checked_strictly():
    with pytest.raises(ValidationError):
        ProjectVersion(project_id="p", version="1.0.0", created_by="u", request_id="r", contributors=[])
    with pytest.raises(ValidationError):
        DashboardSpec(**{**SPEC, "contributors": []})


# ── the list of projects ────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture()
def listed(policy, tmp_path: Path, monkeypatch):
    """A store with three good projects, one whose body is not JSON, one whose body names another project,
    and one whose only version cannot be read at all — and a service stand-in that answers /projects."""
    store = Store(tmp_path / "s.sqlite")
    for project_id in ("alpha", "beta", "gamma"):
        store.save_project(project_id, _project(project_id), "2026-10-24T00:00:00Z")
    _put_raw(store, "projects", ("corrupt", '{"project_id": "corrupt", "title": ', "2026-10-24T00:00:01Z"))
    _put_raw(store, "projects", ("mislabelled", json.dumps(_project("someone-else")), "2026-10-24T00:00:02Z"))
    store.save_project("badversion", _project("badversion"), "2026-10-24T00:00:03Z")
    bad = _version("badversion", status="NOT_A_GATE")
    _put_raw(store, "versions", ("badversion", "1.0.0", json.dumps(bad), bad["created_at"]))
    stand_in = SimpleNamespace(settings=SimpleNamespace(api_token="gateway", superset_gateway_token="superset"),
                               policy=policy, store=store)
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


def test_projects_answers_200_and_lists_the_others_when_one_body_is_corrupt(listed):
    status, body = _ask(main.app, "GET", "/projects", {"Authorization": "Bearer gateway",
                                                       "X-SharpSight-User": "dev.user"})
    assert status == 200, body
    assert sorted(p["project_id"] for p in json.loads(body)) == ["alpha", "beta", "gamma"]


def test_the_projects_left_out_are_counted_for_health_with_why(listed, caplog):
    with caplog.at_level(logging.WARNING, logger="aibi.store"):
        counted = main._unreadable_projects()
    assert counted["count"] == 3
    assert sorted(counted["projects"]) == ["badversion", "corrupt", "mislabelled"]
    assert "not JSON" in counted["projects"]["corrupt"]
    assert "someone-else" in counted["projects"]["mislabelled"]
    assert "ValidationError" in counted["projects"]["badversion"]
    assert {"corrupt", "mislabelled", "badversion"} <= {w for r in caplog.records for w in r.getMessage().split()}
    # repaired, a project is listed again and no longer counted
    listed.store.save_project("corrupt", _project("corrupt"), "2026-10-24T00:00:04Z")
    assert main._unreadable_projects()["count"] == 2


def test_one_broken_project_opened_on_its_own_is_said_to_be_broken_not_a_crash(listed):
    status, body = _ask(main.app, "GET", "/projects/corrupt", {"Authorization": "Bearer gateway",
                                                               "X-SharpSight-User": "dev.user"})
    assert status == 409 and json.loads(body)["code"] == "project_unreadable"
