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

#: what Excel should show, per number of decimals, with a thousands separator
#: `,` in a format code means "the reader's own thousands separator": Excel in French shows a space
_NUM_FORMAT = {0: "#,##0", 1: "#,##0.0", 2: "#,##0.00", 3: "#,##0.000", 4: "#,##0.0000"}

#: a calendar day, with or without a midnight time after it
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]00:00(:00(\.0+)?)?)?$")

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
             "notnull": "n’est pas vide"}
    out = []
    for f in filters or []:
        name = f.get("name")
        label = _label(catalog.get(name) or {"name": name})
        op = words.get(f.get("op", "="), f.get("op", "="))
        value = f.get("value")
        if isinstance(value, list):
            value = (" et " if f.get("op") == "between" else ", ").join(str(v) for v in value)
        out.append(f"{label} {op} {'' if value is None else value}".strip())
    return out or ["aucun"]


def _provenance(view: dict, columns: list, filters: list, catalog: dict,
                who: str, rows: int, truncated: bool, cap: int) -> list[tuple[str, str]]:
    return [
        ("Vue publiée", view.get("label") or view.get("view_id")),
        ("Relation", f'{view.get("schema_name")}.{view.get("object_name")}'),
        ("Vue certifiée", "oui" if view.get("certified") else "non"),
        ("Colonnes", ", ".join(_label(catalog.get(c.get("name"), c)) for c in columns)),
        *([("Colonnes calculées", " · ".join(view["formulas"]))] if view.get("formulas") else []),
        ("Filtres", " · ".join(_describe_filters(filters, catalog))),
        ("Lignes dans ce fichier", f"{rows}"),
        ("Résultat complet", f"non, limité aux {cap} premières lignes" if truncated else "oui"),
        ("Exporté par", who),
        ("Exporté le", time.strftime("%Y-%m-%d %H:%M")),
        ("Source", "SharpSight · Atelier de rapports"),
    ]


def to_xlsx(view: dict, columns: list, rows: list, totals: list | None,
            filters: list, who: str, truncated: bool, cap: int) -> io.BytesIO:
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
    key_f = book.add_format({"bold": True, "valign": "top"})
    val_f = book.add_format({"text_wrap": True, "valign": "top"})
    warn_f = book.add_format({"bold": True, "font_color": "#B42318"})
    num_f = {d: book.add_format({"num_format": fmt, "border": 1, "border_color": "#E3E8EE"})
             for d, fmt in _NUM_FORMAT.items()}
    tot_f = {d: book.add_format({"num_format": fmt, "bold": True, "top": 2, "top_color": "#0972BC"})
             for d, fmt in _NUM_FORMAT.items()}
    tot_label = book.add_format({"bold": True, "top": 2, "top_color": "#0972BC"})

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

    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            _col, _agg, numeric, dec = specs[c]
            if value is None:
                sheet.write_blank(r, c, None, text_f)
            elif numeric and isinstance(value, (int, float)):
                sheet.write_number(r, c, value, num_f[dec])
            elif _col.get("type") == "date" and _DAY.match(str(value)):
                # A real date, so Excel can sort it and group it by month.
                sheet.write_datetime(r, c, dt.datetime.fromisoformat(str(value)[:10]), date_f)
            else:
                sheet.write_string(r, c, str(value), text_f)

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
                sheet.write_number(r, c, value, tot_f[dec])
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


def cross(columns: list, rows: list, pivot: dict) -> tuple[list, list]:
    """A cross-table laid out as the page lays it out (atelier_lire.html, `cross`)."""
    at = {c["name"]: i for i, c in enumerate(columns)}
    label = {c["name"]: c.get("label") or c["name"] for c in columns}
    heads, lines = {}, {}
    for r in rows:
        over, side = tuple(r[at[c]] for c in pivot["cols"]), tuple(r[at[c]] for c in pivot["rows"])
        heads.setdefault(over, None)
        lines.setdefault(side, {}).setdefault(over, [r[at[c]] for c in pivot["values"]])
    over = sorted(heads, key=lambda k: [_order(v) for v in k])
    many = len(pivot["values"]) > 1
    titles = [label[c] for c in pivot["rows"]] + [
        " · ".join(map(_said, k)) + (f" · {label[v]}" if many else "") for k in over for v in pivot["values"]]
    gap = [None] * len(pivot["values"])
    return titles, [list(side) + [v for k in over for v in cells.get(k, gap)] for side, cells in lines.items()]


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
    hour = book.add_format({**line, "num_format": "dd/mm/yyyy hh:mm", "align": "left"})
    num = {d: book.add_format({**line, "num_format": f}) for d, f in _NUM_FORMAT.items()}
    bold, link = book.add_format({"bold": True}), book.add_format({**line, "font_color": "#0972BC", "underline": 1, "valign": "top"})
    warn = book.add_format({**line, "bold": True, "font_color": "#B42318", "text_wrap": True, "valign": "top"})

    first, taken = book.add_worksheet("Sommaire"), {"sommaire"}
    first.set_column(0, 0, 46), first.set_column(1, 1, 12), first.set_column(2, 2, 24), first.set_column(3, 3, 70)
    first.write_string(0, 0, report["name"], book.add_format({"bold": True, "font_size": 14}))
    at = 1
    for k, v in (("Dossier", (report.get("folder") or "").replace("/", " › ")), ("Exporté par", who),
                 ("Exporté le", time.strftime("%d/%m/%Y %H:%M")), ("Source", "SharpSight · Atelier de rapports")):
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
                                           + [str(n) for n in t.get("notes") or []]), warn if cut else wrap)
        titles, rows = [c.get("label") or c["name"] for c in t["columns"]], t["rows"]
        if t.get("pivot"):
            titles, rows = cross(t["columns"], rows, t["pivot"])
        sheet = book.add_worksheet(name)
        sheet.freeze_panes(1, 0)
        for c, title in enumerate(titles[:16384]):
            vals = [r[c] for r in rows]
            nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
            dec = num[2 if any(isinstance(v, float) and not v.is_integer() for v in nums) else 0]
            sheet.write_string(0, c, title, head_num if nums else head)
            sheet.set_column(c, c, max(12, min(40, len(title) + 4, 60)))
            for r, v in enumerate(vals, start=1):
                if v is None:
                    sheet.write_blank(r, c, None, cell)
                elif isinstance(v, bool):
                    sheet.write_boolean(r, c, v, cell)
                elif isinstance(v, (int, float)):
                    sheet.write_number(r, c, v, dec)
                elif isinstance(v, dt.datetime):
                    sheet.write_datetime(r, c, v, day if v.time() == dt.time() else hour)
                elif isinstance(v, dt.date):
                    sheet.write_datetime(r, c, v, day)
                else:
                    sheet.write_string(r, c, str(v)[:32767], cell)
        if rows:
            sheet.autofilter(0, 0, len(rows), max(0, min(len(titles), 16384) - 1))
    book.close()
    buf.seek(0)
    return buf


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
           filters: list, who: str, truncated: bool, cap: int) -> io.BytesIO:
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
