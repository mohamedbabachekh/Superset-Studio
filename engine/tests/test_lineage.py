"""Where a number comes from, the metrics catalogue, and the production build's own record of itself.

dbt's artifacts are written here by hand, in the shape dbt 1.12 writes them, so these tests need neither a
database nor dbt: they hold lineage.py and dbt_build.py to what they read and what they write.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml

from aibi import dbt_build
from aibi.dbt_runner import build_status
from aibi.lineage import Lineage, LineageError, normalise_table
from aibi.lineage import test_summary as summarise_tests
from aibi.models import ProjectVersion
from aibi.store import Store

P = "sharpsight_bi"


def _test(name: str, parent: str) -> tuple[str, dict]:
    return f"test.{P}.{name}", {"resource_type": "test", "name": name, "description": f"{name} holds",
                                "depends_on": {"nodes": [parent]}}


def _manifest() -> dict:
    """The governed project as the production build knows it: source → staging → intermediate → mart, and
    the region seed. The generated model is NOT here: it lives in bi_dev, on the engine's branch."""
    def model(name: str, parents: list[str], meta: dict | None = None, kind: str = "model") -> tuple[str, dict]:
        return f"{kind}.{P}.{name}", {"resource_type": kind, "name": name, "schema": "bi", "description": name,
                                       "original_file_path": f"models/{name}.sql", "meta": meta or {},
                                       "depends_on": {"nodes": parents}}
    nodes = dict([
        model("stg_cem__site_kpi_daily", [f"source.{P}.cem_landing.site_kpi_daily"]),
        model("int_cem__qoe_site_daily", [f"model.{P}.stg_cem__site_kpi_daily"]),
        model("mart_cem_qoe_daily", [f"model.{P}.int_cem__qoe_site_daily"],
              {"sharpsight_dataset": "cem.qoe_daily", "certified": True}),
        model("dim_region", [], {"sharpsight_dataset": "cem.region", "certified": True}, kind="seed"),
        _test("not_null_mart_cem_qoe_daily_date", f"model.{P}.mart_cem_qoe_daily"),
        _test("unique_combination_mart_cem_qoe_daily", f"model.{P}.mart_cem_qoe_daily"),
        _test("unique_dim_region_region", f"seed.{P}.dim_region"),
        _test("not_null_int_cem__qoe_site_daily_qoe_score", f"model.{P}.int_cem__qoe_site_daily"),
        _test("source_not_null_cem_landing_site_kpi_daily_site_id", f"source.{P}.cem_landing.site_kpi_daily"),
    ])
    sources = {f"source.{P}.cem_landing.site_kpi_daily": {
        "resource_type": "source", "source_name": "cem_landing", "name": "site_kpi_daily", "schema": "cem_landing",
        "identifier": "site_kpi_daily", "description": "The CEM extract as it is landed."}}
    return {"metadata": {"dbt_version": "1.12.5", "generated_at": "2026-10-24T14:33:38Z"},
            "nodes": nodes, "sources": sources, "exposures": {}}


def _run_results(not_run: tuple[str, ...] = ()) -> dict:
    results = []
    for unique_id in _manifest()["nodes"]:
        if unique_id.split(".")[-1] in not_run:
            continue
        status = "pass" if unique_id.startswith("test.") else "success"
        results.append({"unique_id": unique_id, "status": status, "message": None, "execution_time": 0.1})
    return {"metadata": {"generated_at": "2026-10-24T14:33:38Z"}, "results": results}


@pytest.fixture()
def prod_state(tmp_path: Path) -> Path:
    folder = tmp_path / "dbt-prod"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps(_manifest()), encoding="utf-8")
    (folder / "run_results.json").write_text(json.dumps(_run_results()), encoding="utf-8")
    return folder


# The generated model as the engine records it after building it in bi_dev (tools.py, _record_generated)
DEV_NODE = {
    "environment": "dev", "unique_id": f"model.{P}.aigen_cem_qoe__qoe_daily_region_iso",
    "name": "aigen_cem_qoe__qoe_daily_region_iso", "resource_type": "model", "schema": "bi_dev",
    "relation": '"devkit"."bi_dev"."aigen_cem_qoe__qoe_daily_region_iso"', "tags": ["ai_generated"],
    "meta": {"certified": False, "project": "cem-qoe"}, "status": "success", "description": "with region_iso",
    "depends_on": [{"unique_id": f"model.{P}.mart_cem_qoe_daily", "name": "mart_cem_qoe_daily"},
                   {"unique_id": f"seed.{P}.dim_region", "name": "dim_region"}],
    "tests": [{"name": "not_null_aigen_cem_qoe__qoe_daily_region_iso_region_iso", "status": "pass"},
              {"name": "equal_rowcount_aigen_cem_qoe__qoe_daily_region_iso", "status": "pass"}],
}

