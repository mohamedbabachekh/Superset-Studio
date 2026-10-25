"""The governed registries: datasets, metrics, templates, design tokens, visualizations, security, vocabulary.

They are files, read at start and checked against each other. A registry that does not hold together stops
the service rather than serving half of itself: a template naming a colour scheme nobody approved is found
here, not on a customer's screen.

Where a dataset physically lives IS in these files: each dataset names its `relation` (« bi.mart_cem_qoe_daily »)
in its own YAML, and nothing else is asked. One place to read it means one place to change it, and a relation
nobody wrote down stops the load instead of being guessed.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import ValidationError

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


def _explain(path: Path, exc: ValidationError) -> RegistryError:
    lines = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        lines.append(f"{where}: {err['msg']}")
    return RegistryError(f"{path.name}: " + "; ".join(lines))


class Registry:
    def __init__(self, registry_dir: Path, generated_dir: Optional[Path] = None):
        # `generated_dir` holds what the former transformation path registered. Nothing writes there any more;
        # it is still read so that discarding an old project can find, and take away, what it had generated.
        self.registry_dir = registry_dir
        self.generated_dir = generated_dir
        self.datasets: dict[str, DatasetDef] = {}
        self.metrics: dict[str, MetricDef] = {}
        self.templates: dict[str, TemplateDef] = {}
        self.visualizations: dict[str, Visualization] = {}
        self.tokens: DesignTokens
        self.rbac: Rbac
        self.lexicon: dict[str, Any] = {}
        self.policies: dict[str, Any] = {}
        self.compatibility: dict[str, Any] = {}
        self.reload()

    # ── loading ─────────────────────────────────────────────────────────────────────────────────────────────
    def reload(self) -> None:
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

        self._cross_check()

    _RELATION = re.compile(r"^([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)$")

    def _add_dataset(self, path: Path) -> None:
        doc = _load(path)
        header = dict(doc.get("dataset") or {})
        relation = header.pop("relation", None)
        if relation is not None:
            # `schema.table`, both plain identifiers: the relation ends up inside SQL, so it is not taken loosely
            found = self._RELATION.match(str(relation).strip())
            if found is None:
                raise RegistryError(f"{path.name}: relation « {relation} » is not schema.table")
            if header.get("source_model") or header.get("db_schema"):
                raise RegistryError(f"{path.name}: the dataset says where it is twice; `relation` alone says it")
            header["db_schema"], header["source_model"] = found.groups()
        try:
            dataset = DatasetDef(**header, columns=doc.get("columns", {}))
        except ValidationError as exc:
            raise _explain(path, exc) from exc
        if not dataset.db_schema:
            raise RegistryError(f"{path.name}: dataset {dataset.id} names no relation (relation: schema.table)")
        if dataset.id in self.datasets:
            raise RegistryError(f"{path.name}: dataset {dataset.id} is defined twice")
        self.datasets[dataset.id] = dataset

    def _cross_check(self) -> None:
        problems: list[str] = []
        for metric in self.metrics.values():
            for ds_id in metric.lineage.datasets:
                dataset = self.datasets.get(ds_id)
                if dataset is None:
                    problems.append(f"metric {metric.id}: lineage names an unknown dataset {ds_id}")
                    continue
                for column in metric.lineage.columns:
                    if column not in dataset.columns:
                        problems.append(f"metric {metric.id}: column {column} is not in {ds_id}")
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

    # ── what an earlier version of the engine added ─────────────────────────────────────────────────────────
    def unregister_generated(self, dataset_id: str) -> None:
        dataset = self.datasets.get(dataset_id)
        if dataset is None or not dataset.generated_by:
            raise RegistryError(f"{dataset_id} is not a generated dataset")
        (self.generated_dir / f"{dataset_id}.yaml").unlink(missing_ok=True)
        del self.datasets[dataset_id]
