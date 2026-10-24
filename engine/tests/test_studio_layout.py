"""The Studio's layout: what a canvas may rearrange, what it may not, and that nothing is lost on the way.

These hold the one structural change the Studio asked for — the layout stops belonging to the template and
starts belonging to the specification (aibi/layout.py, docs/superset-studio.md §4) — and ADR 0026's rule
that there is ONE set of layout rules: the widths the canvas is given are the ones visual QA measures, the
save refuses exactly what the commit's visual QA refuses, and every move the canvas is offered passes it.

Visual QA is held here against the page Superset would draw from the engine's own `position_json`: the
geometry below is the measured one (a 1440 px page, 16 px margins and row spacing, 64 px section headers,
8 px grid units), so a rule that the layout and visual QA read differently fails here, not ninety seconds
into a commit.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aibi import main
from aibi.audit import AuditLog
from aibi.copilot import Copilot
from aibi.dashboard_agent import DashboardAgent
from aibi.layout import (allowed_moves, apply_move, empty_refusal, from_positions, materialise, may_be_empty,
                         payload, problems, reset_layout, resolve, share, source, widths)
from aibi.lifecycle import LifecycleError
from aibi.models import ComponentSpec, DashboardSpec, LayoutRow, SectionSpec, SlotPlacement, TemplateDef
from aibi.store import Store
from aibi.visual_qa_agent import Render, VisualQaAgent

LAYOUT_CHECKS = ("every component is on the page", "no component overlaps another", "nothing is wider than the page",
                 "layout follows the template", "no excessive whitespace", "no template violation")


@pytest.fixture()
def spec(registry) -> DashboardSpec:
    """The demo's own specification, as the engine writes it: three KPIs, a trend, a distribution, a ranking.
    kpi_4 and map_1 are empty, so their rows give their columns away."""
    return DashboardSpec(**{
        "dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
        "filters": ["date"],
        "components": [
            {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
            {"slot": "kpi_2", "type": "big_number", "metric": "cem.active_users", "dataset": "cem.qoe_daily"},
            {"slot": "kpi_3", "type": "big_number", "metric": "cem.degraded_users", "dataset": "cem.qoe_daily"},
            {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
             "dataset": "cem.qoe_daily"},
            {"slot": "distribution_1", "type": "histogram", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
            {"slot": "ranking_1", "type": "bar", "metric": "cem.qoe_score", "dimension": "region",
             "dataset": "cem.qoe_daily"},
        ]})


def _row(name: str, height: int, slots: list[tuple[str, int]]) -> LayoutRow:
    return LayoutRow(row=name, height=height, slots=[SlotPlacement(id=s, width=w) for s, w in slots])


# ── what Superset would draw, and what visual QA says of it ────────────────────────────────────────────────
def _page(position: dict, template: TemplateDef) -> tuple[list[dict], list[dict]]:
    """The cards and the section headers of the page Superset draws from `position`, at the geometry
    measured on the kit: a 1408 px grid from x = 16, rows and headers 16 px apart, headers 64 px high."""
    left, span, top = 16, 1408, 137
    unit, columns = template.grid.row_unit_px, template.grid.columns
    cards, headers, y = [], [], top
    for node_id in position["GRID_ID"]["children"]:
        node = position[node_id]
        if node["type"] == "HEADER":
            headers.append({"text": node["meta"]["text"], "rect": {"x": left, "y": y, "w": span, "h": 64}})
            y += 64 + 16
            continue
        x, high = left, 0
        for child_id in node["children"]:
            meta = position[child_id]["meta"]
            w, h = round(meta["width"] * span / columns), meta["height"] * unit
            cards.append({"chart_id": meta["chartId"], "rect": {"x": x, "y": y, "w": w, "h": h}, "clipped": [],
                          "error": None, "loading": False, "blank_ratio": 0.9})
            x, high = x + w, max(high, h)
        y += high + 16
    return cards, headers


def _visual_qa(registry, dashboards, spec: DashboardSpec, template: TemplateDef):
    """Build the dashboard's grid as the engine does, draw it, and run the commit's visual QA on it."""
    charts = {c.slot: {"id": n + 100, "name": c.slot, "uuid": f"u{n}"} for n, c in enumerate(spec.components)}
    cards, headers = _page(dashboards.layout(spec, template, charts), template)
    render = Render(viewport="desktop", width=1440, screenshot="d.png", load_ms=1, components=cards, headers=headers)
    data = {slot: {"rowcount": 5, "data": []} for slot in charts}
    agent = VisualQaAgent("http://x", "u", "p", registry.policies)
    return agent.check(render, spec, template, charts, data, dashboards.section_titles(spec, template, charts))


def _layout_failures(report) -> list[tuple[str, str]]:
    return [(c.name, c.detail) for c in report.failures if c.name in LAYOUT_CHECKS]


def _filled(template: TemplateDef, slots: list[str]) -> DashboardSpec:
    """A specification of `template` with a chart of the first kind each slot accepts in each of `slots`."""
    components = [ComponentSpec(slot=slot, type=template.slots[slot].accepts[0], metric="cem.qoe_score",
                                dataset="cem.qoe_daily",
                                dimension=None if template.slots[slot].purpose in ("kpi", "distribution") else "region")
                  for slot in slots]
    return DashboardSpec(dashboard={"id": f"t-{template.id}", "template": template.id, "title": "T"},
                         components=components, sections=[SectionSpec(id=s.id) for s in template.section_list()])


def _shapes(template: TemplateDef) -> list[list[str]]:
    """Every slot filled; and only the first slot of each row plus the mandatory ones, so that rows collapse."""
    every = [p.id for row in template.layout for p in row.slots]
    sparse = [p.id for row in template.layout for i, p in enumerate(row.slots)
              if i == 0 or template.slots[p.id].mandatory]
    return [every, sparse]


# ── the rule ───────────────────────────────────────────────────────────────────────────────────────────────
def test_a_specification_without_a_layout_is_laid_out_by_its_template(registry, spec):
    """Every version stored before the Studio carries no layout, and must restore exactly as it was."""
    template = registry.template("executive")
    assert spec.layout == []
    assert source(spec) == "template"
    assert resolve(spec, template) == template.layout
    assert problems(spec, template) == []


def test_the_canvas_is_given_the_widths_visual_qa_measures(registry, dashboards, spec):
    """The bug the rule set ends: the template's widths written as they are on a row whose empty slot gives
    its columns away. kpi_4 is empty, so kpi_1 to kpi_3 are drawn at 4 columns, not 3; map_1 is empty, so
    the ranking takes the whole row."""
    template = registry.template("executive")
    assert materialise(spec, template) == [_row("kpis", 16, [("kpi_1", 4), ("kpi_2", 4), ("kpi_3", 4)]),
                                           _row("trend", 44, [("trend_1", 8), ("distribution_1", 4)]),
                                           _row("breakdown", 52, [("ranking_1", 12)])]
    charts = {c.slot: {"id": n + 100, "name": c.slot} for n, c in enumerate(spec.components)}
    assert from_positions(dashboards.layout(spec, template, charts)) == materialise(spec, template)


def test_the_layout_rule_and_the_engine_s_drawing_share_one_arithmetic(registry):
    """`dashboard_agent._widths` draws; `layout.share` is what the canvas and visual QA read. They must agree
    on every row of every template, for every set of filled slots."""
    from itertools import combinations
    for template_id in registry.templates:
        template = registry.template(template_id)
        for row in template.layout:
            for n in range(1, len(row.slots) + 1):
                for placed in combinations(row.slots, n):
                    assert share(row.slots, list(placed), True) == \
                        DashboardAgent._widths(row.slots, list(placed), True)


def test_a_materialised_layout_with_a_new_title_and_top_n_passes_the_save_and_visual_qa(registry, dashboards,
                                                                                        policy, spec):
    """ADR 0026's first acceptance: what the Studio writes when a person only edits a title and a Top N is
    accepted by the level-1 check of the save and by the commit's visual QA."""
    template = registry.template("executive")
    spec.layout = materialise(spec, template)
    spec.component("kpi_1").title = "Score QoE"
    spec.component("ranking_1").options.row_limit = 5
    assert problems(spec, template) == []
    assert dashboards.validate(spec, policy.identify("dev.user")).passed
    report = _visual_qa(registry, dashboards, spec, template)
    assert _layout_failures(report) == [] and report.passed, [(c.name, c.detail) for c in report.failures]