SPEC = {
    "dashboard": {"id": "cem-qoe-overview", "template": "executive", "title": "CEM QoE Overview"},
    "components": [
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
        {"slot": "ranking_1", "type": "bar", "metric": "cem.qoe_score", "dimension": "region",
         "dataset": "cem.qoe_daily"},
        {"slot": "map_1", "type": "map", "metric": "cem.qoe_score", "dimension": "region_iso",
         "dataset": "cem.cem_qoe__qoe_daily_region_iso"},
    ],
}


@pytest.fixture()
def lineage(with_generated, prod_state) -> Lineage:
    meta = {"title": "CEM QoE Overview", "status": "PROD", "version": "1.0.0",
            "url": "http://127.0.0.1:3002/superset/dashboard/cem-qoe-overview/"}
    return Lineage(with_generated, prod_state, nodes=lambda name: DEV_NODE if name == DEV_NODE["name"] else None,
                   projects=lambda: [("cem-qoe", SPEC, meta)])


# ── the chain ───────────────────────────────────────────────────────────────────────────────────────────────
def test_the_map_chart_ends_at_the_generated_model_in_bi_dev_and_says_it_is_not_certified(lineage):
    chain = lineage.resolve("chart", "cem-qoe:map_1")
    assert [n["kind"] for n in chain["nodes"]] == ["dashboard", "chart", "metric", "dataset", "model"]
    end = chain["nodes"][-1]
    assert end["relation"] == "bi_dev.aigen_cem_qoe__qoe_daily_region_iso"
    assert end["environment"] == "dev" and end["certified"] is False
    assert end["note"] == "generated for cem-qoe, not certified"
    assert end["tests"]["status"] == "pass" and end["tests"]["total"] == 2      # as the engine last ran them
    dataset = chain["nodes"][3]
    assert dataset["environment"] == "dev" and dataset["certified"] is False and dataset["generated_for"] == "cem-qoe"
    # what it is built from reaches the governed mart, the seed and, at the end, the landed source
    upstream = {n["id"]: n for n in chain["upstream"]}
    assert upstream["mart_cem_qoe_daily"]["environment"] == "prod" and upstream["mart_cem_qoe_daily"]["certified"]
    assert "dim_region" in upstream
    assert [s["id"] for s in chain["sources"]] == ["cem_landing.site_kpi_daily"]
    assert chain["sources"][0]["tests"]["status"] == "pass"
    assert chain["governed"] is False
    assert any("bi_dev.aigen_cem_qoe__qoe_daily_region_iso" in flag for flag in chain["flags"])


def test_a_chart_on_the_certified_mart_is_governed_and_links_to_its_dbt_page(lineage):
    chain = lineage.resolve("chart", "cem-qoe:ranking_1")
    model = chain["nodes"][-1]
    assert model["relation"] == "bi.mart_cem_qoe_daily" and model["environment"] == "prod" and model["certified"]
    assert model["docs"] == f"#!/model/model.{P}.mart_cem_qoe_daily"
    assert model["tests"] == {**model["tests"], "status": "pass", "total": 2, "passed": 2}
    assert chain["nodes"][1]["label"] == "QoE Score by Region"
    assert chain["governed"] and chain["flags"] == []


def test_a_test_that_did_not_run_is_never_drawn_as_passed(with_generated, prod_state):
    (prod_state / "run_results.json").write_text(
        json.dumps(_run_results(not_run=("unique_combination_mart_cem_qoe_daily",))), encoding="utf-8")
    model = Lineage(with_generated, prod_state).model("mart_cem_qoe_daily")["model"]
    assert model["tests"]["status"] == "not run" and model["tests"]["not_run"] == 1
    assert summarise_tests([])["status"] == "none"


def test_a_dashboard_lists_every_chart_and_flags_what_is_not_governed(lineage):
    board = lineage.resolve("dashboard", "cem-qoe")
    assert [c["id"] for c in board["charts"]] == ["cem-qoe:kpi_1", "cem-qoe:ranking_1", "cem-qoe:map_1"]
    assert board["governed"] is False and len(board["flags"]) == 1
    assert board["dashboard"]["url"].endswith("/cem-qoe-overview/")


