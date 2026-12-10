"""Where a dashboard's charts sit: the specification's layout when it carries one, the template's otherwise.

Until the Studio there was one answer — the template's rows, applied again at every build, so a row moved in
Superset's own dashboard editor was named and undone (docs/ai-bi.md §9). A canvas cannot live with that: what
a person drags has to be what the next build draws. So a specification may carry a layout OF ITS OWN, and
`resolve` is the one place that says which of the two is in force.

It is carried in the TEMPLATE's own shape (`LayoutRow`, `SlotPlacement`) because that shape is Superset's: a
dashboard is rows of charts, each with a width in twelfths of the grid and the row's height in grid units
(`dashboard_agent.layout` writes exactly that). Superset stores no free coordinates, so none are offered —
and a layout that went out and came back loses nothing.

What a canvas may do is the whole of `problems()`:

  · reorder the rows the template declares, and reorder the charts on a row;
  · move a chart to another row OF ITS OWN SECTION;
  · change a chart's width and a row's height, within the grid and the template's minimum widths.

What it may not do, and why:

  · invent a row — a section owns whole rows (`TemplateSection`), so a row from nowhere belongs to no
    section, has no owner and cannot be announced;
  · move a chart across a section — it would change what the chart is accountable to, and sections have
    owners and filters of their own;
  · scatter a section's rows — a section is announced by one header above its first row, so its rows stay
    together or the header stops meaning anything.

A specification that carries no layout is laid out by its template, exactly as before this file existed, so
every version stored until now restores as it was.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Optional

from .models import DashboardSpec, LayoutRow, SlotPlacement, TemplateDef


def resolve(spec: DashboardSpec, template: TemplateDef) -> list[LayoutRow]:
    """The rows to draw for this specification: its own layout, or — when it carries none — the template's."""
    return spec.layout or template.layout


def materialise(spec: DashboardSpec, template: TemplateDef) -> list[LayoutRow]:
    """The layout in force, with only the slots that HOLD a chart — the rows as they are drawn.

    A template's rows name every slot it offers; a dashboard fills some of them. Writing the template's rows
    into a specification as they are would carry placeholders for charts that do not exist, so what is
    written is what is drawn. Widths are the template's; an empty slot's columns are given away by
    `dashboard_agent._widths` when the template says to collapse them, exactly as before."""
    if spec.layout:
        return [row.model_copy(deep=True) for row in spec.layout]
    held = {component.slot for component in spec.components}
    rows = []
    for row in template.layout:
        slots = [placement.model_copy() for placement in row.slots if placement.id in held]
        if slots:
            rows.append(LayoutRow(row=row.row, height=row.height, slots=slots))
    return rows


def source(spec: DashboardSpec) -> str:
    return "specification" if spec.layout else "template"


def section_of_row(template: TemplateDef, row: str) -> Optional[str]:
    return next((s.id for s in template.section_list() if row in s.rows), None)


def problems(spec: DashboardSpec, template: TemplateDef) -> list[str]:
    """What is wrong with the specification's own layout, in words a person can act on.

    Empty means nothing is — including for a specification that carries no layout, whose layout is the
    template's and was checked when the template was written."""
    if not spec.layout:
        return []
    found: list[str] = []
    declared = [row.row for row in template.layout]
    grid = template.grid.columns
    least = template.responsive.min_slot_width
    where: dict[str, str] = {}                      # slot → the row it was found on
    order: list[str] = []                           # the sections, in the order their rows appear
    found += [f"row {name} appears {count} times" for name, count
              in Counter(row.row for row in spec.layout).items() if count > 1]

    for row in spec.layout:
        if row.row not in declared:
            found.append(f"row {row.row} is not one of {template.id}'s rows ({', '.join(declared)}): a layout "
                         "may reorder the template's rows, not invent one")
            continue
        width = sum(placement.width for placement in row.slots)
        if width > grid:
            found.append(f"row {row.row} is {width} columns wide: the grid has {grid}")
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
            minimum = least.get(slot.purpose, least.get("chart", 1))
            if placement.width < minimum:
                found.append(f"{placement.id} is {placement.width} columns wide: a {slot.purpose} needs "
                             f"{minimum}")
            belongs = template.section_of(placement.id)
            if belongs != section:
                found.append(f"{placement.id} belongs to section {belongs} and is on a row of {section}: a "
                             "chart does not leave the section it is accountable to")

    for component in spec.components:
        if component.slot not in where:
            found.append(f"{component.slot} has a chart and no place on the layout: it would not be drawn")
    return found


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


