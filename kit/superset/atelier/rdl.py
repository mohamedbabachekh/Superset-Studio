"""Reading an SSRS report (.rdl) into the Atelier's own shape: datasets become views, tables become blocks.

THE POINT IS TO CARRY A REPORT OVER, NOT TO UNDERSTAND IT. Its SQL travels as written, `sysdate` included,
so a report that says « the last eight days » still does. What this module cannot carry it names, in
French, on the block concerned: a table that lost a computed column and does not say so is worse than one
that was refused.

Nothing here touches a database, Flask or the network. Field types come from the RDL, which records them.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET

from .compiler import Refused

FIELD = re.compile(r"Fields!(\w+)\.Value", re.I)
PLAIN = re.compile(r"\s*=\s*Fields!(\w+)\.Value\s*", re.I)
AGG = re.compile(r"\s*=\s*(Sum|Avg|Min|Max|Count|CountDistinct|First|Last)\(\s*Fields!(\w+)\.Value\s*\)\s*", re.I)
AGGS = {"sum": "sum", "avg": "avg", "min": "min", "max": "max", "count": "count",
        "countdistinct": "count_distinct", "first": "none", "last": "none"}
NUMBER = re.compile(r"Double|Decimal|Int\d|Single|Byte", re.I)
BLOCK_LIMIT = 10000
VERSION = 2       # raised when the reading changes, so files already imported are read again


def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1]


def _kids(e, name: str) -> list:
    return [c for c in e if _tag(c) == name] if e is not None else []


def _kid(e, *path):
    for name in path:
        found = _kids(e, name)
        if not found:
            return None
        e = found[0]
    return e


def _text(e, *path) -> str:
    e = _kid(e, *path) if path else e
    return (e.text or "").strip() if e is not None else ""


def _all(e, name: str) -> list:
    return [c for c in e.iter() if _tag(c) == name] if e is not None else []


def source_key(reference: str, connect: str) -> str:
    """The name an administrator maps to a Superset connection. The browser derives the same one, so the
    two rules must stay identical. A connect string is cut to its first part: no user, no options."""
    if reference:
        return reference.strip().strip("/")
    return re.sub(r"\s+", " ", connect.split(";")[0]).strip() or "?"


def _cell_value(cell) -> str:
    """The expression or words shown in one cell: the first text run that says anything."""
    for box in _all(cell, "Textbox"):
        said = [(v.text or "").strip() for v in _all(box, "Value") if (v.text or "").strip()]
        runs = [_text(r, "Value") for r in _all(box, "TextRun")]
        runs = [r for r in runs if r] or said
        if runs:
            return next((r for r in runs if r.startswith("=")), " ".join(runs))
    return ""


def _literal_sql(sql: str) -> str | None:
    """`="select …" & " from t"` is a query written as an expression. Without a parameter in it, it is
    just text to unquote; with one, only SSRS can compute it, and None says so."""
    pos, out, body = 0, [], sql.strip()[1:]
    piece = re.compile(r'\s*(?:"((?:[^"]|"")*)"|(vbCrLf|vbLf|Environment\.NewLine))\s*(&|\+|$)', re.I)
    while pos < len(body):
        m = piece.match(body, pos)
        if not m:
            return None
        out.append("\n" if m.group(2) else m.group(1).replace('""', '"'))
        pos = m.end()
        if not m.group(3):
            break
    return "".join(out) if out and pos >= len(body) else None


def tidy(sql: str) -> str:
    """The query without what follows it. `… ; -- old filter` is one statement to a parser, and a syntax
    error once wrapped in parentheses, which is how every definition runs. Only whole comment lines and
    semicolons at the very end go; a comment inside the query is left where it is."""
    while True:
        cut = re.sub(r"(?:;\s*--[^\n]*|;|\n[ \t]*--[^\n]*|;\s*/\*(?:(?!\*/).)*\*/)\s*\Z", "", sql.rstrip(), flags=re.S)
        if cut == sql.rstrip():
            return cut.strip()
        sql = cut


def _view_columns(dataset) -> tuple[list, dict]:
    """The view's columns, and the map from the RDL's field name to the name the query returns."""
    cols, names, seen = [], {}, set()
    for f in _all(dataset, "Field"):
        real = _text(f, "DataField")
        if not real:                                  # a calculated field: the query does not return it
            continue
        names[(f.get("Name") or "").lower()] = real
        if real in seen:
            continue
        seen.add(real)
        kind = _text(f, "TypeName")
        ctype = "number" if NUMBER.search(kind) else "date" if "DateTime" in kind else "string"
        cols.append({"name": real, "type": ctype, "db_type": kind or None, "label": real,
                     "decimals": 2 if re.search(r"Double|Decimal|Single", kind) else 0,
                     "unit": None, "scale": None, "note": None, "hidden": False,
                     "aggs": (["sum", "avg", "min", "max", "count", "count_distinct"]
                              if ctype == "number" or not kind else ["min", "max", "count", "count_distinct"])})
    return cols, names


def _groups(hierarchy) -> tuple[list, list]:
    """(grouping fields, their header cells) from the outside in."""
    fields, heads = [], []

    def walk(member, header):
        head = _kid(member, "TablixHeader")
        value = _cell_value(head) if head is not None else ""
        expressions = _all(_kid(member, "Group", "GroupExpressions"), "GroupExpression")
        shown = FIELD.search(value or "")
        if expressions:
            for ge in expressions:
                m = FIELD.search(ge.text or "")
                pick = shown or m
                if pick and pick.group(1) not in fields:
                    fields.append(pick.group(1))
                    heads.append(value)
        for child in _kids(_kid(member, "TablixMembers"), "TablixMember"):
            walk(child, value)

    for member in _kids(_kid(hierarchy, "TablixMembers"), "TablixMember"):
        walk(member, "")
    return fields, heads


def _title_above(item, parents: dict) -> str:
    """The words the author put over this table: the nearest text box above it, on the same surface."""
    def top(e) -> float:
        m = re.match(r"([\d.]+)\s*(cm|mm|in|pt)?", _text(e, "Top"))
        return float(m.group(1)) * {"mm": .1, "in": 2.54, "pt": .0353}.get(m.group(2) or "cm", 1) if m else 0.0

    here, best = top(item), None
    for box in _kids(parents.get(item), "Textbox"):
        words = _cell_value(box)
        if words and not words.startswith("=") and top(box) <= here and (best is None or top(box) >= best[0]):
            best = (top(box), words)
    return " ".join(best[1].split())[:120] if best else ""


def _block(tablix, names: dict, columns: list) -> dict:
    """One table: which columns, in which order, under which headings, and whether it is a cross-table."""
    notes, picked, used = [], [], set()
    known = {c["name"]: c for c in columns}

    def add(field: str, agg: str = "none", label: str = "") -> str | None:
        real = names.get(field.lower())
        if real is None:
            notes.append(f"La colonne « {label or field} » vient d’un champ calculé et n’est pas reprise.")
            return None
        if real in used:
            return real
        if agg != "none" and agg not in known[real]["aggs"]:
            notes.append(f"« {label or field} » : le calcul {agg} n’est pas possible sur ce type.")
            agg = "none"
        used.add(real)
        picked.append({"name": real, "agg": agg, "label": label or real})
        return real

    rows = [[_cell_value(c) for c in _kids(_kid(r, "TablixCells"), "TablixCell")]
            for r in _kids(_kid(tablix, "TablixBody", "TablixRows"), "TablixRow")]
    corner = [_cell_value(c) for r in _all(tablix, "TablixCornerRow")[-1:] for c in _kids(r, "TablixCornerCell")]
    row_fields, _ = _groups(_kid(tablix, "TablixRowHierarchy"))
    col_fields, _ = _groups(_kid(tablix, "TablixColumnHierarchy"))

    # The line that holds the data is the one showing the most fields as they are; a table made only of
    # subtotals has none, and then the line with the most calculations is the data.
    def score(cells):
        return (sum(bool(PLAIN.fullmatch(c)) for c in cells), sum(bool(FIELD.search(c)) for c in cells))
    data = max(range(len(rows)), key=lambda i: score(rows[i])) if rows else None
    body = rows[data] if data is not None else []

    def heading(i: int) -> str:
        for r in range((data or 0) - 1, -1, -1):
            if i < len(rows[r]) and rows[r][i] and not rows[r][i].startswith("="):
                return " ".join(rows[r][i].split())[:120]
        return ""

    detail = any(_kid(m, "Group") is not None and _kid(m, "Group", "GroupExpressions") is None
                 for m in _all(_kid(tablix, "TablixRowHierarchy"), "TablixMember"))
    for i, f in enumerate(row_fields):
        words = corner[i] if i < len(corner) and not corner[i].startswith("=") else ""
        add(f, label=" ".join(words.split())[:120])
    pivot_rows = [p["name"] for p in picked]
    pivot_col = [r for r in (add(f) for f in col_fields) if r]

    values = []
    for i, cell in enumerate(body):
        if not cell or not cell.startswith("="):
            continue
        label, plain, agg = heading(i), PLAIN.fullmatch(cell), AGG.fullmatch(cell)
        found = list(dict.fromkeys(f.lower() for f in FIELD.findall(cell)))
        if plain:
            got = add(plain.group(1), label=label)
        elif agg:
            got = add(agg.group(2), "none" if detail and not col_fields else AGGS[agg.group(1).lower()], label)
        elif len(found) == 1:
            got = add(found[0], label=label)
            notes.append(f"« {label or found[0]} » : la valeur est affichée sans la formule d’origine.")
        else:
            got = None
            notes.append(f"La colonne calculée « {label or 'sans titre'} » n’est pas reprise.")
        if got and got not in pivot_rows and got not in pivot_col:
            values.append(got)

    if not picked:
        picked = [{"name": c["name"], "agg": "none", "label": c["name"]} for c in columns]
        notes.append("Aucune colonne n’a pu être lue dans le tableau : toutes celles de la requête sont affichées.")
        pivot_col = []
    if any(_kid(e, "FilterExpression") is not None for e in _all(tablix, "Filter")):
        notes.append("Le filtre posé sur ce tableau n’est pas repris : plus de lignes peuvent s’afficher.")

    pivot = None
    if pivot_col and values:
        pivot = {"rows": [r for r in pivot_rows if r not in pivot_col], "cols": pivot_col, "values": values}
    return {"columns": picked, "pivot": pivot, "notes": notes}


def parse(data: bytes, path: str) -> dict:
    """Everything one file says. `path` is where it sat, folders included: it is the report's identity,
    so the same file imported again replaces the same report."""
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise Refused("Ce fichier contient une déclaration XML qu’un rapport n’a pas à contenir.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise Refused(f"Ce fichier n’est pas un XML lisible ({exc}).") from None
    if _tag(root) != "Report":
        raise Refused("Ce fichier n’est pas un rapport RDL.")

    parts = [p.strip() for p in path.replace("\\", "/").split("/") if p.strip()]
    name = re.sub(r"\.rdl$", "", parts[-1] if parts else "Rapport", flags=re.I)
    parents = {child: parent for parent in root.iter() for child in parent}

    where = {s.get("Name"): source_key(_text(s, "DataSourceReference"),
                                       _text(s, "ConnectionProperties", "ConnectString"))
             for s in _all(root, "DataSource")}
    datasets = {}
    for d in _all(root, "DataSet"):
        if not d.get("Name"):
            continue
        sql = next(((c.text or "") for c in _all(d, "CommandText")), "")
        cols, names = _view_columns(d)
        problem = None
        if _all(d, "QueryParameter"):
            problem = "La requête attend un paramètre saisi par le lecteur. Ce cas n’est pas encore repris."
        elif sql.lstrip().startswith("="):
            sql = _literal_sql(sql) or ""
            if not sql:
                problem = "La requête est construite par une formule du rapport. Elle est à réécrire."
        elif _text(d, "Query", "CommandType") not in ("", "Text"):
            problem = "La requête appelle une procédure stockée. Ce cas n’est pas repris."
        if not problem and not cols:
            problem = "Le rapport ne déclare aucune colonne pour cette requête."
        datasets[d.get("Name")] = {
            "sql": tidy(sql), "columns": cols, "names": names, "problem": problem,
            "source": where.get(_text(d, "Query", "DataSourceName"), "?"),
            "notes": (["Le filtre posé sur ces données n’est pas repris : plus de lignes peuvent s’afficher."]
                      if any(_kid(x, "FilterExpression") is not None for x in _all(d, "Filter")) else [])}

    blocks, shown = [], set()
    for t in _all(root, "Tablix"):
        ds = _text(t, "DataSetName") or (next(iter(datasets)) if len(datasets) == 1 else "")
        d = datasets.get(ds)
        if d is None:
            continue
        shown.add(ds)
        block = _block(t, d["names"], d["columns"]) if d["columns"] else {"columns": [], "pivot": None, "notes": []}
        page = _text(t, "PageName")
        block["title"] = (_title_above(t, parents) or ("" if page.startswith("=") else page))
        block["dataset"] = ds
        blocks.append(block)

    charts = _all(root, "Chart")
    for c in charts:                    # a chart nobody tabulated: its figures at least come across
        ds = _text(c, "DataSetName")
        if ds in datasets and ds not in shown:
            shown.add(ds)
            blocks.append({"columns": [{"name": x["name"], "agg": "none", "label": x["name"]}
                                       for x in datasets[ds]["columns"]],
                           "pivot": None, "title": "", "dataset": ds,
                           "notes": ["Le graphique d’origine est remplacé par ses données."]})
    given: dict[str, int] = {}
    for n, b in enumerate(blocks, 1):
        d = datasets[b["dataset"]]
        base = b["title"] or f"Tableau {n}"
        given[base] = given.get(base, 0) + 1       # one heading over three tables: three names to tell apart
        b["title"] = base if given[base] == 1 else f"{base} ({given[base]})"
        b["notes"] = list(dict.fromkeys(b["notes"] + d["notes"]))
        b["problem"] = d["problem"]
    notes = []
    if charts:
        notes.append(f"{len(charts)} graphique(s) non repris.")
    return {"name": name, "folder": "/".join(parts[:-1]), "path": "/".join(parts), "blocks": blocks,
            "datasets": datasets, "notes": notes,
            "slug": "rdl" + hashlib.sha256("/".join(parts).encode()).hexdigest()[:14],
            "sha": hashlib.sha256(data).hexdigest()}


def view_id(database_id: int, sql: str) -> str:
    """The same SQL on the same connection is the same view, whichever report brought it."""
    return f"rdl.q_{hashlib.sha256(f'{database_id}|{sql.strip()}'.encode()).hexdigest()[:16]}"


def status_of(blocks: list, notes: list) -> str:
    ok = [b for b in blocks if not b.get("problem")]
    if not ok:
        return "blocked"
    return "warn" if len(ok) < len(blocks) or notes or any(b.get("notes") for b in blocks) else "ok"
