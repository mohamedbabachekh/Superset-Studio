"""Taking a report out of the Atelier, as a file.

An export is the point of the whole layer: the client reads a table on screen, then sends it on. Two
things decide whether that file is trustworthy.

THE FILE SAYS WHERE IT CAME FROM. Every workbook carries a second sheet naming the view, the relation,
the filters, who exported it, when, how many rows, and whether the result was cut at the cap. A number in
a spreadsheet with no provenance is a rumour, and a truncated extract that does not say so is worse than
no extract at all.

THE FILE IS NOT A PROGRAM. A cell beginning with `=`, `+`, `-` or `@` is executed by Excel when the file
is opened — CSV injection, and it is a real path from a database value to code on the reader's machine.
We never let a value become a formula: xlsxwriter is built with `strings_to_formulas` off, and in CSV the
cell is prefixed with an apostrophe.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import time

from .cache import zone

#: what Excel should show, per number of decimals, with a thousands separator
#: `,` in a format code means "the reader's own thousands separator": Excel in French shows a space
_NUM_FORMAT = {0: "#,##0", 1: "#,##0.0", 2: "#,##0.00", 3: "#,##0.000", 4: "#,##0.0000"}

#: a calendar day, with or without a midnight time after it
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]00:00(:00(\.0+)?)?)?$")

#: how a column of times is written, by how fine it is: minutes, seconds. One way for the whole column.
_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?")
_HOUR = {1: "dd/mm/yyyy hh:mm", 2: "dd/mm/yyyy hh:mm:ss"}


def _fine(values) -> int:
    """0 when every value is a day, 1 when some have an hour, 2 when some have seconds."""
    top = 0
    for v in values:
        clock = (v.strftime("%H:%M:%S") if isinstance(v, dt.datetime) else str(v)[11:19]) if v is not None else ""
        if clock[6:8] not in ("", "00"):
            return 2
        top = 1 if clock[:5] not in ("", "00:00") else top
    return top


#: a share of 1, shown out of 100
_PCT_FORMAT = {d: "0" + ("." + "0" * d if d else "") + "%" for d in range(5)}

DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def _label(column: dict) -> str:
    """The published label. A column nobody has named yet is made readable rather than shown raw."""
    name = column.get("name") or ""
    label = column.get("label") or name
    return label if label != name else name.replace("_", " ").capitalize()


def _header(column: dict, agg: str | None) -> str:
    """The column's published label, with its unit and the aggregate that was applied."""
    bits = [_label(column)]
    if column.get("unit"):
        bits.append(f"({column['unit']})")
    if agg and agg != "none":
        bits.append("· " + {"sum": "somme", "avg": "moyenne", "min": "minimum", "max": "maximum",
                            "count": "nombre", "count_distinct": "valeurs distinctes"}.get(agg, agg))
    return " ".join(bits)


def _decimals(column: dict, agg: str | None, chosen=None) -> int:
    if chosen is not None:                      # what the reader set on screen is what the file shows
        return max(0, min(int(chosen), 4))
    d = int(column.get("decimals") or 0)
    if agg == "avg":
        d = max(d, 2)
    if agg in ("count", "count_distinct"):
        d = 0
    return min(d, 4)


def _describe_filters(filters: list, catalog: dict) -> list[str]:
    words = {"=": "égal à", "!=": "différent de", ">": "supérieur à", ">=": "au moins",
             "<": "inférieur à", "<=": "au plus", "~": "contient", "^": "commence par",
             "in": "parmi", "nin": "hors de", "between": "entre", "null": "est vide",
             "notnull": "n’est pas vide", "top": "parmi les plus hauts :", "bottom": "parmi les plus bas :"}
    out = []
    for f in filters or []:
        name = f.get("name")
        label = _label(catalog.get(name) or {"name": name})
        op = words.get(f.get("op", "="), f.get("op", "="))
        value = f.get("value")
        if isinstance(value, dict) and value.get("column"):
            value = _label(catalog.get(value.get("column")) or {"name": value.get("column")})
        if isinstance(value, list):
            value = (" et " if f.get("op") == "between" else ", ").join(str(v) for v in value)
        out.append(f"{label} {op} {'' if value is None else value}".strip())
    return out or ["aucun"]


def said_when(at: float, how: str = "%d/%m/%Y %H:%M") -> str:
    """When the source answered, which is not when the file was made: an answer is kept until the next run."""
    return dt.datetime.fromtimestamp(at, zone()).strftime(how)