def test_a_model_knows_the_dashboards_that_read_it(lineage):
    mart = lineage.resolve("model", "mart_cem_qoe_daily")
    assert [d["id"] for d in mart["dashboards"]] == ["cem-qoe"]
    assert mart["dashboards"][0]["charts"] == ["kpi_1", "ranking_1"]
    generated = lineage.resolve("model", "aigen_cem_qoe__qoe_daily_region_iso")
    assert generated["dashboards"][0]["charts"] == ["map_1"]


def test_what_is_not_known_is_said(lineage):
    with pytest.raises(LineageError, match="not for « table »"):
        lineage.resolve("table", "x")
    with pytest.raises(LineageError, match="no project is known as nobody"):
        lineage.resolve("dashboard", "nobody")
    with pytest.raises(LineageError, match="no chart in slot nowhere"):
        lineage.resolve("chart", "cem-qoe:nowhere")
    with pytest.raises(LineageError, match="no dbt model is known as mart_nothing"):
        lineage.resolve("model", "mart_nothing")


# ── the metrics catalogue ───────────────────────────────────────────────────────────────────────────────────
def test_the_catalogue_finds_a_metric_by_the_table_it_is_computed_on(lineage):
    found = {m["id"]: m for m in lineage.catalogue("mart_cem_qoe_daily")}
    assert "cem.qoe_score" in found
    score = found["cem.qoe_score"]
    assert score["expression"].startswith("SUM(qoe_score * active_users)") and score["owner"] == "CEM"
    assert score["certified"] and score["test_status"] == "pass"
    assert score["file"] == "metrics/cem.qoe_score.yaml"
    governed = next(d for d in score["datasets"] if d["id"] == "cem.qoe_daily")
    assert governed["label"] == "certified" and governed["dbt_model"] == "mart_cem_qoe_daily"
    assert governed["docs"] == f"#!/model/model.{P}.mart_cem_qoe_daily"


def test_the_table_copied_from_superset_finds_the_generated_model_labelled_as_such(lineage):
    found = {m["id"]: m for m in lineage.catalogue('"devkit"."bi_dev"."aigen_cem_qoe__qoe_daily_region_iso"')}
    assert "cem.qoe_score" in found
    generated = next(d for d in found["cem.qoe_score"]["datasets"] if d["generated_for"])
    assert generated["label"] == "generated for cem-qoe, not certified" and generated["certified"] is False
    assert generated["relation"] == "bi_dev.aigen_cem_qoe__qoe_daily_region_iso"
    assert any(m.startswith("table bi_dev.aigen_cem_qoe__qoe_daily_region_iso") for m in found["cem.qoe_score"]["matched_on"])
    assert normalise_table('"devkit"."bi"."mart_cem_qoe_daily"') == "bi.mart_cem_qoe_daily"


def test_the_catalogue_finds_a_metric_by_synonym_and_lists_them_all_without_a_query(lineage):
    assert [m["id"] for m in lineage.catalogue("quality of experience")] == ["cem.qoe_score"]
    assert {m["id"] for m in lineage.catalogue()} == set(lineage.registry.metrics)
    assert lineage.catalogue("revenue") == []


# ── the production build's record of itself ─────────────────────────────────────────────────────────────────
FAKE_DBT = r'''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
work = Path(args[args.index("--project-dir") + 1])
target = work / "target"
target.mkdir(exist_ok=True)
fail = os.environ.get("FAKE_DBT_FAIL") == "1"
if "build" in args:
    exposures = work / "models" / "exposures" / "_sharpsight_dashboards.yml"
    manifest = {"metadata": {"generated_at": "NEW"}, "nodes": {
        "model.sharpsight_bi.mart_cem_qoe_daily": {"resource_type": "model", "name": "mart_cem_qoe_daily",
                                                   "depends_on": {"nodes": []}},
        "test.sharpsight_bi.not_null_mart_cem_qoe_daily_date": {
            "resource_type": "test", "name": "not_null_mart_cem_qoe_daily_date",
            "depends_on": {"nodes": ["model.sharpsight_bi.mart_cem_qoe_daily"]}}},
        "exposures_file": exposures.read_text() if exposures.exists() else None}
    results = [{"unique_id": "model.sharpsight_bi.mart_cem_qoe_daily", "status": "success"},
               {"unique_id": "test.sharpsight_bi.not_null_mart_cem_qoe_daily_date",
                "status": "fail" if fail else "pass", "message": "Got 3 results, configured to fail if != 0",
                "failures": 3 if fail else 0}]
    (target / "manifest.json").write_text(json.dumps(manifest))
    (target / "run_results.json").write_text(json.dumps({"results": results}))
    print("Completed with 1 error" if fail else "Completed successfully")
    sys.exit(1 if fail else 0)
if "docs" in args:
    (target / "catalog.json").write_text("{}")
    (target / "index.html").write_text("<html>docs</html>")
    (target / "run_results.json").write_text(json.dumps({"results": []}))
    sys.exit(0)
'''


