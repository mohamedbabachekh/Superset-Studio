from __future__ import annotations

import pytest
import yaml

from aibi.dataset_agent import DatasetAgent
from aibi.planner import PLAN, DeterministicParser, match_vocabulary, new_steps, slugify
from aibi.registry import Registry, RegistryError
from aibi.semantic_agent import d3_format


def test_the_registries_load_and_hold_together(registry):
    assert {"cem.qoe_daily", "cem.region", "cem.qoe_site_daily"} <= set(registry.datasets)
    assert set(registry.templates) == {"executive", "telecom-kpi", "operational", "geographic", "customer-experience",
                                       "management"}
    assert registry.metric("cem.qoe_score").certified
    assert registry.template("Executive").id == "executive"
    assert registry.template("executive-telecom-v1").id == "executive"      # the brief's own name for it


def test_an_unclassified_column_stops_the_load(registry_copy):
    path = registry_copy / "datasets" / "cem.qoe_daily.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    del document["columns"]["qoe_score"]["classification"]
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(RegistryError, match="classification"):
        Registry(registry_copy)


def test_a_template_cannot_name_a_colour_scheme_nobody_approved(registry_copy):
    path = registry_copy / "templates" / "executive.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["theme"]["color_scheme"] = "neon"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(RegistryError, match="neon is not approved"):
        Registry(registry_copy)


def test_a_metric_must_point_at_columns_that_exist(registry_copy):
    path = registry_copy / "metrics" / "cem.qoe_score.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["metric"]["lineage"]["columns"] = ["mos"]
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(RegistryError, match="column mos is not in cem.qoe_daily"):
        Registry(registry_copy)


def test_where_a_dataset_is_is_read_from_its_own_file(registry):
    """No manifest is asked: each dataset's YAML names its relation, and that is where its SQL goes."""
    assert registry.dataset("cem.qoe_daily").relation == "bi.mart_cem_qoe_daily"
    assert registry.dataset("cem.region").relation == "bi.dim_region"
    assert registry.dataset("cem.qoe_site_daily").relation == "bi.int_cem__qoe_site_daily"
    # the map's code is a column of the mart itself, a function of the region (contract with the SQL build)
    iso = registry.dataset("cem.qoe_daily").columns["region_iso"]
    assert (iso.type, iso.role, iso.determined_by) == ("text", "geo_region", ["region"])
    assert iso.geo.standard == "iso_3166_2" and iso.classification == "public"
    assert all(m.lineage.model_dump(exclude_defaults=True).keys() <= {"datasets", "columns"}
               for m in registry.metrics.values())


@pytest.mark.parametrize("relation,why", [
    (None, "names no relation"),
    ("mart_cem_qoe_daily", "is not schema.table"),
    ("bi.mart; drop table x", "is not schema.table"),
])
def test_a_dataset_without_a_plain_relation_stops_the_load(registry_copy, relation, why):
    path = registry_copy / "datasets" / "cem.qoe_daily.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["dataset"].pop("relation")
    if relation is None:
        document["dataset"]["source_model"] = "mart_cem_qoe_daily"
    else:
        document["dataset"]["relation"] = relation
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    with pytest.raises(RegistryError, match=why):
        Registry(registry_copy)


def test_a_dataset_says_where_it_is_once(registry_copy):
    path = registry_copy / "datasets" / "cem.region.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["dataset"]["source_model"] = "dim_region"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    with pytest.raises(RegistryError, match="says where it is twice"):
        Registry(registry_copy)


# ── the planner ─────────────────────────────────────────────────────────────────────────────────────────────
def test_the_briefs_request_is_read_as_the_brief_means_it(requirement):
    assert requirement.subject == "CEM QoE"
    assert requirement.template == "executive"
    assert requirement.metrics == ["cem.qoe_score", "cem.active_users", "cem.degraded_users"]
    assert [(v.intent, v.dimension, v.metric) for v in requirement.views] == [
        ("trend", None, None), ("ranking", "region", None), ("distribution", None, "cem.qoe_score"), ("geo", None, None)]
    assert requirement.views[0].time_grain == "P1D"
    assert requirement.filters == ["date", "region", "rat"]
    assert requirement.unresolved == []
    # « the CEM Executive template » is not a registered name; it is read, and the reading is said
    assert requirement.assumptions == ["template « CEM Executive » read as Executive overview (executive)"]
    assert slugify(requirement.subject) == "cem-qoe"