def test_a_layout_written_with_the_template_s_own_widths_is_drawn_as_visual_qa_expects(registry, dashboards, spec):
    """What the canvas wrote before this rule: kpi_1 to kpi_3 at 3 columns on a row whose kpi_4 is empty.
    It is accepted, and drawn at the rule's 4, so the commit that follows is not refused."""
    template = registry.template("executive")
    spec.layout = [_row("kpis", 16, [("kpi_1", 3), ("kpi_2", 3), ("kpi_3", 3)]),
                   _row("trend", 44, [("trend_1", 8), ("distribution_1", 4)]),
                   _row("breakdown", 52, [("ranking_1", 6)])]
    assert problems(spec, template) == []
    assert resolve(spec, template)[0] == _row("kpis", 16, [("kpi_1", 4), ("kpi_2", 4), ("kpi_3", 4)])
    assert _layout_failures(_visual_qa(registry, dashboards, spec, template)) == []


# ── what a canvas may do ───────────────────────────────────────────────────────────────────────────────────
def test_a_canvas_may_reorder_rows_and_reorder_a_row(registry, dashboards, spec):
    template = registry.template("executive")
    spec.layout = [
        _row("breakdown", 52, [("ranking_1", 12)]),                              # the sections, in another order
        _row("kpis", 16, [("kpi_2", 4), ("kpi_1", 4), ("kpi_3", 4)]),           # reordered
        _row("trend", 44, [("distribution_1", 4), ("trend_1", 8)]),             # swapped within the row
    ]
    assert problems(spec, template) == []
    assert source(spec) == "specification"
    assert [row.row for row in resolve(spec, template)] == ["breakdown", "kpis", "trend"]
    assert _layout_failures(_visual_qa(registry, dashboards, spec, template)) == []