def patch_position(live: dict, fresh: dict, rows: set[str], sections: set[str]) -> dict:
    """What Superset holds (`live`), with only the named rows taken from a freshly derived layout (`fresh`).

    An in-place apply that adds, drops or hides one chart must not lay the whole dashboard out again: a person
    may have resized a card or added a markdown note in Superset's own editor, and those are kept (ADR 0027).
    So the rows the change touches are replaced by the fresh layout's — their chart nodes, widths and height —
    a row the fresh layout no longer has is removed with its charts, a row it gained is inserted where the
    fresh layout puts it, and a section header is added or removed with the first row of its section. Every
    other node of `live` is left exactly as it was.

    `sections` are the template's section ids: only `HEADER-<section>` nodes are ours to remove, so a header
    a person typed in Superset is never taken away."""
    position = json.loads(json.dumps(live)) if live else {}
    if "GRID_ID" not in position or "ROOT_ID" not in position:
        return json.loads(json.dumps(fresh))
    grid = position["GRID_ID"].setdefault("children", [])
    fresh_grid = (fresh.get("GRID_ID") or {}).get("children", [])

    def detach(node_id: str) -> None:
        """Take a node out of whichever parent lists it — a chart a person dragged to another row too."""
        for node in position.values():
            if isinstance(node, dict) and node_id in (node.get("children") or []):
                node["children"].remove(node_id)

    def drop(node_id: str) -> None:
        for child in (position.get(node_id) or {}).get("children", []):
            position.pop(child, None)
        detach(node_id)
        position.pop(node_id, None)

    def insert(node_id: str) -> None:
        """Put a grid child where the fresh layout has it: after the nearest node before it that live has."""
        at = fresh_grid.index(node_id)
        before = next((n for n in reversed(fresh_grid[:at]) if n in grid), None)
        grid.insert(grid.index(before) + 1 if before is not None else 0, node_id)

    for name in rows:
        row_id = f"ROW-{name}"
        if row_id not in fresh:
            drop(row_id)
            continue
        for child in (position.get(row_id) or {}).get("children", []):
            position.pop(child, None)
        for child in fresh[row_id].get("children", []):
            detach(child)
            position[child] = json.loads(json.dumps(fresh[child]))
        position[row_id] = json.loads(json.dumps(fresh[row_id]))
        if row_id not in grid:
            insert(row_id)

    for section in sections:
        header = f"HEADER-{section}"
        if header in fresh and header not in grid:
            position[header] = json.loads(json.dumps(fresh[header]))
            insert(header)
        elif header not in fresh and header in grid:
            drop(header)
        elif header in fresh and header in position:
            # a section renamed in the specification: the header says its new title, where it already stands
            position[header]["meta"] = json.loads(json.dumps(fresh[header].get("meta") or {}))
    if "HEADER_ID" in fresh:
        position["HEADER_ID"] = json.loads(json.dumps(fresh["HEADER_ID"]))
    return position


def chart_nodes(position: dict) -> dict[int, str]:
    """Which node draws each chart id: what an apply compares to know a chart is on the page, and where."""
    return {node["meta"]["chartId"]: node_id for node_id, node in position.items()
            if isinstance(node, dict) and node.get("type") == "CHART" and (node.get("meta") or {}).get("chartId")
            is not None}


def remove_chart_nodes(position: dict, chart_ids: list) -> dict:
    """The layout without the nodes that draw these charts, and without a row they leave empty. Nothing else
    is touched."""
    def parents_of(node_id: str) -> list[str]:
        return [n for n, node in position.items()
                if isinstance(node, dict) and node_id in (node.get("children") or [])]

    def detach(node_id: str) -> list[str]:
        holders = parents_of(node_id)
        for holder in holders:
            position[holder]["children"].remove(node_id)
        position.pop(node_id, None)
        return holders

    gone = set(chart_ids)
    for chart_id, node_id in chart_nodes(position).items():
        if chart_id not in gone:
            continue
        for holder in detach(node_id):
            if position[holder].get("type") == "ROW" and not position[holder].get("children"):
                detach(holder)
    return position
