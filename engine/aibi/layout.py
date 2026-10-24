"""Where a dashboard's charts sit: the one set of layout rules the canvas, the save and visual QA all read.

Until the Studio there was one answer — the template's rows, applied again at every build, so a row moved in
Superset's own dashboard editor was named and undone (docs/ai-bi.md §9). A canvas cannot live with that: what
a person drags has to be what the next build draws. So a specification may carry a layout OF ITS OWN, and
`resolve` is the one place that says which of the two is in force.

It is carried in the TEMPLATE's own shape (`LayoutRow`, `SlotPlacement`) because that shape is Superset's: a
dashboard is rows of charts, each with a width in twelfths of the grid and the row's height in grid units
(`dashboard_agent.layout` writes exactly that). Superset stores no free coordinates, so none are offered —
and a layout that went out and came back loses nothing.

ONE RULE SET (ADR 0026). The canvas used to offer widths, heights and « take off the dashboard », the save
accepted them, and the commit's visual QA refused each of them about ninety seconds later. Now the widths and
heights a dashboard is drawn at are not a choice: they are `widths()` — the template's, with an empty slot's
columns given to its neighbours when the template collapses empty slots — and the template's row heights.
`materialise` writes exactly those, visual QA measures the page against exactly those, and `problems` (the
level-1 check a save runs and a commit runs again) refuses exactly what visual QA would refuse. So what a
canvas may do is the whole of `allowed_moves()`:

  · reorder the rows, keeping each section's rows together;
  · reorder the charts on a row;
  · put the template's layout back (`reset_layout`).

What it may not do, and why:

  · change a width or a height — visual QA measures each card against `widths()` and the template's row
    height, and refuses any other; the day it learns a rule for them, `allowed_moves()` can offer them;
  · invent a row — a section owns whole rows (`TemplateSection`), so a row from nowhere belongs to no
    section, has no owner and cannot be announced;
  · move a chart off its template row — visual QA measures every row as one line of equal cards, and a chart
    moved across rows is measured against the row it left;
  · scatter a section's rows — a section is announced by one header above its first row, so its rows stay
    together or the header stops meaning anything;
  · leave empty a slot that `may_be_empty` says may not be — a mandatory slot, or one whose columns nothing
    would take.

A specification that carries no layout is laid out by its template, exactly as before this file existed, so
every version stored until now restores as it was. A layout written before these rules, with the template's
own widths on a row whose empty slot gave its columns away, is still accepted: it is drawn at `widths()`, so
it comes out as visual QA expects.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Optional

from .models import DashboardSpec, LayoutRow, SlotPlacement, TemplateDef


# ── the rule ────────────────────────────────────────────────────────────────────────────────────────────────
def share(row_slots: list[SlotPlacement], placed: list[SlotPlacement], collapse: bool) -> list[int]:
    """The widths `placed` is drawn at on a template row: their own, plus — when the template collapses empty
    slots — the columns of the row's empty slots, shared out from the left. The same arithmetic as
    `dashboard_agent._widths`, which draws it; test_studio_layout holds the two together."""
    widths = [p.width for p in placed]
    if not collapse or len(placed) == len(row_slots):
        return widths
    spare = sum(p.width for p in row_slots) - sum(widths)
    each, extra = divmod(spare, len(placed)) if placed else (0, 0)
    return [w + each + (1 if i < extra else 0) for i, w in enumerate(widths)]


def widths(template: TemplateDef, held: Iterable[str]) -> dict[str, int]:
    """Slot → the width it is drawn at when the slots in `held` hold a chart. The only widths visual QA
    accepts, so the only ones a canvas is given."""
    held = set(held)
    found: dict[str, int] = {}
    for row in template.layout:
        placed = [p for p in row.slots if p.id in held]
        found.update(zip((p.id for p in placed),
                         share(row.slots, placed, template.responsive.collapse_empty_slots)))
    return found


def template_row(template: TemplateDef, slot: str) -> Optional[LayoutRow]:
    return next((row for row in template.layout if any(p.id == slot for p in row.slots)), None)


def _declared_width(template: TemplateDef, slot: str) -> Optional[int]:
    row = template_row(template, slot)
    return next((p.width for p in row.slots if p.id == slot), None) if row else None


def _held(spec: DashboardSpec) -> set[str]:
    return {component.slot for component in spec.components}


# ── what is in force ────────────────────────────────────────────────────────────────────────────────────────
def resolve(spec: DashboardSpec, template: TemplateDef) -> list[LayoutRow]:
    """The rows to draw for this specification: its own layout, or — when it carries none — the template's.

    A specification's own rows come back as they are drawn (`materialise`): only the slots that hold a
    chart, at the widths the rule gives them. The template's rows come back whole, with their empty slots,
    because `dashboard_agent.layout` gives an empty slot's columns away itself — the same rule, applied there."""
    return materialise(spec, template) if spec.layout else template.layout