def test_every_move_offered_on_every_template_passes_visual_qa(registry, dashboards):
    """ADR 0026: « a test proves that every move it offers passes visual QA ». Each move is made once, from
    the template's own layout, on every registry template, with every slot filled and with rows collapsed."""
    tried = 0
    for template_id in registry.templates:
        template = registry.template(template_id)
        for slots in _shapes(template):
            start = _filled(template, slots)
            start.layout = materialise(start, template)
            assert _layout_failures(_visual_qa(registry, dashboards, start, template)) == [], template_id
            moves = allowed_moves(start, template)
            first = start.layout[0].row
            # no width, height or park move is offered, and the first row is not offered « up »
            assert {(m["move"], m["direction"]) for m in moves} <= {
                ("order_rows", "up"), ("order_rows", "down"), ("order_in_row", "left"), ("order_in_row", "right")}
            assert not any(m["direction"] == "up" and m["row"] == first for m in moves)
            assert not any(m["direction"] == "down" and m["row"] == start.layout[-1].row for m in moves)
            for move in moves:
                after = apply_move(start, template, move)
                assert problems(after, template) == [], (template_id, move)
                failures = _layout_failures(_visual_qa(registry, dashboards, after, template))
                assert failures == [], (template_id, move, failures)
                tried += 1
    assert tried > 50


def test_a_layout_already_the_template_s_offers_no_reset_and_a_moved_one_does(registry, spec):
    template = registry.template("executive")
    spec.layout = materialise(spec, template)
    assert not any(m["move"] == "reset_layout" for m in allowed_moves(spec, template))
    moved = apply_move(spec, template, {"move": "order_rows", "direction": "up", "row": "trend"})
    assert [r.row for r in moved.layout] == ["trend", "kpis", "breakdown"]
    assert any(m["move"] == "reset_layout" for m in allowed_moves(moved, template))
    with pytest.raises(ValueError, match="already at the edge"):
        apply_move(spec, template, {"move": "order_rows", "direction": "up", "row": "kpis"})
    with pytest.raises(ValueError, match="not a move a layout offers"):
        apply_move(spec, template, {"move": "width", "row": "kpis", "slot": "kpi_1"})


