"""The governed registries: datasets, metrics, templates, design tokens, visualizations, security, vocabulary.

They are files, read at start and checked against each other. A registry that does not hold together stops
the service rather than serving half of itself: a template naming a colour scheme nobody approved is found
here, not on a customer's screen.

Where a dataset physically lives is NOT in these files. It is read from dbt's own manifest, so the registry
cannot drift from what dbt built.

A registry is never half-replaced. `reload()` builds a whole new one beside the one in service, cross-checks
it, and swaps it in only when it holds together; a broken edit leaves the service on what it had. And
`python -m aibi.registry --check` does the same load in a one-shot process, so an engineer reads the error in
seconds without stopping the engine.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

import sqlglot
import yaml
from pydantic import ValidationError
from sqlglot import exp

from .models import DatasetDef, DesignTokens, MetricDef, Rbac, TemplateDef, Visualization


class RegistryError(Exception):
    pass


def _load(path: Path) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RegistryError(f"{path.name}: not valid YAML — {exc}") from exc
    if not isinstance(doc, dict):
        raise RegistryError(f"{path.name}: expected a mapping at the top")
    return doc


def expression_columns(expression: str) -> tuple[list[str], Optional[str]]:
    """The columns a metric's SQL expression names, read as a tree — a function's name or a word inside a
    string is not a column — and why it could not be read, when it could not."""
    try:
        tree = sqlglot.parse_one(expression, read="postgres")
    except sqlglot.errors.ParseError as exc:
        return [], str(exc).splitlines()[0]
    if tree is None:
        return [], "it is empty"
    return list(dict.fromkeys(column.name for column in tree.find_all(exp.Column))), None


def _explain(path: Path, exc: ValidationError) -> RegistryError:
    lines = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        lines.append(f"{where}: {err['msg']}")
    return RegistryError(f"{path.name}: " + "; ".join(lines))


class Registry:
    def __init__(self, registry_dir: Path, generated_dir: Optional[Path] = None,
                 prod_manifest: Optional[Path] = None, default_schema: str = "bi"):
        self.registry_dir = registry_dir
        self.generated_dir = generated_dir
        self.prod_manifest = prod_manifest
        self.default_schema = default_schema
        self.datasets: dict[str, DatasetDef] = {}
        self.metrics: dict[str, MetricDef] = {}
        self.templates: dict[str, TemplateDef] = {}
        self.visualizations: dict[str, Visualization] = {}
        self.tokens: DesignTokens
        self.rbac: Rbac
        self.lexicon: dict[str, Any] = {}
        self.policies: dict[str, Any] = {}
        self.compatibility: dict[str, Any] = {}
        # where each metric was read from, so that a problem names the file a person has to open
        self.files: dict[str, str] = {}
        # every model and seed name in dbt's production manifest; None when there is no manifest to ask, in
        # which case a metric's dbt_models cannot be checked and are not (a unit test, or a first start)
        self.dbt_nodes: Optional[set[str]] = None
        self._load()

    # ── loading ─────────────────────────────────────────────────────────────────────────────────────────────
    def reload(self) -> dict[str, Any]:
        """Read the files again, as a NEW registry, and take its content only if it holds together.

        The new registry is a whole object: if a file is broken its constructor raises and this one is not
        touched, so the service keeps answering with what it had. Its content is then moved into this object
        rather than the object being replaced, because every agent holds a reference to this one."""
        candidate = Registry(self.registry_dir, generated_dir=self.generated_dir,
                             prod_manifest=self.prod_manifest, default_schema=self.default_schema)
        self.__dict__.update(candidate.__dict__)
        return self.summary()

    def summary(self) -> dict[str, Any]:
        return {"datasets": len(self.datasets), "metrics": len(self.metrics), "templates": len(self.templates),
                "generated_datasets": sum(1 for d in self.datasets.values() if d.generated_by),
                "dbt_manifest": str(self.prod_manifest) if self.dbt_nodes is not None else None}

    def _load(self) -> None:
        root = self.registry_dir
        self.datasets = {}
        for path in sorted((root / "datasets").glob("*.yaml")):
            self._add_dataset(path)
        if self.generated_dir and self.generated_dir.exists():
            for path in sorted(self.generated_dir.glob("*.yaml")):
                self._add_dataset(path)

        self.metrics = {}
        for path in sorted((root / "metrics").glob("*.yaml")):
            doc = _load(path)
            try:
                metric = MetricDef(**doc.get("metric", {}))
            except ValidationError as exc:
                raise _explain(path, exc) from exc
            self.metrics[metric.id] = metric
            self.files[metric.id] = f"metrics/{path.name}"

        self.templates = {}
        for path in sorted((root / "templates").glob("*.yaml")):
            try:
                template = TemplateDef(**_load(path))
            except ValidationError as exc:
                raise _explain(path, exc) from exc
            self.templates[template.id] = template

        try:
            self.tokens = DesignTokens(**_load(root / "design" / "tokens.yaml"))
            self.rbac = Rbac(**_load(root / "security" / "rbac.yaml"))
            self.visualizations = {name: Visualization(**body) for name, body in
                                   _load(root / "visualizations.yaml").get("visualizations", {}).items()}
        except ValidationError as exc:
            raise RegistryError(f"registry: {exc}") from exc
        self.lexicon = _load(root / "lexicon.yaml")
        self.policies = _load(root / "policies.yaml")
        matrix = root / "compatibility.yaml"
        self.compatibility = _load(matrix) if matrix.exists() else {}

        self._resolve_physical()
        self._cross_check()

    def _add_dataset(self, path: Path) -> None:
        doc = _load(path)
        try:
            dataset = DatasetDef(**doc.get("dataset", {}), columns=doc.get("columns", {}))
        except ValidationError as exc:
            raise _explain(path, exc) from exc
        if dataset.id in self.datasets:
            raise RegistryError(f"{path.name}: dataset {dataset.id} is defined twice")
        self.datasets[dataset.id] = dataset

    def _resolve_physical(self) -> None:
        """Each dbt-backed dataset's schema, from the production manifest."""
        schemas: dict[str, str] = {}
        if self.prod_manifest and self.prod_manifest.exists():
            try:
                manifest = json.loads(self.prod_manifest.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise RegistryError(f"{self.prod_manifest}: dbt's manifest is not valid JSON — {exc}") from exc
            self.dbt_nodes = set()
            for node in manifest.get("nodes", {}).values():
                if node.get("resource_type") in ("model", "seed"):
                    schemas[node.get("alias") or node["name"]] = node["schema"]
                    self.dbt_nodes.update({node["name"], node.get("alias") or node["name"]})
        for dataset in self.datasets.values():
            if dataset.db_schema is None:
                dataset.db_schema = schemas.get(dataset.source_model, self.default_schema)

    def _cross_check(self) -> None:
        problems: list[str] = []
        for metric in self.metrics.values():
            where = f"{self.files.get(metric.id, 'metrics')}: metric {metric.id}"
            named, unreadable = expression_columns(metric.expression)
            if unreadable:
                problems.append(f"{where}: its expression is not SQL the engine can read — {unreadable}")
            for ds_id in metric.lineage.datasets:
                dataset = self.datasets.get(ds_id)
                if dataset is None:
                    problems.append(f"{where}: lineage names an unknown dataset {ds_id}")
                    continue
                for column in metric.lineage.columns:
                    if column not in dataset.columns:
                        problems.append(f"{where}: column {column} is not in {ds_id}")
                # The expression is what Superset runs on the dataset: a column it names that the dataset lacks
                # is an error on a dashboard, so it is an error here, at load.
                for column in named:
                    if column not in dataset.columns:
                        problems.append(f"{where}: its expression names {column}, which is not a column of {ds_id}")
            if self.dbt_nodes is not None:
                for model in metric.lineage.dbt_models:
                    if model not in self.dbt_nodes:
                        problems.append(f"{where}: lineage names dbt model {model}, which is not in dbt's "
                                        f"production manifest ({self.prod_manifest})")
        for dataset in self.datasets.values():
            for name in dataset.grain + dataset.join_keys + [c for c in (dataset.time_column,) if c]:
                if name not in dataset.columns:
                    problems.append(f"dataset {dataset.id}: {name} is named but is not one of its columns")
        tokens = self.tokens
        for template in self.templates.values():
            tid = template.id
            placed = [p.id for row in template.layout for p in row.slots]
            if sorted(placed) != sorted(template.slots):
                problems.append(f"template {tid}: the layout and the slot list do not name the same slots")
            minimum = template.responsive.min_slot_width
            for row in template.layout:
                if sum(p.width for p in row.slots) > template.grid.columns:
                    problems.append(f"template {tid}: row {row.row} is wider than the grid")
                # the narrowest a slot may be, by kind — collapsing only ever widens one, so the check is here
                for placement in row.slots:
                    slot = template.slots.get(placement.id)
                    kind = "kpi" if slot is not None and slot.purpose == "kpi" else "chart"
                    if placement.width < minimum.get(kind, 1):
                        problems.append(f"template {tid}: slot {placement.id} is {placement.width} columns wide, "
                                        f"under the template's own minimum of {minimum[kind]} for a {kind}")
            for slot_id, slot in template.slots.items():
                for kind in slot.accepts:
                    if kind not in self.visualizations:
                        problems.append(f"template {tid}: slot {slot_id} accepts {kind}, which is not approved")
            for name, brand in tokens.brands.items():
                if brand.color_scheme not in tokens.color_schemes:
                    problems.append(f"brand {name}: colour scheme {brand.color_scheme} is not approved")
            if tokens.default_brand is not None and tokens.default_brand not in tokens.brands:
                problems.append(f"default brand {tokens.default_brand} is not a brand")
            if template.theme.color_scheme not in tokens.color_schemes:
                problems.append(f"template {tid}: colour scheme {template.theme.color_scheme} is not approved")
            if template.theme.sequential_scheme not in tokens.sequential_schemes:
                problems.append(f"template {tid}: sequential scheme {template.theme.sequential_scheme} is not approved")
            if template.theme.variant not in tokens.theme_variants:
                problems.append(f"template {tid}: theme variant {template.theme.variant} is not approved")
            for use, name in template.typography.items():
                if name not in tokens.typography:
                    problems.append(f"template {tid}: typography {use} → {name} is not a token")
            for use, name in template.spacing.items():
                if name not in tokens.spacing:
                    problems.append(f"template {tid}: spacing {use} → {name} is not a token")
            for use, name in template.colors.items():
                if name not in tokens.colors:
                    problems.append(f"template {tid}: colour {use} → {name} is not a token")
            for component, variant in template.components.items():
                if variant not in tokens.component_variants.get(component, []):
                    problems.append(f"template {tid}: {component} variant {variant} is not approved")
            rows = [row.row for row in template.layout]
            owned = [name for section in template.sections for name in section.rows]
            if template.sections and (sorted(owned) != sorted(rows) or owned != [r for r in rows if r in owned]):
                problems.append(f"template {tid}: its sections must name every row exactly once, in the layout's order")
            if len({s.id for s in template.sections}) != len(template.sections):
                problems.append(f"template {tid}: two sections have the same id")
        for user, body in self.rbac.users.items():
            for role in body.roles:
                if role not in self.rbac.roles:
                    problems.append(f"rbac: user {user} has an unknown role {role}")
        if problems:
            raise RegistryError("the registries do not hold together:\n  " + "\n  ".join(problems))

    # ── reading ─────────────────────────────────────────────────────────────────────────────────────────────
    def dataset(self, dataset_id: str) -> DatasetDef:
        try:
            return self.datasets[dataset_id]
        except KeyError:
            raise RegistryError(f"no dataset is registered as {dataset_id}") from None

    def metric(self, metric_id: str) -> MetricDef:
        try:
            return self.metrics[metric_id]
        except KeyError:
            raise RegistryError(f"no metric is registered as {metric_id}") from None

    def template(self, name: str) -> TemplateDef:
        wanted = name.strip().lower()
        for template in self.templates.values():
            if wanted == template.id or wanted in (a.lower() for a in template.template.aliases):
                return template
        raise RegistryError(f"no dashboard template is registered as {name}")

    def dataset_by_relation(self, schema: Optional[str], table: str) -> Optional[DatasetDef]:
        matches = [d for d in self.datasets.values()
                   if d.source_model == table and (schema is None or d.db_schema == schema)]
        return matches[0] if len(matches) == 1 else None

    # ── what the engine adds ────────────────────────────────────────────────────────────────────────────────
    def register_generated(self, dataset: DatasetDef) -> Path:
        """A dataset the engine built. It is written beside the governed ones, never among them, and it is
        never certified: certification is a decision, and it is not this service's to take."""
        if self.generated_dir is None:
            raise RegistryError("this registry has nowhere to keep generated datasets")
        if dataset.certified:
            raise RegistryError("a generated dataset cannot be registered as certified")
        existing = self.datasets.get(dataset.id)
        if existing is not None and not existing.generated_by:
            raise RegistryError(f"{dataset.id} is a governed dataset and cannot be replaced by a generated one")
        if existing is not None and existing.project != dataset.project:
            raise RegistryError(f"{dataset.id} was generated for BI project {existing.project} and cannot be "
                                f"replaced by {dataset.project}")
        self.generated_dir.mkdir(parents=True, exist_ok=True)
        body = dataset.model_dump(exclude_none=True)
        columns = body.pop("columns")
        path = self.generated_dir / f"{dataset.id}.yaml"
        path.write_text(yaml.safe_dump({"dataset": body, "columns": columns}, sort_keys=False, allow_unicode=True),
                        encoding="utf-8")
        self.datasets[dataset.id] = dataset
        return path

    def unregister_generated(self, dataset_id: str) -> None:
        dataset = self.datasets.get(dataset_id)
        if dataset is None or not dataset.generated_by:
            raise RegistryError(f"{dataset_id} is not a generated dataset")
        (self.generated_dir / f"{dataset_id}.yaml").unlink(missing_ok=True)
        del self.datasets[dataset_id]


# ── the one-shot check ──────────────────────────────────────────────────────────────────────────────────────
def _parse_dbt(project_dir: Path) -> Optional[str]:
    """`dbt parse` on a copy of the governed project: what is wrong with its YAML or its Jinja, without a
    database. The profile reads its connection from the environment, so a placeholder is given for anything
    unset — parse never connects. Returns dbt's own words when it fails, None when it parses."""
    work = Path(tempfile.mkdtemp(prefix="dbt-check-")) / "dbt"
    try:
        shutil.copytree(project_dir, work, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages",
                                                                         ".user.yml", "__pycache__"))
        env = {"DBT_HOST": "unused", "DBT_USER": "unused", "DBT_PASSWORD": "unused", "DBT_DBNAME": "unused",
               **os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"}
        done = subprocess.run(["dbt", "--no-use-colors", "parse", "--project-dir", str(work),
                               "--profiles-dir", str(work / "profiles")],
                              cwd=str(work), env=env, capture_output=True, text=True, timeout=180)
        if done.returncode != 0:
            return "\n".join(((done.stdout or "") + (done.stderr or "")).splitlines()[-15:])
        return None
    except FileNotFoundError:
        return "dbt is not installed where this check runs"
    finally:
        shutil.rmtree(work.parent, ignore_errors=True)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aibi.registry",
                                     description="Load the governed registries the way the engine does, and say "
                                                 "whether they hold together.")
    parser.add_argument("--check", action="store_true",
                        help="load and cross-check; print the problem and exit 1 when there is one")
    parser.add_argument("--dbt", action="store_true", help="also parse the governed dbt project")
    args = parser.parse_args(argv)
    if not args.check:
        parser.print_help()
        return 2
    registry_dir = Path(os.environ.get("AIBI_REGISTRY_DIR", "/app/governance/registry"))
    state = Path(os.environ.get("AIBI_STATE_DIR", "/var/lib/ai-bi"))
    manifest = Path(os.environ.get("AIBI_DBT_PROD_STATE", "/var/lib/dbt-prod")) / "manifest.json"
    failed = False
    try:
        registry = Registry(registry_dir, generated_dir=state / "registry" / "datasets", prod_manifest=manifest)
    except RegistryError as exc:
        print(f"RegistryError: {exc}", flush=True)
        failed = True
    else:
        found = registry.summary()
        checked = (f"dbt models checked against {found['dbt_manifest']}" if found["dbt_manifest"]
                   else f"dbt models NOT checked: there is no production manifest at {manifest}")
        print(f"the registry holds together: {found['datasets']} datasets ({found['generated_datasets']} "
              f"generated), {found['metrics']} metrics, {found['templates']} templates; {checked}", flush=True)
    if args.dbt:
        problem = _parse_dbt(Path(os.environ.get("AIBI_DBT_PROJECT_DIR", "/app/governance/dbt")))
        if problem:
            print(f"dbt parse FAILED:\n{problem}", flush=True)
            failed = True
        else:
            print("the dbt project parses", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
