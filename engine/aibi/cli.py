"""A terminal in front of the API, for the kit — what the Studio's buttons do, typed.

    python -m aibi.cli demo                                    the brief's own request, end to end
    python -m aibi.cli generate "<request>" [--user dev.user]
    python -m aibi.cli run <run id>
    python -m aibi.cli project <project id>
    python -m aibi.cli approve <project id> UAT --user lead.reviewer
    python -m aibi.cli approve <project id> PROD --user lead.reviewer --confirm --comment "…"
    python -m aibi.cli publish <project id> PROD|<target> --user release.manager
    python -m aibi.cli reject <project id> --user lead.reviewer --comment "…"
    python -m aibi.cli restore <project id> <version> --user release.manager
    python -m aibi.cli discard <project id>                    a project still in DEV, taken away
    python -m aibi.cli people --user release.manager           BI-engine accounts given the roles rbac.yaml says
    python -m aibi.cli person <rbac user> --user release.manager   an account for someone who has none yet
    python -m aibi.cli audit [--project <id>] [--request <id>] --user lead.reviewer
    python -m aibi.cli compatibility                           the matrix, beside what is actually running
    python -m aibi.cli reload                                  the registry read again by the running engine
    python -m aibi.cli check [--registry <dir>]                the registry and dbt's project, judged offline
    python -m aibi.cli metric-new <domain>.<id> --on <dataset> [--registry <dir>]
    python -m aibi.cli dbt-status                              what the last dbt build left in its status file

It calls the service like any other client: with the command line's token, and a user named on each call.
That token may name anyone, so on the command line separation of duties rests on whoever holds it; the
engine records every decision taken this way as coming from the command line.

`check`, `metric-new` and `dbt-status` call nothing: they read files, and are run by ai-bi.sh in a one-shot
container beside the engine, never inside it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Any, Optional

import requests

DEMO = ("Create a CEM QoE dashboard using the CEM Executive template.\n\n"
        "Use QoE Score, Active Users and Degraded Users.\n\n"
        "Show daily trend, regional ranking, QoE distribution and geographic view.\n\n"
        "Add Date, Region and RAT filters.")

BASE = os.environ.get("AIBI_URL", "http://127.0.0.1:8080")
MARK = {"done": "✓", "skipped": "–", "failed": "✗", "running": "…", "pending": " "}
# What a run that has not ended says about itself, whichever record it is: a generation's or a publication's.
UNDER_WAY = ("running", "pending", "queued", "started", "accepted")


class Missing(Exception):
    """The engine that answers has no such route: it is older than this command line."""


def request(method: str, path: str, user: str, **kwargs: Any) -> tuple[int, Any]:
    """One call, and what came back, refused or not. `call` is the same for the callers a refusal ends."""
    headers = {"Authorization": f"Bearer {os.environ.get('AIBI_API_TOKEN', '')}", "X-SharpSight-User": user}
    answer = requests.request(method, BASE + path, headers=headers, timeout=900, **kwargs)
    try:
        body = answer.json()
    except ValueError:
        body = answer.text[:300]
    return answer.status_code, body


def _reason(body: Any) -> Any:
    if isinstance(body, dict):
        return body.get("error") or body.get("detail") or body
    return body


def call(method: str, path: str, user: str, missing_ok: bool = False, **kwargs: Any) -> Any:
    status, body = request(method, path, user, **kwargs)
    # FastAPI's own answer for a path it has no route for is exactly this; a project or a version the engine
    # does not know is a 404 with a sentence of ours. Only the first means the engine predates the command.
    if status == 404 and _reason(body) == "Not Found":
        if missing_ok:
            raise Missing(f"{method} {path}")
        print(f"the running engine has no {method} {path.split('?')[0]}: it is older than this command line. "
              "bash ai-bi.sh builds and starts the engine of this checkout.", file=sys.stderr)
        sys.exit(1)
    if status >= 400:
        print(f"refused ({status}): {_reason(body)}", file=sys.stderr)
        sys.exit(1)
    return body


def _brief(summary: dict[str, Any]) -> str:
    """One line of what a step found — the facts a person looks for, not the whole record."""
    picks = []
    for key in ("reason", "project_id", "template", "transformation_needed", "model", "dataset", "rows",
                "version", "git_commit", "status", "package", "checks", "failures", "warnings", "iterations"):
        if key in summary and not isinstance(summary[key], (dict, list)):
            value = summary[key]
            picks.append(f"{key}={value[:12] if key == 'git_commit' and isinstance(value, str) else value}")
    if "candidates" in summary:
        picks.append("candidates=" + ", ".join(c["id"] for c in summary["candidates"]))
    if "metrics" in summary and summary["metrics"] and isinstance(summary["metrics"][0], dict):
        picks.append("metrics=" + ", ".join(m["id"] for m in summary["metrics"]))
    if "missing" in summary and summary["missing"]:
        picks.append("missing=" + "; ".join(f"{m['slot']}: {m['missing']}" for m in summary["missing"]))
    if "charts" in summary and isinstance(summary["charts"], dict):
        picks.append(f"charts={len(summary['charts'])}")
    if "fixes" in summary and summary["fixes"]:
        picks.append("fixes=" + "; ".join(f"{f['slot']}: {f['fix']}" for f in summary["fixes"]))
    if "renders" in summary:
        picks.append("renders=" + ", ".join(f"{r['viewport']} {r['load_ms']} ms" for r in summary["renders"]))
    return "  ".join(picks)


def follow(run_id: str, user: str) -> dict[str, Any]:
    shown: dict[int, str] = {}
    while True:
        run = call("GET", f"/runs/{run_id}", user)
        for step in run["steps"]:
            if step["status"] in ("done", "skipped", "failed") and shown.get(step["number"]) != step["status"]:
                shown[step["number"]] = step["status"]
                print(f" {MARK[step['status']]} {step['number']:>2}. {step['title']:<48} {_brief(step['summary'])}")
                if step["error"]:
                    print(f"       {step['error']}")
                for failed in step["summary"].get("failed", [])[:8]:
                    print(f"       ✗ {failed['category']} · {failed['check']} · {failed['subject']}: {failed['detail']}")
                # a warning does not stop a version, and a reviewer should still see it without asking
                for warned in step["summary"].get("warned", [])[:6]:
                    print(f"       ! {warned['category']} · {warned['check']} · {warned['subject']}: {warned['detail']}")
        if run["status"] != "running":
            return run
        time.sleep(2)


def validate(project_id: str, user: str) -> dict[str, Any]:
    """What Superset holds now against the project's specification — said chart by chart."""
    found = call("GET", f"/projects/{project_id}/changes", user)
    same = found["same_as_validated"]
    print(f"{project_id} {found['version'] or '(no version)'} — {found['gate']}   {found['dashboard']}")
    print("  Superset shows " + ("the version as it was validated" if same else
                                 "something other than the validated version" if same is False else "a dashboard never validated"))
    for chart in found["charts"]:
        if chart["in_step"]:
            continue
        print(f"  {chart['title']}  ({chart['slot']})")
        for field, change in chart["changed"].items():
            print(f"      {field}: {change['specification']} → {change['superset']}")
        for reason in chart["refused"]:
            print(f"      ✗ cannot be taken — {reason}")
        if chart["not_carried"]:
            print(f"      · a specification has no place for: {', '.join(chart['not_carried'])}  (a commit sets it back)")
    for difference in found["on_the_dashboard"]:
        print(f"  on the dashboard itself: {difference}")
    if found["on_the_dashboard"]:
        print("      · a specification has no place for these: A COMMIT UNDOES THEM (the template's layout and the "
              "specification's filters are applied again)")
    untouched = sum(1 for chart in found["charts"] if chart["in_step"])
    print(f"  {untouched} of {len(found['charts'])} charts are as specified")
    print("  a commit would take: " + (", ".join(found["would_take"]) or "nothing")
          if found["can_commit"] else f"  cannot be committed: {found['why_not']}")
    return found


