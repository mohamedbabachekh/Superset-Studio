"""The dbt-runner's job: build the governed project into production, and publish what dbt knows about it.

This is what Airflow triggers in the target architecture. In this kit it runs once at every start, with a role
the AI service never holds (bi_builder), into a schema the AI service cannot write to (`bi`).

It publishes dbt's artifacts — manifest.json, catalog.json, run_results.json, and semantic_manifest.json when
dbt writes one — into a volume the AI service mounts READ-ONLY. They are what a generated model defers to, and
where lineage and model metadata come from. A build whose tests fail publishes nothing: the service keeps
working on the last good state rather than on a mart that failed its own checks.

Every build, passed or failed, also writes a build-status file (build-status.json) beside the artifacts and
beside dbt's documentation site: when it ran, how it ended, which node failed and why, and how many tests
passed — the production build's, with the AI's dev branch counted apart. A failed build is therefore SAID, on
/health and on the Data models page, instead of looking like the last good one. The failed build's own
run_results.json is kept as run_results.failed.json, so the failure can be read without touching what was
last published.

Before building, it writes one dbt exposure per SharpSight dashboard that is live (UAT or PROD), read from the
engine's records when they are mounted here. dbt's own lineage graph then ends at the dashboards that read
each mart, which is the question « what breaks if I change this model » asks.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yaml

from .dbt_runner import BUILD_STATUS

ARTIFACTS = ("manifest.json", "catalog.json", "semantic_manifest.json")
# dbt's OWN documentation site (models, columns, tests, the lineage graph) is one file, index.html, which reads
# manifest.json and catalog.json from beside it. The three go into a volume of their own, which SUPERSET mounts
# read-only and serves behind its sign-in (studio/addon/sharpsight_bi.py): the engine has no page of its own.
# run_results.json goes there too, so that the page Superset draws around the site can show real test results.
DOCS = ("index.html", "manifest.json", "catalog.json")
FAILED_RESULTS = "run_results.failed.json"
# Where the generated exposures are written in the build's own copy of the project — never in the governed
# repository, which the runner mounts read-only and which is reviewed by people.
EXPOSURES_FILE = Path("models") / "exposures" / "_sharpsight_dashboards.yml"
# a version in one of these has reached people: it is a dashboard that reads the marts (ADR 0026, « Live »)
LIVE = ("APPROVED_FOR_UAT", "UAT", "APPROVED_FOR_PROD", "PROD")
FAILED = ("error", "fail", "runtime error")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, body: dict[str, Any]) -> None:
    """Written whole, then renamed: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        return {}


# ── test counts ─────────────────────────────────────────────────────────────────────────────────────────────
def count_tests(results: list[dict[str, Any]]) -> dict[str, int]:
    """How the tests in one list of results went, by dbt's own statuses (pass · fail · error · warn · skipped)."""
    counts = {"total": 0, "pass": 0, "fail": 0, "error": 0, "warn": 0, "skipped": 0, "not_run": 0}
    for result in results:
        if not str(result.get("unique_id", "")).startswith("test."):
            continue
        counts["total"] += 1
        status = str(result.get("status") or "not run").replace("runtime error", "error")
        counts[status if status in counts else "not_run"] += 1
    return counts