def _provenance(view: dict, columns: list, filters: list, catalog: dict,
                who: str, rows: int, truncated: bool, cap: int) -> list[tuple[str, str]]:
    return [
        ("Vue publiée", view.get("label") or view.get("view_id")),
        ("Relation", f'{view.get("schema_name")}.{view.get("object_name")}'),
        ("Vue certifiée", "oui" if view.get("certified") else "non"),
        ("Colonnes", ", ".join(_label(catalog.get(c.get("name"), c)) for c in columns)),
        *([("Colonnes calculées", " · ".join(view["formulas"]))] if view.get("formulas") else []),
        *[(f"Paramètre · {k}", v) for k, v in view.get("said") or []],
        ("Filtres", " · ".join(_describe_filters(filters, catalog))),
        ("Lignes dans ce fichier", f"{rows}"),
        ("Résultat complet", f"non, limité aux {cap} premières lignes" if truncated else "oui"),
        ("Exporté par", who),
        ("Exporté le", said_when(time.time(), "%Y-%m-%d %H:%M")),
        *([("Données lues le", said_when(view["read_at"], "%Y-%m-%d %H:%M"))] if view.get("read_at") else []),
        ("Source", "SharpSight · Atelier de rapports"),
    ]


def _wardrobe(book, line: dict):
    """The formats of coloured cells, each made once: a workbook has a limit on how many it holds."""
    made: dict = {}

    def wear(look: dict, worn):
        key = (tuple(sorted(look.items())), worn)
        if key not in made:
            fill, ink = worn
            made[key] = book.add_format({**line, **look, **({"bg_color": fill} if fill else {}), **({"font_color": ink} if ink else {})})
        return made[key]
    return wear