def commit(project_id: str, comment: str, user: str) -> int:
    found = validate(project_id, user)
    if not found["can_commit"]:
        return 1
    started = call("POST", f"/projects/{project_id}/commit", user, json={"comment": comment})
    print(f"\ncommit, as {user}: taking {', '.join(started['taken'])}"
          + (f"; setting back {', '.join(started['set_back'])}" if started["set_back"] else "")
          + (f"; undoing, on the dashboard: {'; '.join(started['undone_on_the_dashboard'])}"
             if started["undone_on_the_dashboard"] else "")
          + f"\nrun {started['run_id']} · request {started['request_id']}\n")
    return report(follow(started["run_id"], user), user)


def generate(prompt: str, user: str) -> int:
    print(f"request, as {user}:\n  " + prompt.replace("\n", "\n  ") + "\n")
    started = call("POST", "/projects/generate", user, json={"prompt": prompt})
    print(f"run {started['run_id']} · request {started['request_id']}\n")
    return report(follow(started["run_id"], user), user)


def report(run: dict[str, Any], user: str) -> int:
    print()
    if run["status"] != "succeeded":
        print(f"the run FAILED, and left the project at {run.get('quality_gate')}: {run['error']}")
        return 1
    record = call("GET", f"/projects/{run['project_id']}/versions/{run['version']}", user)
    print(f"{record['project_id']} {record['version']} — {record['status']}")
    print("  gates          " + " → ".join(h["status"] for h in record["history"]))
    print(f"  package        {record['package'].get('exported_to') or record['package'].get('file')}  "
          f"sha256 {record['package'].get('sha256', '')[:16]}…")
    print(f"  dashboard      {record['dashboard'].get('url')}")
    print(f"  git commit     {record['git_commit']}")
    print(f"  dbt commit     {record['dbt_commit']}")
    print(f"  superset       {record['superset_asset_version']}")
    print(f"  template       {record['template_version']}")
    print(f"  validation     {record['validation']['checks']} checks, {record['validation']['failures']} failed, "
          f"{record['validation']['warnings']} warnings")
    return 0