# ── what a canvas may not do ───────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("rows, says", [
    ([_row("summary", 16, [("kpi_1", 3)])], "not one of executive's rows"),
    ([_row("kpis", 16, [("kpi_1", 7), ("kpi_2", 7)])], "14 columns wide: the grid has 12"),
    ([_row("kpis", 16, [("kpi_1", 1)])], "a kpi needs 2"),
    ([_row("trend", 44, [("trend_1", 2)])], "a trend needs 4"),
    ([_row("kpis", 16, [("kpi_1", 3)]), _row("trend", 44, [("kpi_1", 4), ("trend_1", 8)])], "is on two rows"),
    ([_row("kpis", 16, [("kpi_1", 3)]), _row("kpis", 16, [("kpi_2", 3)])], "appears 2 times"),
    ([_row("kpis", 16, [("kpi_1", 3)]), _row("trend", 44, [("trend_1", 8), ("ranking_1", 4)])],
     "does not leave the section it is accountable to"),
    ([_row("kpis", 16, [("kpi_1", 3), ("nowhere", 3)])], "not a slot of executive"),
    # a width or a height of its own: visual QA measures each card against the rule, and refuses any other
    ([_row("kpis", 16, [("kpi_1", 2), ("kpi_2", 4), ("kpi_3", 6)])], "on this dashboard the template gives it 4"),
    ([_row("trend", 40, [("trend_1", 8), ("distribution_1", 4)])], "the template's row is 44"),
])
def test_what_a_layout_may_not_do_is_said_in_words_a_person_can_act_on(registry, spec, rows, says):
    template = registry.template("executive")
    spec.layout = rows
    found = problems(spec, template)
    assert any(says in problem for problem in found), found


@pytest.mark.parametrize("rows", [
    [_row("kpis", 16, [("kpi_1", 2), ("kpi_2", 4), ("kpi_3", 6)]),                  # a width of its own
     _row("trend", 44, [("trend_1", 8), ("distribution_1", 4)]), _row("breakdown", 52, [("ranking_1", 12)])],
    [_row("kpis", 24, [("kpi_1", 4), ("kpi_2", 4), ("kpi_3", 4)]),                  # a height of its own
     _row("trend", 44, [("trend_1", 8), ("distribution_1", 4)]), _row("breakdown", 52, [("ranking_1", 12)])],
])
def test_what_the_save_refuses_the_commit_s_visual_qa_refuses_too(registry, dashboards, spec, rows):
    """The other half of « one rule set »: a width or a height the save refuses is one visual QA would
    refuse on the page, so the refusal comes at the save and not ninety seconds into a commit."""
    template = registry.template("executive")
    spec.layout = rows
    assert problems(spec, template)
    names = {name for name, _ in _layout_failures(_visual_qa(registry, dashboards, spec, template))}
    assert "no template violation" in names


def test_a_chart_with_no_place_on_the_layout_is_refused(registry, spec):
    """A canvas that forgets a chart would silently stop drawing it — the one failure a person cannot see."""
    template = registry.template("executive")
    spec.layout = [_row("kpis", 16, [("kpi_1", 4), ("kpi_2", 4), ("kpi_3", 4)]),
                   _row("trend", 44, [("trend_1", 8), ("distribution_1", 4)])]
    assert any("ranking_1 has a chart and no place on the layout" in p for p in problems(spec, template))


def _two_row_template() -> TemplateDef:
    return TemplateDef(**{
        "template": {"id": "two-row", "name": "Two rows in one section", "version": "0.1"},
        "layout": [{"row": "a", "height": 16, "slots": [{"id": "kpi_1", "width": 6}]},
                   {"row": "b", "height": 16, "slots": [{"id": "kpi_2", "width": 6}]},
                   {"row": "c", "height": 40, "slots": [{"id": "trend_1", "width": 12}]}],
        "slots": {"kpi_1": {"purpose": "kpi", "accepts": ["big_number"], "mandatory": True},
                  "kpi_2": {"purpose": "kpi", "accepts": ["big_number"]},
                  "trend_1": {"purpose": "trend", "accepts": ["line"]}},
        "theme": {"color_scheme": "sharpsight", "sequential_scheme": "superset_seq_1"},
        "responsive": {"viewports": [{"name": "desktop", "width": 1440}], "min_slot_width": {"kpi": 2, "chart": 4}},
        "sections": [{"id": "headline", "rows": ["a", "b"]}, {"id": "evolution", "rows": ["c"]}]})