def to_xlsx(view: dict, columns: list, rows: list, totals: list | None,
            filters: list, who: str, truncated: bool, cap: int, paint=None) -> io.BytesIO:
    import xlsxwriter

    catalog = {c["name"]: c for c in view.get("columns", [])}
    buf = io.BytesIO()
    book = xlsxwriter.Workbook(buf, {
        "in_memory": True,
        "strings_to_formulas": False,     # a value is a value, never a formula
        "strings_to_urls": False,
        "default_date_format": "yyyy-mm-dd",
    })

    head = book.add_format({"bold": True, "bg_color": "#0972BC", "font_color": "#FFFFFF",
                            "border": 1, "border_color": "#0A5A91", "text_wrap": True,
                            "valign": "vcenter", "align": "left"})
    head_num = book.add_format({"bold": True, "bg_color": "#0972BC", "font_color": "#FFFFFF",
                                "border": 1, "border_color": "#0A5A91", "text_wrap": True,
                                "valign": "vcenter", "align": "right"})
    text_f = book.add_format({"border": 1, "border_color": "#E3E8EE"})
    date_f = book.add_format({"border": 1, "border_color": "#E3E8EE", "num_format": "dd/mm/yyyy", "align": "left"})
    hour_f = {n: book.add_format({"border": 1, "border_color": "#E3E8EE", "num_format": f, "align": "left"}) for n, f in _HOUR.items()}
    key_f = book.add_format({"bold": True, "valign": "top"})
    val_f = book.add_format({"text_wrap": True, "valign": "top"})
    warn_f = book.add_format({"bold": True, "font_color": "#B42318"})
    num_f = {d: book.add_format({"num_format": fmt, "border": 1, "border_color": "#E3E8EE"})
             for d, fmt in _NUM_FORMAT.items()}
    tot_f = {d: book.add_format({"num_format": fmt, "bold": True, "top": 2, "top_color": "#0972BC"})
             for d, fmt in _NUM_FORMAT.items()}
    pct_f = {d: book.add_format({"num_format": fmt, "border": 1, "border_color": "#E3E8EE"}) for d, fmt in _PCT_FORMAT.items()}
    ptot_f = {d: book.add_format({"num_format": fmt, "bold": True, "top": 2, "top_color": "#0972BC"})
              for d, fmt in _PCT_FORMAT.items()}
    tot_label = book.add_format({"bold": True, "top": 2, "top_color": "#0972BC"})
    wear = _wardrobe(book, {"border": 1, "border_color": "#E3E8EE"})

    sheet = book.add_worksheet("Données")
    sheet.freeze_panes(1, 0)

    specs = []
    for i, item in enumerate(columns):
        col = catalog.get(item.get("name"), {"name": item.get("name")})
        agg = item.get("agg") or "none"
        numeric = col.get("type") == "number"
        specs.append((col, agg, numeric, _decimals(col, agg, item.get("dec"))))
        title = _header(col, agg)
        sheet.write_string(0, i, title, head_num if numeric else head)
        sheet.set_column(i, i, max(12, min(40, len(title) + 4)))

    fine = [_fine(row[c] for row in rows) if specs[c][0].get("type") == "date" else 0 for c in range(len(specs))]
    for c, level in enumerate(fine):
        if level:
            sheet.set_column(c, c, max(20, min(40, len(_header(*specs[c][:2])) + 4)))
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            _col, _agg, numeric, dec = specs[c]
            worn = paint.at(r - 1, c) if paint else None
            if value is None:
                sheet.write_blank(r, c, None, wear({}, worn) if worn else text_f)
            elif numeric and isinstance(value, (int, float)):
                sheet.write_number(r, c, value, wear({"num_format": (_PCT_FORMAT if columns[c].get("pct") else _NUM_FORMAT)[dec]}, worn)
                                   if worn else (pct_f if columns[c].get("pct") else num_f)[dec])
            elif fine[c] and _MOMENT.match(str(value)):
                look = hour_f[fine[c]]
                sheet.write_datetime(r, c, dt.datetime.fromisoformat(str(value)[:19]),
                                     wear({"num_format": look.num_format, "align": "left"}, worn) if worn else look)
            elif _col.get("type") == "date" and _DAY.match(str(value)):
                # A real date, so Excel can sort it and group it by month.
                sheet.write_datetime(r, c, dt.datetime.fromisoformat(str(value)[:10]),
                                     wear({"num_format": "dd/mm/yyyy", "align": "left"}, worn) if worn else date_f)
            else:
                sheet.write_string(r, c, str(value), wear({}, worn) if worn else text_f)

    if rows:
        sheet.autofilter(0, 0, len(rows), max(0, len(columns) - 1))

    if totals:
        r = len(rows) + 1
        wrote_label = False
        for c, value in enumerate(totals):
            _col, _agg, numeric, dec = specs[c]
            if value is None:
                if not wrote_label:
                    sheet.write_string(r, c, "Ensemble", tot_label)
                    wrote_label = True
                else:
                    sheet.write_blank(r, c, None, tot_label)
            elif isinstance(value, (int, float)):
                sheet.write_number(r, c, value, (ptot_f if columns[c].get("pct") else tot_f)[dec])
            else:
                sheet.write_string(r, c, str(value), tot_label)

    # The second sheet is the one that makes the first one trustworthy.
    meta = book.add_worksheet("Paramètres")
    meta.set_column(0, 0, 26)
    meta.set_column(1, 1, 90)
    for r, (k, v) in enumerate(_provenance(view, columns, filters, catalog, who,
                                           len(rows), truncated, cap)):
        meta.write_string(r, 0, k, key_f)
        meta.write_string(r, 1, str(v), warn_f if (k == "Résultat complet" and truncated) else val_f)

    book.close()
    buf.seek(0)
    return buf


def _order(value):
    """Numbers as numbers, text as a person sorts it (2 before 10), nothing last."""
    if value is None:
        return (2, 0, ())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, ())
    bits = re.split(r"(\d+)", str(value).lower())
    return (1, 0, tuple((0, int(b), "") if b.isdigit() else (1, 0, b) for b in bits))


def _said(value) -> str:
    if isinstance(value, dt.datetime):
        return value.strftime("%d/%m/%Y" if value.time() == dt.time() else "%d/%m/%Y %H:%M")
    return value.strftime("%d/%m/%Y") if isinstance(value, dt.date) else "" if value is None else str(value)


def _stacked(at: dict, label: dict, rows: list, pivot: dict) -> tuple:
    """One figure per line, its name in front. Here `source` is per line: each has its own way of being written."""
    heads, lines = {}, {}
    for n, r in enumerate(rows):
        over = tuple(r[at[c]] for c in pivot["cols"])
        heads.setdefault(over, None)
        start = tuple(r[at[c]] for c in pivot["rows"])
        lines.setdefault(start if pivot["cols"] else (n, start), (start, {}, n))[1].setdefault(over, (r, n))
    over = sorted(heads, key=lambda k: [_order(v) for v in k])
    titles = [label[c] for c in pivot["rows"]] + ["Indicateur"] + [
        " · ".join(map(_said, k)) or pivot.get("head") or "Valeur" for k in over]
    out, source, came = [], [], []
    for start, cells, first in lines.values():
        for v in pivot["values"]:
            out.append([*start, label[v], *[cells[k][0][at[v]] if k in cells else None for k in over]])
            came.append([*[(first, at[c]) for c in pivot["rows"]], None, *[(cells[k][1] if k in cells else None, at[v]) for k in over]])
            source.append(at[v])
    return titles, out, source, came