# ── decisions: every one names the version and its package, read first ─────────────────────────────────────
def _step(record: dict[str, Any]) -> str:
    """The step people are shown — Draft, In review, Live — when the engine says it, and the gate beside it."""
    step = record.get("step")
    detail = record.get("step_detail")
    shown = f"{step} ({record.get('status')})" if step else str(record.get("status"))
    return shown + (f" — {detail}" if detail else "")


def _sha256(record: dict[str, Any]) -> Optional[str]:
    # A version record carries its package as a mapping; the Studio's entry for a version carries the file's
    # name as `package` and the checksum beside it.
    package = record.get("package")
    return record.get("sha256") or (package.get("sha256") if isinstance(package, dict) else None)


def bound(project_id: str, user: str, version: Optional[str] = None) -> dict[str, Any]:
    """The version a decision is about and the sha256 of its package, as the engine holds them NOW. The
    decision routes refuse (409) a version that is no longer the latest or a package that changed since, so
    what is printed here is exactly what the decision is taken on."""
    if version is None:
        versions = call("GET", f"/projects/{project_id}", user).get("versions") or []
        if not versions:
            print(f"{project_id} has no version yet: there is nothing to decide on", file=sys.stderr)
            sys.exit(1)
        record = versions[-1]
    else:
        record = call("GET", f"/projects/{project_id}/versions/{version}", user)
    sha256 = _sha256(record)
    print(f"{project_id} {record['version']} — {_step(record)}")
    if not sha256:
        print(f"  cannot be reviewed: version {record['version']} has no package", file=sys.stderr)
        sys.exit(1)
    print(f"  package  sha256 {sha256}")
    return {"version": record["version"], "sha256": sha256, "status": record.get("status")}


def _step_up(body: dict[str, Any]) -> dict[str, Any]:
    # The command line's token stands for the person, so the engine is not expected to ask it for a password.
    # Should it ask, the password is taken from the environment for this one call, and printed nowhere.
    secret = os.environ.get("AIBI_STEP_UP")
    if secret:
        body["step_up"] = secret
    return body


def _show(record: Any) -> None:
    """What a decision answered with: the version, its gates, its package."""
    if not isinstance(record, dict):
        print(f"  {record}")
        return
    if record.get("version"):
        which = " ".join(part for part in (record.get("project_id"), record["version"]) if part)
        print(f"  now      {which} — {_step(record)}")
    if record.get("history"):
        print("  gates    " + " → ".join(h["status"] for h in record["history"]))
    package = record.get("package")
    name = (package.get("exported_to") or package.get("file")) if isinstance(package, dict) else package
    if _sha256(record):
        print(f"  package  {name or ''}  sha256 {_sha256(record)}  (verified: the file cut when the version was "
              "generated)")


def approve(project_id: str, target: str, comment: str, confirm: bool, user: str,
            version: Optional[str] = None) -> int:
    on = bound(project_id, user, version)
    print(f"\n{user} approves it for {target}")
    body = {"target": target, "sha256": on["sha256"], "comment": comment, "confirm": confirm}
    if target == "PROD":
        body = _step_up(body)
    try:
        record = call("POST", f"/projects/{project_id}/versions/{on['version']}/decisions/approve", user,
                      missing_ok=True, json=body)
    except Missing:
        if target == "PROD":
            # The old route published PROD in the same call, as whoever approved; that is precisely what the
            # new road takes apart (ADR 0026), so it is not used in its place.
            print("the running engine has no decision routes: it is older than this command line, and its own "
                  "approval for PROD would publish too. bash ai-bi.sh builds and starts the current engine.",
                  file=sys.stderr)
            return 1
        print("  (the running engine predates the decision routes: its own approval for UAT is the same act)")
        record = call("POST", f"/projects/{project_id}/approve", user,
                      json={"target": target, "comment": comment, "confirm": confirm})
    _show(record)
    if target == "PROD":
        print(f"\nApproved for PROD, not yet published: the audience sees it once the release manager publishes "
              f"it —  bash ai-bi.sh publish {project_id} PROD")
    return 0


def reject(project_id: str, comment: str, user: str, version: Optional[str] = None) -> int:
    on = bound(project_id, user, version)
    print(f"\n{user} sends it back: {comment}")
    try:
        record = call("POST", f"/projects/{project_id}/versions/{on['version']}/decisions/reject", user,
                      missing_ok=True, json={"sha256": on["sha256"], "comment": comment})
    except Missing:
        print("  (the running engine predates the decision routes: its own rejection is the same act)")
        record = call("POST", f"/projects/{project_id}/reject", user, json={"comment": comment})
    _show(record)
    return 0