def test_a_section_is_not_cut_in_two_and_a_chart_stays_on_its_row(registry):
    """A section is announced by one header above its first row: its rows stay together. And a chart stays
    on its template row, which is where visual QA measures it. No template of the registry has a section of
    two rows yet, so the rules are held against a template made here."""
    template = _two_row_template()
    spec = DashboardSpec(**{
        "dashboard": {"id": "two-row", "template": "two-row", "title": "Two rows"},
        "components": [{"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score", "dataset": "cem.qoe_daily"},
                       {"slot": "kpi_2", "type": "big_number", "metric": "cem.active_users",
                        "dataset": "cem.qoe_daily"},
                       {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date",
                        "dataset": "cem.qoe_daily"}]})
    # the rows of one section, with another section's row between them
    spec.layout = [_row("a", 16, [("kpi_1", 6)]), _row("c", 40, [("trend_1", 12)]), _row("b", 16, [("kpi_2", 6)])]
    assert any("in two pieces" in problem for problem in problems(spec, template))
    # a chart moved onto the OTHER row of its own section
    spec.layout = [_row("a", 16, [("kpi_1", 6), ("kpi_2", 6)]), _row("c", 40, [("trend_1", 12)])]
    assert any("the template puts it on row b" in problem for problem in problems(spec, template))
    # and the moves offered keep the section whole: the trend never goes between a and b
    spec.layout = reset_layout(spec, template)
    for move in allowed_moves(spec, template):
        assert problems(apply_move(spec, template, move), template) == [], move
    assert {(m["direction"], m["row"]) for m in allowed_moves(spec, template)} == {("up", "b"), ("down", "a")}


# ── a slot left empty ──────────────────────────────────────────────────────────────────────────────────────
def test_may_be_empty_follows_the_template(registry):
    executive = registry.template("executive")
    assert not may_be_empty(executive, "kpi_1") and not may_be_empty(executive, "trend_1")
    assert all(may_be_empty(executive, slot) for slot in ("kpi_2", "kpi_3", "kpi_4", "distribution_1",
                                                          "ranking_1", "map_1"))
    # a template that does not give an empty slot's columns away leaves a hole: the slot may not be emptied
    holes = _two_row_template().model_copy(deep=True)
    holes.layout[0].slots.append(SlotPlacement(id="kpi_3", width=6))
    holes.slots["kpi_3"] = holes.slots["kpi_2"].model_copy()
    holes.responsive.collapse_empty_slots = False
    assert not may_be_empty(holes, "kpi_3") and "would have a hole" in empty_refusal(holes, "kpi_3")
    assert may_be_empty(holes, "kpi_2")                                   # alone on its row: nothing is left empty


@pytest.fixture()
def service(registry, policy, semantic, tmp_path: Path, monkeypatch, spec):
    """`aibi.main`'s save and commit routes, with only what they touch before the pipeline starts."""
    store = Store(tmp_path / "control-plane.sqlite")
    project = {"project_id": "cem-qoe", "title": "CEM QoE", "template": "executive", "tenant": "default",
               "created_by": "dev.user", "spec": spec.model_dump(exclude_none=True), "spec_valid": True,
               "engine": {"dashboard": {"id": 7}, "charts": {}}}
    store.save_project("cem-qoe", json.loads(json.dumps(project)), "2026-10-24T00:00:00Z")
    dashboards = DashboardAgent(registry, policy, semantic)
    stand_in = SimpleNamespace(registry=registry, policy=policy, store=store, audit=AuditLog(tmp_path / "audit", []),
                               tools=SimpleNamespace(dashboards=dashboards), copilot=Copilot(registry, policy, dashboards),
                               pictures=SimpleNamespace(taken=lambda project_id: None))
    monkeypatch.setattr(main, "service", stand_in)
    return stand_in


def test_a_removed_chart_that_may_not_be_removed_is_refused_at_the_save_as_at_the_commit(registry, service,
                                                                                         policy, spec):
    """ADR 0026: the save says what the commit would say, in the same words. Removing kpi_1, which the
    template makes mandatory, is named at the save, and the commit refuses with that sentence; « Reset
    layout » then gives a layout that passes once the chart is back."""
    dev = policy.identify("dev.user")
    template = registry.template("executive")
    removed = spec.model_copy(deep=True)
    removed.layout = [row for row in materialise(spec, template)]
    removed.components = [c for c in removed.components if c.slot != "kpi_1"]
    removed.layout[0].slots = [p for p in removed.layout[0].slots if p.id != "kpi_1"]
    sentence = empty_refusal(template, "kpi_1")
    saved = main.save_draft("cem-qoe", main.Draft(spec=removed.model_dump(exclude_none=True), token="none"), dev)
    assert sentence in saved["problems"]
    with pytest.raises(LifecycleError) as refused:
        main.commit_draft("cem-qoe", main.Commit(), None, dev)
    assert sentence in str(refused.value)
    # the chart back, the layout reset: nothing to say
    removed.components = spec.model_copy(deep=True).components
    removed.layout = reset_layout(removed, template)
    assert problems(removed, template) == []