def test_the_longest_phrase_wins(registry):
    parser = DeterministicParser(registry)
    only_degraded = parser.parse("Create a CEM dashboard using the executive template. Use Degraded Users.")
    assert only_degraded.metrics == ["cem.degraded_users"]
    found = match_vocabulary("degraded users and active users", [("users", "u"), ("degraded users", "d"), ("active users", "a")])
    assert [key for _, _, key in found] == ["d", "a"]


def test_what_is_not_understood_is_reported_not_guessed(registry):
    parser = DeterministicParser(registry)
    read = parser.parse("Create a CEM QoE dashboard using the cinematic template. Use QoE Score. "
                        "Show a sankey of churn and daily trend.")
    assert read.template is None
    assert any("cinematic" in note for note in read.unresolved)
    assert any("sankey of churn" in note for note in read.unresolved)
    assert [v.intent for v in read.views] == ["trend"]


def test_a_request_naming_no_metric_says_so(registry):
    read = DeterministicParser(registry).parse("Create a sales dashboard using the executive template. Show revenue.")
    assert read.metrics == []
    assert any("no registered metric" in note for note in read.unresolved)


def test_the_plan_has_no_transformation_and_no_fix_loop():
    steps = new_steps()
    keys = [s.key for s in steps]
    assert keys == [key for key, _ in PLAN]
    assert keys[0] == "parse_requirement" and keys[-1] == "mark_ready_for_review"
    assert [s.number for s in steps] == list(range(1, len(PLAN) + 1))
    assert keys.index("create_superset_assets") < keys.index("set_dashboard_owners") < keys.index("retrieve_dashboard_data")
    assert not {"determine_transformations", "generate_dbt_model", "dbt_compile", "dbt_test", "dbt_run",
                "register_dataset", "fix_problems", "re_render"} & set(keys)


# ── a map, planned straight on the mart ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("prompt", ["carte de la QoE par région", "map of QoE by region"])
def test_a_map_is_planned_on_the_mart_with_its_region_code(registry, policy, semantic, dashboards, prompt):
    """In French and in English, a map of the QoE needs no transformation: the mart holds region_iso, so the
    map's dataset is the certified mart, its dimension the ISO code, and no gap is left to close."""
    requirement = DeterministicParser(registry).parse(prompt)
    assert requirement.metrics == ["cem.qoe_score"]
    assert [(v.intent, v.dimension) for v in requirement.views] == [("geo", "region")]
    identity = policy.identify("dev.user")
    template = registry.template(requirement.template or "executive")
    metrics, _ = semantic.find_metrics(requirement)
    agent = DatasetAgent(registry, semantic)
    candidates = agent.discover(requirement, policy.permitted_datasets(identity), metrics)
    drafts, _ = dashboards.draft(requirement, template, metrics)
    assert "map" in {d.type for d in drafts}
    for draft in drafts:                                  # as the pipeline's identify_missing_data does it
        dataset, gap = agent.resolve(draft.need(), candidates)
        assert gap is None and dataset.id == "cem.qoe_daily" and dataset.relation == "bi.mart_cem_qoe_daily"
        draft.dataset = dataset.id
        draft.dimension = draft.column or (dataset.columns_with_role(draft.role)[0] if draft.role else None)
    spec, _ = dashboards.specify("cem-qoe", requirement, template, drafts)
    on_map = next(c for c in spec.components if c.type == "map")
    assert (on_map.dataset, on_map.dimension) == ("cem.qoe_daily", "region_iso")
    report = dashboards.validate(spec, identity)
    assert report.passed, [f"{c.name}: {c.detail}" for c in report.failures]


def test_formats_become_d3():
    assert d3_format("0.00") == ".2f"
    assert d3_format("#,##0") == ",.0f"
    assert d3_format("0.0%") == ".1%"
    assert d3_format("#,##0", compact=True) == ".3~s"
