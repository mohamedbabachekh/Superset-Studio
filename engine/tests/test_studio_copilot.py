"""The copilot: a request in words, answered with a proposal — and never with a change.

It reads with the same governed vocabulary the planner uses (governance/registry/lexicon.yaml, the registered metrics,
the template's own slots), narrowed to what a person says about an existing dashboard. These hold it to two
things above all: that what it proposes is valid, and that what it does not understand it SAYS it does not
understand, rather than guessing.
"""
from __future__ import annotations

import re

import pytest

from aibi.copilot import Copilot, diff
from aibi.models import DashboardSpec

SPEC = {
    "dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
    "filters": ["date"],
    "components": [
        {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
        {"slot": "kpi_2", "type": "big_number", "metric": "cem.active_users", "dataset": "cem.qoe_daily"},
        {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
         "dataset": "cem.qoe_daily", "options": {"time_grain": "P1D"}},
        {"slot": "ranking_1", "type": "bar", "metric": "cem.qoe_score", "dimension": "region",
         "dataset": "cem.qoe_daily"},
    ]}


@pytest.fixture()
def copilot(registry, policy, dashboards) -> Copilot:
    return Copilot(registry, policy, dashboards)


@pytest.fixture()
def spec() -> DashboardSpec:
    return DashboardSpec(**SPEC)


@pytest.fixture()
def template(registry):
    return registry.template("executive")


@pytest.fixture()
def dev(policy):
    return policy.identify("dev.user")


def test_it_adds_a_view_to_a_free_slot_of_the_right_purpose(copilot, spec, template, dev):
    proposal = copilot.propose("add a distribution of QoE Score", spec, template, dev)
    assert proposal.changes and proposal.changes[0].slot == "distribution_1"
    assert "histogram" in proposal.changes[0].says
    assert proposal.validation["passed"] is True
    # the specification it proposes is complete: the dataset was resolved, not left to the page
    after = DashboardSpec(**proposal.spec)
    assert after.component("distribution_1").dataset == "cem.qoe_daily"
    # and nothing was changed: the specification it was given is untouched
    assert spec.component("distribution_1") is None


def test_it_refuses_when_the_template_has_no_free_slot_for_that_view(copilot, spec, template, dev):
    full = copilot.propose("add a trend of active users", spec, template, dev)
    assert not full.changes
    assert any("no free trend slot" in said for said in full.unresolved), full.unresolved


def test_it_refuses_a_metric_that_is_not_in_the_registry(copilot, spec, template, dev):
    proposal = copilot.propose("add a ranking of customer happiness", spec, template, dev)
    assert not proposal.changes
    assert any("no registered metric" in said for said in proposal.unresolved)


def test_it_says_when_it_did_not_understand_rather_than_guessing(copilot, spec, template, dev):
    proposal = copilot.propose("make it pop a bit more", spec, template, dev)
    assert not proposal.changes and proposal.spec is None
    assert any("was not recognised" in said for said in proposal.unresolved)
    assert "deterministic" in proposal.unresolved[0]


def test_it_changes_a_time_grain_an_order_and_a_top_n(copilot, spec, template, dev):
    weekly = copilot.propose("make the trend weekly", spec, template, dev)
    assert DashboardSpec(**weekly.spec).component("trend_1").options.time_grain == "P1W"
    top = copilot.propose("show only the top 5 on the ranking", spec, template, dev)
    assert DashboardSpec(**top.spec).component("ranking_1").options.row_limit == 5
    order = copilot.propose("order the ranking ascending", spec, template, dev)
    assert DashboardSpec(**order.spec).component("ranking_1").options.sort == "asc"


def test_all_the_kpis_means_every_kpi_slot(copilot, spec, template, dev):
    proposal = copilot.propose("make all the KPIs compact", spec, template, dev)
    after = DashboardSpec(**proposal.spec)
    assert [c.slot for c in proposal.changes] == ["kpi_1", "kpi_2"]
    assert after.component("kpi_1").options.number_format == "compact"
    assert after.component("trend_1").options.number_format is None


def test_it_renames_a_chart_named_by_its_purpose(copilot, spec, template, dev):
    proposal = copilot.propose("rename the ranking to Top regions by QoE", spec, template, dev)
    assert DashboardSpec(**proposal.spec).component("ranking_1").title == "Top regions by QoE"


def test_a_chart_taken_off_the_dashboard_is_parked_in_its_section(copilot, spec, template, dev):
    proposal = copilot.propose("remove the ranking", spec, template, dev)
    after = DashboardSpec(**proposal.spec)
    assert after.component("ranking_1") is None
    assert after.section("breakdown").parked[0].slot == "ranking_1"
    assert "no longer on the dashboard" in proposal.summary


def test_a_mandatory_slot_is_not_taken_off(copilot, spec, template, dev):
    """Refused with the sentence the save gives, and not counted as a change: an Apply of « it stays »
    would apply nothing."""
    proposal = copilot.propose("remove the trend", spec, template, dev)
    assert not proposal.changes and proposal.understood is False
    assert any("mandatory" in said for said in proposal.unresolved), proposal.unresolved


@pytest.mark.parametrize("asked", ["make the trend wider", "make kpi_1 narrower", "make the ranking taller"])
def test_a_width_or_a_height_is_refused_in_words(copilot, spec, template, dev, asked):
    """Visual QA measures every chart against the template's widths and heights (ADR 0026): a proposal that
    changed one would be refused at the commit, after the person applied it."""
    proposal = copilot.propose(asked, spec, template, dev)
    assert not proposal.changes and proposal.understood is False
    assert any("widths and heights follow the template" in said for said in proposal.unresolved)


def test_a_row_is_moved_when_the_save_would_accept_it(copilot, spec, template, dev):
    proposal = copilot.propose("move the ranking up", spec, template, dev)
    assert proposal.changes and proposal.problems == [], (proposal.unresolved, proposal.problems)
    rows = [row.row for row in DashboardSpec(**proposal.spec).layout]
    assert rows.index("breakdown") < rows.index("trend")


def test_a_question_is_answered_from_the_registry_and_changes_nothing(copilot, spec, template, dev):
    proposal = copilot.propose("what is the QoE Score?", spec, template, dev)
    assert proposal.changes == [] and proposal.spec is None
    assert "cem.qoe_score" in proposal.answer and "owned by" in proposal.answer


def test_the_form_places_a_chart_the_same_way_the_words_do(copilot, spec, template, dev):
    proposal = copilot.compose("distribution_1", "cem.qoe_score", "histogram", None, None, spec, template, dev)
    assert proposal.changes[0].slot == "distribution_1"
    assert proposal.read_by == "the Studio's own form"
    assert DashboardSpec(**proposal.spec).component("distribution_1").type == "histogram"


def test_the_form_refuses_a_type_the_slot_does_not_accept(copilot, spec, template, dev):
    proposal = copilot.compose("distribution_1", "cem.qoe_score", "map", None, None, spec, template, dev)
    assert not proposal.changes
    assert any("does not accept a map" in said for said in proposal.unresolved)


def test_the_form_refuses_a_slot_that_already_holds_a_chart(copilot, spec, template, dev):
    proposal = copilot.compose("kpi_1", "cem.qoe_score", "big_number", None, None, spec, template, dev)
    assert any("already holds a chart" in said for said in proposal.unresolved)


def test_a_metric_the_person_is_not_cleared_for_is_refused(copilot, spec, template, policy, registry):
    """The copilot is not a way round the registry's rules: the policy engine answers for the person who
    asked, exactly as it does on the command line."""
    restricted = next((m for m in registry.metrics.values()
                       if not policy.may_use(policy.identify("cem.analyst"), m)), None)
    if restricted is None:
        pytest.skip("no metric in the registry is closed to cem.analyst")
    proposal = copilot.compose("distribution_1", restricted.id, None, None, None, spec, template,
                               policy.identify("cem.analyst"))
    assert not proposal.changes and any("not cleared" in said for said in proposal.unresolved)


def test_what_it_can_be_asked_is_drawn_from_the_project_itself(copilot, spec, template):
    asked = copilot.examples(spec, template)
    assert any("weekly" in example for example in asked) and len(asked) <= 6


def test_the_diff_says_what_one_specification_changes_about_another(copilot, spec, template, dev):
    proposal = copilot.propose("add a distribution of QoE Score", spec, template, dev)
    said = diff(spec, DashboardSpec(**proposal.spec), template)
    assert any(line.startswith("+ ") and "distribution_1" in line for line in said)


# ── the inspector's own controls ────────────────────────────────────────────────────────────────────────────
# Changing what a chart measures is not a field edit: it is the same proposal the words and the gallery
# produce, and the same rules decide it.

def test_a_chart_s_kind_is_changed_only_to_one_its_slot_accepts(copilot, spec, template, dev):
    good = copilot.alter("trend_1", {"type": "area"}, spec, template, dev)
    assert good.changes and "drawn as a area" in good.changes[0].says
    assert DashboardSpec(**good.spec).component("trend_1").type == "area"
    bad = copilot.alter("trend_1", {"type": "pie"}, spec, template, dev)
    assert not bad.changes and any("accepts line, area" in said for said in bad.unresolved)


def test_a_metric_is_changed_and_its_dataset_found_again(copilot, spec, template, dev):
    proposal = copilot.alter("kpi_1", {"metric": "cem.active_users"}, spec, template, dev)
    after = DashboardSpec(**proposal.spec).component("kpi_1")
    assert after.metric == "cem.active_users" and after.dataset, "the dataset is resolved for the new metric"
    assert proposal.validation["passed"] is True


def test_a_metric_the_person_may_not_use_is_refused_by_the_controls_too(copilot, spec, template, policy):
    analyst = policy.identify("cem.analyst")
    restricted = next((m for m in copilot.registry.metrics.values() if not policy.may_use(analyst, m)), None)
    if restricted is None:
        pytest.skip("no metric in the registry is closed to cem.analyst")
    proposal = copilot.alter("kpi_1", {"metric": restricted.id}, spec,
                             copilot.registry.template("executive"), analyst)
    assert not proposal.changes and any("not cleared" in said for said in proposal.unresolved)


def test_changing_nothing_proposes_nothing(copilot, spec, template, dev):
    proposal = copilot.alter("trend_1", {"type": "line"}, spec, template, dev)
    assert not proposal.changes and any("nothing of that chart would change" in said
                                        for said in proposal.unresolved)


def test_a_slot_with_no_chart_has_nothing_to_alter(copilot, spec, template, dev):
    proposal = copilot.alter("map_1", {"type": "table"}, spec, template, dev)
    assert not proposal.changes and "holds no chart" in proposal.unresolved[0]


def test_the_form_s_empty_choices_are_not_set_rather_refused():
    """The Studio's form sends an empty choice as "" — for a time grain a Literal would refuse it with a 422."""
    from aibi.main import Compose
    body = Compose(slot="distribution_1", metric="cem.qoe_score", type="", dimension="", time_grain="")
    assert body.type is None and body.dimension is None and body.time_grain is None
    assert Compose(slot="trend_1", metric="cem.qoe_score", time_grain="P1W").time_grain == "P1W"


def test_the_inspector_s_none_clears_a_dimension_and_an_absent_one_does_not(copilot, spec, template, dev):
    cleared = copilot.alter("ranking_1", {"dimension": ""}, spec, template, dev)
    assert cleared.changes and "no longer broken down by region" in cleared.changes[0].says
    assert DashboardSpec(**cleared.spec).component("ranking_1").dimension is None
    # the Superset side sends every key, so None is "not asked about" and changes nothing of the dimension
    kept = copilot.alter("ranking_1", {"metric": "cem.active_users", "dimension": None}, spec, template, dev)
    assert DashboardSpec(**kept.spec).component("ranking_1").dimension == "region"


def test_a_chart_on_a_row_the_layout_dropped_gets_that_row_back(copilot, template, dev):
    """A layout keeps only the rows that hold a chart, so a chart added to an empty row's slot finds no row:
    the row is put back where the template has it, and the chart is drawn."""
    own = DashboardSpec(**{**SPEC, "components": [c for c in SPEC["components"] if c["slot"] != "ranking_1"],
                           "layout": [
                               {"row": "kpis", "height": 16, "slots": [{"id": "kpi_1", "width": 6},
                                                                        {"id": "kpi_2", "width": 6}]},
                               {"row": "trend", "height": 44, "slots": [{"id": "trend_1", "width": 12}]}]})
    proposal = copilot.compose("ranking_1", "cem.qoe_score", None, "region", None, own, template, dev)
    assert proposal.changes and proposal.problems == [], proposal.problems
    after = DashboardSpec(**proposal.spec)
    assert [row.row for row in after.layout] == ["kpis", "trend", "breakdown"]
    assert [p.id for p in after.layout[2].slots] == ["ranking_1"] and after.layout[2].height == 52
    # and a row before the others in the template goes before them, not at the end
    no_kpis = DashboardSpec(**{**SPEC, "components": [c for c in SPEC["components"] if c["slot"] == "trend_1"],
                               "layout": [{"row": "trend", "height": 44,
                                           "slots": [{"id": "trend_1", "width": 12}]}]})
    proposal = copilot.compose("kpi_2", "cem.active_users", None, None, None, no_kpis, template, dev)
    assert [row["row"] for row in proposal.spec["layout"]] == ["kpis", "trend"]


# ── what it offers, and what it says when it does not understand ───────────────────────────────────────────
# A chip the copilot does not act on is a button that does nothing. Every suggestion is read back through
# propose(), on every template, on dashboards empty, half full and full, and must change something.

def _filled(copilot, template, dev, every: bool) -> DashboardSpec:
    """A dashboard on `template` with a chart on the first slot of each purpose, or on every slot it can."""
    spec = DashboardSpec(dashboard={"id": f"probe-{template.id}", "template": template.id, "title": "Probe"},
                         components=[])
    seen: set[str] = set()
    for row in template.layout:
        for place in row.slots:
            purpose = template.slots[place.id].purpose
            if not every and purpose in seen:
                continue
            for metric in copilot.registry.metrics:
                made = copilot.compose(place.id, metric, None, None, None, spec, template, dev)
                if made.changes and not made.unresolved:
                    spec = DashboardSpec(**made.spec)
                    seen.add(purpose)
                    break
    return spec


def _projects(copilot, registry, dev):
    for template in registry.templates.values():
        yield template, "empty", DashboardSpec(
            dashboard={"id": f"empty-{template.id}", "template": template.id, "title": "Empty"}, components=[])
        yield template, "one of each", _filled(copilot, template, dev, every=False)
        full = _filled(copilot, template, dev, every=True)
        yield template, "full", full
        # the same dashboard once its suggestions were taken: weekly, top 5, compact, ascending, renamed
        taken = full
        for asked in copilot.examples(full, template, dev):
            made = copilot.propose(asked, taken, template, dev)
            if made.spec:
                taken = DashboardSpec(**made.spec)
        yield template, "suggestions taken", taken
    yield registry.template("executive"), "cem-qoe", DashboardSpec(**SPEC)


def test_every_suggestion_is_a_phrasing_it_acts_on(copilot, registry, dev):
    checked = 0
    for template, name, spec in _projects(copilot, registry, dev):
        for identity in (dev, None):
            offered = copilot.examples(spec, template, identity)
            assert 2 <= len(offered) <= 6, (template.id, name, offered)
            for asked in offered:
                made = copilot.propose(asked, spec, template, dev)
                assert made.changes, (template.id, name, asked, made.unresolved)
                assert made.understood is True and made.spec is not None
                checked += 1
    assert checked > 50


def test_no_suggestion_is_a_question_or_a_layout_move(copilot, registry, dev):
    """A question changes nothing, and widths, heights and parking are not offered by the Studio today."""
    for template, name, spec in _projects(copilot, registry, dev):
        for asked in copilot.examples(spec, template, dev):
            assert not re.search(r"\b(what|wider|narrower|taller|shorter|remove|move)\b", asked), (name, asked)


def test_a_suggestion_already_true_of_the_dashboard_is_not_offered(copilot, spec, template, dev):
    weekly = DashboardSpec(**copilot.propose("make the trend weekly", spec, template, dev).spec)
    offered = copilot.examples(weekly, template, dev)
    assert "make the trend weekly" not in offered and "make the trend monthly" in offered
    again = copilot.propose("make the trend weekly", weekly, template, dev)
    assert not again.changes and again.understood is False


def test_a_refusal_carries_no_changes_and_says_what_can_be_asked(copilot, spec, template, dev):
    from fastapi.encoders import jsonable_encoder

    proposal = copilot.propose("make it look nicer and add sparkles", spec, template, dev)
    for sent in (proposal.model_dump(mode="json"), jsonable_encoder(proposal)):
        assert sent["understood"] is False
        assert "changes" not in sent and "spec" not in sent
        assert len(sent["examples"]) >= 2
        assert sent["unresolved"], "the reason is said"
    # and each example offered with the refusal is itself understood
    for asked in proposal.examples:
        assert copilot.propose(asked, spec, template, dev).changes, asked


def test_a_proposal_that_changes_something_is_sent_whole(copilot, spec, template, dev):
    sent = copilot.propose("make the trend weekly", spec, template, dev).model_dump(mode="json")
    assert sent["understood"] is True and sent["changes"] and sent["spec"]
    assert sent["plan"] == "trend_1: time grain P1W"


def test_an_answer_is_understood_and_changes_nothing(copilot, spec, template, dev):
    sent = copilot.propose("what is the QoE Score?", spec, template, dev).model_dump(mode="json")
    assert sent["understood"] is True and sent["answer"] and sent["changes"] == []
    unanswered = copilot.propose("what is this?", spec, template, dev)
    assert unanswered.understood is False and len(unanswered.examples) >= 2


def test_the_map_is_named_the_way_people_name_it(copilot, registry, dev):
    template = registry.template("executive")
    on_map = copilot.compose("map_1", "cem.qoe_score", None, None, None, DashboardSpec(**SPEC), template, dev)
    assert on_map.changes, on_map.unresolved
    proposal = copilot.propose("rename the map to Where QoE is low", DashboardSpec(**on_map.spec), template, dev)
    assert [c.slot for c in proposal.changes] == ["map_1"]


# ── the inspector's alterations, shown under their own field ────────────────────────────────────────────────

def test_an_accepted_metric_type_and_breakdown_say_so_under_each_field(copilot, spec, template, dev):
    proposal = copilot.alter("ranking_1", {"metric": "cem.active_users", "type": "table", "dimension": "rat"},
                             spec, template, dev)
    assert proposal.understood is True, proposal.unresolved
    inline = proposal.model_dump(mode="json")["inline"]
    assert inline["metric"]["before"] == "cem.qoe_score" and inline["metric"]["after"] == "cem.active_users"
    assert inline["metric"]["accepted"] is True and "measures Active Users" in inline["metric"]["says"]
    assert inline["type"]["before"] == "bar" and inline["type"]["after"] == "table" and inline["type"]["accepted"]
    assert inline["dimension"]["after"] == "rat" and "broken down by rat" in inline["dimension"]["says"]
    assert {c.field for c in proposal.changes} == {"metric", "type", "dimension"}


def test_a_refused_field_says_why_under_that_field(copilot, spec, template, dev):
    proposal = copilot.alter("trend_1", {"type": "pie", "metric": "cem.active_users"}, spec, template, dev)
    # the metric is taken and the kind is not: the proposal stands, and the kind says why beside it
    assert proposal.understood is True
    assert proposal.inline["type"].accepted is False and "accepts line, area" in proposal.inline["type"].says
    assert proposal.inline["metric"].accepted is True
    sent = copilot.alter("trend_1", {"type": "pie"}, spec, template, dev).model_dump(mode="json")
    assert sent["understood"] is False and "changes" not in sent
    assert sent["inline"]["type"]["accepted"] is False and sent["inline"]["type"]["before"] == "line"


def test_clearing_a_breakdown_is_shown_under_the_breakdown(copilot, spec, template, dev):
    cleared = copilot.alter("ranking_1", {"dimension": ""}, spec, template, dev)
    assert cleared.inline["dimension"].before == "region" and cleared.inline["dimension"].after is None