def test_reset_layout_puts_back_the_template_s_own_rows(registry, dashboards, spec):
    template = registry.template("executive")
    spec.layout = [_row("breakdown", 52, [("ranking_1", 12)]),
                   _row("kpis", 24, [("kpi_3", 2), ("kpi_1", 6), ("kpi_2", 4)]),
                   _row("trend", 40, [("distribution_1", 4), ("trend_1", 8)])]
    assert problems(spec, template)
    assert [m["move"] for m in allowed_moves(spec, template)] == ["reset_layout"]   # nothing else passes from here
    after = apply_move(spec, template, {"move": "reset_layout"})
    assert after.layout == materialise(DashboardSpec(**{**spec.model_dump(), "layout": []}), template)
    assert problems(after, template) == []
    assert _layout_failures(_visual_qa(registry, dashboards, after, template)) == []


def test_the_payload_carries_the_rows_the_moves_and_what_may_be_left_empty(registry, spec):
    template = registry.template("executive")
    served = payload(spec, template)
    assert served["rows"][0] == {"row": "kpis", "height": 16,
                                 "slots": [{"id": "kpi_1", "width": 4}, {"id": "kpi_2", "width": 4},
                                           {"id": "kpi_3", "width": 4}]}
    assert served["may_be_empty"]["kpi_1"] is False and served["may_be_empty"]["ranking_1"] is True
    assert set(served["empty_refusal"]) == {"kpi_1", "trend_1"}
    assert {"move": "order_rows", "direction": "down", "row": "kpis", "slots": ["kpi_1", "kpi_2", "kpi_3"],
            "says": "Move row kpis below row trend"} in served["allowed_moves"]
    assert served["problems"] == []
    assert widths(template, {"trend_1"}) == {"trend_1": 12}


# ── the round trip ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_layout_written_for_superset_and_read_back_is_the_same_layout(registry, dashboards, spec):
    """The round trip. Without it a canvas is a promise nobody checked: Superset holds rows of charts with a
    width in twelfths and a height in grid units, and that is all a layout may say."""
    template = registry.template("executive")
    spec.components.append(ComponentSpec(slot="kpi_4", type="big_number", metric="cem.qoe_score",
                                         dataset="cem.qoe_daily"))
    spec.components.append(ComponentSpec(slot="map_1", type="table", metric="cem.qoe_score", dimension="region",
                                         dataset="cem.qoe_daily"))
    spec.layout = [
        _row("breakdown", 52, [("map_1", 6), ("ranking_1", 6)]),
        _row("kpis", 16, [("kpi_4", 3), ("kpi_3", 3), ("kpi_2", 3), ("kpi_1", 3)]),
        _row("trend", 44, [("distribution_1", 4), ("trend_1", 8)]),
    ]
    assert problems(spec, template) == []
    charts = {c.slot: {"id": n + 100, "name": c.slot, "uuid": f"u{n}"} for n, c in enumerate(spec.components)}
    position = dashboards.layout(spec, template, charts)
    assert from_positions(position) == spec.layout


def test_the_template_s_own_layout_round_trips_too(registry, dashboards, spec):
    template = registry.template("executive")
    charts = {c.slot: {"id": n + 100, "name": c.slot, "uuid": f"u{n}"} for n, c in enumerate(spec.components)}
    position = dashboards.layout(spec, template, charts)
    # the template's rows, less the slots no chart was made for: a dashboard draws what it has
    expected = [_row("kpis", 16, [("kpi_1", 4), ("kpi_2", 4), ("kpi_3", 4)]),
                _row("trend", 44, [("trend_1", 8), ("distribution_1", 4)]),
                _row("breakdown", 52, [("ranking_1", 12)])]
    assert from_positions(position) == expected == materialise(spec, template)


def test_validation_refuses_a_layout_the_template_does_not_allow(registry, dashboards, policy, spec):
    """Level 1 of the brief's validation (§53.1). A draft whose layout is impossible never reaches Superset."""
    identity = policy.identify("dev.user")
    assert dashboards.validate(spec, identity).passed
    named = "layout is the template's, or a change of it the template allows"
    assert all(c.status == "pass" for c in dashboards.validate(spec, identity).checks if c.name == named)
    spec.layout = [_row("kpis", 16, [("kpi_1", 1)])]
    report = dashboards.validate(spec, identity)
    failed = [c for c in report.failures if c.name == named]
    assert failed and "a kpi needs 2" in failed[0].detail
    assert not report.passed