@pytest.fixture()
def build_dirs(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    """A copy of nothing real: a project, a published volume holding a previous good build, a docs volume."""
    project = tmp_path / "project"
    (project / "models" / "marts").mkdir(parents=True)
    (project / "models" / "marts" / "_marts.yml").write_text(yaml.safe_dump({"version": 2, "models": [
        {"name": "mart_cem_qoe_daily", "meta": {"sharpsight_dataset": "cem.qoe_daily"}}]}), encoding="utf-8")
    (project / "seeds").mkdir()
    (project / "seeds" / "_seeds.yml").write_text(yaml.safe_dump({"version": 2, "seeds": [
        {"name": "dim_region", "meta": {"sharpsight_dataset": "cem.region"}}]}), encoding="utf-8")
    published = tmp_path / "dbt-prod"
    published.mkdir()
    (published / "manifest.json").write_text('{"metadata": {"generated_at": "PREVIOUS"}}', encoding="utf-8")
    (published / "run_results.json").write_text('{"results": "PREVIOUS"}', encoding="utf-8")
    docs = tmp_path / "dbt-docs"
    docs.mkdir()
    fake = tmp_path / "bin" / "fake_dbt.py"
    fake.parent.mkdir()
    fake.write_text(FAKE_DBT, encoding="utf-8")
    monkeypatch.setattr(dbt_build, "_now", iter(f"2026-10-24T15:00:{s:02d}+00:00" for s in range(60)).__next__)
    return {"project": project, "published": published, "docs": docs, "state": tmp_path / "state", "fake": fake}


def _build(dirs: dict[str, Path]) -> dict:
    return dbt_build.build(dirs["project"], dirs["published"], dirs["docs"], dirs["state"],
                           dbt_command=(sys.executable, str(dirs["fake"])))


def test_a_failed_build_says_which_node_failed_and_leaves_the_last_good_build_in_place(build_dirs, monkeypatch):
    monkeypatch.setenv("FAKE_DBT_FAIL", "1")
    status = _build(build_dirs)
    published = build_dirs["published"]
    assert status["status"] == "failed" and status["step"] == "build" and status["published"] is False
    assert [n["name"] for n in status["failed_nodes"]] == ["not_null_mart_cem_qoe_daily_date"]
    assert status["failed_nodes"][0]["reads"] == ["mart_cem_qoe_daily"]
    assert "not_null_mart_cem_qoe_daily_date: fail" in status["error"]
    assert status["tests"]["prod"]["fail"] == 1 and status["tests"]["prod"]["total"] == 1
    # the previous manifest and results are untouched; the failed run's results are kept apart
    assert json.loads((published / "manifest.json").read_text())["metadata"]["generated_at"] == "PREVIOUS"
    assert json.loads((published / "run_results.json").read_text())["results"] == "PREVIOUS"
    assert (published / dbt_build.FAILED_RESULTS).exists()
    assert status["last_good"]["manifest_generated_at"] == "PREVIOUS"
    # the status is where the engine and Superset read it, and the engine reads it back as written
    assert json.loads((build_dirs["docs"] / "build-status.json").read_text())["status"] == "failed"
    assert build_status(published)["failed_nodes"][0]["unique_id"].endswith("not_null_mart_cem_qoe_daily_date")
    assert not (build_dirs["docs"] / "index.html").exists()


def test_a_passed_build_publishes_and_counts_prod_and_dev_tests_apart(build_dirs, monkeypatch):
    monkeypatch.delenv("FAKE_DBT_FAIL", raising=False)
    store = Store(build_dirs["state"] / "control-plane.sqlite")
    store.save_lineage([DEV_NODE])
    status = _build(build_dirs)
    published = build_dirs["published"]
    assert status["status"] == "passed" and status["published"] and status["error"] is None
    assert status["tests"]["prod"] == {**status["tests"]["prod"], "total": 1, "pass": 1}
    assert status["tests"]["dev"]["available"] and status["tests"]["dev"]["total"] == 2
    assert status["tests"]["dev"]["models"] == ["aigen_cem_qoe__qoe_daily_region_iso"]
    assert json.loads((published / "manifest.json").read_text())["metadata"]["generated_at"] == "NEW"
    # the BUILD's results are published, not those `docs generate` leaves behind
    assert len(json.loads((published / "run_results.json").read_text())["results"]) == 2
    assert (build_dirs["docs"] / "index.html").exists() and (build_dirs["docs"] / "run_results.json").exists()
    assert status["last_good"]["manifest_generated_at"] == "NEW"


def test_without_the_engines_records_the_build_says_so_instead_of_inventing_exposures(build_dirs, monkeypatch):
    monkeypatch.delenv("FAKE_DBT_FAIL", raising=False)
    status = _build(build_dirs)
    assert status["status"] == "passed"
    assert status["exposures"]["available"] is False and "not mounted" in status["exposures"]["reason"]
    assert status["tests"]["dev"]["available"] is False


def _version(project: str, version: str, gate: str, datasets: list[str]) -> ProjectVersion:
    return ProjectVersion(project_id=project, version=version, status=gate, created_by="dev.user",
                          request_id="r", title=f"{project} board", dataset_versions={d: "1.0" for d in datasets},
                          dashboard={"url": f"http://127.0.0.1:3002/superset/dashboard/{project}/"})


def test_every_live_dashboard_becomes_an_exposure_that_refs_only_governed_models(build_dirs, monkeypatch,
                                                                                    with_generated):
    monkeypatch.delenv("FAKE_DBT_FAIL", raising=False)
    state = build_dirs["state"]
    store = Store(state / "control-plane.sqlite")
    for record in (_version("cem-qoe", "1.0.0", "PROD", ["cem.qoe_daily", "cem.cem_qoe__qoe_daily_region_iso",
                                                        "cem.region"]),
                   _version("cem-pulse", "1.0.0", "READY_FOR_REVIEW", ["cem.qoe_daily"]),
                   _version("cem-pulse", "1.1.0", "UAT", ["cem.qoe_daily"]),
                   _version("cem-draft", "1.0.0", "READY_FOR_REVIEW", ["cem.qoe_daily"])):
        store.save_project(record.project_id, {"project_id": record.project_id, "title": record.title}, "now")
        store.save_version(record)
    # the generated dataset, where the engine keeps it
    (state / "registry" / "datasets").mkdir(parents=True)
    generated = with_generated.datasets["cem.cem_qoe__qoe_daily_region_iso"]
    (state / "registry" / "datasets" / "g.yaml").write_text(
        yaml.safe_dump({"dataset": generated.model_dump(exclude={"columns"})}), encoding="utf-8")

    status = _build(build_dirs)
    assert status["exposures"] == {"available": True, "count": 2,
                                   "names": ["sharpsight_cem_pulse", "sharpsight_cem_qoe"]}
    # what the build itself was given: the fake dbt put the exposures file it found into the manifest
    written = yaml.safe_load(json.loads((build_dirs["published"] / "manifest.json").read_text())["exposures_file"])
    by_name = {e["name"]: e for e in written["exposures"]}
    qoe = by_name["sharpsight_cem_qoe"]
    assert qoe["type"] == "dashboard" and qoe["maturity"] == "high" and qoe["owner"] == {"name": "dev.user"}
    assert qoe["depends_on"] == ["ref('mart_cem_qoe_daily')", "ref('dim_region')"]
    assert qoe["meta"]["dev_models"] == ["bi_dev.aigen_cem_qoe__qoe_daily_region_iso"]
    assert "not certified" in qoe["description"]
    assert by_name["sharpsight_cem_pulse"]["maturity"] == "medium"
    assert by_name["sharpsight_cem_pulse"]["meta"]["version"] == "1.1.0"
    # the governed repository was not written to
    assert not (build_dirs["project"] / "models" / "exposures").exists()


def test_the_engines_records_are_opened_read_only(build_dirs):
    store = Store(build_dirs["state"] / "control-plane.sqlite")
    store.save_lineage([DEV_NODE])
    connection = dbt_build._store(build_dirs["state"])
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("delete from lineage")
    connection.close()


# ── what the API serves ─────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture()
def records(tmp_path: Path) -> Store:
    store = Store(tmp_path / "records" / "control-plane.sqlite")
    store.save_lineage([DEV_NODE])
    draft = {**SPEC, "components": [*SPEC["components"], {"slot": "trend_1", "type": "line", "metric": "cem.active_users",
                                                          "dimension": "date", "dataset": "cem.qoe_daily"}]}
    store.save_project("cem-qoe", {"project_id": "cem-qoe", "tenant": "default", "title": "CEM QoE Overview",
                                   "spec": SPEC, "draft": {"spec": draft}}, "now")
    store.save_project("elsewhere", {"project_id": "elsewhere", "tenant": "another", "title": "Not yours",
                                     "spec": SPEC}, "now")
    store.save_version(_version("cem-qoe", "1.0.0", "PROD", ["cem.qoe_daily"]))
    return store


def test_the_route_answers_a_chain_as_nodes_and_edges_ending_at_the_model_to_open(with_generated, records, policy,
                                                                                   prod_state):
    from aibi.lineage import build
    found = build("chart", "cem-qoe:map_1", registry=with_generated, store=records, policy=policy,
                  identity=policy.identify("dev.user"), prod_state_dir=prod_state)
    assert found["model"] == "aigen_cem_qoe__qoe_daily_region_iso"
    assert found["data_models_url"] == "/sharpsight/data-models/?model=aigen_cem_qoe__qoe_daily_region_iso"
    assert found["chain"][-1]["relation"] == "bi_dev.aigen_cem_qoe__qoe_daily_region_iso"
    keys = {n["key"]: n for n in found["nodes"]}
    assert keys["model:aigen_cem_qoe__qoe_daily_region_iso"]["name"] == "aigen_cem_qoe__qoe_daily_region_iso"
    edges = {(e["from"], e["to"]) for e in found["edges"]}
    assert {("model:mart_cem_qoe_daily", "model:aigen_cem_qoe__qoe_daily_region_iso"),
            ("seed:dim_region", "model:aigen_cem_qoe__qoe_daily_region_iso"),
            ("source:cem_landing.site_kpi_daily", "model:stg_cem__site_kpi_daily"),
            ("model:aigen_cem_qoe__qoe_daily_region_iso", "dataset:cem.cem_qoe__qoe_daily_region_iso"),
            ("dataset:cem.cem_qoe__qoe_daily_region_iso", "metric:cem.qoe_score"),
            ("metric:cem.qoe_score", "chart:cem-qoe:map_1"), ("chart:cem-qoe:map_1", "dashboard:cem-qoe")} <= edges
    # the Studio asks about the chart it shows, so a chart only in the draft has its chain too
    assert build("chart", "cem-qoe:trend_1", registry=with_generated, store=records, policy=policy,
                 identity=policy.identify("dev.user"), prod_state_dir=prod_state)["model"] == "mart_cem_qoe_daily"
    with pytest.raises(LineageError, match="no project is known as elsewhere"):
        build("dashboard", "elsewhere", registry=with_generated, store=records, policy=policy,
              identity=policy.identify("dev.user"), prod_state_dir=prod_state)


def test_a_dataset_the_person_may_not_read_is_named_and_not_described(with_generated, records, policy, prod_state):
    from aibi.lineage import build, catalogue
    guest = policy.identify("guest.user")
    found = build("chart", "cem-qoe:map_1", registry=with_generated, store=records, policy=policy, identity=guest,
                  prod_state_dir=prod_state)
    hidden = found["chain"][-1]
    assert hidden["kind"] == "dataset" and hidden["hidden"] and "relation" not in hidden and found["model"] is None
    listed = catalogue(registry=with_generated, store=records, policy=policy, identity=guest, q="qoe",
                       prod_state_dir=prod_state)
    assert listed["datasets"] == [] and all(m["datasets"] == [] for m in listed["metrics"])
    mine = catalogue(registry=with_generated, store=records, policy=policy, identity=policy.identify("dev.user"),
                     q="bi.mart_cem_qoe_daily", prod_state_dir=prod_state)
    assert "cem.qoe_score" in {m["id"] for m in mine["metrics"]}
    assert [d["id"] for d in mine["datasets"]] == ["cem.qoe_daily"]
    assert mine["datasets"][0]["data_models_url"] == "/sharpsight/data-models/?model=mart_cem_qoe_daily"
