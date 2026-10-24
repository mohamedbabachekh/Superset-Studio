"""Where a number on a dashboard comes from: dashboard → chart → metric → dataset → dbt model → source.

One answer, drawn in three places — the Studio's « Where this number comes from », its Data screen, and the
Data models page — so that the three can never disagree. It is assembled from what the engine already holds,
never typed by hand:

- the dashboard's specification (which chart computes which metric on which dataset),
- the governed registry (the metric's expression, owner and certification; the dataset's relation),
- dbt's production manifest and run_results.json (what each model is built from, and how its tests went),
- the engine's own records of the models it generated in bi_dev (their tests, as it last ran them).

A test status here is the one dbt reported. A model nobody ran tests on says « not run »; it is never drawn
as passed.

The same sources give the metrics catalogue: every governed metric, searchable by its id, its name, its
synonyms, or the name of a table it is computed on — the table a person copies from Superset's « Voir la
requête » finds its metric, including a model the engine generated, which is labelled as such and never as
certified.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .models import DashboardSpec, DatasetDef, MetricDef
from .registry import Registry, RegistryError
from .semantic_agent import SemanticAgent

KINDS = ("dashboard", "chart", "metric", "dataset", "model")
FAILED = ("fail", "error", "runtime error")

# (project_id, specification as stored, what is known of its dashboard: title, url, status)
ProjectRow = tuple[str, dict[str, Any], dict[str, Any]]


class LineageError(RegistryError):
    """Nothing is known by that name. A RegistryError, so the API answers it as « not found »."""


def test_summary(tests: list[dict[str, Any]]) -> dict[str, Any]:
    """How a node's tests went, in one word and in counts. « none » when it has no test, which is not a pass."""
    items = [{"name": t.get("name"), "status": t.get("status") or "not run"} for t in tests]
    failed = sum(1 for t in items if t["status"] in FAILED)
    warned = sum(1 for t in items if t["status"] == "warn")
    passed = sum(1 for t in items if t["status"] in ("pass", "success"))
    not_run = len(items) - failed - warned - passed
    if not items:
        word = "none"
    elif failed:
        word = "fail"
    elif not_run:
        word = "not run"
    elif warned:
        word = "warn"
    else:
        word = "pass"
    return {"status": word, "total": len(items), "passed": passed, "failed": failed, "warned": warned,
            "not_run": not_run, "items": items}


