"""The command line on the decision routes (ADR 0026), and the registry loop it adds: every decision names the
version and the sha256 it was read on, publishing is a run that is followed, an older engine is told apart
from a refusal, and a scaffolded metric is refused until its expression is written.

No engine is called: `aibi.cli.request` is replaced by a stand-in that answers like the routes would.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from aibi import cli
from aibi.registry import Registry, RegistryError

NOT_FOUND = (404, {"detail": "Not Found"})


class Engine:
    """Answers by (method, path); records every call with its user and body."""

    def __init__(self, routes: dict[tuple[str, str], Any]):
        self.routes = routes
        self.calls: list[tuple[str, str, str, Any]] = []

    def __call__(self, method: str, path: str, user: str, **kwargs: Any) -> tuple[int, Any]:
        self.calls.append((method, path, user, kwargs.get("json")))
        answer = self.routes.get((method, path), NOT_FOUND)
        if isinstance(answer, list) and answer and isinstance(answer[0], tuple):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer if isinstance(answer, tuple) else (200, answer)

    def posted(self) -> list[tuple[str, str, Any]]:
        return [(path, user, body) for method, path, user, body in self.calls if method == "POST"]


VERSION = {"project_id": "cem-x", "version": "1.1.0", "status": "READY_FOR_REVIEW", "step": "In review",
           "package": {"file": "cem-x-1.1.0.ssbi", "sha256": "ab" * 32}, "history": [{"status": "READY_FOR_REVIEW"}]}
PROJECT = {"project": {"project_id": "cem-x"},
           "versions": [{**VERSION, "version": "1.0.0", "package": {"sha256": "00" * 32}}, VERSION]}


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch):
    def make(routes: dict[tuple[str, str], Any]) -> Engine:
        fake = Engine({("GET", "/projects/cem-x"): PROJECT, **routes})
        monkeypatch.setattr(cli, "request", fake)
        return fake
    return make


# ── decisions ───────────────────────────────────────────────────────────────────────────────────────────────
def test_approve_reads_the_latest_version_and_its_sha256_first(engine, capsys) -> None:
    fake = engine({("POST", "/projects/cem-x/versions/1.1.0/decisions/approve"): {**VERSION, "status": "UAT"}})
    assert cli.approve("cem-x", "UAT", "reviewed", False, "lead.reviewer") == 0
    assert fake.calls[0][:2] == ("GET", "/projects/cem-x")
    path, user, body = fake.posted()[0]
    assert path == "/projects/cem-x/versions/1.1.0/decisions/approve" and user == "lead.reviewer"
    assert body == {"target": "UAT", "sha256": "ab" * 32, "comment": "reviewed", "confirm": False}
    out = capsys.readouterr().out
    assert "cem-x 1.1.0 — In review (READY_FOR_REVIEW)" in out and "ab" * 32 in out


def test_approve_for_prod_says_it_is_not_published_yet(engine, capsys) -> None:
    # what the route answers: the Studio's entry for the version, the package's file name and its sha256 apart
    entry = {"decided": "approved", "target": "PROD", "version": "1.1.0", "status": "APPROVED_FOR_PROD",
             "step": "Live · UAT", "step_detail": "approved for PROD by lead.reviewer, waiting to be published",
             "package": "cem-x-1.1.0.ssbi", "sha256": "ab" * 32, "history": [{"status": "APPROVED_FOR_PROD"}]}
    fake = engine({("POST", "/projects/cem-x/versions/1.1.0/decisions/approve"): entry})
    assert cli.approve("cem-x", "PROD", "checked in UAT", True, "lead.reviewer") == 0
    assert fake.posted()[0][2]["confirm"] is True and fake.posted()[0][2]["target"] == "PROD"
    out = capsys.readouterr().out
    assert "bash ai-bi.sh publish cem-x PROD" in out and "waiting to be published" in out
    assert "cem-x-1.1.0.ssbi  sha256 " + "ab" * 32 in out


def test_a_password_for_the_step_up_comes_from_the_environment_only(engine, monkeypatch) -> None:
    fake = engine({("POST", "/projects/cem-x/versions/1.1.0/decisions/approve"): VERSION})
    monkeypatch.setenv("AIBI_STEP_UP", "s3cret")
    cli.approve("cem-x", "PROD", "checked", True, "lead.reviewer")
    assert fake.posted()[0][2]["step_up"] == "s3cret"
    monkeypatch.delenv("AIBI_STEP_UP")
    cli.approve("cem-x", "UAT", "ok", False, "lead.reviewer")
    assert "step_up" not in fake.posted()[1][2]


def test_an_older_engine_approves_uat_on_its_own_route_and_never_prod(engine, capsys) -> None:
    fake = engine({("POST", "/projects/cem-x/approve"): VERSION})
    assert cli.approve("cem-x", "UAT", "ok", False, "lead.reviewer") == 0
    assert [p for p, _, _ in fake.posted()][-1] == "/projects/cem-x/approve"
    # the old route would publish PROD in the same call: not used in place of the new one
    assert cli.approve("cem-x", "PROD", "ok", True, "lead.reviewer") == 1
    assert [p for p, _, _ in fake.posted()].count("/projects/cem-x/approve") == 1
    assert "older than this command line" in capsys.readouterr().err


def test_a_refusal_is_not_mistaken_for_an_older_engine(engine, capsys) -> None:
    engine({("POST", "/projects/cem-x/versions/1.1.0/decisions/approve"):
            (409, {"detail": "this version changed since you opened it"})})
    with pytest.raises(SystemExit):
        cli.approve("cem-x", "UAT", "ok", False, "lead.reviewer")
    assert "refused (409): this version changed since you opened it" in capsys.readouterr().err


def test_a_version_without_a_package_cannot_be_reviewed(engine, capsys) -> None:
    engine({("GET", "/projects/cem-x"): {"versions": [{**VERSION, "package": {}}]}})
    with pytest.raises(SystemExit):
        cli.approve("cem-x", "UAT", "ok", False, "lead.reviewer")
    assert "cannot be reviewed: version 1.1.0 has no package" in capsys.readouterr().err


def test_reject_names_the_version_and_its_sha256(engine) -> None:
    fake = engine({("POST", "/projects/cem-x/versions/1.1.0/decisions/reject"): {**VERSION, "status": "DRAFT"}})
    assert cli.reject("cem-x", "the ranking is wrong", "lead.reviewer") == 0
    assert fake.posted()[0][2] == {"sha256": "ab" * 32, "comment": "the ranking is wrong"}


def test_publish_is_a_run_that_is_followed_to_its_end(engine, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    fake = engine({
        ("POST", "/projects/cem-x/versions/1.1.0/publish"): (202, {"run_id": "r1", "status": "running"}),
        ("GET", "/runs/r1"): [(200, {"status": "running", "steps": [{"title": "package verified", "status": "done"}]}),
                              (200, {"status": "succeeded", "dashboard": {"url": "http://x/d/"},
                                     "steps": [{"title": "package verified", "status": "done"},
                                               {"title": "who gets in", "status": "done"}]})],
        ("GET", "/projects/cem-x/versions/1.1.0"): {**VERSION, "status": "PROD", "step": "Live · PROD"},
    })
    assert cli.publish("cem-x", "PROD", "release.manager") == 0
    assert fake.posted()[0][2] == {"target": "PROD", "sha256": "ab" * 32}
    out = capsys.readouterr().out
    assert out.count("package verified") == 1 and "who gets in" in out and "Live · PROD (PROD)" in out


def test_publish_to_a_target_on_an_older_engine_is_its_deploy(engine) -> None:
    fake = engine({("POST", "/projects/cem-x/versions/1.0.0/deploy"):
                   {"status": "succeeded", "steps": [], "checks": [], "dashboard": {"url": "http://run/d/"}},
                   ("GET", "/projects/cem-x/versions/1.0.0"): {**VERSION, "version": "1.0.0"}})
    assert cli.publish("cem-x", "run", "release.manager", version="1.0.0", gate="UAT") == 0
    assert [p for p, _, _ in fake.posted()] == ["/projects/cem-x/versions/1.0.0/publish",
                                                "/projects/cem-x/versions/1.0.0/deploy"]
    assert fake.posted()[1][2]["target"] == "run"


def test_reload_refused_keeps_the_engine_and_says_so(engine, monkeypatch, capsys) -> None:
    engine({("POST", "/registry/reload"): (422, {"detail": "cem.x.yaml: expression: Field required"})})
    monkeypatch.setattr(cli.requests, "get", lambda *a, **k: type("A", (), {"status_code": 200})())
    assert cli.reload("dev.user") == 1
    out = capsys.readouterr().out
    assert "cem.x.yaml: expression: Field required" in out and "still answers" in out
    engine({("POST", "/registry/reload"): {"reloaded": True, "before": {"metrics": 4}, "after": {"metrics": 5}}})
    assert cli.reload("release.manager") == 0
    assert "after: metrics 5" in capsys.readouterr().out


# ── the registry loop ───────────────────────────────────────────────────────────────────────────────────────
def test_a_new_metric_is_refused_until_its_expression_is_written(registry_copy: Path, tmp_path: Path) -> None:
    assert cli.metric_new("cem.test_metric", "cem.qoe_daily", registry_copy, "reg") == 0
    written = registry_copy / "metrics" / "cem.test_metric.yaml"
    assert b"\r\n" not in written.read_bytes()
    with pytest.raises(RegistryError, match=r"cem\.test_metric\.yaml: expression"):
        Registry(registry_copy, generated_dir=tmp_path / "generated")
    written.write_text(written.read_text(encoding="utf-8").replace(
        "  expression:\n", '  expression: "SUM(degraded_users)"\n'), encoding="utf-8")
    metric = Registry(registry_copy, generated_dir=tmp_path / "generated").metric("cem.test_metric")
    assert metric.lineage.datasets == ["cem.qoe_daily"] and metric.lineage.dbt_models == ["mart_cem_qoe_daily"]
    assert metric.certified is False and metric.classification == "internal"
    assert set(metric.dimensions) == {"date", "region", "rat"}


def test_metric_new_refuses_what_it_cannot_write_well(registry_copy: Path, capsys) -> None:
    assert cli.metric_new("TestMetric", "cem.qoe_daily", registry_copy, "reg") == 2
    assert cli.metric_new("cem.qoe_score", "cem.qoe_daily", registry_copy, "reg") == 1
    assert cli.metric_new("cem.other", "cem.nowhere", registry_copy, "reg") == 1
    err = capsys.readouterr().err
    assert "exists already" in err and "cem.qoe_daily" in err and "no governed dataset" in err


def test_check_names_the_error_and_its_file(registry_copy: Path, tmp_path: Path, capsys) -> None:
    missing = tmp_path / "none"
    assert cli.check(registry_copy, None, missing, missing / "manifest.json", "reg") == 0
    target = registry_copy / "metrics" / "cem.qoe_score.yaml"
    target.write_text(target.read_text(encoding="utf-8").replace("  expression:", "  expresion:"), encoding="utf-8")
    assert cli.check(registry_copy, None, missing, missing / "manifest.json", "reg") == 1
    out = capsys.readouterr().out
    assert "RegistryError: cem.qoe_score.yaml" in out and "in reg/metrics/cem.qoe_score.yaml" in out


def test_a_cross_check_is_traced_to_the_file_that_defines_the_id(registry_copy: Path) -> None:
    found = cli._registry_files("the registries do not hold together:\n  metric cem.qoe_score: column x is not "
                                "in cem.qoe_daily", registry_copy, [])
    assert [p.name for p in found] == ["cem.qoe_score.yaml"]
    found = cli._registry_files("metrics/cem.qoe_score.yaml: dataset cem.qoe_daily: x", registry_copy, [])
    assert [p.relative_to(registry_copy).as_posix() for p in found] == ["metrics/cem.qoe_score.yaml",
                                                                       "datasets/cem.qoe_daily.yaml"]


def test_the_script_lists_every_verb_on_one_line() -> None:
    script = Path(__file__).resolve().parents[2] / "ai-bi.sh"
    if not script.exists():
        pytest.skip("ai-bi.sh is not beside the engine here (inside its container)")
    header = script.read_text(encoding="utf-8").split("# SUPERSET IS")[0]
    for verb in ("approve", "reject", "publish", "deploy", "check", "reload", "dbt-build", "metric new", "restore"):
        assert sum(1 for line in header.splitlines() if line.startswith(f"#   bash ai-bi.sh {verb} ")) == 1, verb