def failed_nodes(results: list[dict[str, Any]], manifest: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    nodes = (manifest or {}).get("nodes", {})
    found = []
    for result in results:
        if result.get("status") not in FAILED:
            continue
        unique_id = result.get("unique_id", "")
        node = nodes.get(unique_id, {})
        found.append({"unique_id": unique_id, "name": node.get("name") or unique_id.split(".")[-1],
                      "resource_type": node.get("resource_type") or unique_id.split(".")[0],
                      "status": result.get("status"), "message": result.get("message"),
                      "failures": result.get("failures"),
                      # a failed test names the models it reads: those are where a person goes to look
                      "reads": [p.split(".")[-1] for p in node.get("depends_on", {}).get("nodes", [])]})
    return found


def _store(state_dir: Path) -> Optional[sqlite3.Connection]:
    """The engine's records, opened read-only — the runner never writes them. None when they are not here."""
    path = state_dir / "control-plane.sqlite"
    if not path.exists():
        return None
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def dev_test_counts(state_dir: Path) -> dict[str, Any]:
    """The tests of the AI's generated models, as the engine last ran them in bi_dev. Counted apart from the
    production build's: a generated model is a draft, and its result says nothing about the governed marts."""
    try:
        db = _store(state_dir)
    except sqlite3.Error as exc:
        return {"available": False, "reason": f"the engine's records could not be read: {exc}"}
    if db is None:
        return {"available": False, "reason": f"the engine's records are not mounted here ({state_dir})"}
    try:
        rows = db.execute("select body from lineage where environment = 'dev'").fetchall()
    except sqlite3.Error as exc:
        return {"available": False, "reason": f"the engine's records could not be read: {exc}"}
    finally:
        db.close()
    results, models = [], []
    for row in rows:
        node = json.loads(row["body"])
        models.append(node.get("name"))
        results += [{"unique_id": t.get("unique_id") or f"test.{t.get('name')}", "status": t.get("status")}
                    for t in node.get("tests", [])]
    return {"available": True, "models": sorted(models), **count_tests(results)}


# ── exposures ───────────────────────────────────────────────────────────────────────────────────────────────
def governed_models(project_dir: Path) -> dict[str, str]:
    """Dataset id → the governed model or seed that builds it, from the `sharpsight_dataset` meta of the
    project's own YAML. Read from the files, not a manifest: the exposures are written before the build."""
    found: dict[str, str] = {}
    for path in sorted([*project_dir.glob("models/**/*.yml"), *project_dir.glob("seeds/**/*.yml")]):
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue          # dbt itself says what is wrong with it, in the build
        for kind in ("models", "seeds"):
            for node in document.get(kind) or []:
                dataset = ((node.get("meta") or {}).get("sharpsight_dataset")
                           or ((node.get("config") or {}).get("meta") or {}).get("sharpsight_dataset"))
                if dataset and node.get("name"):
                    found[dataset] = node["name"]
    return found


def generated_datasets(state_dir: Path) -> dict[str, dict[str, Any]]:
    """The datasets the engine generated (kept in its state), by id: their dev model and what they derive from."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted((state_dir / "registry" / "datasets").glob("*.yaml")):
        try:
            body = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("dataset") or {}
        except yaml.YAMLError:
            continue
        if body.get("id"):
            found[body["id"]] = body
    return found


def deployed_dashboards(state_dir: Path) -> Optional[list[dict[str, Any]]]:
    """Each project's latest LIVE version — in this Superset, at UAT or PROD — and where else it was deployed.
    None when the engine's records are not mounted where the runner can read them."""
    db = _store(state_dir)
    if db is None:
        return None
    try:
        projects = {r["project_id"]: json.loads(r["body"]) for r in db.execute("select project_id, body from projects")}
        versions = [json.loads(r["body"]) for r in db.execute("select body from versions")]
    finally:
        db.close()

    def key(version: str) -> tuple[int, ...]:
        return tuple(int(p) for p in version.split(".") if p.isdigit())

    live: dict[str, dict[str, Any]] = {}
    for version in versions:
        if version.get("status") not in LIVE:
            continue
        held = live.get(version["project_id"])
        if held is None or key(version["version"]) > key(held["version"]):
            live[version["project_id"]] = version
    found = []
    for project_id, version in sorted(live.items()):
        project = projects.get(project_id) or {}
        targets = sorted({d.get("target") for d in project.get("deployments", [])
                          if d.get("status") == "succeeded" and d.get("version") == version["version"]} - {None})
        found.append({"project_id": project_id, "version": version["version"], "status": version["status"],
                      "title": version.get("title") or project.get("title") or project_id,
                      "url": (version.get("dashboard") or {}).get("url"),
                      "owner": version.get("created_by") or project.get("created_by") or "SharpSight",
                      "datasets": sorted(version.get("dataset_versions") or {}), "targets": targets})
    return found


def exposures_document(dashboards: list[dict[str, Any]], governed: dict[str, str],
                       generated: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """One dbt exposure per live dashboard. It may only ref() models of the governed project — a generated
    model lives on the AI's branch, not here, and a ref() to it would fail the production build. A dashboard
    reading a generated model therefore refs the governed models that model is built on, and names the dev
    model itself in its meta and its description: the graph stays true, and the dev step is not hidden."""
    exposures = []
    for board in dashboards:
        refs: list[str] = []
        dev_models: list[str] = []
        unresolved: list[str] = []
        for dataset_id in board["datasets"]:
            if dataset_id in governed:
                refs.append(governed[dataset_id])
            elif dataset_id in generated:
                body = generated[dataset_id]
                dev_models.append(f"{body.get('db_schema') or 'bi_dev'}.{body.get('source_model')}")
                bases = [governed[p] for p in body.get("derived_from") or [] if p in governed]
                refs += bases
                if not bases:
                    unresolved.append(dataset_id)
            else:
                unresolved.append(dataset_id)
        refs = list(dict.fromkeys(refs))
        name = "sharpsight_" + re.sub(r"[^a-z0-9_]", "_", board["project_id"].lower())
        description = (f"SharpSight dashboard « {board['title']} », project {board['project_id']}, version "
                       f"{board['version']} ({board['status']}).")
        if dev_models:
            description += (" It also reads " + ", ".join(dev_models) + ": generated for this project in bi_dev, "
                            "not certified, and not part of this governed project.")
        if board["targets"]:
            description += " Deployed to: " + ", ".join(board["targets"]) + "."
        exposure: dict[str, Any] = {
            "name": name, "label": board["title"][:100], "type": "dashboard",
            "maturity": "high" if board["status"] == "PROD" else "medium",
            "description": description, "owner": {"name": board["owner"]},
            "depends_on": [f"ref('{model}')" for model in refs],
            "tags": ["sharpsight"],
            "meta": {"sharpsight_project": board["project_id"], "version": board["version"],
                     "gate": board["status"], "dev_models": dev_models, "unresolved_datasets": unresolved,
                     "targets": board["targets"]},
        }
        if board.get("url"):
            exposure["url"] = board["url"]
        exposures.append(exposure)
    return {"version": 2, "exposures": exposures}


def write_exposures(work: Path, state_dir: Path) -> dict[str, Any]:
    dashboards = deployed_dashboards(state_dir)
    if dashboards is None:
        return {"available": False, "count": 0, "names": [],
                "reason": f"the engine's records are not mounted here ({state_dir}), so no exposure was written"}
    document = exposures_document(dashboards, governed_models(work), generated_datasets(state_dir))
    path = work / EXPOSURES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ("# Written by aibi/dbt_build.py at build time, from the engine's records: one exposure per live\n"
              "# SharpSight dashboard. Not part of the governed repository, and rewritten at every build.\n")
    path.write_text(header + yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=110),
                    encoding="utf-8", newline="\n")
    return {"available": True, "count": len(document["exposures"]),
            "names": [e["name"] for e in document["exposures"]]}


# ── the build ───────────────────────────────────────────────────────────────────────────────────────────────
def _error_in(output: str) -> str:
    """dbt's own words for what went wrong: from its first error line to the end of what it printed."""
    lines = output.splitlines()
    first = next((i for i, line in enumerate(lines) if re.search(r"\b(Error|ERROR|error)\b", line)), None)
    shown = lines[first:] if first is not None else lines[-12:]
    return "\n".join(shown[-20:]).strip()


def build(source: Path, published: Path, docs: Optional[Path], state_dir: Path,
          dbt_command: tuple[str, ...] = ("dbt",)) -> dict[str, Any]:
    """Build, publish when the build passed, and write the build-status file either way. Returns the status."""
    started = _now()
    work = Path(tempfile.mkdtemp(prefix="dbt-build-")) / "dbt"
    status: dict[str, Any] = {"status": "running", "started_at": started, "finished_at": None, "step": "copy",
                              "error": None, "failed_nodes": [], "target": "prod", "published": False}
    previous = _read_json(published / BUILD_STATUS)
    last_manifest = _read_json(published / "manifest.json").get("metadata", {})
    # what is still published if this build fails: the last build that passed, or — before any status file
    # was written — whatever manifest is there
    status["last_good"] = previous.get("last_good") or (
        {"finished_at": None, "manifest_generated_at": last_manifest.get("generated_at")} if last_manifest else None)

    def finish(state: str, step: str, error: Optional[str] = None) -> dict[str, Any]:
        status.update(status=state, step=step, error=error, finished_at=_now())
        if state == "passed":
            status["last_good"] = {"finished_at": status["finished_at"],
                                   "manifest_generated_at": _read_json(work / "target" / "manifest.json")
                                   .get("metadata", {}).get("generated_at")}
        try:
            status["duration_s"] = round((datetime.fromisoformat(status["finished_at"])
                                          - datetime.fromisoformat(started)).total_seconds(), 1)
        except ValueError:
            pass
        _write_json(published / BUILD_STATUS, status)
        if docs is not None and docs.is_dir():
            _write_json(docs / BUILD_STATUS, status)
        shutil.rmtree(work.parent, ignore_errors=True)
        return status

    shutil.copytree(source, work, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages", ".user.yml",
                                                                "__pycache__"))
    env = {**os.environ, "DBT_TARGET": "prod", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"}
    base = ["--project-dir", str(work), "--profiles-dir", str(work / "profiles"), "--target", "prod"]

    def dbt(*args: str) -> tuple[int, str]:
        """dbt, with its output shown as it comes (the container's log) and kept (the status file)."""
        print(f"── dbt {' '.join(args)}", flush=True)
        try:
            process = subprocess.Popen([*dbt_command, "--no-use-colors", *args, *base], cwd=str(work), env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except FileNotFoundError:
            return 127, f"Error: {dbt_command[0]} is not installed where the build runs"
        kept: list[str] = []
        for line in process.stdout:                   # type: ignore[union-attr]
            print(line, end="", flush=True)
            kept.append(line.rstrip("\n"))
        return process.wait(), "\n".join(kept[-200:])

    status["step"] = "exposures"
    try:
        status["exposures"] = write_exposures(work, state_dir)
    except (sqlite3.Error, OSError, ValueError) as exc:
        # an exposure is documentation: failing to write one must not stop the production build
        status["exposures"] = {"available": False, "count": 0, "names": [], "reason": f"not written: {exc}"}
    status["tests"] = {"prod": None, "dev": dev_test_counts(state_dir)}

    status["step"] = "build"
    code, output = dbt("build")
    results_path = work / "target" / "run_results.json"
    results = _read_json(results_path).get("results", [])
    manifest = _read_json(work / "target" / "manifest.json")
    status["tests"]["prod"] = count_tests(results)
    status["models"] = sum(1 for r in results if str(r.get("unique_id", "")).startswith(("model.", "seed.")))
    if code != 0:
        status["failed_nodes"] = failed_nodes(results, manifest)
        if results_path.exists():
            published.mkdir(parents=True, exist_ok=True)
            shutil.copy2(results_path, published / (FAILED_RESULTS + ".tmp"))
            os.replace(published / (FAILED_RESULTS + ".tmp"), published / FAILED_RESULTS)
        first = status["failed_nodes"][0] if status["failed_nodes"] else None
        error = (f"{first['resource_type']} {first['name']}: {first['status']} — {first['message']}" if first
                 else _error_in(output) or f"dbt build exited with {code}")
        print("the production build FAILED — nothing is published, the last good artifacts stay in place",
              file=sys.stderr)
        return finish("failed", "build", error)
    # `docs generate` rewrites run_results.json with its own compile; the build's results are the ones to keep
    shutil.copy2(results_path, work / "run_results.build.json")
    code, output = dbt("docs", "generate")
    if code != 0:
        print("the build passed but catalog.json could not be generated", file=sys.stderr)
        return finish("failed", "docs", _error_in(output) or f"dbt docs generate exited with {code}")

    published.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACTS:
        artifact = work / "target" / name
        if artifact.exists():
            shutil.copy2(artifact, published / (name + ".tmp"))
            os.replace(published / (name + ".tmp"), published / name)
    shutil.copy2(work / "run_results.build.json", published / "run_results.json.tmp")
    os.replace(published / "run_results.json.tmp", published / "run_results.json")
    (published / FAILED_RESULTS).unlink(missing_ok=True)
    status["published"] = True
    print("published: " + ", ".join(sorted(p.name for p in published.iterdir())), flush=True)

    if docs is not None and docs.is_dir():
        for name in DOCS:
            shutil.copy2(work / "target" / name, docs / (name + ".tmp"))
            os.replace(docs / (name + ".tmp"), docs / name)
        shutil.copy2(work / "run_results.build.json", docs / "run_results.json.tmp")
        os.replace(docs / "run_results.json.tmp", docs / "run_results.json")
        print("documentation, for Superset to serve: " + ", ".join([*DOCS, "run_results.json"]), flush=True)
    return finish("passed", "done")


def main() -> int:
    source = Path(os.environ.get("AIBI_DBT_PROJECT_DIR", "/app/governance/dbt"))
    published = Path(os.environ.get("AIBI_DBT_PROD_STATE", "/var/lib/dbt-prod"))
    docs = Path(os.environ.get("AIBI_DBT_DOCS_DIR", "/var/lib/dbt-docs"))
    state = Path(os.environ.get("AIBI_STATE_DIR", "/var/lib/ai-bi"))
    status = build(source, published, docs, state)
    prod = status.get("tests", {}).get("prod") or {}
    dev = status.get("tests", {}).get("dev") or {}
    print(f"build {status['status']} at {status['finished_at']}: prod tests {prod.get('pass', 0)} passed of "
          f"{prod.get('total', 0)}; dev branch "
          + (f"{dev.get('pass', 0)} passed of {dev.get('total', 0)}" if dev.get("available") else "not counted")
          + f"; exposures {status.get('exposures', {}).get('count', 0)}"
          + (f" — {status['error']}" if status.get("error") else ""), flush=True)
    return 0 if status["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