def cross(columns: list, rows: list, pivot: dict) -> tuple[list, list, list]:
    """A cross-table laid out as the page lays it out (atelier_lire.html, `cross`): the headings, the lines,
    and which column each heading comes from."""
    return _crossed(columns, rows, pivot)[:3]


def _crossed(columns: list, rows: list, pivot: dict) -> tuple:
    """`cross`, and for each cell the line and the column of the answer it shows: its colour is found there."""
    at = {c["name"]: i for i, c in enumerate(columns)}
    label = {c["name"]: c.get("label") or c["name"] for c in columns}
    if pivot.get("stack"):
        return _stacked(at, label, rows, pivot)
    side, by = pivot.get("side") or [], pivot.get("by") or []
    heads, lines, ends, froms = {}, {}, {}, {}
    for n, r in enumerate(rows):
        over = tuple(r[at[c]] for c in pivot["cols"] + (pivot.get("cols_on") or []))
        start = tuple(r[at[c]] for c in pivot["rows"] + (pivot.get("rows_on") or []))
        heads.setdefault(over, [r[at[s["name"]]] for s in by])
        ends.setdefault(start, [r[at[c]] for c in side])
        lines.setdefault(start, {}).setdefault(over, [r[at[c]] for c in pivot["values"]])
        froms.setdefault(start, (n, {}))[1].setdefault(over, n)
    over = sorted(heads, key=lambda k: [_order(v) for v in k])
    for n in reversed(range(len(by))):
        over.sort(key=lambda k: _order(heads[k][n]), reverse=by[n].get("dir") == "desc")
    many = len(pivot["values"]) > 1
    titles = [label[c] for c in pivot["rows"]] + [
        " · ".join(map(_said, k[:len(pivot["cols"])])) + (f" · {label[v]}" if many else "") for k in over for v in pivot["values"]] + [label[c] for c in side]
    source = [at[c] for c in pivot["rows"]] + [at[v] for _k in over for v in pivot["values"]] + [at[c] for c in side]
    gap = [None] * len(pivot["values"])
    came = [[(first, at[c]) for c in pivot["rows"]] + [(on.get(k), at[v]) for k in over for v in pivot["values"]]
            + [(first, at[c]) for c in side] for first, on in froms.values()]
    return titles, [list(start[:len(pivot["rows"])]) + [v for k in over for v in cells.get(k, gap)] + ends[start]
                    for start, cells in lines.items()], source, came


def _sheet_name(title: str, taken: set) -> str:
    """31 characters at most, none of []:*?/\\, and unique without regard to case: Excel's rules."""
    base = " ".join(re.sub(r"[\[\]:*?/\\\x00-\x1f]+", " ", str(title or "")).split()).strip("' ") or "Tableau"
    name, n = base[:31].strip("' "), 2
    while name.lower() in taken or name.lower() in ("history", "historique"):
        tail = f" ({n})"
        name, n = base[:31 - len(tail)].strip() + tail, n + 1
    taken.add(name.lower())
    return name


