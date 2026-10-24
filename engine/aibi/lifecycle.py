"""A BI project's life after it is generated: versions, the .ssbi package, DEV → UAT → PROD, restore.

  DEV   the AI and the developer create and modify. A generation that passes validation ends here as
        READY_FOR_REVIEW.
  UAT   a reviewer approves. Refused unless the version's validation passed AND the dashboard in the BI
        engine is still the one that was validated — same content, whatever ids the engine gave it
        (canonical_assets). The .ssbi package is built here.
  PROD  an explicit approval by a reviewer who did not make the version, then a publication by a release
        manager who did not approve it (ADR 0026). What ships is the package UAT built — its checksum is
        verified again — not whatever the BI engine holds that day.

People are shown three steps over these gates — Draft, In review, Live (models.step) — and the gates stay.

WHAT THIS KIT DOES NOT HAVE: three BI engines and three warehouses. There is one Superset and one PostgreSQL,
so a promotion here is the gate, the package, the record and a visible mark on the dashboard — not a copy onto
other machines. The package is what an installer on a real UAT or PROD would be given, which is the point of
building and checksumming it.

A project's folder in the `bi-projects` repository IS the package layout (manifest, dbt/, semantic/,
datasets/, metrics/, superset/, dashboards/, charts/, security/, tests/, documentation/): a version is a
commit of that folder, and a package is that commit, zipped, with the commit named in its manifest.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional, Union

import yaml

from . import __version__
from .models import (HELD, Approval, DashboardSpec, ModelPlan, ProjectVersion, StatusChange, ValidationReport,
                     contributors_of, utcnow)
from .policy_engine import STATE_CODES, Identity, PolicyError
from .store import version_key
from .tools import ToolContext, Toolbox

# Set by a promotion, on purpose, after validation: they are governance marks, not content. `tags` is how the
# gate a project stands at is shown in Superset's own lists (superset_view.py) — and a tag a person adds there
# changes what a dashboard is filed under, not what it shows. An export carries them (measured on 6.1).
_GOVERNANCE_KEYS = ("certified_by", "certification_details", "published", "is_managed_externally", "external_url",
                    "tags")


class LifecycleError(Exception):
    pass


class VersionConflict(LifecycleError):
    """A decision named a version that is not the latest, or a package that is not the one the version holds:
    what the person was shown is no longer what would be decided on (409)."""


def _meaningful(value: Any) -> Any:
    """A document without its empties. The BI engine writes « nothing » five ways — null, an empty string,
    an empty list, an empty mapping, and the TEXT « {} » — and moves between them on its own: refreshing a
    dataset turned every column's `expression: null` into `expression: ''`, copying a dashboard gave it
    `default_filters: '{}'` and importing it took that away again. Each time, a dashboard nobody had touched
    was reported as changed."""
    if isinstance(value, dict):
        kept = {k: _meaningful(v) for k, v in value.items()}
        return {k: v for k, v in kept.items() if v not in (None, "", [], {}, "{}", "[]")}
    if isinstance(value, list):
        return [_meaningful(v) for v in value]
    return value


# What the engine assigns, or derives, and a person did not decide.
_ENGINE_KEYS = ("uuid", "theme_uuid", "database_uuid", "version")
_DERIVED_METADATA = ("color_scheme_domain", "shared_label_colors", "map_label_colors", "chart_configuration",
                     "global_chart_configuration")


def canonical_assets(bundle: bytes) -> dict[str, Any]:
    """A dashboard export, re-told without anything the BI engine assigned: every chart is named by its PLACE
    on the dashboard, every dataset by its table, and numeric ids, uuids and file names are gone.

    Two exports are the same here exactly when a reviewer would call the dashboards the same. That matters
    the day a chart is deleted and re-created — by a restore, or by a failed regeneration being put back:
    the engine gives it a new id, the export names its file after that id, and a byte-level comparison
    would refuse, as « changed after validation », a dashboard that is identical."""
    documents: dict[str, Any] = {}
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        for name in archive.namelist():
            inner = name.split("/", 1)[-1]
            if name.endswith("/") or "/" not in inner:          # metadata.yaml, tags.yaml: about the export
                continue
            document = yaml.safe_load(archive.read(name))
            if isinstance(document, dict):
                documents[inner] = document

    tables = {doc.get("uuid"): f"{doc.get('schema')}.{doc.get('table_name')}"
              for path, doc in documents.items() if path.startswith("datasets/")}
    place_by_uuid: dict[Any, str] = {}
    place_by_id: dict[Any, str] = {}
    for path, doc in documents.items():
        if path.startswith("dashboards/"):
            for key, entry in (doc.get("position") or {}).items():
                if isinstance(entry, dict) and entry.get("type") == "CHART":
                    place_by_uuid[entry.get("meta", {}).get("uuid")] = key
                    place_by_id[entry.get("meta", {}).get("chartId")] = key

    def places(ids: Any) -> list[str]:
        return sorted(place_by_id.get(i, f"chart {i}") for i in (ids or []))

    def strip(doc: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in doc.items() if k not in _ENGINE_KEYS and k not in _GOVERNANCE_KEYS}

    told: dict[str, Any] = {}
    for path, doc in documents.items():
        kind = path.split("/", 1)[0]
        body = strip(doc)
        if kind == "dashboards":
            position = {}
            for key, entry in (body.get("position") or {}).items():
                if isinstance(entry, dict) and entry.get("type") == "CHART":
                    entry = {**entry, "meta": {k: v for k, v in entry.get("meta", {}).items()
                                               if k not in ("chartId", "uuid")}}
                position[key] = entry
            metadata = {k: v for k, v in (body.get("metadata") or {}).items() if k not in _DERIVED_METADATA}
            filters = []
            for flt in metadata.get("native_filter_configuration") or []:
                flt = dict(flt)
                flt["chartsInScope"] = places(flt.get("chartsInScope"))
                scope = dict(flt.get("scope") or {})
                scope["excluded"] = places(scope.get("excluded"))
                flt["scope"] = scope
                flt["targets"] = [{**{k: v for k, v in target.items() if k not in ("datasetUuid", "datasetId")},
                                   "dataset": tables.get(target.get("datasetUuid"))}
                                  if target else target for target in flt.get("targets") or []]
                filters.append(flt)
            metadata["native_filter_configuration"] = filters
            told[f"dashboard {body.get('slug') or body.get('dashboard_title')}"] = {
                **body, "position": position, "metadata": metadata}
        elif kind == "charts":
            place = place_by_uuid.get(doc.get("uuid"), f"{doc.get('slice_name')} ({doc.get('viz_type')})")
            params = {k: v for k, v in (body.get("params") or {}).items()
                      if k not in ("datasource", "slice_id", "dashboards")}
            body.pop("dataset_uuid", None)
            told[f"chart {place}"] = {**body, "params": params, "dataset": tables.get(doc.get("dataset_uuid"))}
        elif kind == "datasets":
            told[f"dataset {doc.get('schema')}.{doc.get('table_name')}"] = body
        elif kind == "databases":
            told[f"database {doc.get('database_name')}"] = body
    return _meaningful(told)


def asset_version(bundle: bytes) -> str:
    """The fingerprint of a dashboard as validated: a hash of its content (canonical_assets), and of nothing
    else — not the export's timestamped folder, not the marks a promotion sets, not an id."""
    told = canonical_assets(bundle)
    return "sha256:" + hashlib.sha256(json.dumps(told, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def _dump(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=110),
                    encoding="utf-8", newline="\n")


class Lifecycle:
    def __init__(self, tools: Toolbox, exports_dir: Path):
        self.tools = tools
        self.store = tools.store
        self.registry = tools.registry
        self.git = tools.git
        self.superset = tools.superset
        self.audit = tools.audit
        self.packages_dir = tools.state_dir / "packages"
        self.exports_dir = exports_dir
        tools.packager = self.package_latest          # what the create_deployment_package tool asks

    # ── versions ────────────────────────────────────────────────────────────────────────────────────────────
    def next_version(self, project_id: str) -> str:
        latest = self.store.latest_version(project_id)
        if latest is None:
            return "1.0.0"
        major, minor, _ = version_key(latest.version)
        return f"{major}.{minor + 1}.0"

    def store_version(self, ctx: ToolContext, requirement: dict[str, Any], report: ValidationReport,
                      dbt_results: list[dict[str, Any]], notes: list[str],
                      history: Optional[list[StatusChange]] = None) -> ProjectVersion:
        """Write everything this version IS into the project's folder. Nothing is committed yet.
        `history`: the gates the run went through to get here; the version carries them on."""
        body = self.tools.project(ctx)
        project_id = body["project_id"]
        spec = DashboardSpec(**body["spec"])
        template = self.registry.template(spec.dashboard.template)
        version = self.next_version(project_id)
        if spec.dashboard.version != version:
            # a specification that came with its own number (« 1.0 ») is stored under the engine's
            spec.dashboard.version = version
            body["spec"] = spec.model_dump()
            self.tools.save_project(body)
        folder = self.git.project_dir(project_id)
        for entry in folder.iterdir():                       # the folder is this version, not a pile of them
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()

        datasets = [self.registry.dataset(ds) for ds in spec.datasets()]
        metrics = [self.registry.metric(m) for m in spec.metrics()]
        plan = ModelPlan(**body["model_plan"]) if body.get("model_plan") else None
        if plan:
            datasets += [self.registry.dataset(j.dataset) for j in plan.joins
                         if j.dataset not in {d.id for d in datasets}]

        _dump(folder / "dashboards" / f"{spec.dashboard.id}.spec.yaml", spec.model_dump(exclude_none=True))
        _dump(folder / "dashboards" / "requirement.yaml", requirement)
        for dataset in datasets:
            document = dataset.model_dump(exclude_none=True)
            _dump(folder / "datasets" / f"{dataset.id}.yaml", {"dataset": {k: v for k, v in document.items() if k != "columns"},
                                                               "columns": document["columns"]})
        for metric in metrics:
            _dump(folder / "metrics" / f"{metric.id}.yaml", {"metric": metric.model_dump(exclude_none=True)})

        # dbt: what was generated, and exactly which governed project it was built against
        dbt_info = body.get("dbt") or {}
        dbt_document: dict[str, Any] = {"governed_project_commit": self.git.dbt.git("rev-parse", "main"),
                                        "generated": bool(plan)}
        if plan:
            workspace = self.git.workspaces / project_id / "dbt"
            for entry in dbt_info.get("files", []):
                target = folder / "dbt" / entry["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(workspace / entry["path"], target)
            dbt_document.update(branch=dbt_info.get("branch"), commit=dbt_info.get("commit"),
                                model=plan.name, plan=plan.model_dump())
        _dump(folder / "dbt" / "dbt.yaml", dbt_document)

        lineage = {"metrics": {}, "datasets": {}}
        for metric in metrics:
            lineage["metrics"][metric.id] = {"version": metric.version, "certified": metric.certified,
                                             "expression": metric.expression, **metric.lineage.model_dump()}
        for dataset in datasets:
            node = self.store.lineage_for(dataset.source_model) or {}
            lineage["datasets"][dataset.id] = {
                "version": dataset.version, "certified": dataset.certified, "relation": dataset.relation,
                "dbt_model": dataset.source_model, "derived_from": dataset.derived_from,
                "built_from": [p["name"] for p in node.get("depends_on", [])],
                "tests": node.get("tests", [])}
        _dump(folder / "semantic" / "lineage.yaml", lineage)

        identity = ctx.identity
        policy = self.tools.policy
        used = [self.registry.dataset(ds) for ds in spec.datasets()]
        audience = policy.audience(used, metrics)
        _dump(folder / "security" / "access.yaml", {
            "requested_by": identity.user, "tenant": identity.tenant, "roles": list(identity.roles),
            # who the dashboard is for, and the rows each of them sees — as SharpSight's RBAC says it
            "audience": audience,
            # each metric's own classification: the audience is the roles cleared for every one of them
            "metrics": {m.id: m.classification for m in metrics},
            "datasets": {d.id: {"tenant": d.tenant,
                                "classifications": {name: col.classification for name, col in d.columns.items()},
                                "row_level_policies": {role: clause for role in audience
                                                       if (clause := policy.role_row_policy(role, d))}}
                         for d in datasets},
            # the same, as it was set in the BI engine
            "bi_engine": {"connection": {"name": self.tools._bi_database[0], "read_only": True},
                          "dashboard_roles": [self.tools.engine_role(r) for r in audience],
                          "row_level_rules": [self.tools.rule_name(r["role"], r["dataset"])
                                              for r in policy.row_rules(used, metrics)]},
            # what may leave the BI engine as a file, and for whom (governance/registry/policies.yaml)
            "export": self.registry.policies.get("security", {}).get("export", {})})

        # the BI engine's own export: charts and dashboards where a reviewer expects them, the rest together
        bundle = self.superset.export_dashboard(body["engine"]["dashboard"]["id"])
        (folder / "superset").mkdir(parents=True, exist_ok=True)
        (folder / "superset" / "dashboard_export.zip").write_bytes(bundle)
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            for name in archive.namelist():
                inner = name.split("/", 1)[-1]
                if name.endswith("/") or not inner:
                    continue
                top = inner.split("/", 1)[0]
                target = folder / inner if top in ("charts", "dashboards") else folder / "superset" / inner
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))

        (folder / "tests").mkdir(parents=True, exist_ok=True)
        (folder / "tests" / "validation_report.json").write_text(
            json.dumps({"summary": report.summary(), "checks": [c.model_dump() for c in report.checks]},
                       indent=2, ensure_ascii=False), encoding="utf-8", newline="\n")
        (folder / "tests" / "dbt_results.json").write_text(json.dumps(dbt_results, indent=2), encoding="utf-8",
                                                           newline="\n")

        documentation = folder / "documentation"
        documentation.mkdir(parents=True, exist_ok=True)
        shots = []
        for render in self.tools.evidence.get(project_id, {}).get("renders", []):
            if render.screenshot and Path(render.screenshot).exists():
                shutil.copy2(render.screenshot, documentation / Path(render.screenshot).name)
                shots.append(Path(render.screenshot).name)
        (documentation / "README.md").write_text(
            self._readme(spec, template, metrics, datasets, plan, report, notes, version, shots),
            encoding="utf-8", newline="\n")

        record = ProjectVersion(
            project_id=project_id, version=version, created_by=identity.user, request_id=ctx.request_id,
            status=history[-1].status if history else "DRAFT", history=list(history or []),
            title=spec.dashboard.title, dbt_commit=dbt_info.get("commit") or dbt_document["governed_project_commit"],
            superset_asset_version=asset_version(bundle),
            dataset_versions={d.id: d.version for d in datasets},
            metric_versions={m.id: m.version for m in metrics},
            template_version=f"{template.id}@{template.version}",
            dashboard=body["engine"]["dashboard"], validation=report.summary(),
            built_with={"sharpsight_ai_bi": __version__, "superset": self.superset.version()},
            # who made it, besides whoever submits it: everyone who saved the draft, and anyone the commit
            # recorded as an editor in Superset. None of them decides on it (policy_engine.judge).
            contributors=contributors_of(body.get("draft"), *(body.get("superset_editors") or [])))
        _dump(folder / "manifest.yaml", self._manifest(record))
        return record

    @staticmethod
    def _manifest(record: ProjectVersion, **extra: Any) -> dict[str, Any]:
        # No status here: a version moves through the gates, and what it IS does not change when it does.
        return {"format": "ssbi/1", "project_id": record.project_id, "version": record.version,
                "title": record.title, "created_by": record.created_by, "created_at": record.created_at, "request_id": record.request_id,
                "dbt_commit": record.dbt_commit, "superset_asset_version": record.superset_asset_version,
                "dataset_versions": record.dataset_versions, "metric_versions": record.metric_versions,
                "template_version": record.template_version, "built_with": record.built_with,
                "validation": record.validation, **extra}

    def _readme(self, spec, template, metrics, datasets, plan, report, notes, version, shots) -> str:
        summary = report.summary()
        lines = [f"# {spec.dashboard.title}", "",
                 f"BI project `{spec.dashboard.id}` · version {version} · template `{template.id}@{template.version}`",
                 "", f"> {spec.dashboard.description}", "", "## What it shows", "",
                 "| Slot | Visualization | Metric | By | Dataset |", "|---|---|---|---|---|"]
        for c in spec.components:
            lines.append(f"| {c.slot} | {c.type} | {c.metric} | {c.dimension or '—'} | {c.dataset} |")
        lines += ["", "Filters: " + (", ".join(spec.filters) or "none")]
        titled = [s for s in self.tools.dashboards.sections(spec, template) if s["declared"]]
        if titled:
            lines += ["", "## Sections", ""]
            for s in titled:
                lines.append(f"- **{s['title'] or s['id']}**" + (f" — {s['description']}" if s["description"] else "")
                             + (f" · owner {s['owner']}" if s["owner"] else "")
                             + (f" · filters: {', '.join(s['filters'])}" if s["filters"] else "")
                             + (" · HIDDEN" if s["visibility"] == "hidden" else ""))
        lines += ["", "## Metrics", ""]
        for m in metrics:
            lines += [f"**{m.name}** (`{m.id}` v{m.version}, {'certified' if m.certified else 'NOT certified'}, "
                      f"owner {m.owner})", "", f"    {m.expression}", "", " ".join(m.documentation.split()), ""]
        lines += ["## Datasets", ""]
        for d in datasets:
            mark = "certified" if d.certified else "generated, NOT certified" if d.generated_by else "not certified"
            lines.append(f"- `{d.id}` v{d.version} — {mark} — `{d.relation}` — {d.description.strip()}")
        if plan:
            lines += ["", "## Generated transformation", "",
                      f"`{plan.name}` — {plan.reason}. It is built on the project's own branch into the "
                      "development schema, and reaches the governed dbt project only when a person merges it."]
        lines += ["", "## Validation", "",
                  f"{summary['checks']} checks, {summary['failures']} failed, {summary['warnings']} warnings.", "",
                  "| Category | Pass | Warn | Fail | Skipped |", "|---|---|---|---|---|"]
        for category, counts in summary["by_category"].items():
            lines.append(f"| {category} | {counts['pass']} | {counts['warn']} | {counts['fail']} | {counts['skipped']} |")
        if notes:
            lines += ["", "## Notes from the generation", ""] + [f"- {n}" for n in notes]
        for shot in shots:
            lines += ["", f"![{shot}]({shot})"]
        return "\n".join(lines) + "\n"

    def commit_version(self, ctx: ToolContext, record: ProjectVersion) -> ProjectVersion:
        message = (f"{record.project_id} {record.version}: {record.title}\n\n"
                   f"Request {record.request_id} by {record.created_by}\n"
                   f"Template {record.template_version} · dbt {record.dbt_commit[:12] if record.dbt_commit else '-'}\n"
                   f"Superset assets {record.superset_asset_version}")
        record.git_commit = self.tools.commit_project_version(ctx, message=message)["commit"]
        self.git.tag_project(record.project_id, record.version, "", f"{record.project_id} {record.version}")
        self.store.save_version(record)
        return record

    def mark_ready(self, ctx: ToolContext, record: ProjectVersion) -> ProjectVersion:
        if not record.validation.get("passed"):
            raise LifecycleError("a version whose validation failed cannot be offered for review")
        summary = record.validation
        record.move("READY_FOR_REVIEW", by="sharpsight-ai",
                    note=f"{summary.get('checks')} checks, none failed, {summary.get('warnings')} warning(s); "
                         f"requested by {ctx.identity.user}")
        self.store.save_version(record)
        self.audit.record(action="version:ready_for_review", user=ctx.identity.user, request_id=ctx.request_id,
                          actor="ai", ai_model=ctx.ai_model, project_id=record.project_id,
                          validation=record.validation, git_commit=record.git_commit,
                          metrics=list(record.metric_versions), datasets=list(record.dataset_versions),
                          visual_qa=summary.get("by_category", {}).get("visual"),
                          detail={"version": record.version, "git_commit": record.git_commit,
                                  "dbt_commit": record.dbt_commit,
                                  "superset_asset_version": record.superset_asset_version})
        return record

    # ── the package ─────────────────────────────────────────────────────────────────────────────────────────
    def build_package(self, record: ProjectVersion) -> dict[str, Any]:
        """<project>-<version>.ssbi: the project's folder AS COMMITTED, with the commit named in its manifest."""
        # straight from the commit, as bytes: what is zipped is what was committed, not what lies in the folder
        done = subprocess.run(["git", "-c", "safe.directory=*", "archive", "--format=tar",
                               f"{record.git_commit}:{record.project_id}"],
                              cwd=str(self.git.projects.path), capture_output=True)
        if done.returncode != 0:
            raise LifecycleError("the version's commit could not be read: " + done.stderr.decode()[:200])
        files: dict[str, bytes] = {}
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            for member in archive.getmembers():
                if member.isfile():
                    files[member.name] = archive.extractfile(member).read()
        checksums = {name: hashlib.sha256(content).hexdigest() for name, content in sorted(files.items())
                     if name != "manifest.yaml"}
        manifest = self._manifest(record, git_commit=record.git_commit, packaged_at=utcnow(),
                                  status_when_packaged=record.status, files=checksums)
        files["manifest.yaml"] = yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True).encode()

        self.packages_dir.mkdir(parents=True, exist_ok=True)
        path = self.packages_dir / f"{record.project_id}-{record.version}.ssbi"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
            for name in sorted(files):
                package.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), files[name])
        info = {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size, "files": len(files), "version": record.version,
                "git_commit": record.git_commit, "packaged_at": manifest["packaged_at"]}
        try:                                    # for whoever carries it to another environment
            self.exports_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, self.exports_dir / path.name)
            info["exported_to"] = f"exports/{path.name}"
        except OSError as exc:
            info["export_error"] = str(exc)[:200]
        return info

    def package_for(self, record: ProjectVersion) -> dict[str, Any]:
        """The version's package, built ONCE. Asked for again, the same file is returned. A package that
        has gone missing or no longer matches its checksum is NOT quietly rebuilt: the checksum is what the
        later gates hold it to, and a new one would make any file pass."""
        if not record.git_commit or not record.validation.get("passed"):
            raise LifecycleError("a package is cut from a committed version whose validation passed")
        if record.package:
            broken = self.package_problem(record)
            if broken:
                raise LifecycleError(f"{record.project_id} {record.version} was packaged, and {broken}; "
                                     "a package is not built twice — generate a new version")
            return record.package
        record.package = self.build_package(record)
        self.store.save_version(record)
        self.audit.record(action="package", user=record.created_by, request_id=record.request_id, actor="system",
                          project_id=record.project_id, git_commit=record.git_commit,
                          deployment={"version": record.version, "package": record.package})
        return record.package

    def package_latest(self, project_id: str) -> dict[str, Any]:
        record = self.store.latest_version(project_id)
        if record is None or record.status not in ("READY_FOR_REVIEW", *HELD):
            raise LifecycleError(f"BI project {project_id} has no version awaiting review or beyond: there is "
                                 "nothing to package")
        return self.package_for(record)

    def package_problem(self, record: ProjectVersion) -> Optional[str]:
        """None when the package on disk is, byte for byte, the one that was built for this version."""
        path = self.package_path(record)
        if path is None:
            return "its package is missing"
        if hashlib.sha256(path.read_bytes()).hexdigest() != record.package.get("sha256"):
            return "its package no longer matches the checksum recorded when it was built"
        return None

    def package_path(self, record: ProjectVersion) -> Optional[Path]:
        path = self.packages_dir / record.package.get("file", "")
        return path if record.package.get("file") and path.exists() else None

    # ── promotion ───────────────────────────────────────────────────────────────────────────────────────────
    def drift(self, record: ProjectVersion) -> Optional[str]:
        """None when the dashboard in the BI engine is still the one that was validated."""
        dashboard_id = record.dashboard.get("id")
        if dashboard_id is None or self.superset.get_dashboard(dashboard_id) is None:
            return "the dashboard no longer exists in the BI engine"
        current = asset_version(self.superset.export_dashboard(dashboard_id))
        if current != record.superset_asset_version:
            return (f"the dashboard in the BI engine ({current[:19]}…) is not the one that was validated "
                    f"({(record.superset_asset_version or '')[:19]}…): it was changed after validation")
        return None

    # ── decisions ───────────────────────────────────────────────────────────────────────────────────────────
    # Approve for UAT, Approve for PROD, Publish and Send back (ADR 0026). Each names the version it is about and
    # the sha256 of its package — what the person was shown — and is refused when either is no longer what the
    # project holds. Who may take it is the policy engine's judge(), the same function the Studio asks through
    # explain(), so a refusal and the sentence shown beside a missing button cannot differ. Every attempt is
    # audited, taken or refused. `version`/`sha256` left out: the command line's older call, about the latest
    # version, whatever its package.
    def _bound(self, project_id: str, version: Optional[str], sha256: Optional[str]) -> ProjectVersion:
        latest = self.store.latest_version(project_id)
        if latest is None:
            raise LifecycleError(f"BI project {project_id} has no version to decide on")
        if version is None or version == latest.version:
            record = latest
        else:
            record = self.store.get_version(project_id, version)
            if record is None:
                raise VersionConflict(f"{project_id} has no version {version}; the latest version is "
                                      f"{latest.version}")
            raise VersionConflict(f"this version changed since you opened it: {project_id} {version} is not the "
                                  f"latest version, {latest.version} is")
        if sha256 is not None and sha256 != (record.package or {}).get("sha256"):
            held = (record.package or {}).get("sha256")
            raise VersionConflict(
                f"this version changed since you opened it: the package of {project_id} {record.version} "
                + (f"is sha256 {held[:16]}…, the page showed {sha256[:16]}…" if held else
                   "is missing, so it cannot be reviewed: no package")
                + f"; the latest version is {latest.version}")
        return record

    def _judged(self, identity: Identity, action: str, record: ProjectVersion) -> None:
        refusal = self.tools.policy.judge(identity, action, record)
        if refusal is None:
            return
        if refusal.code in STATE_CODES:
            raise LifecycleError(str(refusal))
        raise refusal

    def _policy_in_force(self, identity: Identity, request_id: str, project_id: str) -> dict[str, Any]:
        """The rules a decision is taken under, carried on its record. A setting that tried to switch one off is
        audited here, each time it is ignored, so nobody reads the file and believes it."""
        values = self.tools.policy.policy_values()
        if values["overrides_ignored"]:
            self.audit.record(action="policy:override_ignored", user=identity.user, request_id=request_id,
                              actor="system", project_id=project_id, outcome="ignored",
                              detail={"ignored": values["overrides_ignored"]})
        return values

    def _decision(self, action: str, identity: Identity, request_id: str, project_id: str,
                  record: Union[ProjectVersion, str, None], sha256: Optional[str], outcome: str, reason: str = "",
                  channel: Optional[str] = None, step_up: Optional[str] = None, **extra: Any) -> None:
        """One audit record per attempt: who, by which way, on which version and package, what came of it.
        `record`: the version decided on, or — refused before it was found — the version the call named."""
        version = record if isinstance(record, str) or record is None else record.version
        record = record if isinstance(record, ProjectVersion) else None
        self.audit.record(action=action, user=identity.user, request_id=request_id, actor="human",
                          project_id=project_id, outcome=outcome, channel=channel, version=version,
                          sha256=sha256 or ((record.package or {}).get("sha256") if record is not None else None),
                          git_commit=record.git_commit if record is not None else None,
                          deployment={"version": version, **extra.pop("deployment", {})},
                          detail={"reason": reason, "step_up": step_up, **extra})

    def promote(self, identity: Identity, project_id: str, target: str, comment: str, confirm: bool,
                request_id: str, *, version: Optional[str] = None, sha256: Optional[str] = None,
                channel: Optional[str] = None, step_up: Optional[str] = None) -> ProjectVersion:
        """Approve for UAT — and the version goes on into UAT by `system` in the same call (ADR 0017: one
        Superset, so UAT is a gate in place) — or Approve for PROD, which stops at APPROVED_FOR_PROD: nothing is
        certified or published until another person publishes it (publish)."""
        if target not in ("UAT", "PROD"):
            raise LifecycleError(f"{target} is not a gate a version is approved for")
        action = f"approval:{target}"
        record: Optional[ProjectVersion] = None
        try:
            record = self._bound(project_id, version, sha256)
            self._judged(identity, f"approve_{target.lower()}", record)
            policy = self._policy_in_force(identity, request_id, project_id)
            changed = self.drift(record)
            if changed:
                raise LifecycleError(f"unvalidated assets are not deployed: {changed}. Regenerate, or restore "
                                     f"version {record.version}.")
            # who may open it is not in an export, so it is checked on its own: roles and row-level rules
            # set by hand in the BI engine are as unvalidated as a chart edited by hand
            access = self.tools.access_differences(self.store.get_project(project_id))
            if access:
                raise LifecycleError("unvalidated assets are not deployed: the access set in the BI engine is not "
                                     "what SharpSight grants — " + "; ".join(access)
                                     + f". Restore version {record.version}.")
            if target == "PROD":
                if not confirm or not comment.strip():
                    raise LifecycleError("production needs an explicit approval: confirm=true and a comment "
                                         "saying what was checked in UAT")
                broken = self.package_problem(record) if record.package else "its package is missing"
                if broken:
                    raise LifecycleError(f"what was tested in UAT is not what would ship: {broken}")
            elif not record.package:
                self.package_for(record)        # a version stored before packages were cut at generation
        except (LifecycleError, PolicyError) as exc:
            self._decision(action, identity, request_id, project_id, record or version, sha256, "refused", str(exc),
                           channel, step_up, deployment={"target": target})
            raise

        # The approval is a fact of its own, recorded before anything is done on the strength of it.
        package = record.package or {}
        record.approvals.append(Approval(target=target, decision="approved", by=identity.user, comment=comment,
                                         sha256=package.get("sha256", ""), policy=policy))
        record.move(f"APPROVED_FOR_{target}", by=identity.user, note=comment)
        self.store.save_version(record)
        self._decision(action, identity, request_id, project_id, record, sha256, "ok", "", channel, step_up,
                       deployment={"target": target, "comment": comment}, policy=policy)
        if target == "PROD":
            self._record_deployments(record, f"{project_id} {record.version}: approved for PROD by {identity.user}")
            return record

        # What enters UAT is the package built when the version became reviewable — the same file, checked.
        # Nothing is marked on the dashboard yet: it is under test, and it stays an unpublished draft.
        broken = self.package_problem(record)
        if broken:
            record.move("UAT_FAILED", by="system", note=broken)
            self.store.save_version(record)
            self.audit.record(action=f"promotion:{target}", user=identity.user, request_id=request_id,
                              actor="system", project_id=project_id, outcome="error", channel=channel,
                              version=record.version, sha256=package.get("sha256"),
                              deployment={"target": target, "version": record.version}, detail={"reason": broken})
            raise LifecycleError(f"approved, and it failed on its way into UAT: {broken}")
        record.move("UAT", by="system", note=f"package {record.package['sha256'][:16]}… verified")
        self.store.save_version(record)
        tag = self._record_deployments(record, f"{project_id} {record.version}: approved for UAT by {identity.user}",
                                       tag=("uat", f"{project_id} {record.version} → UAT, approved by {identity.user}"))
        self.audit.record(action=f"promotion:{target}", user=identity.user, request_id=request_id, actor="human",
                          project_id=project_id, validation=record.validation, git_commit=record.git_commit,
                          metrics=list(record.metric_versions), datasets=list(record.dataset_versions),
                          channel=channel, version=record.version, sha256=package.get("sha256"),
                          superset_assets=[{"type": "dashboard", "id": record.dashboard["id"], "action": "marked"}],
                          deployment={"target": target, "version": record.version, "git_commit": record.git_commit,
                                      "tag": tag, "package": record.package, "comment": comment},
                          detail={"policy": policy, "step_up": step_up})
        return record

    def publish(self, identity: Identity, project_id: str, version: Optional[str], sha256: Optional[str],
                target: str = "PROD", *, request_id: Optional[str] = None, channel: Optional[str] = None,
                step_up: Optional[str] = None, comment: str = "") -> ProjectVersion:
        """Publish to PROD: the second half of what promote(PROD) used to do in the approver's call, lifted as
        it was. The package is verified again, the published / managed / certified marks are set, the BI engine
        is asked who it lets in, and the version is withdrawn to UAT when its answer is not SharpSight's. The
        publisher holds bi.publish, did not make the version, and did not approve it for PROD. Another
        Superset is the deployer's (deploy.py), not this."""
        request_id = request_id or str(uuid.uuid4())
        action = f"publish:{target}"
        record: Optional[ProjectVersion] = None
        try:
            if target != "PROD":
                raise LifecycleError(f"publishing to {target} is a deployment to another Superset: the deployer "
                                     "carries it, not the kit's own lifecycle")
            record = self._bound(project_id, version, sha256)
            self._judged(identity, "publish", record)
            policy = self._policy_in_force(identity, request_id, project_id)
            changed = self.drift(record)
            if changed:
                raise LifecycleError(f"unvalidated assets are not deployed: {changed}. Restore version "
                                     f"{record.version}.")
            access = self.tools.access_differences(self.store.get_project(project_id))
            if access:
                raise LifecycleError("unvalidated assets are not deployed: the access set in the BI engine is not "
                                     "what SharpSight grants — " + "; ".join(access)
                                     + f". Restore version {record.version}.")
            broken = self.package_problem(record) if record.package else "its package is missing"
            if broken:
                raise LifecycleError(f"what was tested in UAT is not what would ship: {broken}")
        except (LifecycleError, PolicyError) as exc:
            self._decision(action, identity, request_id, project_id, record or version, sha256, "refused", str(exc),
                           channel, step_up, deployment={"target": target})
            raise

        approver = self.tools.policy.prod_approver(record)
        dashboard_id = record.dashboard["id"]
        marks: dict[str, Any] = {"published": True, "is_managed_externally": True,
                                 "certified_by": f"{approver} (SharpSight)",
                                 "certification_details": f"SharpSight BI project {project_id} v{record.version} — "
                                                          f"PROD, published by {identity.user}. "
                                                          f"Package sha256 {record.package['sha256'][:16]}…"}
        project = self.store.get_project(project_id)
        charts = list(self.tools.live_charts(project["engine"]).values())
        # its charts carry the same badge in Superset's own chart list: they were approved with it
        for chart in charts:
            self.superset.update_chart(chart["id"], {"is_managed_externally": True,
                                                     "certified_by": marks["certified_by"],
                                                     "certification_details": marks["certification_details"]})
        self.superset.update_dashboard(dashboard_id, marks)
        # Published, the dashboard's grants take effect — so THIS is the moment to ask the BI engine who it
        # lets in. If the answer is not SharpSight's, the dashboard is withdrawn and nothing is recorded.
        asked = self.who_gets_in(project)
        if asked["problems"]:
            self.superset.update_dashboard(dashboard_id, {"published": False, "is_managed_externally": False,
                                                          "certified_by": "", "certification_details": ""})
            for chart in charts:
                self.superset.update_chart(chart["id"], {"is_managed_externally": False, "certified_by": "",
                                                         "certification_details": ""})
            reason = ("the dashboard was published and withdrawn again: the BI engine does not enforce the "
                      "access SharpSight grants — " + "; ".join(asked["problems"]))
            record.move("UAT", by="system", note=reason)
            self.store.save_version(record)
            self._decision(action, identity, request_id, project_id, record, sha256, "refused", reason, channel,
                           step_up, deployment={"target": target, "access": asked["probes"]})
            raise LifecycleError(reason)
        marks["access_verified"] = asked["probes"]
        record.approvals.append(Approval(target="PROD", decision="published", by=identity.user, comment=comment,
                                         sha256=record.package.get("sha256", ""), policy=policy))
        record.move("PROD", by="system", note="published; every role asked, and answered as SharpSight grants")
        self.store.save_version(record)
        tag = self._record_deployments(record, f"{project_id} {record.version}: published to PROD by {identity.user}",
                                       tag=("prod", f"{project_id} {record.version} → PROD, approved by {approver}, "
                                                    f"published by {identity.user}"))
        # promotion:PROD, as before the act was split: the record that says the version reached production
        self.audit.record(action="promotion:PROD", user=identity.user, request_id=request_id, actor="human",
                          project_id=project_id, validation=record.validation, git_commit=record.git_commit,
                          metrics=list(record.metric_versions), datasets=list(record.dataset_versions),
                          channel=channel, version=record.version, sha256=record.package.get("sha256"),
                          superset_assets=[{"type": "dashboard", "id": dashboard_id, "action": "marked", **marks}],
                          deployment={"target": "PROD", "version": record.version, "git_commit": record.git_commit,
                                      "tag": tag, "package": record.package, "comment": comment,
                                      "approved_by": approver, "published_by": identity.user},
                          detail={"policy": policy, "step_up": step_up})
        return record

    def _record_deployments(self, record: ProjectVersion, message: str,
                            tag: Optional[tuple[str, str]] = None) -> Optional[str]:
        """The gates and decisions, written beside the version in the bi-projects repository and committed."""
        project_id = record.project_id
        folder = self.git.project_dir(project_id)
        _dump(folder / "deployments.yaml", {"status": record.status,
                                            "history": [h.model_dump() for h in record.history],
                                            "approvals": [a.model_dump() for a in record.approvals],
                                            "package": record.package})
        self.git.commit_project(project_id, message)
        return self.git.tag_project(project_id, record.version, *tag) if tag else None

    def who_gets_in(self, project: dict[str, Any]) -> dict[str, Any]:
        """Ask the BI engine, role by role: an account with no SharpSight role must be refused; an account
        holding one of the dashboard's roles must be served, with exactly the rows the data gateway gives
        that role — on screen and in a file it exports — and must reach nothing the dashboard is made of
        by asking for it outright. Only meaningful once the dashboard is published — a draft is its
        owner's alone."""
        tools = self.tools
        spec = DashboardSpec(**project["spec"])
        datasets = [self.registry.dataset(ds) for ds in spec.datasets()]
        metrics = [self.registry.metric(m) for m in spec.metrics()]
        probes, problems = {}, []
        outsider = tools.probe_access(project, None)
        probes["(no role)"] = outsider
        if not tools.refused(outsider):
            problems.append(f"an account with no SharpSight role got dashboard → {outsider['dashboard']}, "
                            f"data → {outsider['data']}")
        problems += [f"an account with no SharpSight role: {p}"
                     for p in (*tools.export_problems(outsider), *tools.direct_problems(outsider))]
        for role in tools.policy.audience(datasets, metrics):
            probe = tools.probe_access(project, role)
            probes[role] = probe
            if not tools.served(probe):
                unequal = [ds for ds, rows in probe["rows"].items() if not rows["same"]]
                problems.append(f"{role}: dashboard → {probe['dashboard']}, data → {probe['data']}"
                                + (f", rows differ from the data gateway's on {', '.join(unequal)}" if unequal else ""))
            problems += [f"{role}: {p}" for p in (*tools.export_problems(probe), *tools.direct_problems(probe))]
        return {"probes": probes, "problems": problems}

    def reject(self, identity: Identity, project_id: str, comment: str, request_id: str, *,
               version: Optional[str] = None, sha256: Optional[str] = None,
               channel: Optional[str] = None) -> ProjectVersion:
        """Send back. From review, a version is a draft again; refused in UAT or after its PROD approval, it
        failed UAT. Either way the next thing that happens to the project is a new version, not this one moving
        on. The capability is checked inside the audited part: a refused attempt is on the record too."""
        record: Optional[ProjectVersion] = None
        try:
            record = self._bound(project_id, version, sha256)
            self._judged(identity, "reject", record)
            if not comment.strip():
                raise LifecycleError("sending a version back needs a comment saying why")
        except (LifecycleError, PolicyError) as exc:
            self._decision("reject", identity, request_id, project_id, record or version, sha256, "refused", str(exc),
                           channel)
            raise
        target, status = {"READY_FOR_REVIEW": ("UAT", "DRAFT"), "UAT": ("PROD", "UAT_FAILED"),
                          "APPROVED_FOR_PROD": ("PROD", "UAT_FAILED")}[record.status]
        record.approvals.append(Approval(target=target, decision="rejected", by=identity.user, comment=comment,
                                         sha256=(record.package or {}).get("sha256", "")))
        record.move(status, by=identity.user, note=comment)
        self.store.save_version(record)
        # promotion:<target> with outcome rejected, as a send-back has always been recorded
        self.audit.record(action=f"promotion:{target}", user=identity.user, request_id=request_id, actor="human",
                          project_id=project_id, outcome="rejected", channel=channel, version=record.version,
                          sha256=(record.package or {}).get("sha256"),
                          deployment={"target": target, "version": record.version, "comment": comment})
        return record

    # ── discard ─────────────────────────────────────────────────────────────────────────────────────────────
    def discard(self, identity: Identity, project_id: str, request_id: str) -> dict[str, Any]:
        """A project still in DEV — or one whose promotion was rejected — taken away: its dashboard and charts
        in the BI engine, the datasets it generated, its place among the projects. A project standing in UAT
        or PROD is not discarded: it is superseded, by a version.

        What stays, on purpose: the commits in the bi-projects repository and the branch in the dbt one
        (history), the governed datasets in the BI engine (other projects use them), and the generated table
        in the development schema (the next production build of that name would replace it anyway)."""
        self.tools.policy.require(identity, "bi.generate")
        project = self.store.get_project(project_id)
        latest = self.store.latest_version(project_id)
        if latest is not None and latest.status in HELD:
            raise LifecycleError(f"{project_id} v{latest.version} is {latest.status}: only a project still in DEV, "
                                 "or one that was sent back, can be discarded")
        engine = project.get("engine", {})
        removed: list[dict[str, Any]] = []
        for slot, chart in self.tools.live_charts(engine).items():
            self.superset.delete_chart(chart["id"])
            removed.append({"type": "chart", "id": chart["id"], "slot": slot, "action": "deleted"})
        if engine.get("dashboard"):
            self.superset.delete_dashboard(engine["dashboard"]["id"])
            removed.append({"type": "dashboard", "id": engine["dashboard"]["id"], "action": "deleted"})
        generated = [d for d in self.registry.datasets.values() if d.project == project_id]
        for dataset in generated:
            for rule in self.superset.row_rules("sharpsight:"):
                if rule["name"].split(":", 2)[-1] == dataset.id:
                    self.superset.delete_row_rule(rule["id"])
                    removed.append({"type": "row_level_rule", "id": rule["id"], "name": rule["name"], "action": "deleted"})
            engine_id = engine.get("datasets", {}).get(dataset.id)
            if engine_id is not None:
                self.superset.delete_dataset(engine_id)
                removed.append({"type": "dataset", "id": engine_id, "table": dataset.relation, "action": "deleted"})
            self.registry.unregister_generated(dataset.id)
        # its packages: none of them was promoted, and a file left in exports/ is one somebody may carry on
        packages = []
        for version in self.store.list_versions(project_id):
            name = version.package.get("file")
            for path in ((self.packages_dir / name, self.exports_dir / name) if name else ()):
                try:
                    path.unlink()
                    packages.append(str(path.parent.name + "/" + path.name))
                except OSError:
                    pass
        folder = self.git.project_dir(project_id)
        shutil.rmtree(folder)
        commit = self.git.commit_project(project_id, f"{project_id}: discarded by {identity.user}")
        self.store.delete_project(project_id)
        self.tools.evidence.pop(project_id, None)
        self.audit.record(action="discard", user=identity.user, request_id=request_id, actor="human",
                          project_id=project_id, datasets=[d.id for d in generated], superset_assets=removed,
                          git_commit=commit,
                          detail={"version": latest.version if latest else None,
                                  "status": latest.status if latest else None, "packages_removed": packages})
        return {"project_id": project_id, "discarded": True, "removed_from_bi_engine": len(removed),
                "generated_datasets": [d.id for d in generated]}

    # ── restore ─────────────────────────────────────────────────────────────────────────────────────────────
    def specification_at(self, project_id: str, version: str) -> DashboardSpec:
        """The specification as it was committed for that version — from git, not from memory."""
        tag = f"{project_id}/v{version}"
        listing = self.git.projects.git("ls-tree", "--name-only", f"{tag}:{project_id}/dashboards", check=False)
        name = next((n for n in listing.splitlines() if n.endswith(".spec.yaml")), None)
        if name is None:
            raise LifecycleError(f"version {version} of {project_id} is not in the repository")
        text = self.git.projects.git("show", f"{tag}:{project_id}/dashboards/{name}")
        return DashboardSpec(**yaml.safe_load(text))