def materialise(spec: DashboardSpec, template: TemplateDef,
                held: Optional[Iterable[str]] = None) -> list[LayoutRow]:
    """The layout in force as it is DRAWN: the rows that hold a chart, in the order in force, each chart at
    the width `widths()` gives it and each row at its height.

    This is what the canvas is drawn from and what visual QA measures the page against, so the two cannot
    disagree. `held` is the slots that hold a chart (the specification's components by default; visual QA
    passes the charts the build made). A width or height the rules do not accept is kept as stored, so that
    `problems` names it and visual QA, if it were ever drawn, would refuse it too."""
    held = _held(spec) if held is None else set(held)
    drawn = widths(template, held)
    rows = []
    if spec.layout:
        for row in spec.layout:
            slots = []
            for placement in row.slots:
                if placement.id not in held:
                    continue
                accepted = {drawn.get(placement.id), _declared_width(template, placement.id)} - {None}
                own = template_row(template, placement.id)
                on_own_row = own is not None and own.row == row.row
                width = drawn[placement.id] if on_own_row and placement.width in accepted else placement.width
                slots.append(SlotPlacement(id=placement.id, width=width))
            if slots:
                rows.append(LayoutRow(row=row.row, height=row.height, slots=slots))
        return rows
    for row in template.layout:
        slots = [SlotPlacement(id=p.id, width=drawn[p.id]) for p in row.slots if p.id in held]
        if slots:
            rows.append(LayoutRow(row=row.row, height=row.height, slots=slots))
    return rows


def reset_layout(spec: DashboardSpec, template: TemplateDef) -> list[LayoutRow]:
    """The template's own layout for this specification's charts — what « Reset layout to the template »
    writes. It passes `problems` and visual QA by construction: it is the rule, with nothing moved."""
    return materialise(DashboardSpec(**{**spec.model_dump(exclude_none=True), "layout": []}), template)


def source(spec: DashboardSpec) -> str:
    return "specification" if spec.layout else "template"


def section_of_row(template: TemplateDef, row: str) -> Optional[str]:
    return next((s.id for s in template.section_list() if row in s.rows), None)


# ── a slot left empty ───────────────────────────────────────────────────────────────────────────────────────
def empty_refusal(template: TemplateDef, slot: str) -> Optional[str]:
    """Why `slot` may not be left without a chart, in the sentence the save and the commit both give — or None
    when it may. The Studio offers « Remove chart » only where this is None."""
    body = template.slots.get(slot)
    if body is None:
        return None
    if body.mandatory:
        return f"{slot} is mandatory in template {template.id}: it cannot be left without a chart"
    row = template_row(template, slot)
    if row is not None and len(row.slots) > 1 and not template.responsive.collapse_empty_slots:
        return (f"{slot} cannot be left without a chart: template {template.id} does not give an empty slot's "
                f"columns away, so row {row.row} would have a hole that visual QA refuses")
    return None


def may_be_empty(template: TemplateDef, slot: str) -> bool:
    return empty_refusal(template, slot) is None