def _print_steps(steps: list[dict[str, Any]], shown: dict[Any, str]) -> None:
    """The steps of a run that ended since the last look — a publication's or a deployment's, whichever shape."""
    for index, step in enumerate(steps):
        key = step.get("number", index)
        status = step.get("status", "")
        if status in UNDER_WAY or status == "" or shown.get(key) == status:
            continue
        shown[key] = status
        detail = step.get("detail") or (_brief(step["summary"]) if isinstance(step.get("summary"), dict) else "")
        print(f"  {MARK.get(status, '?')} {step.get('title', key)!s:<48} {str(detail)[:70]}")
        if step.get("error"):
            print(f"       {step['error']}")


def _ended(done: dict[str, Any]) -> int:
    for check in done.get("checks") or []:
        print(f"  {'✓' if check.get('status') == 'pass' else '✗'} {check.get('check', ''):<48} "
              f"{str(check.get('detail', ''))[:60]}")
    if done.get("status") == "succeeded":
        url = (done.get("dashboard") or {}).get("url")
        if url:
            print(f"\n{url}")
        return 0
    print(f"\nit did not succeed ({done.get('status')}): {done.get('error')}")
    return 1


def publish(project_id: str, target: str, user: str, version: Optional[str] = None, gate: str = "UAT",
            comment: str = "") -> int:
    """Publish a version: to PROD, in this Superset, or to another Superset (a target). It is a run under
    the engine's one lock, so the call answers with a run id and this follows it to its end."""
    on = bound(project_id, user, version)
    print(f"\n{user} publishes it to {target}")
    body = _step_up({"target": target, "sha256": on["sha256"]})
    if comment:
        body["comment"] = comment
    try:
        started = call("POST", f"/projects/{project_id}/versions/{on['version']}/publish", user,
                       missing_ok=True, json=body)
    except Missing:
        if target == "PROD":
            print("the running engine has no publish route: it is older than this command line. bash ai-bi.sh "
                  "builds and starts the current engine.", file=sys.stderr)
            return 1
        # to another Superset, the deploy route is the same act, and it stays for the command line
        print("  (the running engine predates the publish route: its deploy route is the same act)")
        done = call("POST", f"/projects/{project_id}/versions/{on['version']}/deploy", user,
                    json={"target": target, "gate": gate, "comment": comment})
        _print_steps(done.get("steps") or [], {})
        return _ended(done)
    run_id = started.get("run_id") if isinstance(started, dict) else None
    if not run_id:
        # an engine that answered with the result itself, as the deploy route does
        _print_steps(started.get("steps") or [], {})
        return _ended(started)
    poll = started.get("poll") or started.get("url") or f"/runs/{run_id}"
    print(f"  run {run_id}")
    shown: dict[Any, str] = {}
    deadline = time.monotonic() + 900
    while True:
        done = call("GET", poll, user)
        _print_steps(done.get("steps") or [], shown)
        if done.get("status") not in UNDER_WAY:
            break
        if time.monotonic() > deadline:
            print(f"  still running after 15 minutes; it goes on in the engine:  python -m aibi.cli run {run_id}")
            return 1
        time.sleep(2)
    code = _ended(done)
    if code == 0:
        record = call("GET", f"/projects/{project_id}/versions/{on['version']}", user)
        print(f"{project_id} {record['version']} — {_step(record)}")
    return code


def restore(project_id: str, version: str, user: str) -> int:
    done = call("POST", f"/projects/{project_id}/restore", user, json={"version": version})
    print(f"{done['project_id']} — the dashboard is version {done['restored_version']} again   "
          f"{(done.get('dashboard') or {}).get('url', '')}")
    print("  Superset shows the version as it was validated" if done.get("drift") is None
          else f"  it still differs from the version: {done['drift']}")
    return 0


# ── the registry: read again by the running engine, or judged without it ───────────────────────────────────
def reload(user: str) -> int:
    """Ask the running engine to read the registry again. It builds a new one beside the old, checks it, and
    swaps it in only when it holds together, so a refusal leaves the engine serving what it served."""
    started = time.monotonic()
    status, body = request("POST", "/registry/reload", user)
    took = time.monotonic() - started
    if status == 404 and _reason(body) == "Not Found":
        print("the running engine has no POST /registry/reload: it is older than this command line. "
              "bash ai-bi.sh check judges the registry without it.", file=sys.stderr)
        return 1
    if status >= 400:
        print(f"✗ registry refused ({status}, in {took:.1f} s) — the engine keeps the registry it had:")
        reason = _reason(body)
        for line in (reason if isinstance(reason, str) else json.dumps(reason, ensure_ascii=False)).splitlines():
            print(f"    {line}")
    else:
        print(f"✓ registry reloaded in {took:.1f} s")
        for key, value in (body.items() if isinstance(body, dict) else []):
            if key == "reloaded":
                continue
            shown = ", ".join(f"{k} {v}" for k, v in value.items()) if isinstance(value, dict) else value
            print(f"    {key}: {shown}")
    # the point of a reload that refuses is that nothing stopped: said, not assumed
    alive = requests.get(BASE + "/health", timeout=30).status_code
    print(f"  the engine {'still answers' if alive == 200 else f'answers {alive} on'} /health")
    return 0 if status < 400 else 1