def report_to_xlsx(report: dict, who: str, tables: list) -> io.BytesIO:
    """A whole report: a summary, then one sheet per table, in the report's order.

    A table that could not be read still has its line in the summary, with the reason. A workbook that
    quietly had one sheet fewer would be believed complete.
    """
    import xlsxwriter

    buf = io.BytesIO()
    book = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
                                     "nan_inf_to_errors": True, "remove_timezone": True})
    line = {"border": 1, "border_color": "#E3E8EE"}
    top = {"bold": True, "bg_color": "#0972BC", "font_color": "#FFFFFF", "border": 1, "border_color": "#0A5A91",
           "text_wrap": True, "valign": "vcenter"}
    head, head_num = book.add_format({**top, "align": "left"}), book.add_format({**top, "align": "right"})
    cell, wrap = book.add_format(line), book.add_format({**line, "text_wrap": True, "valign": "top"})
    day = book.add_format({**line, "num_format": "dd/mm/yyyy", "align": "left"})
    hour, second = (book.add_format({**line, "num_format": f, "align": "left"}) for f in _HOUR.values())
    num = {d: book.add_format({**line, "num_format": f}) for d, f in _NUM_FORMAT.items()}
    pct = {d: book.add_format({**line, "num_format": f}) for d, f in _PCT_FORMAT.items()}
    bold, link = book.add_format({"bold": True}), book.add_format({**line, "font_color": "#0972BC", "underline": 1, "valign": "top"})
    warn = book.add_format({**line, "bold": True, "font_color": "#B42318", "text_wrap": True, "valign": "top"})

    wear = _wardrobe(book, dict(line))
    first, taken = book.add_worksheet("Sommaire"), {"sommaire"}
    first.set_column(0, 0, 46), first.set_column(1, 1, 12), first.set_column(2, 2, 24), first.set_column(3, 3, 70)
    first.write_string(0, 0, report["name"], book.add_format({"bold": True, "font_size": 14}))
    at = 1
    for k, v in (("Dossier", (report.get("folder") or "").replace("/", " › ")), ("Exporté par", who),
                 ("Exporté le", said_when(time.time())), ("Source", "SharpSight · Atelier de rapports"),
                 *(report.get("said") or [])):
        if v:
            first.write_string(at, 0, k, bold)
            first.write_string(at, 1, v)
            at += 1
    at += 1
    for c, t in enumerate(("Tableau", "Lignes", "Connexion", "État")):
        first.write_string(at, c, t, head_num if c == 1 else head)
    first.freeze_panes(at + 1, 0)

    for t in tables:
        at += 1
        first.write_string(at, 2, t.get("source") or "", wrap)
        if t.get("error"):
            first.write_string(at, 0, t["title"], wrap)
            first.write_blank(at, 1, None, wrap)
            first.write_string(at, 3, "Non exporté : " + t["error"], warn)
            continue
        name = _sheet_name(t["title"], taken)
        first.write_url(at, 0, "internal:'" + name.replace("'", "''") + "'!A1", link, t["title"])
        first.write_number(at, 1, len(t["rows"]), num[0])
        cut = t["truncated"]
        first.write_string(at, 3, " ".join([f"Incomplet : limité aux {len(t['rows'])} premières lignes." if cut
                                            else "Complet." if t["rows"] else "Aucune ligne."]
                                           + ([f"Données lues le {said_when(t['read_at'])}."] if t.get("read_at") else [])
                                           + [str(n) for n in t.get("notes") or []]), warn if cut else wrap)
        titles, rows, source = [c.get("label") or c["name"] for c in t["columns"]], t["rows"], range(len(t["columns"]))
        paint, came = t.get("paint"), None
        if t.get("pivot"):
            titles, rows, source, came = _crossed(t["columns"], rows, t["pivot"])
        elif t.get("totals"):
            line = list(t["totals"])
            if line and line[0] is None:
                line[0] = "Total"
            rows = [*rows, line]
        sheet = book.add_worksheet(name)
        sheet.freeze_panes(1, 0)
        for c, title in enumerate(titles[:16384]):
            vals = [r[c] for r in rows]
            nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
            stacked = bool((t.get("pivot") or {}).get("stack"))
            col = {} if stacked else t["columns"][source[c]]
            dec = (pct if col.get("pct") else num)[
                max(0, min(col["dec"], 4)) if col.get("dec") is not None
                else 2 if any(isinstance(v, float) and not v.is_integer() for v in nums) else 0]
            sheet.write_string(0, c, title, head_num if nums else head)
            sheet.set_column(c, c, max(12, min(40, len(title) + 4, 60)))
            fine = _fine(v for v in vals if isinstance(v, dt.datetime))
            if fine:
                sheet.set_column(c, c, max(20, min(40, len(title) + 4)))
            for r, v in enumerate(vals, start=1):
                at_cell = (came[r - 1][c] if came else (r - 1, c)) if paint else None
                worn = paint.at(*at_cell) if at_cell else None            # the « Total » line has none
                if v is None:
                    sheet.write_blank(r, c, None, wear({}, worn) if worn else cell)
                elif isinstance(v, bool):
                    sheet.write_boolean(r, c, v, wear({}, worn) if worn else cell)
                elif isinstance(v, (int, float)):
                    own = t["columns"][source[r - 1]] if stacked and r <= len(source) else {}
                    kind = pct if own.get("pct") else num
                    look = kind[max(0, min(own["dec"], 4))] if own.get("dec") is not None else dec
                    sheet.write_number(r, c, v, wear({"num_format": look.num_format}, worn) if worn else look)
                elif isinstance(v, dt.datetime):
                    look = {0: day, 1: hour, 2: second}[fine]
                    sheet.write_datetime(r, c, v, wear({"num_format": look.num_format, "align": "left"}, worn) if worn else look)
                elif isinstance(v, dt.date):
                    sheet.write_datetime(r, c, v, wear({"num_format": day.num_format, "align": "left"}, worn) if worn else day)
                else:
                    sheet.write_string(r, c, str(v)[:32767], wear({}, worn) if worn else cell)
        if rows:
            sheet.autofilter(0, 0, len(rows), max(0, min(len(titles), 16384) - 1))
            if t.get("chart"):
                _draw(book, sheet, name, t, titles, rows, source)
    book.close()
    buf.seek(0)
    return buf