# ── what is wrong ───────────────────────────────────────────────────────────────────────────────────────────
def problems(spec: DashboardSpec, template: TemplateDef) -> list[str]:
    """What is wrong with the specification's layout, in words a person can act on — the level-1 check a
    save returns and a commit refuses on, and exactly what the commit's visual QA would refuse.

    Empty means nothing is. A specification that carries no layout is the template's, which was checked
    when the template was written; only a slot it leaves empty that may not be is named."""
    held = _held(spec)
    found = [said for slot in template.slots if slot not in held
             for said in [empty_refusal(template, slot)] if said]
    if not spec.layout:
        return found
    declared = [row.row for row in template.layout]
    heights = {row.row: row.height for row in template.layout}
    grid = template.grid.columns
    least = template.responsive.min_slot_width
    drawn = widths(template, held)
    where: dict[str, str] = {}                      # slot → the row it was found on
    order: list[str] = []                           # the sections, in the order their rows appear
    found += [f"row {name} appears {count} times" for name, count
              in Counter(row.row for row in spec.layout).items() if count > 1]

    for row in spec.layout:
        if row.row not in declared:
            found.append(f"row {row.row} is not one of {template.id}'s rows ({', '.join(declared)}): a layout "
                         "may reorder the template's rows, not invent one")
            continue
        placed = [p for p in row.slots if p.id in held]
        width = sum(placement.width for placement in placed)
        if width > grid:
            found.append(f"row {row.row} is {width} columns wide: the grid has {grid}")
        if placed and row.height != heights[row.row]:
            found.append(f"row {row.row} is {row.height} units high: the template's row is {heights[row.row]}, "
                         "and visual QA refuses any other height")
        section = section_of_row(template, row.row)
        if section and (section in order and order[-1] != section):
            found.append(f"section {section} is in two pieces: its rows are announced by one header, so they "
                         "stay together")
        if section and (not order or order[-1] != section):
            order.append(section)
        for placement in row.slots:
            slot = template.slots.get(placement.id)
            if slot is None:
                found.append(f"{placement.id} is not a slot of {template.id}")
                continue
            if placement.id in where:
                found.append(f"{placement.id} is on two rows ({where[placement.id]} and {row.row})")
                continue
            where[placement.id] = row.row
            if placement.id not in held:
                continue                            # a place with no chart is not drawn, so it is not wrong
            belongs = template.section_of(placement.id)
            if belongs != section:
                found.append(f"{placement.id} belongs to section {belongs} and is on a row of {section}: a "
                             "chart does not leave the section it is accountable to")
                continue
            own = template_row(template, placement.id)
            if own is not None and own.row != row.row:
                found.append(f"{placement.id} is on row {row.row}: the template puts it on row {own.row}, and "
                             "visual QA measures each chart on its own row")
                continue
            minimum = least.get(slot.purpose, least.get("chart", 1))
            if placement.width < minimum:
                found.append(f"{placement.id} is {placement.width} columns wide: a {slot.purpose} needs "
                             f"{minimum}")
            elif placement.width not in {drawn[placement.id], _declared_width(template, placement.id)}:
                found.append(f"{placement.id} is {placement.width} columns wide: on this dashboard the template "
                             f"gives it {drawn[placement.id]}, and visual QA refuses any other width")

    for component in spec.components:
        if component.slot not in where:
            found.append(f"{component.slot} has a chart and no place on the layout: it would not be drawn")
    return found


# ── what a canvas may do ────────────────────────────────────────────────────────────────────────────────────
# A move is a dict the payload carries as it is: `move` is the name the Studio gates its controls by
# (studio/web/state.js::moveAllowed) — « order_rows », « order_in_row » or « reset_layout » — and `direction`,
# `row`, `slot` and `slots` say which one, so the canvas offers « up » only on a row that may go up.
def _candidates(rows: list[LayoutRow]) -> list[dict[str, Any]]:
    moves: list[dict[str, Any]] = []
    for at, row in enumerate(rows):
        on_row = [p.id for p in row.slots]
        if at > 0:
            moves.append({"move": "order_rows", "direction": "up", "row": row.row, "slots": on_row,
                          "says": f"Move row {row.row} above row {rows[at - 1].row}"})
        if at < len(rows) - 1:
            moves.append({"move": "order_rows", "direction": "down", "row": row.row, "slots": on_row,
                          "says": f"Move row {row.row} below row {rows[at + 1].row}"})
        for i, placement in enumerate(row.slots):
            if i > 0:
                moves.append({"move": "order_in_row", "direction": "left", "row": row.row, "slot": placement.id,
                              "slots": [placement.id],
                              "says": f"Move {placement.id} left of {row.slots[i - 1].id}"})
            if i < len(row.slots) - 1:
                moves.append({"move": "order_in_row", "direction": "right", "row": row.row, "slot": placement.id,
                              "slots": [placement.id],
                              "says": f"Move {placement.id} right of {row.slots[i + 1].id}"})
    return moves