def normalise_table(text: str) -> str:
    """`"devkit"."bi"."mart_x"`, `bi.mart_x` and `mart_x` as one shape: lower case, no quotes, no database."""
    cleaned = re.sub(r'["`\[\]]', "", text.strip().lower())
    parts = [p for p in cleaned.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 3 else ".".join(parts)


class _Artifacts:
    """dbt's production manifest and run results, indexed, and read again only when the files change."""

    def __init__(self, directory: Optional[Path]):
        self.directory = directory
        self._stamp: Optional[tuple[float, float]] = None
        self.nodes: dict[str, dict[str, Any]] = {}
        self.by_name: dict[str, str] = {}
        self.sources: dict[str, dict[str, Any]] = {}
        self.exposures: dict[str, dict[str, Any]] = {}
        self.tests: dict[str, list[dict[str, Any]]] = {}
        self.outcomes: dict[str, Any] = {}

    def fresh(self) -> "_Artifacts":
        if self.directory is None:
            return self
        manifest, results = self.directory / "manifest.json", self.directory / "run_results.json"
        stamp = (manifest.stat().st_mtime if manifest.exists() else 0.0,
                 results.stat().st_mtime if results.exists() else 0.0)
        if stamp != self._stamp:
            self._read(manifest, results)
            self._stamp = stamp
        return self

    def _read(self, manifest_path: Path, results_path: Path) -> None:
        def load(path: Path) -> dict[str, Any]:
            try:
                return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            except ValueError:
                return {}
        manifest, results = load(manifest_path), load(results_path)
        outcomes = {r.get("unique_id"): r.get("status") for r in results.get("results", [])}
        self.nodes, self.by_name, self.tests = {}, {}, {}
        self.sources = manifest.get("sources", {})
        self.exposures = manifest.get("exposures", {})
        for unique_id, node in manifest.get("nodes", {}).items():
            kind = node.get("resource_type")
            if kind in ("model", "seed"):
                self.nodes[unique_id] = node
                self.by_name[node.get("name")] = unique_id
            elif kind == "test":
                for parent in node.get("depends_on", {}).get("nodes", []):
                    self.tests.setdefault(parent, []).append(
                        {"name": node.get("name"), "unique_id": unique_id,
                         "description": node.get("description") or "",
                         "status": outcomes.get(unique_id, "not run")})
        self.outcomes = outcomes


class Lineage:
    def __init__(self, registry: Registry, prod_state_dir: Optional[Path] = None,
                 nodes: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
                 projects: Optional[Callable[[], Iterable[ProjectRow]]] = None,
                 project: Optional[Callable[[str], Optional[ProjectRow]]] = None,
                 readable: Optional[Callable[[DatasetDef], bool]] = None):
        """`nodes`: the engine's record of a model by name (Store.lineage_for) — how a generated model in bi_dev
        is known, since the production manifest never holds it. `projects`: every project's committed
        specification, for « which dashboards read this model ». `project`: one project as the Studio shows
        it — its draft when it has one — for that dashboard's own chain; by default, its row in `projects`.
        `readable`: whether the person asking may read a dataset; one they may not is named, never described."""
        self.registry = registry
        self.semantic = SemanticAgent(registry)
        self._artifacts = _Artifacts(prod_state_dir)
        self._nodes = nodes or (lambda name: None)
        self._projects = projects or (lambda: [])
        self._project = project or (lambda pid: next((r for r in self._projects() if r[0] == pid), None))
        self._readable = readable or (lambda dataset: True)

    @classmethod
    def from_store(cls, registry: Registry, prod_state_dir: Path, store: Any,
                   readable: Optional[Callable[[DatasetDef], bool]] = None,
                   tenant: Optional[str] = None) -> "Lineage":
        """Wired to the engine's own records: what the API serves. With a tenant, only its projects are seen,
        as every other route sees them."""
        def mine(body: dict[str, Any]) -> bool:
            return tenant is None or body.get("tenant") == tenant

        def meta_of(body: dict[str, Any]) -> dict[str, Any]:
            latest = store.latest_version(body["project_id"])
            return {"title": body.get("title"), "status": latest.status if latest else None,
                    "version": latest.version if latest else None,
                    "url": (latest.dashboard or {}).get("url") if latest else None}

        def projects() -> list[ProjectRow]:
            return [(body["project_id"], body["spec"], meta_of(body)) for body in store.list_projects()
                    if body.get("spec") and mine(body)]

        def project(project_id: str) -> Optional[ProjectRow]:
            body = store.get_project(project_id)
            if not body or not mine(body):
                return None
            spec = (body.get("draft") or {}).get("spec") or body.get("spec")
            return (project_id, spec, meta_of(body)) if spec else None
        return cls(registry, prod_state_dir, nodes=store.lineage_for, projects=projects, project=project,
                   readable=readable)

    # ── nodes ───────────────────────────────────────────────────────────────────────────────────────────────
    def _dbt(self, name: str) -> Optional[dict[str, Any]]:
        """A model or seed, as the production build knows it, or else as the engine recorded it in bi_dev."""
        artifacts = self._artifacts.fresh()
        unique_id = artifacts.by_name.get(name)
        if unique_id is not None:
            node = artifacts.nodes[unique_id]
            meta = node.get("meta") or node.get("config", {}).get("meta", {}) or {}
            return {"unique_id": unique_id, "name": name, "resource_type": node.get("resource_type"),
                    "environment": "prod", "schema": node.get("schema"),
                    "certified": bool(meta.get("certified")), "description": node.get("description") or "",
                    "status": artifacts.outcomes.get(unique_id), "path": node.get("original_file_path"),
                    "parents": node.get("depends_on", {}).get("nodes", []),
                    "tests": artifacts.tests.get(unique_id, [])}
        recorded = self._nodes(name)
        if recorded is None:
            return None
        meta = recorded.get("meta") or {}
        return {"unique_id": recorded.get("unique_id"), "name": name,
                "resource_type": recorded.get("resource_type", "model"),
                "environment": recorded.get("environment", "dev"), "schema": recorded.get("schema"),
                # nothing the engine generated is certified, whatever its YAML might say
                "certified": bool(meta.get("certified")) and recorded.get("environment") == "prod",
                "description": recorded.get("description") or "", "status": recorded.get("status"),
                "path": recorded.get("path"),
                "parents": [p.get("unique_id") for p in recorded.get("depends_on", [])],
                "tests": recorded.get("tests", [])}

    @staticmethod
    def _docs(unique_id: Optional[str]) -> Optional[str]:
        """The fragment dbt's documentation site opens a node at (the Data models page appends it)."""
        if not unique_id:
            return None
        kind = unique_id.split(".", 1)[0]
        return f"#!/{kind}/{unique_id}"

    def model_node(self, name: str, dataset: Optional[DatasetDef] = None) -> dict[str, Any]:
        found = self._dbt(name)
        if found is None:
            return {"kind": "model", "id": name, "label": name, "known": False,
                    "environment": dataset.environment if dataset else None,
                    "relation": dataset.relation if dataset else None, "certified": False,
                    "status": None, "tests": test_summary([]), "docs": None,
                    "note": "dbt has not built this model: it is in neither the production manifest nor the "
                            "engine's records"}
        relation = f"{found['schema']}.{name}" if found.get("schema") else (dataset.relation if dataset else name)
        node = {"kind": found["resource_type"] or "model", "id": name, "label": name, "known": True,
                "unique_id": found["unique_id"], "environment": found["environment"], "relation": relation,
                "certified": found["certified"], "status": found["status"], "description": found["description"],
                "path": found["path"], "tests": test_summary(found["tests"]), "docs": self._docs(found["unique_id"]),
                "parents": found["parents"]}
        if dataset is not None and dataset.generated_by:
            node["certified"] = False
            node["note"] = f"generated for {dataset.project}, not certified"
        return node

    def source_node(self, unique_id: str) -> dict[str, Any]:
        artifacts = self._artifacts.fresh()
        source = artifacts.sources.get(unique_id) or {}
        name = f"{source.get('source_name', '?')}.{source.get('name', unique_id.split('.')[-1])}"
        return {"kind": "source", "id": name, "label": name, "known": bool(source), "unique_id": unique_id,
                "environment": "prod", "relation": f"{source.get('schema')}.{source.get('identifier') or source.get('name')}"
                if source else None, "certified": None, "description": source.get("description") or "",
                "tests": test_summary(artifacts.tests.get(unique_id, [])), "docs": self._docs(unique_id),
                "parents": []}

    def _by_unique_id(self, unique_id: str) -> Optional[dict[str, Any]]:
        if unique_id.startswith("source."):
            return self.source_node(unique_id)
        name = unique_id.split(".")[-1]
        return self.model_node(name) if name else None

    def upstream(self, model: dict[str, Any]) -> list[dict[str, Any]]:
        """Everything the model is built from, nearest first, each once, down to the sources."""
        seen: set[str] = set()
        found: list[dict[str, Any]] = []
        queue = list(model.get("parents", []))
        while queue:
            unique_id = queue.pop(0)
            if not unique_id or unique_id in seen:
                continue
            seen.add(unique_id)
            node = self._by_unique_id(unique_id)
            if node is None:
                continue
            found.append(node)
            queue += node.get("parents", [])
        return found

    def metric_node(self, metric: MetricDef) -> dict[str, Any]:
        return {"kind": "metric", "id": metric.id, "label": metric.name, "certified": metric.certified,
                "owner": metric.owner, "version": metric.version, "expression": metric.expression,
                "aggregation": metric.aggregation, "documentation": metric.documentation.strip(),
                "file": self.registry.files.get(metric.id)}

    @staticmethod
    def dataset_node(dataset: DatasetDef) -> dict[str, Any]:
        node = {"kind": "dataset", "id": dataset.id, "label": dataset.name, "certified": dataset.certified,
                "environment": dataset.environment, "relation": dataset.relation, "owner": dataset.owner,
                "model": dataset.source_model, "generated_for": dataset.project if dataset.generated_by else None}
        if dataset.generated_by:
            node["note"] = f"generated for {dataset.project}, not certified"
        return node

    # ── chains ──────────────────────────────────────────────────────────────────────────────────────────────
    def _tail(self, metric: MetricDef, dataset: DatasetDef) -> dict[str, Any]:
        """metric → dataset → model, and what the model is built from."""
        if not self._readable(dataset):
            # named, so the chain is not silently shorter; not described, since the person may not read it
            hidden = {"kind": "dataset", "id": dataset.id, "label": dataset.id, "hidden": True,
                      "note": "you may not read this dataset, so where it comes from is not shown"}
            return {"nodes": [self.metric_node(metric), hidden], "upstream": [], "sources": [],
                    "governed": dataset.certified and dataset.environment == "prod" and not dataset.generated_by,
                    "flags": []}
        model = self.model_node(dataset.source_model, dataset)
        upstream = self.upstream(model)
        nodes = [self.metric_node(metric), self.dataset_node(dataset), model]
        flags = []
        if not dataset.certified or dataset.environment != "prod" or not model.get("certified"):
            reason = model.get("note") or ("not certified" if not dataset.certified else
                                           f"in the {dataset.environment} environment")
            flags.append(f"reads {dataset.relation}: {reason}")
        failing = [n for n in [model, *upstream] if n["tests"]["status"] == "fail"]
        flags += [f"{n['id']}: {n['tests']['failed']} test(s) failed" for n in failing]
        return {"nodes": nodes, "upstream": upstream,
                "sources": [n for n in upstream if n["kind"] == "source"],
                # what the PROD gate asks: a certified dataset, in prod, on a certified model, tests not failing
                "governed": not flags, "flags": flags}

    def _dataset_of(self, metric: MetricDef, dataset_id: Optional[str]) -> DatasetDef:
        if dataset_id:
            return self.registry.dataset(dataset_id)
        if not metric.lineage.datasets:
            raise LineageError(f"metric {metric.id} names no dataset in its lineage")
        return self.registry.dataset(metric.lineage.datasets[0])

    @staticmethod
    def chart_node(component: dict[str, Any], metric: MetricDef, dataset: DatasetDef) -> dict[str, Any]:
        dimension = component.get("dimension")
        label = component.get("title") or (f"{metric.name} by {dataset.label(dimension)}" if dimension else metric.name)
        return {"kind": "chart", "id": component["slot"], "label": label, "type": component.get("type")}

    def chart(self, project_id: str, spec: DashboardSpec | dict[str, Any], slot: str,
              meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        spec = spec_dict(spec)
        component = next((c for c in spec.get("components", []) if c.get("slot") == slot), None)
        if component is None:
            raise LineageError(f"{project_id} has no chart in slot {slot}")
        metric = self.registry.metric(component["metric"])
        dataset = self._dataset_of(metric, component.get("dataset"))
        tail = self._tail(metric, dataset)
        board = self.dashboard_node(project_id, spec, meta)
        return {"kind": "chart", "id": f"{project_id}:{slot}",
                **tail, "nodes": [board, self.chart_node(component, metric, dataset), *tail["nodes"]]}

    @staticmethod
    def dashboard_node(project_id: str, spec: dict[str, Any], meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        meta = meta or {}
        header = spec.get("dashboard", {})
        return {"kind": "dashboard", "id": project_id, "label": meta.get("title") or header.get("title") or project_id,
                "url": meta.get("url"), "status": meta.get("status"), "version": meta.get("version")}

    def dashboard(self, project_id: str, spec: DashboardSpec | dict[str, Any], meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Every chart's chain. A chart whose metric or dataset is no longer registered says so instead of
        hiding the dashboard's other charts."""
        spec = spec_dict(spec)
        charts, problems = [], []
        for component in spec.get("components", []):
            try:
                charts.append(self.chart(project_id, spec, component["slot"], meta))
            except RegistryError as exc:
                problems.append(f"{component.get('slot')}: {exc}")
        flags = list(dict.fromkeys(f for c in charts for f in c["flags"]))
        return {"kind": "dashboard", "id": project_id, "dashboard": self.dashboard_node(project_id, spec, meta),
                "charts": charts, "flags": flags, "problems": problems,
                "governed": not problems and all(c["governed"] for c in charts)}

    def metric(self, metric_id: str) -> dict[str, Any]:
        metric = self.registry.metric(metric_id)
        chains = [self._tail(metric, d) for d in self.datasets_for(metric)]
        return {"kind": "metric", "id": metric.id, "metric": self.metric_node(metric), "chains": chains,
                "dashboards": self.dashboards_reading(metrics={metric.id})}

    def dataset(self, dataset_id: str) -> dict[str, Any]:
        dataset = self.registry.dataset(dataset_id)
        if not self._readable(dataset):
            raise LineageError(f"no dataset you may read is registered as {dataset_id}")
        model = self.model_node(dataset.source_model, dataset)
        return {"kind": "dataset", "id": dataset.id, "dataset": self.dataset_node(dataset), "model": model,
                "upstream": self.upstream(model),
                "metrics": [m.id for m in self.registry.metrics.values() if self.semantic.valid_on(m, dataset)[0]],
                "dashboards": self.dashboards_reading(datasets={dataset.id})}

    def model(self, name: str) -> dict[str, Any]:
        datasets = [d for d in self.registry.datasets.values() if d.source_model == name and self._readable(d)]
        model = self.model_node(name, datasets[0] if datasets else None)
        if not model["known"] and not datasets:
            raise LineageError(f"no dbt model is known as {name}")
        return {"kind": "model", "id": name, "model": model, "upstream": self.upstream(model),
                "datasets": [self.dataset_node(d) for d in datasets],
                "dashboards": self.dashboards_reading(datasets={d.id for d in datasets})}

    def dashboards_reading(self, datasets: Optional[set[str]] = None,
                           metrics: Optional[set[str]] = None) -> list[dict[str, Any]]:
        """The dashboards with a chart on one of these datasets, or computing one of these metrics."""
        found = []
        for project_id, spec, meta in self._projects():
            slots = [c.get("slot") for c in spec.get("components", [])
                     if (datasets and self._component_dataset(c) in datasets) or (metrics and c.get("metric") in metrics)]
            if slots:
                found.append({**self.dashboard_node(project_id, spec, meta), "charts": slots})
        return found

    def _component_dataset(self, component: dict[str, Any]) -> Optional[str]:
        if component.get("dataset"):
            return component["dataset"]
        metric = self.registry.metrics.get(component.get("metric", ""))
        return metric.lineage.datasets[0] if metric and metric.lineage.datasets else None

    def resolve(self, kind: str, ident: str) -> dict[str, Any]:
        """GET /lineage/{kind}/{id}. A chart is `<project>:<slot>`; a dashboard is its project's id."""
        if kind == "metric":
            return self.metric(ident)
        if kind == "dataset":
            return self.dataset(ident)
        if kind == "model":
            return self.model(ident)
        if kind in ("dashboard", "chart"):
            project_id, _, slot = ident.partition(":")
            row = self._project(project_id)
            if row is None:
                raise LineageError(f"no project is known as {project_id}")
            if kind == "dashboard":
                return self.dashboard(*row)
            if not slot:
                raise LineageError("a chart is named <project>:<slot>")
            return self.chart(row[0], row[1], slot, row[2])
        raise LineageError(f"lineage is drawn for {', '.join(KINDS)}, not for « {kind} »")

    # ── the metrics catalogue ───────────────────────────────────────────────────────────────────────────────
    def datasets_for(self, metric: MetricDef) -> list[DatasetDef]:
        """The datasets a metric may be computed on: its lineage's, then the generated ones derived from them."""
        named = [self.registry.datasets[d] for d in metric.lineage.datasets if d in self.registry.datasets]
        derived = [d for d in self.registry.datasets.values()
                   if d.generated_by and d.id not in metric.lineage.datasets and self.semantic.valid_on(metric, d)[0]]
        return named + sorted(derived, key=lambda d: d.id)

    def catalogue(self, query: str = "") -> list[dict[str, Any]]:
        """Every metric, or those matching the query by id, name, synonym, dataset or table name. Each says what
        it matched on, so a person sees why a metric was offered for the table they typed."""
        wanted = query.strip().lower()
        table = normalise_table(query) if wanted else ""
        found = []
        for metric in sorted(self.registry.metrics.values(), key=lambda m: m.id):
            datasets = []
            for dataset in self.datasets_for(metric):
                if not self._readable(dataset):
                    continue
                model = self.model_node(dataset.source_model, dataset)
                datasets.append({
                    **self.dataset_node(dataset),
                    "label": ("certified" if dataset.certified and not dataset.generated_by
                              else f"generated for {dataset.project}, not certified" if dataset.generated_by
                              else "not certified"),
                    "dbt_model": dataset.source_model, "docs": model.get("docs"), "schema": dataset.db_schema,
                    "project": dataset.project, "data_models_url": data_models_url(dataset.source_model),
                    "tests": {k: v for k, v in model["tests"].items() if k != "items"}})
            matched = self._matches(metric, datasets, wanted, table) if wanted else ["everything"]
            if not matched:
                continue
            governed = [d for d in datasets if not d["generated_for"]]
            found.append({
                "id": metric.id, "name": metric.name, "short_name": metric.short_name,
                "synonyms": metric.synonyms, "expression": metric.expression, "aggregation": metric.aggregation,
                "format": metric.format, "unit": metric.unit, "owner": metric.owner, "certified": metric.certified,
                "version": metric.version, "documentation": metric.documentation.strip(),
                "file": self.registry.files.get(metric.id),
                "classification": metric.classification, "dbt_models": metric.lineage.dbt_models,
                "datasets": datasets, "relations": [d["relation"] for d in datasets],
                # the last real result on the governed models it is computed from
                "test_status": self._worst([d["tests"]["status"] for d in governed]),
                "matched_on": matched})
        return found

    @staticmethod
    def _worst(statuses: list[str]) -> str:
        for word in ("fail", "not run", "warn", "pass"):
            if word in statuses:
                return word
        return "none"

    @staticmethod
    def _matches(metric: MetricDef, datasets: list[dict[str, Any]], wanted: str, table: str) -> list[str]:
        matched = []
        if wanted in metric.id.lower() or wanted in metric.key.lower():
            matched.append(f"metric {metric.id}")
        if wanted in metric.name.lower() or wanted in (metric.short_name or "").lower():
            matched.append(f"name {metric.name}")
        matched += [f"synonym {s}" for s in metric.synonyms if wanted in s.lower()]
        matched += [f"dbt model {m}" for m in metric.lineage.dbt_models if wanted in m.lower()]
        for dataset in datasets:
            relation = (dataset["relation"] or "").lower()
            if table and (table == relation or table == relation.split(".")[-1] or table in relation):
                matched.append(f"table {dataset['relation']}" + (f" ({dataset['label']})" if dataset["generated_for"] else ""))
            elif wanted in dataset["id"].lower():
                matched.append(f"dataset {dataset['id']}")
        return list(dict.fromkeys(matched))



def spec_dict(spec: "DashboardSpec | dict[str, Any]") -> dict[str, Any]:
    """A specification as the lineage reads it, whether it comes as a model or as stored JSON."""
    return spec.model_dump() if isinstance(spec, DashboardSpec) else spec


def data_models_url(model: str) -> str:
    """The Data models page, inside Superset, opened at a model."""
    return f"/sharpsight/data-models/?model={model}"


# ── what the API calls ──────────────────────────────────────────────────────────────────────────────────────
# main.py calls these two with the keywords it offers (registry, store, policy, identity, …) and keeps only the
# ones a signature names: they are the route's contract, the class above is how it is kept.
def _for(registry: Registry, store: Any, policy: Any = None, identity: Any = None,
         prod_state_dir: Optional[Path] = None) -> Lineage:
    readable = (lambda d: policy.can_read(identity, d)) if policy is not None and identity is not None else None
    directory = prod_state_dir or Path(os.environ.get("AIBI_DBT_PROD_STATE", "/var/lib/dbt-prod"))
    return Lineage.from_store(registry, directory, store, readable=readable, tenant=getattr(identity, "tenant", None))


def catalogue(registry: Registry, store: Any, policy: Any = None, identity: Any = None, q: Optional[str] = None,
              prod_state_dir: Optional[Path] = None) -> dict[str, Any]:
    """GET /models: the metrics catalogue, searched by `q`, and the datasets the search names."""
    found = _for(registry, store, policy, identity, prod_state_dir)
    metrics = found.catalogue(q or "")
    wanted = normalise_table(q) if q and q.strip() else ""
    datasets = []
    for dataset in sorted(registry.datasets.values(), key=lambda d: d.id):
        if not found._readable(dataset):
            continue
        words = (dataset.id.lower(), dataset.relation.lower(), dataset.source_model.lower())
        if wanted and not any(wanted in w or wanted == w.split(".")[-1] for w in words):
            continue
        model = found.model_node(dataset.source_model, dataset)
        datasets.append({**found.dataset_node(dataset), "data_models_url": data_models_url(dataset.source_model),
                         "docs": model.get("docs"), "tests": {k: v for k, v in model["tests"].items() if k != "items"}})
    return {"query": q or "", "metrics": metrics, "datasets": datasets}


def graph(answer: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Any answer of Lineage.resolve as one list of nodes and the edges between them, upstream to downstream:
    source → model → dataset → metric → chart → dashboard. Each node keeps every field it had."""
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []

    def add(node: dict[str, Any]) -> str:
        key = f"{node['kind']}:{node['id']}" if node["kind"] != "chart" else f"chart:{node.get('project')}:{node['id']}"
        nodes.setdefault(key, {**node, "key": key, "name": node["id"]})
        return key

    def link(upstream: str, downstream: str) -> None:
        if upstream != downstream and {"from": upstream, "to": downstream} not in edges:
            edges.append({"from": upstream, "to": downstream})

    def chain(found: dict[str, Any], project: Optional[str] = None) -> None:
        keys = [add({**n, "project": project} if n["kind"] == "chart" else n) for n in found["nodes"]]
        for downstream, upstream in zip(keys, keys[1:]):
            link(upstream, downstream)
        by_unique = {n.get("unique_id"): n for n in [*found["nodes"], *found.get("upstream", [])] if n.get("unique_id")}
        for node in [found["nodes"][-1], *found.get("upstream", [])]:
            if not node.get("unique_id"):
                continue
            for parent in node.get("parents", []):
                if parent in by_unique:
                    link(add(by_unique[parent]), add(node))

    kind = answer["kind"]
    if kind == "chart":
        chain(answer, answer["id"].partition(":")[0])
    elif kind == "dashboard":
        for found in answer["charts"]:
            chain(found, answer["id"])
    elif kind == "metric":
        for found in answer["chains"]:
            chain(found)
    else:
        start = answer.get("model") or {}
        chain({"nodes": [*( [answer["dataset"]] if "dataset" in answer else []), start],
               "upstream": answer.get("upstream", [])})
    return list(nodes.values()), edges


def build(kind: str, id: str, registry: Registry, store: Any, policy: Any = None,  # noqa: A002 — the route's word
          identity: Any = None, prod_state_dir: Optional[Path] = None) -> dict[str, Any]:
    """GET /lineage/{kind}/{id}: the answer of Lineage.resolve, with `nodes` and `edges` for a drawing and
    `model` naming the dbt model the chain ends at (the one « Open in Data models » opens)."""
    answer = _for(registry, store, policy, identity, prod_state_dir).resolve(kind, id)
    detail = {k: v for k, v in answer.items() if k != "nodes"}
    chain_nodes = answer.get("nodes")
    nodes, edges = graph(answer)
    end = None
    if kind == "chart":
        end = chain_nodes[-1] if chain_nodes and chain_nodes[-1]["kind"] in ("model", "seed") else None
    elif kind in ("model", "dataset"):
        end = answer.get("model")
    return {**detail, "kind": kind, "id": id, "chain": chain_nodes, "nodes": nodes, "edges": edges,
            "model": end["id"] if end else None,
            "data_models_url": data_models_url(end["id"]) if end else None}
