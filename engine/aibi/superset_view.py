"""The engine's own records, shown by Superset.

Superset is the interface: the engine has no page. What it knows — which projects exist, the gate each stands
at, every check of its last validation, the way through the gates, the audit trail — is shown three ways, and
all three are Superset's own:

  TABLES      The records live in the engine's volume (a SQLite file, a JSON-lines audit trail, git). They are
              copied, whole, into the schema `bi_factory` of the warehouse, where the read-only connection
              Superset charts through can see them. A copy: nothing reads it back.
  DASHBOARDS  « Audit trail », made through Superset's REST API like any other dashboard, and reached from
              the SharpSight menu Superset's top bar carries (studio/addon/). It is the read-only record an
              auditor opens. The four that drew the other tables raw (BI Factory, Data Quality, Impact
              Analysis, Releases) are gone (ADR 0027): a person finds their work on the Projects page, and a
              sync deletes the copies an earlier engine made (RETIRED_DASHBOARDS).
  TAGS        The gate a project stands at is a tag on its dashboard — `gate:UAT` — so Superset's own
              dashboard list shows it and filters on it. Certification at PROD is the lifecycle's.

None of it is a source of truth. Drop the schema, delete the dashboard, take a tag off: the next refresh
puts it back. And a tag is not content: it is left out of the fingerprint a dashboard is validated under
(lifecycle._GOVERNANCE_KEYS), so showing a gate never looks like a change made after validation.

WHO MAY READ THE COPY. The API asks `audit.read` for the trail; the copy must not be a way round that.
  · It is read through a database role of its own (bi_records_reader) and a Superset connection of its own,
    closed to SQL Lab. The role every BI chart reads through cannot see the schema.
  · The dashboard is granted — Superset's dashboard roles — to the BI-engine roles of those rbac.yaml gives
    the matching capability: those who hold audit.read. Nobody else opens it; an administrator of Superset
    does, as of everything.
  · It is NOT certified: in Superset's list that badge means « a person approved this for PROD ». What
    marks it as the engine's is a tag, `sharpsight:system`.
  · Every row carries its tenant. This kit has one workspace, so no row-level rule is set on these tables;
    with several, one rule per workspace on `tenant` is what is missing — said in docs/ai-bi.md.

A dashboard here is plain Superset charts over a table (a count, a table, bars over time) written as form
data, without a template or a specification: they show records, they are not BI projects, and nothing of a
project's own is made this way.
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import psycopg2
from psycopg2.extras import execute_values

from .audit import AuditLog
from .models import DashboardSpec, utcnow
from .people import READS_THE_TRAIL, ROLE_PREFIX
from .registry import Registry
from .store import Store
from .superset_adapter import SupersetAdapter, SupersetError

log = logging.getLogger("aibi.superset_view")

SCHEMA = "bi_factory"
GATE_TAG = "gate:"
EXTENSION = "sharpsight.bi"                 # studio/extension/: the panel of SQL Lab and its backend
MANAGED_TAGS = (GATE_TAG, "project:", "env:", "domain:")      # on a project's dashboard: kept exact
SYSTEM_TAG = "sharpsight:system"
VIEW_VERSION = 4                 # raise it when a dashboard below changes: it is then made again
VERSION_TAG = f"sharpsight:view-v{VIEW_VERSION}"
AUDIT_ROWS = 5000                # the newest records; the whole trail stays in the engine's volume

TABLES: dict[str, list[tuple[str, str]]] = {
    "projects": [("tenant", "text"), ("project_id", "text"), ("title", "text"), ("template", "text"), ("version", "text"),
                 ("gate", "text"), ("environment", "text"), ("created_by", "text"), ("gate_since", "timestamptz"),
                 ("checks", "integer"), ("failures", "integer"), ("warnings", "integer"), ("dashboard", "text"),
                 ("package", "text"), ("git_commit", "text"), ("last_request", "text"), ("last_error", "text")],
    "gate_history": [("tenant", "text"), ("project_id", "text"), ("version", "text"), ("step", "integer"),
                     ("gate", "text"), ("moved_by", "text"), ("moved_at", "timestamptz"), ("note", "text")],
    "checks": [("tenant", "text"), ("project_id", "text"), ("version", "text"), ("category", "text"),
               ("check_name", "text"), ("result", "text"), ("subject", "text"), ("detail", "text")],
    "requests": [("tenant", "text"), ("run_id", "text"), ("project_id", "text"), ("requested_by", "text"),
                 ("request", "text"), ("outcome", "text"), ("gate", "text"), ("version", "text"),
                 ("started_at", "timestamptz"), ("seconds", "integer"), ("error", "text")],
    "audit": [("tenant", "text"), ("seq", "integer"), ("at", "timestamptz"), ("actor", "text"), ("by_user", "text"),
              ("action", "text"), ("project_id", "text"), ("outcome", "text"), ("metrics", "text"),
              ("datasets", "text"), ("git_commit", "text"), ("note", "text")],
    "datasets": [("tenant", "text"), ("dataset_id", "text"), ("name", "text"), ("owner", "text"), ("domain", "text"),
                 ("certified", "text"), ("kind", "text"), ("environment", "text"), ("generated_for", "text"),
                 ("relation", "text"), ("version", "text"), ("freshness_sla_minutes", "integer"),
                 ("used_by_dashboards", "integer")],
    "metrics": [("metric_id", "text"), ("name", "text"), ("owner", "text"), ("certified", "text"),
                ("classification", "text"), ("version", "text"), ("unit", "text"), ("used_by_dashboards", "integer")],
    "usage": [("tenant", "text"), ("project_id", "text"), ("dashboard", "text"), ("gate", "text"),
              ("environment", "text"), ("slot", "text"), ("chart", "text"), ("chart_type", "text"),
              ("metric_id", "text"), ("dataset_id", "text"), ("dimension", "text")],
    "deployments": [("tenant", "text"), ("project_id", "text"), ("version", "text"), ("target", "text"),
                    ("decision", "text"), ("decided_by", "text"), ("decided_at", "timestamptz"), ("comment", "text"),
                    ("package", "text"), ("package_sha256", "text"), ("git_commit", "text")],
    "version_changes": [("tenant", "text"), ("project_id", "text"), ("version", "text"), ("from_version", "text"),
                        ("slot", "text"), ("what", "text"), ("was", "text"), ("now", "text"),
                        ("committed_by", "text"), ("committed_at", "timestamptz"), ("comment", "text")],
    "published": [("at", "timestamptz"), ("audit_chain", "text"), ("audit_records", "integer"),
                  ("projects", "integer")],
}

# Tables an earlier engine wrote and this one does not: dbt left the kit (ADR 0027), and a table left in the
# schema would still be offered to Superset as a dataset over rows nothing rewrites any more.
RETIRED_TABLES = ("dbt_models", "dbt_tests")


def _count(label: str, where: Optional[str] = None) -> dict[str, Any]:
    form: dict[str, Any] = {"viz_type": "big_number_total", "y_axis_format": ",d", "header_font_size": 0.4,
                            "subheader_font_size": 0.15,
                            "metric": {"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": label}}
    if where:
        form["adhoc_filters"] = [{"expressionType": "SQL", "clause": "WHERE", "sqlExpression": where}]
    return form


def _rows(columns: list[str], newest: Optional[str] = None, where: Optional[str] = None, limit: int = 1000,
          paged: bool = False) -> dict[str, Any]:
    """A table of rows as they are. `paged`: Superset asks for one page at a time — for a table that can be
    long, so that the browser is never sent all of it."""
    form: dict[str, Any] = {"viz_type": "table", "query_mode": "raw", "all_columns": columns, "row_limit": limit,
                            "include_search": True, "page_length": 25, "server_pagination": paged,
                            "table_timestamp_format": "%Y-%m-%d %H:%M:%S", "show_cell_bars": False}
    if paged:
        form["server_page_length"] = 50
    if newest:
        form["order_by_cols"] = [json.dumps([newest, False])]
    if where:
        form["adhoc_filters"] = [{"expressionType": "SQL", "clause": "WHERE", "sqlExpression": where}]
    return form


# A dashboard is rows of (key, table, title, width of 12, height, form) under headers. Plain Superset charts:
# a count, a table, a bar over time — there is no visualization of ours here.
DASHBOARDS: dict[str, dict[str, Any]] = {
    "sharpsight-audit-trail": {
        "title": "Audit trail",
        "audience": READS_THE_TRAIL,
        "rows": [
            "Every action, by whom, and how it ended",
            [("records", "audit", "Records shown", 3, 18, _count("records")),
             ("refused", "audit", "Refused", 3, 18, _count("refused", "outcome = 'refused'")),
             ("errors", "audit", "Ended in error", 3, 18, _count("errors", "outcome = 'error'")),
             ("chain", "published", "The chain, when this was published", 3, 18,
              _rows(["audit_chain", "audit_records", "at"]))],
            [("per-day", "audit", "Actions per day", 12, 40,
              {"viz_type": "echarts_timeseries_bar", "x_axis": "at", "time_grain_sqla": "P1D",
               "metrics": [{"expressionType": "SQL", "sqlExpression": "COUNT(*)", "label": "actions"}],
               "groupby": ["outcome"], "stack": "Stack", "row_limit": 10000, "show_legend": True,
               "x_axis_time_format": "%Y-%m-%d", "y_axis_format": ",d", "rich_tooltip": True})],
            [("trail", "audit", "The trail, newest first", 12, 70,
              _rows(["seq", "at", "actor", "by_user", "action", "project_id", "outcome", "metrics", "datasets",
                     "git_commit", "note"], newest="seq", limit=AUDIT_ROWS, paged=True))],
        ],
    },
}

# The dashboards an earlier engine made over the raw tables, removed by ADR 0027. A sync deletes each one, with
# its charts — but only one the engine made: its slug AND the engine's marks (the system tag, managed
# externally). A dashboard a person made under one of these slugs, or named « BI Factory », is left alone.
RETIRED_DASHBOARDS = ("sharpsight-bi-factory", "sharpsight-data-quality", "sharpsight-impact-analysis",
                      "sharpsight-releases")
CHART_DESCRIPTION = f"The AI BI engine's own records ({SCHEMA}."      # what _make writes on each of its charts


class SupersetView:
    def __init__(self, registry: Registry, store: Store, audit: AuditLog, superset: SupersetAdapter,
                 projects_repo: Path, writer_dsn: str, records_database: tuple[str, str]):
        self.registry = registry
        self.store = store
        self.audit = audit
        self.superset = superset                 # a session of its own: this runs beside a generation
        self.projects_repo = projects_repo
        self._dsn = writer_dsn
        self._records_database = records_database
        self._lock = threading.Lock()
        self._changed = threading.Event()
        self._tables_ready = False
        self._dashboards_ready = False
        self._checks: dict[tuple[str, str, Optional[str]], list[dict[str, Any]]] = {}
        self._tagged: set[tuple[str, int]] = set()      # charts and datasets already given their tags
        self.retired: list[str] = []
        self.skipped: list[str] = []
        self.last: dict[str, Any] = {}
        self.error: Optional[str] = None

    # ── the records, as rows ────────────────────────────────────────────────────────────────────────────────
    def _validation_checks(self, project_id: str, version: str, commit: Optional[str]) -> list[dict[str, Any]]:
        """A version's validation report is in the project's git repository, under its tag — and never changes."""
        key = (project_id, version, commit)
        if key not in self._checks:
            done = subprocess.run(["git", "-c", "safe.directory=*", "show",
                                   f"{project_id}/v{version}:{project_id}/tests/validation_report.json"],
                                  cwd=str(self.projects_repo), capture_output=True)
            self._checks[key] = json.loads(done.stdout).get("checks", []) if done.returncode == 0 else []
        return self._checks[key]

    def _projects(self) -> list[tuple[dict[str, Any], list[Any]]]:
        """Each project with its versions — those whose records can be read. One the store cannot read (a
        record an older or newer engine wrote) is passed over with a warning and named in `skipped`: one bad
        record once took the whole copy, and /health with it, down for every project (re-audit, ADR 0027)."""
        found: list[tuple[dict[str, Any], list[Any]]] = []
        self.skipped = []
        for body in self.store.list_projects():
            project_id = body.get("project_id") if isinstance(body, dict) else None
            try:
                if not isinstance(project_id, str):
                    raise ValueError("a project record without a project_id")
                found.append((body, self.store.list_versions(project_id)))
            except (ValueError, TypeError, KeyError) as error:
                self.skipped.append(str(project_id))
                log.warning("project %s is not shown in Superset — its records cannot be read: %s",
                            project_id, str(error)[:300])
        return found

    def records(self) -> dict[str, list[tuple]]:
        rows: dict[str, list[tuple]] = {name: [] for name in TABLES}
        tenant_of_project: dict[str, Optional[str]] = {}
        tenant_of_user = {name: user.tenant for name, user in self.registry.rbac.users.items()}
        projects = self._projects()
        for body, versions in projects:
            project_id, tenant = body["project_id"], body.get("tenant")
            tenant_of_project[project_id] = tenant
            latest = versions[-1] if versions else None
            attempt = body.get("attempt") or {}
            found = latest.validation if latest else {}
            rows["projects"].append((
                tenant, project_id, body.get("title"), body.get("template"), latest.version if latest else None,
                latest.status if latest else attempt.get("status") or "DRAFT", latest.state if latest else "DEV",
                body.get("created_by"), latest.history[-1].at if latest and latest.history else None,
                found.get("checks"), found.get("failures"), found.get("warnings"),
                (body.get("engine") or {}).get("dashboard", {}).get("url"),
                (latest.package or {}).get("file") if latest else None,
                (latest.git_commit or "")[:12] if latest else None,
                attempt.get("status"), (attempt.get("error") or "")[:300] or None))
            for version in versions:
                rows["gate_history"] += [(tenant, project_id, version.version, step, change.status, change.by,
                                          change.at, change.note) for step, change in enumerate(version.history, 1)]
            if latest:
                rows["checks"] += [(tenant, project_id, latest.version, check.get("category"), check.get("name"),
                                    check.get("status"), str(check.get("subject") or "")[:200],
                                    str(check.get("detail") or "")[:500])
                                   for check in self._validation_checks(project_id, latest.version, latest.git_commit)]
        for run in self.store.list_runs(limit=500):
            seconds = None
            if run.ended_at:
                seconds = int((datetime.fromisoformat(run.ended_at) - datetime.fromisoformat(run.started_at)).total_seconds())
            rows["requests"].append((tenant_of_project.get(run.project_id or "") or tenant_of_user.get(run.user),
                                     run.id, run.project_id, run.user, " ".join(run.prompt.split())[:500], run.status,
                                     run.quality_gate, run.version, run.started_at, seconds,
                                     (run.error or "")[:300] or None))
        for record in self.audit.read(limit=AUDIT_ROWS):
            detail = record.get("detail") or {}
            note = next((str(detail[k]) for k in ("purpose", "error", "note", "comment", "reason") if detail.get(k)), "")
            rows["audit"].append((tenant_of_project.get(record.get("project_id") or "") or tenant_of_user.get(record.get("user")),
                                  record.get("seq"), record.get("timestamp"), record.get("actor"), record.get("user"),
                                  record.get("action"), record.get("project_id"), record.get("outcome"),
                                  ", ".join(record.get("metrics") or []), ", ".join(record.get("datasets") or []),
                                  (record.get("git_commit") or "")[:12] or None, " ".join(note.split())[:300]))
        # ── the registries, as rows: which governed dataset and metric each project's charts are drawn from ──
        used_dataset: dict[str, set[str]] = {}
        used_metric: dict[str, set[str]] = {}
        for body, versions in projects:
            project_id, latest = body["project_id"], versions[-1] if versions else None
            charts = (body.get("engine") or {}).get("charts", {})
            try:
                spec = DashboardSpec(**body["spec"]) if body.get("spec") else None
            except (ValueError, TypeError):
                spec = None                                                   # an older engine's: not read as usage
            for component in spec.components if spec else []:
                used_dataset.setdefault(component.dataset or "", set()).add(project_id)
                used_metric.setdefault(component.metric, set()).add(project_id)
                rows["usage"].append((
                    body.get("tenant"), project_id, spec.dashboard.title,
                    latest.status if latest else (body.get("attempt") or {}).get("status") or "DRAFT",
                    latest.state if latest else "DEV", component.slot,
                    (charts.get(component.slot) or {}).get("name") or component.title, component.type,
                    component.metric, component.dataset, component.dimension))
            for version in versions:
                package = version.package or {}
                rows["deployments"] += [(body.get("tenant"), project_id, version.version, a.target, a.decision, a.by,
                                         a.at, a.comment, package.get("file"), (package.get("sha256") or "")[:16] or None,
                                         (version.git_commit or "")[:12] or None) for a in version.approvals]
        for dataset in self.registry.datasets.values():
            rows["datasets"].append((
                dataset.tenant, dataset.id, dataset.name, dataset.owner, dataset.domain or None,
                "yes" if dataset.certified else "no", dataset.kind, dataset.environment, dataset.project,
                dataset.relation or None,
                dataset.version, dataset.freshness_sla_minutes, len(used_dataset.get(dataset.id, ()))))
        for metric in self.registry.metrics.values():
            rows["metrics"].append((metric.id, metric.name, metric.owner, "yes" if metric.certified else "no",
                                    metric.classification, metric.version, metric.unit or None,
                                    len(used_metric.get(metric.id, ()))))
        # what each commit took from Superset — the trail has it, and the run says which version it became
        became = {run.request_id: run.version for run in self.store.list_runs(limit=500)}
        for record in self.audit.read(action="commit:edited_in_superset", limit=AUDIT_ROWS):
            detail, project_id = record.get("detail") or {}, record.get("project_id")
            base = (tenant_of_project.get(project_id or ""), project_id, became.get(record.get("request_id")),
                    detail.get("from_version"))
            tail = (record.get("user"), record.get("timestamp"), detail.get("comment") or None)
            for slot, changes in (detail.get("taken") or {}).items():
                rows["version_changes"] += [(*base, slot, field, str(change.get("specification")),
                                             str(change.get("superset")), *tail) for field, change in changes.items()]
            for slot, settings in (detail.get("set_back") or {}).items():
                rows["version_changes"].append((*base, slot, "set back (no place in a specification)",
                                                ", ".join(settings), None, *tail))
            for undone in detail.get("undone_on_the_dashboard") or []:
                rows["version_changes"].append((*base, "the dashboard itself", "undone by the commit", undone, None, *tail))
        chain = self.audit.verify()
        rows["published"].append((utcnow(), "intact" if chain.get("ok") else f"BROKEN at record {chain.get('broken_at_seq')}",
                                  chain.get("records"), len(rows["projects"])))
        return rows

    # ── 1 · tables ──────────────────────────────────────────────────────────────────────────────────────────
    def publish(self) -> dict[str, int]:
        rows = self.records()
        connection = psycopg2.connect(self._dsn, connect_timeout=10, application_name="sharpsight-ai-bi view")
        try:
            with connection, connection.cursor() as cursor:          # one transaction: never read half-written
                if not self._tables_ready:
                    for table in RETIRED_TABLES:
                        cursor.execute(f"drop table if exists {SCHEMA}.{table}")
                for table, columns in TABLES.items():
                    if not self._tables_ready:                        # the definition may be an older one's
                        cursor.execute(f"drop table if exists {SCHEMA}.{table}")
                    cursor.execute(f"create table if not exists {SCHEMA}.{table} ("
                                   + ", ".join(f"{name} {kind}" for name, kind in columns) + ")")
                    cursor.execute(f"truncate {SCHEMA}.{table}")
                    if rows[table]:
                        execute_values(cursor, f"insert into {SCHEMA}.{table} values %s", rows[table])
        finally:
            connection.close()
        self._tables_ready = True
        return {table: len(found) for table, found in rows.items()}

    # ── 2 · dashboards ──────────────────────────────────────────────────────────────────────────────────────
    def audience(self, slug: str) -> list[str]:
        """The BI-engine roles a dashboard over the records is granted to: those of the rbac.yaml roles that
        hold one of the capabilities it is for."""
        return sorted(ROLE_PREFIX + name for name, role in self.registry.rbac.roles.items()
                      if any(capability in role.capabilities for capability in DASHBOARDS[slug]["audience"]))

    def _in_place(self, slug: str) -> Optional[int]:
        """The dashboard's id when it is there, is this version's, and has all its charts."""
        existing = self.superset.get_dashboard(slug)
        if not existing:
            return None
        wanted = sum(len(row) for row in DASHBOARDS[slug]["rows"] if not isinstance(row, str))
        if VERSION_TAG in self.superset.dashboard_tags(existing["id"]) and \
                len(self.superset.dashboard_charts(existing["id"])) == wanted:
            return existing["id"]
        return None

    def ensure_dashboards(self) -> list[str]:
        """Make the dashboard if it is not there, or is an older version's, and delete those this engine no
        longer makes. Returns what was made."""
        made: list[str] = []
        self.retired = self.retire_dashboards()
        database_id = self.superset.ensure_database(*self._records_database, sql_lab=False)
        # after the retired dashboards' charts, nothing is drawn from a retired table's dataset any more
        for table in RETIRED_TABLES:
            found = self.superset.find_dataset(database_id, SCHEMA, table)
            if found:
                self.superset.delete_dataset(found["id"])
        datasets: dict[str, int] = {}
        for table in TABLES:
            found = self.superset.find_dataset(database_id, SCHEMA, table)
            datasets[table] = found["id"] if found else self.superset.create_dataset(database_id, SCHEMA, table)
            if not found:
                self.superset.update_dataset(datasets[table], {
                    "description": f"The AI BI engine's own records — {table.replace('_', ' ')}. A copy, rewritten whole.",
                    "is_managed_externally": True, "external_url": f"sharpsight://factory/{table}"})
        for slug, view in DASHBOARDS.items():
            dashboard_id = self._in_place(slug)
            if dashboard_id is None:
                dashboard_id = self._make(slug, view, datasets)
                made.append(slug)
            # granted to its audience every time: a role taken off by hand in Superset comes back, like a tag
            wanted_roles = self.audience(slug)
            if self.superset.dashboard_roles(dashboard_id) != wanted_roles:
                self.superset.update_dashboard(dashboard_id, {
                    "roles": [self.superset.ensure_role(name) for name in wanted_roles]})
        self._dashboards_ready = True
        return made

    def retire_dashboards(self) -> list[str]:
        """Delete the dashboards an earlier engine made and this one does not, with the charts it made on
        them. Matched by slug and by the engine's own marks, never by title: a dashboard a person made, or one
        that only shares a name, is not the engine's to delete. Returns the slugs deleted."""
        deleted: list[str] = []
        for slug in RETIRED_DASHBOARDS:
            found = self.superset.get_dashboard(slug)
            if not found or found.get("slug") != slug or not found.get("is_managed_externally") \
                    or SYSTEM_TAG not in self.superset.dashboard_tags(found["id"]):
                continue
            for chart in self.superset.dashboard_charts(found["id"]):
                # a chart a person added to it is theirs: only those _make wrote go with the dashboard
                if (chart.get("description") or "").startswith(CHART_DESCRIPTION):
                    self.superset.delete_chart(chart["id"])
            self.superset.delete_dashboard(found["id"])
            log.info("deleted %s (id %s): ADR 0027 removed it", slug, found["id"])
            deleted.append(slug)
        return deleted

    def _make(self, slug: str, view: dict[str, Any], datasets: dict[str, int]) -> int:
        existing = self.superset.get_dashboard(slug)
        if existing:
            for chart in self.superset.dashboard_charts(existing["id"]):
                self.superset.delete_chart(chart["id"])
            self.superset.delete_dashboard(existing["id"])
        for table in {chart[1] for row in view["rows"] if not isinstance(row, str) for chart in row}:
            self.superset.refresh_dataset(datasets[table])
        dashboard_id = self.superset.create_dashboard({
            "dashboard_title": view["title"], "slug": slug, "published": True, "is_managed_externally": True,
            "external_url": f"sharpsight://factory/{slug}"})
        position: dict[str, Any] = {
            "DASHBOARD_VERSION_KEY": "v2",
            "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
            "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
            "HEADER_ID": {"type": "HEADER", "id": "HEADER_ID", "meta": {"text": view["title"]}},
        }
        for number, row in enumerate(view["rows"], 1):
            if isinstance(row, str):
                node = f"HEADER-{number}"
                position[node] = {"type": "HEADER", "id": node, "children": [], "parents": ["ROOT_ID", "GRID_ID"],
                                  "meta": {"text": row, "headerSize": "SMALL_HEADER",
                                           "background": "BACKGROUND_TRANSPARENT"}}
                position["GRID_ID"]["children"].append(node)
                continue
            row_id = f"ROW-{number}"
            position[row_id] = {"type": "ROW", "id": row_id, "children": [], "parents": ["ROOT_ID", "GRID_ID"],
                                "meta": {"background": "BACKGROUND_TRANSPARENT"}}
            position["GRID_ID"]["children"].append(row_id)
            for key, table, title, width, height, form in row:
                chart_id = self.superset.create_chart({
                    "slice_name": title, "viz_type": form["viz_type"], "datasource_id": datasets[table],
                    "datasource_type": "table", "dashboards": [dashboard_id],
                    "params": json.dumps({**form, "datasource": f"{datasets[table]}__table"}, ensure_ascii=False),
                    "description": f"{CHART_DESCRIPTION}{table}).",
                    "is_managed_externally": True, "external_url": f"sharpsight://factory/{slug}/{key}"})
                chart = self.superset.get_chart(chart_id) or {}
                node = f"CHART-{key}"
                position[node] = {"type": "CHART", "id": node, "children": [],
                                  "parents": ["ROOT_ID", "GRID_ID", row_id],
                                  "meta": {"chartId": chart_id, "width": width, "height": height,
                                           "sliceName": title, "uuid": chart.get("uuid")}}
                position[row_id]["children"].append(node)
        self.superset.update_dashboard(dashboard_id, {
            "position_json": json.dumps(position),
            "json_metadata": json.dumps({"cross_filters_enabled": True, "refresh_frequency": 0})})
        self.superset.tag_dashboard(dashboard_id, [SYSTEM_TAG, VERSION_TAG])
        return dashboard_id

    # ── 3 · the gate, in Superset's own dashboard list ──────────────────────────────────────────────────────
    def marks(self, body: dict[str, Any], versions: Optional[list[Any]] = None) -> list[str]:
        """What Superset's own dashboard list should say of a project's dashboard: the environment and the gate
        it stands in, and its project. Three, and in that order of the alphabet, on purpose: the list shows the
        first two tags of a dashboard and counts the rest (seen on 6.1) — with a domain tag as well, the gate
        was the one hidden. The domain is said where it describes something: on the charts and the datasets."""
        if versions is None:
            versions = self.store.list_versions(body["project_id"])
        latest = versions[-1] if versions else None
        gate = latest.status if latest else (body.get("attempt") or {}).get("status") or "DRAFT"
        return [GATE_TAG + gate, f"project:{body['project_id']}", f"env:{latest.state if latest else 'DEV'}"]

    def domains(self, body: dict[str, Any]) -> list[str]:
        datasets = (body.get("engine") or {}).get("datasets", {})
        return sorted({self.registry.datasets[d].domain for d in datasets
                       if d in self.registry.datasets and self.registry.datasets[d].domain})

    def mark_projects(self) -> list[dict[str, Any]]:
        """Tags, in Superset's own lists. On a dashboard they are kept EXACT — the gate moves, the environment
        with it — and a tag a person added is left alone. On its charts and datasets they never change
        (which project, which domain), so they are added once and not asked about again."""
        changed: list[dict[str, Any]] = []
        for body, versions in self._projects():
            engine = body.get("engine") or {}
            dashboard_id = engine.get("dashboard", {}).get("id")
            if dashboard_id is None or self.superset.get_dashboard(dashboard_id) is None:
                continue
            wanted = self.marks(body, versions)
            ours = [tag for tag in self.superset.dashboard_tags(dashboard_id) if tag.startswith(MANAGED_TAGS)]
            if sorted(ours) != sorted(wanted):
                for tag in ours:
                    if tag not in wanted:
                        self.superset.untag_dashboard(dashboard_id, tag)
                missing = [tag for tag in wanted if tag not in ours]
                if missing:
                    self.superset.tag_dashboard(dashboard_id, missing)
                changed.append({"project_id": body["project_id"], "dashboard": dashboard_id, "tag": wanted[0],
                                "tags": wanted, "was": ours})
            chart_tags = [f"project:{body['project_id']}", *(f"domain:{domain}" for domain in self.domains(body))]
            for chart in engine.get("charts", {}).values():
                if chart.get("id") is not None and ("chart", chart["id"]) not in self._tagged:
                    self.superset.tag("chart", chart["id"], chart_tags)
                    self._tagged.add(("chart", chart["id"]))
            for dataset_id, engine_id in engine.get("datasets", {}).items():
                dataset = self.registry.datasets.get(dataset_id)
                if dataset is None or ("dataset", engine_id) in self._tagged:
                    continue
                self.superset.tag("dataset", engine_id, [tag for tag in (
                    f"domain:{dataset.domain}" if dataset.domain else None,
                    "sharpsight:certified" if dataset.certified else "sharpsight:generated") if tag])
                self._tagged.add(("dataset", engine_id))
        return changed

    # ── keeping it current ──────────────────────────────────────────────────────────────────────────────────
    def refresh(self) -> dict[str, Any]:
        with self._lock:
            published = self.publish()
            # two questions to Superset, so that a dashboard deleted there comes back at the next refresh
            if self._dashboards_ready and any(self.superset.get_dashboard(slug) is None for slug in DASHBOARDS):
                self._dashboards_ready = False
            made = [] if self._dashboards_ready else self.ensure_dashboards()
            tagged = self.mark_projects()
            for change in tagged:
                self.audit.record(action="superset:gate_tag", user="system", actor="system", request_id="-",
                                  project_id=change["project_id"],
                                  superset_assets=[{"type": "dashboard", "id": change["dashboard"],
                                                    "action": "tagged", "tag": change["tag"]}],
                                  detail={"note": ", ".join(change["tags"]) + " in Superset's dashboard list", "was": change["was"]})
            loaded = {found.get("id"): found.get("version") for found in self.superset.extensions()}
            self.last = {"at": utcnow(), "rows": published, "dashboards_made": made,
                         "dashboards_retired": list(self.retired), "gates_tagged": len(tagged),
                         "projects_skipped": list(self.skipped),
                         # Superset's loader fails quietly — it prints, and starts without the extension:
                         # so it is asked, each time, whether sharpsight-bi.supx is among what it loaded
                         "extension": f"sharpsight.bi {loaded[EXTENSION]}" if EXTENSION in loaded else None}
            self.error = None
            return self.last

    def watch(self) -> None:
        """Refresh when something happened — every action leaves an audit record, and the trail says so
        (AuditLog.on_record): nothing is polled. A burst of records is one refresh. A failure — Superset
        restarting, the warehouse away — is kept for /health to show and tried again within a minute: what
        Superset shows is late, never wrong for long."""
        self.audit.on_record = self._changed.set

        def loop() -> None:
            self._changed.set()                               # once at start: the records as they stand
            while True:
                self._changed.wait(timeout=60 if self.error else None)
                threading.Event().wait(2)                     # let a burst finish
                self._changed.clear()
                try:
                    self.refresh()
                except (psycopg2.Error, SupersetError, OSError, ValueError, KeyError) as error:
                    self._dashboards_ready = False
                    self.error = f"{type(error).__name__}: {str(error)[:300]}"
                    log.warning("the records could not be shown in Superset — %s", self.error)
        threading.Thread(target=loop, name="superset-view", daemon=True).start()