def _registry_files(message: str, root: Path, extra: list[Path]) -> list[Path]:
    """The files a RegistryError is about. A load error names its file; a cross-check names a metric, a
    dataset or a template by id, and the file that defines that id is looked up."""
    found: list[Path] = []
    folders = [root, *extra]
    for name in re.findall(r"(?:^|\s)([\w.\-/]+\.yaml):", message, flags=re.M):
        for folder in folders:
            # a path under the registry when the message gives one, its bare file name otherwise
            here = [folder / name] if (folder / name).is_file() else sorted(folder.rglob(Path(name).name))
            found += [p for p in here if p not in found]
    kinds = {"metric": [root / "metrics"], "dataset": [root / "datasets", *extra], "template": [root / "templates"]}
    for kind, ident in re.findall(r"\b(metric|dataset|template) ([\w.\-]+)", message):
        pattern = re.compile(rf"^\s*id:\s*['\"]?{re.escape(ident)}['\"]?\s*$", re.M)
        for folder in kinds[kind]:
            for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
                if path not in found and pattern.search(path.read_text(encoding="utf-8")):
                    found.append(path)
    for word, path in (("rbac:", root / "security" / "rbac.yaml"), ("brand", root / "design" / "tokens.yaml")):
        if word in message and path not in found:
            found.append(path)
    return found


def _dbt_parse(dbt_dir: Path) -> tuple[bool, str, Optional[dict[str, Any]], float]:
    """dbt's own reading of the governed project, on a copy: nothing is built and nothing is connected to."""
    work = Path(tempfile.mkdtemp(prefix="dbt-check-")) / "dbt"
    started = time.monotonic()
    try:
        shutil.copytree(dbt_dir, work, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages", ".user.yml",
                                                                      "__pycache__"))
        # `parse` renders the profile but opens no connection, so these need only exist
        env = {**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"}
        for name, value in (("DBT_TARGET", "prod"), ("DBT_HOST", "devkit-db"), ("DBT_USER", "check"),
                            ("DBT_PASSWORD", "check"), ("DBT_DBNAME", "devkit")):
            env.setdefault(name, value)
        done = subprocess.run(["dbt", "--no-use-colors", "parse", "--project-dir", str(work),
                               "--profiles-dir", str(work / "profiles"), "--target", "prod"],
                              cwd=str(work), env=env, capture_output=True, text=True, timeout=300)
        output = (done.stdout or "") + (done.stderr or "")
        manifest_file = work / "target" / "manifest.json"
        manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if done.returncode == 0 and \
            manifest_file.exists() else None
        return done.returncode == 0, output, manifest, time.monotonic() - started
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc), None, time.monotonic() - started
    finally:
        shutil.rmtree(work.parent, ignore_errors=True)


def check(registry_dir: Path, dbt_dir: Optional[Path], generated_dir: Path, prod_manifest: Path,
          label: str) -> int:
    """What the engine would say of this registry and this dbt project at its next start — in seconds, and
    without stopping it."""
    from aibi.registry import Registry, RegistryError

    started = time.monotonic()
    failed = False
    registry = None
    try:
        registry = Registry(registry_dir, generated_dir=generated_dir if generated_dir.is_dir() else None,
                            prod_manifest=prod_manifest if prod_manifest.exists() else None)
        print(f"✓ registry   {label}: {len(registry.datasets)} datasets, {len(registry.metrics)} metrics, "
              f"{len(registry.templates)} templates — they hold together")
    except RegistryError as exc:
        failed = True
        message = str(exc)
        print(f"✗ registry   {label}: refused — the engine would not start on it, and a reload would keep "
              "the registry it has")
        print("  RegistryError: " + message.replace("\n", "\n  "))
        for path in _registry_files(message, registry_dir, [generated_dir]):
            shown = f"{label}/{path.relative_to(registry_dir).as_posix()}" if registry_dir in path.parents \
                else f"{path} (a dataset the engine generated)"
            print(f"  in {shown}")

    if dbt_dir is not None:
        ok, output, manifest, took = _dbt_parse(dbt_dir)
        if ok:
            models = {n.get("alias") or n["name"] for n in (manifest or {}).get("nodes", {}).values()
                      if n.get("resource_type") in ("model", "seed")}
            print(f"✓ dbt parse  governance/dbt: {len(models)} models and seeds ({took:.0f} s)")
            # what the registry says dbt builds, against what dbt says it has — the file is named for each
            if registry is not None:
                for dataset in registry.datasets.values():
                    # a generated dataset's model lives on its project's branch, built in bi_dev: not here
                    if dataset.source_type == "dbt" and dataset.source_model and dataset.source_model not in models \
                            and not dataset.project:
                        failed = True
                        print(f"✗ dataset {dataset.id}: its source_model {dataset.source_model} is not a dbt model  "
                              f"(in {label}/datasets/)")
                for metric in registry.metrics.values():
                    for model in metric.lineage.dbt_models:
                        if model not in models:
                            failed = True
                            print(f"✗ metric {metric.id}: lineage.dbt_models names {model}, which is not a dbt "
                                  f"model  (in {label}/metrics/{metric.id}.yaml)")
        else:
            failed = True
            print(f"✗ dbt parse  governance/dbt: refused ({took:.0f} s)")
            for line in [ln for ln in output.splitlines() if ln.strip()][-15:]:
                print(f"    {line}")
    # reload reads the mounted governance/registry, never a copy checked here
    after = (" — bash ai-bi.sh reload gives it to the running engine" if label == "governance/registry" else
             " — the running engine reads governance/registry: a copy reaches it once copied there, then reload")
    print(f"{'refused' if failed else 'passed'} in {time.monotonic() - started:.0f} s" + ("" if failed else after))
    return 1 if failed else 0