def _draw(book, sheet, name: str, t: dict, titles: list, rows: list, source) -> None:
    """The chart of a table, drawn by Excel from the cells beside it, so it follows them when they change."""
    # Excel has no pyramid a file can carry: its segments are drawn as bars, in the same order
    chart = dict(t["chart"], type="bar") if t["chart"]["type"] in ("pyramid", "funnel") else t["chart"]
    axis = len((t.get("pivot") or {}).get("rows") or t["chart"].get("x") or [])
    lines = {i for i, c in enumerate(t["columns"]) if c["name"] in (chart.get("lines") or [])}
    figures = [c for c in range(axis, len(titles)) if any(isinstance(r[c], (int, float)) for r in rows)][:60]
    if not figures:
        return
    if not axis:                    # a few totals side by side: one series, named by the headings
        one = book.add_chart({"type": chart["type"]})
        one.add_series({"name": t["title"][:255], "categories": [name, 0, figures[0], 0, figures[-1]],
                        "values": [name, 1, figures[0], 1, figures[-1]]})
        one.set_title({"name": t["title"][:255], "name_font": {"size": 12}})
        sheet.insert_chart(3, 0, one)
        return
    kind = {"type": chart["type"]} | ({"subtype": "stacked"} if chart.get("stacked") and chart["type"] != "pie" else {})
    main, over = book.add_chart(kind), None
    for c in figures[:1] if chart["type"] == "pie" else figures:
        into = main
        if source[c] in lines and chart["type"] != "line":
            into = over = over or book.add_chart({"type": "line"})
        into.add_series({"name": [name, 0, c], "values": [name, 1, c, len(rows), c]}
                        | ({"categories": [name, 1, 0, len(rows), axis - 1]} if axis else {})
                        | ({"line": {"none": True}, "marker": {"type": "circle"}} if chart.get("points") else {}))
    if over:
        main.combine(over)
    main.set_title({"name": t["title"][:255], "name_font": {"size": 12}})
    main.set_legend({"none": True} if len(figures) == 1 and chart["type"] != "pie" else {"position": "bottom"})
    main.set_size({"width": 900, "height": 420})
    sheet.insert_chart(1, min(len(titles), 16000) + 1, main)


def _safe_cell(value) -> str:
    """Never hand Excel something it will run."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A number is never a formula, and French Excel only reads it as one with a decimal COMMA.
        return (repr(int(value)) if float(value).is_integer() else repr(value)).replace(".", ",")
    text = str(value)
    return "'" + text if text[:1] in DANGEROUS else text


def to_csv(view: dict, columns: list, rows: list, totals: list | None,
           filters: list, who: str, truncated: bool, cap: int, paint=None) -> io.BytesIO:     # a CSV has no colours
    """UTF-8 with a byte-order mark and `;` between fields.

    Not a preference: this platform runs in French, and French Excel reads `,` as the decimal separator,
    so a comma-separated file opens as one column per row. The BOM is what stops accented labels from
    arriving as mojibake.
    """
    catalog = {c["name"]: c for c in view.get("columns", [])}
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")

    for key, value in _provenance(view, columns, filters, catalog, who, len(rows), truncated, cap):
        writer.writerow([f"# {key}", _safe_cell(value)])
    writer.writerow([])

    writer.writerow([_safe_cell(_header(catalog.get(c.get("name"), {"name": c.get("name")}),
                                        c.get("agg"))) for c in columns])
    for row in rows:
        writer.writerow([_safe_cell(v) for v in row])
    if totals:
        line = [_safe_cell(v) for v in totals]
        if totals[0] is None:                   # never write the word over a figure
            line[0] = "Ensemble"
        writer.writerow(line)

    buf = io.BytesIO(out.getvalue().encode("utf-8-sig"))
    buf.seek(0)
    return buf