def apply_move(spec: DashboardSpec, template: TemplateDef, move: dict[str, Any]) -> DashboardSpec:
    """A copy of `spec` with one move made — a row up or down, a chart left or right on its row, or the
    template's layout put back. The layout is written as drawn, so a move never carries a width or a height
    of its own."""
    after = spec.model_copy(deep=True)
    kind, direction = move.get("move"), move.get("direction")
    if kind == "reset_layout":
        after.layout = reset_layout(spec, template)
        return after
    if kind not in ("order_rows", "order_in_row"):
        raise ValueError(f"{kind} is not a move a layout offers")
    rows = materialise(spec, template)
    at = next((i for i, row in enumerate(rows) if row.row == move.get("row")), None)
    if at is None:
        raise ValueError(f"row {move.get('row')} is not on this dashboard's layout")
    if kind == "order_rows" and direction in ("up", "down"):
        to = at - 1 if direction == "up" else at + 1
        if not 0 <= to < len(rows):
            raise ValueError(f"row {move['row']} cannot move {direction}: it is already at the edge")
        rows[at], rows[to] = rows[to], rows[at]
    elif kind == "order_in_row" and direction in ("left", "right"):
        slots = rows[at].slots
        i = next((n for n, p in enumerate(slots) if p.id == move.get("slot")), None)
        if i is None:
            raise ValueError(f"{move.get('slot')} is not on row {move['row']}")
        to = i - 1 if direction == "left" else i + 1
        if not 0 <= to < len(slots):
            raise ValueError(f"{move['slot']} cannot move {direction}: it is already at the edge")
        slots[i], slots[to] = slots[to], slots[i]
    else:
        raise ValueError(f"{kind} {direction} is not a move a layout offers")
    after.layout = rows
    return after


def allowed_moves(spec: DashboardSpec, template: TemplateDef) -> list[dict[str, Any]]:
    """Every move the canvas may offer on this specification, each one tried here first: a move is offered
    only when the layout it leaves has no problem, so nothing the canvas offers is refused at the save or,
    ninety seconds later, by the commit's visual QA. No width, height or park move is among them (see the
    module's docstring). « Reset layout » is offered when the layout is not already the template's."""
    moves = []
    for move in _candidates(materialise(spec, template)):
        if not problems(apply_move(spec, template, move), template):
            moves.append(move)
    if spec.layout and [r.model_dump() for r in spec.layout] != \
            [r.model_dump() for r in reset_layout(spec, template)]:
        moves.append({"move": "reset_layout", "says": f"Put back template {template.id}'s own layout"})
    return moves


def payload(spec: DashboardSpec, template: TemplateDef) -> dict[str, Any]:
    """What the Studio's payload carries of the layout: the rows as drawn, the moves it may offer, and for
    every slot whether « Remove chart » may be offered there and, when not, the sentence that says why."""
    return {"rows": [row.model_dump() for row in materialise(spec, template)],
            "allowed_moves": allowed_moves(spec, template),
            "may_be_empty": {slot: may_be_empty(template, slot) for slot in template.slots},
            "empty_refusal": {slot: said for slot in template.slots
                              for said in [empty_refusal(template, slot)] if said},
            "problems": problems(spec, template)}


def from_positions(position: dict) -> list[LayoutRow]:
    """Read a layout back out of what Superset holds (`position_json`), as rows of slots.

    The one assertion that makes a canvas safe to build: a layout written for Superset and read back again
    is the layout that went in. It is also how what a person moved in Superset's own dashboard editor could
    one day be adopted instead of undone — the reading is here, the decision is not ours (docs/ai-bi.md §9).

    Rows and charts are named for their slots by `dashboard_agent.layout` (`ROW-<row>`, `CHART-<slot>`), so
    nothing has to be guessed; anything else in the layout — headers, markdown, a tab — is not a row of
    charts and is left alone.
    """
    rows: list[LayoutRow] = []
    for node_id in (position.get("GRID_ID") or {}).get("children", []):
        node = position.get(node_id) or {}
        if node.get("type") != "ROW" or not str(node_id).startswith("ROW-"):
            continue
        slots: list[SlotPlacement] = []
        height = 0
        for child_id in node.get("children", []):
            child = position.get(child_id) or {}
            if child.get("type") != "CHART" or not str(child_id).startswith("CHART-"):
                continue
            meta = child.get("meta") or {}
            slots.append(SlotPlacement(id=str(child_id)[len("CHART-"):], width=int(meta.get("width", 1))))
            height = max(height, int(meta.get("height", 0)))
        if slots:
            rows.append(LayoutRow(row=str(node_id)[len("ROW-"):], height=height, slots=slots))
    return rows