# The order in which a classification is more sensitive, as rbac.yaml's clearances read it.
SENSITIVITY = ["public", "internal", "confidential", "sensitive", "pii"]
METRIC = """\
# {name} — written by `ai-bi.sh metric new` on {today}, on the dataset {dataset}.
#
# NOT READY UNTIL ITS EXPRESSION IS WRITTEN. The registry refuses this file while `expression` is empty, on
# purpose: a metric without a formula must not load. Write it, name the columns it reads in
# `lineage.columns`, then:  bash ai-bi.sh check   and   bash ai-bi.sh reload
metric:
  id: {id}
  name: {name}
  # The SQL aggregate over {dataset}'s columns, e.g. "SUM(active_users)". Measures of {dataset}:
  #   {measures}
  expression:
  # How it rolls up, in words the Studio shows: sum, ratio, daily_average, weighted_average.
  aggregation: sum
  # What it may be broken down by — enforced. Every time and dimension column of {dataset}; keep those
  # it means something along.
  dimensions: [{dimensions}]
  format: "#,##0"
  unit: ""
  # A new metric is not certified: certifying it is a decision of its owner, written here by hand.
  certified: false
  owner: {owner}
  version: "0.1"
  documentation: >
    What it measures, for a person who reads it on a dashboard.
  # The words a request uses for it: this list is how « … » in a request finds the metric.
  synonyms: []
  # Do its values for the parts add up to its value for the whole? A score or a rate does not.
  additive: false
  # Who may be shown it. Set to the most sensitive of {dataset}'s measures; lower it only on purpose.
  classification: {classification}
  lineage:
    datasets: [{dataset}]
    # The columns the expression reads; each must be a column of {dataset}.
    columns: []
    dbt_models: [{models}]
"""


def metric_new(metric_id: str, dataset_id: str, registry_dir: Path, label: str) -> int:
    """A metric's file with every field the registry requires, filled from its dataset where it can be.
    Only the expression is left to write, and the registry refuses the file until it is."""
    import yaml

    if not re.fullmatch(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*", metric_id):
        print(f"« {metric_id} » is not a metric id: <domain>.<name>, in lower case, e.g. cem.dropped_calls",
              file=sys.stderr)
        return 2
    target = registry_dir / "metrics" / f"{metric_id}.yaml"
    if target.exists():
        print(f"{label}/metrics/{target.name} exists already: a metric is changed in its file, not scaffolded "
              "again", file=sys.stderr)
        return 1
    datasets: dict[str, dict[str, Any]] = {}
    for path in sorted((registry_dir / "datasets").glob("*.yaml")):
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        ident = (doc.get("dataset") or {}).get("id")
        if ident:
            datasets[ident] = doc
    for path in sorted((registry_dir / "metrics").glob("*.yaml")):
        if re.search(rf"^\s*id:\s*['\"]?{re.escape(metric_id)}['\"]?\s*$", path.read_text(encoding="utf-8"), re.M):
            print(f"{metric_id} is already defined, in {label}/metrics/{path.name}", file=sys.stderr)
            return 1
    doc = datasets.get(dataset_id)
    if doc is None:
        print(f"no governed dataset is registered as {dataset_id}. A metric is defined on one of: "
              + ", ".join(sorted(datasets)), file=sys.stderr)
        return 1
    dataset, columns = doc["dataset"], doc.get("columns") or {}
    measures = [n for n, c in columns.items() if (c or {}).get("role") == "measure"]
    dimensions = [n for n, c in columns.items() if (c or {}).get("role") in ("time", "dimension")]
    classes = [(columns[n] or {}).get("classification", "internal") for n in (measures or list(columns))]
    classification = max(classes, key=lambda c: SENSITIVITY.index(c) if c in SENSITIVITY else 1, default="internal")
    models = [dataset["source_model"]] if dataset.get("source_type") == "dbt" and dataset.get("source_model") else []
    name = metric_id.split(".", 1)[1].replace("_", " ").title()
    text = METRIC.format(id=metric_id, name=name, today=date.today().isoformat(), dataset=dataset_id,
                         measures=", ".join(measures) or "(none: a count over rows is still possible)",
                         dimensions=", ".join(dimensions), owner=dataset.get("owner", ""),
                         classification=classification, models=", ".join(models))
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"wrote {label}/metrics/{target.name}")
    print("  next: write its expression and lineage.columns, then  bash ai-bi.sh check  and  bash ai-bi.sh reload")
    return 0


def dbt_status(state_dir: Path) -> int:
    """What the last dbt build wrote about itself — passed or failed, when, and what failed."""
    candidates = [state_dir / name for name in ("build_status.json", "build-status.json")]
    candidates += sorted(p for p in state_dir.glob("*status*.json") if p not in candidates)
    status_file = next((p for p in candidates if p.exists()), None)
    if status_file is None:
        print(f"the build wrote no status file in {state_dir}: what is there is "
              + (", ".join(sorted(p.name for p in state_dir.iterdir())) if state_dir.is_dir() else "nothing"))
        return 1
    body = json.loads(status_file.read_text(encoding="utf-8"))
    print(f"{status_file.name}:")
    for key, value in body.items():
        print(f"  {key:<16} {json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value}")
    ok = str(body.get("status", "")).lower() in ("pass", "passed", "success", "succeeded", "ok")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="aibi", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("demo", "generate", "run", "project", "approve", "reject", "publish", "restore", "discard", "audit",
                 "health", "people", "person", "compatibility", "validate", "commit", "deploy", "targets",
                 "deployments", "reload", "check", "metric-new", "dbt-status"):
        command = sub.add_parser(name)
        command.add_argument("--user", default="dev.user")
        if name == "generate":
            command.add_argument("prompt")
        if name == "run":
            command.add_argument("run_id")
        if name in ("project", "approve", "reject", "publish", "restore", "discard", "validate", "commit", "deploy",
                    "deployments"):
            command.add_argument("project_id")
        if name in ("deploy", "restore"):
            command.add_argument("version")
        if name == "deploy":
            command.add_argument("--to", required=True, help="a target of this service's environment")
            command.add_argument("--gate", choices=["UAT", "PROD"], default="UAT")
            command.add_argument("--comment", default="")
        if name == "approve":
            command.add_argument("target", choices=["UAT", "PROD"])
            command.add_argument("--confirm", action="store_true")
        if name == "publish":
            command.add_argument("target", help="PROD, in this Superset, or a target of this service's environment")
            command.add_argument("--gate", choices=["UAT", "PROD"], default="UAT",
                                 help="for an engine older than the publish route only")
        if name in ("approve", "reject", "publish"):
            command.add_argument("--version", help="the version decided on; by default the latest")
        if name in ("approve", "reject", "commit", "publish"):
            command.add_argument("--comment", default="")
        if name == "person":
            command.add_argument("username")
        if name == "audit":
            command.add_argument("--project")
            command.add_argument("--request")
            command.add_argument("--limit", type=int, default=40)
        if name in ("check", "metric-new"):
            command.add_argument("--registry", type=Path,
                                 default=Path(os.environ.get("AIBI_REGISTRY_DIR", "/app/governance/registry")))
            command.add_argument("--label", default="governance/registry",
                                 help="how the registry's folder is named to the person reading")
        if name == "check":
            command.add_argument("--dbt", type=Path,
                                 default=Path(os.environ.get("AIBI_DBT_PROJECT_DIR", "/app/governance/dbt")))
            command.add_argument("--no-dbt", action="store_true")
        if name == "metric-new":
            command.add_argument("metric_id")
            command.add_argument("--on", required=True, dest="dataset", help="the governed dataset it is computed on")
    args = parser.parse_args()

    if args.command == "health":
        print(json.dumps(requests.get(BASE + "/health", timeout=30).json(), indent=2))
    elif args.command == "demo":
        return generate(DEMO, args.user)
    elif args.command == "generate":
        return generate(args.prompt, args.user)
    elif args.command == "validate":
        validate(args.project_id, args.user)
    elif args.command == "commit":
        return commit(args.project_id, args.comment, args.user)
    elif args.command == "targets":
        found = call("GET", "/targets", args.user)
        if not found:
            print("no deployment target is configured. A target is a Superset somewhere else, named in this\n"
                  "service's environment: AIBI_TARGET_<NAME>_URL, _USER, _PASSWORD, _DB_NAME, _DB_URI, and\n"
                  "_GATE=UAT for one that takes versions approved for UAT (without it, a target is held to PROD).")
            return 1
        for target in found:
            # the gate is the target's: a version reaches it only once approved for that gate, whatever was asked
            print(f"{target['name']:<12} needs {target.get('gate', 'PROD'):<4}  {target['url']}  "
                  f"({target['database']})"
                  + ("" if target["from_studio"] else "  — the command line only"))
    elif args.command == "deployments":
        for one in call("GET", f"/projects/{args.project_id}/deployments", args.user):
            print(f"{one['started_at']}  {one['version']} → {one['target']:<10} {one['status']:<10} "
                  f"by {one['by']}" + (f"  — {one['error'][:90]}" if one.get("error") else ""))
    elif args.command == "deploy":
        # an alias of publishing to a target, kept for whatever already types it
        return publish(args.project_id, args.to, args.user, args.version, args.gate, args.comment)
    elif args.command == "publish":
        return publish(args.project_id, args.target, args.user, args.version, args.gate, args.comment)
    elif args.command == "run":
        print(json.dumps(follow(args.run_id, args.user), indent=2, ensure_ascii=False))
    elif args.command == "project":
        print(json.dumps(call("GET", f"/projects/{args.project_id}", args.user), indent=2, ensure_ascii=False))
    elif args.command == "approve":
        return approve(args.project_id, args.target, args.comment, args.confirm, args.user, args.version)
    elif args.command == "reject":
        return reject(args.project_id, args.comment, args.user, args.version)
    elif args.command == "restore":
        return restore(args.project_id, args.version, args.user)
    elif args.command == "reload":
        return reload(args.user)
    elif args.command == "check":
        return check(args.registry, None if args.no_dbt else args.dbt,
                     Path(os.environ.get("AIBI_STATE_DIR", "/var/lib/ai-bi")) / "registry" / "datasets",
                     Path(os.environ.get("AIBI_DBT_PROD_STATE", "/var/lib/dbt-prod")) / "manifest.json", args.label)
    elif args.command == "metric-new":
        return metric_new(args.metric_id, args.dataset, args.registry, args.label)
    elif args.command == "dbt-status":
        return dbt_status(Path(os.environ.get("AIBI_DBT_PROD_STATE", "/var/lib/dbt-prod")))
    elif args.command == "compatibility":
        found = call("GET", "/compatibility", args.user)
        own = found["sharpsight_ai_bi"]
        print(f"  {'sharpsight ai-bi':<14} running {own['running']:<10} matrix written for {own['matrix_written_for']}")
        for name, body in found["components"].items():
            if body.get("status") == "not_used":
                print(f"  {name:<14} not used      {body.get('note', '')}")
            else:
                print(f"  {name:<14} running {str(body['running']):<10} tested with {', '.join(body['tested']):<8} "
                      f"→ {body['verdict']}")
        print("  connectors     " + ", ".join(f"{n}: {b['status'].replace('_', ' ')}" for n, b in found["connectors"].items()))
        print("  " + ("everything running is a tested version" if found["ok"]
                      else "UNTESTED: " + "; ".join(found["untested"])))
    elif args.command == "discard":
        done = call("POST", f"/projects/{args.project_id}/discard", args.user)
        print(f"{done['project_id']} discarded — {done['removed_from_bi_engine']} assets removed from the BI engine"
              + (f", generated datasets unregistered: {', '.join(done['generated_datasets'])}"
                 if done["generated_datasets"] else ""))
    elif args.command == "people":
        done = call("POST", "/people/sync", args.user)
        for change in done["changed"]:
            print(f"  {change['account']:<22} granted {', '.join(change['granted']) or '—'}; "
                  f"withdrawn {', '.join(change['withdrawn']) or '—'}  ({change['why']})")
        for same in done["unchanged"]:
            print(f"  {same['account']:<22} already holds {', '.join(same['roles'])}")
        if done["without_an_account"]:
            print("  no account in the BI engine yet: " + ", ".join(done["without_an_account"])
                  + "   (bash ai-bi.sh person <name>)")
        if not (done["changed"] or done["unchanged"] or done["without_an_account"]):
            print("  nobody to bring up to date")
    elif args.command == "person":
        made = call("POST", f"/people/{args.username}", args.user)
        print(f"  account   {made['account']}")
        print(f"  roles     {', '.join(made['roles'])}")
        print(f"  password  {made['password']}     ({made['note']})")
    elif args.command == "audit":
        params = {k: v for k, v in (("project_id", args.project), ("request_id", args.request),
                                    ("limit", args.limit)) if v}
        for record in call("GET", "/audit", args.user, params=params):
            what = record["detail"].get("purpose") or record["detail"].get("error") or ""
            print(f"{record['seq']:>5} {record['timestamp']} {record['actor']:<6} {record['user']:<16} "
                  f"{record['action']:<34} {record['outcome']:<8} {str(what)[:60]}")
        print(json.dumps(call("GET", "/audit/verify", args.user)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
