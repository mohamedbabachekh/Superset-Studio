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
from .calc import worked
from .params import MARK, _scan
from .rdl_formula import _LINES, _TOKEN, Unsaid, functions, translate

FIELD = re.compile(r"Fields!(\w+)\.Value", re.I)
PLAIN = re.compile(r"\s*=\s*Fields!(\w+)\.Value\s*", re.I)
AGG = re.compile(r"\s*=\s*(Sum|Avg|Min|Max|Count|CountDistinct|First|Last)\(\s*Fields!(\w+)\.Value\s*\)\s*", re.I)
AGGS = {"sum": "sum", "avg": "avg", "min": "min", "max": "max", "count": "count",
        "countdistinct": "count_distinct", "first": "none", "last": "none"}
NUMBER = re.compile(r"Double|Decimal|Int\d|Single|Byte", re.I)
BLOCK_LIMIT = 10000
VERSION = 7       # raised when the reading changes, so files already imported are read again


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


def _asked(source: str, scope: dict) -> str:
    """An expression that reads parameters and no field, as a formula."""
    return translate(source, {}, {}, scope, True).text


def _spelled_out(sql: str, scope: dict) -> str:
    """`="select … where d = '" & Format(Parameters!J.Value, "yyyyMMdd") & "'"`: the words of the query, with a
    marker (see params.py) where the report inserts a value."""
    body, at, deep, start, pieces = sql.strip()[1:], 0, 0, 0, []
    while at < len(body):
        m = _TOKEN.match(body, at)
        if not m:
            if not body[at:].strip():
                break
            raise Unsaid(f"signe non reconnu « {body[at:at + 12].strip()} »")
        op = m.group("op")
        if op in ("(", ")"):
            deep += 1 if op == "(" else -1
        elif op in ("&", "+") and not deep:
            pieces.append(body[start:at])
            start = m.end()
        at = m.end()
    pieces.append(body[start:])
    out = []
    for piece in (p.strip() for p in pieces):
        if re.fullmatch(r'"(?:[^"]|"")*"', piece, re.S):
            out.append(piece[1:-1].replace('""', '"'))
        elif piece.lower() in _LINES:
            out.append("\n")
        elif piece:
            several = re.fullmatch(r"\(*Code\.(\w+)\(\s*Parameters!(\w+)\.Value\s*\)\)*", piece, re.I)
            code = " ".join(scope["code"].get(several[1].lower(), ([], []))[1]) if several else ""
            if "For Each" in code and "Join(\"','\"" in code:      # it writes a','b','c between the quotes of the query
                piece = f"Parameters!{several[2]}.Value"
            out.append("{{ " + _asked(piece, scope) + " }}")
    whole = "".join(out)
    for m in _scan("hive").finditer(whole):
        name = re.fullmatch(r'\{\{ PARAMETRE\("(\w+)"\) \}\}', m[0])
        if name and scope["kinds"].get(name[1]) == "text":
            raise Unsaid(f"le texte saisi pour « {name[1]} » devient un morceau de la requête")
    return whole


_BLANK = re.compile(r"(?:\s|--[^\n]*(?:\n|\Z)|/\*.*?\*/)+", re.S)
_DECLARE = re.compile(r"DECLARE\s+@(\w+)\s+(?:AS\s+)?(\w+(?:\s*\(\s*\w+(?:\s*,\s*\d+)?\s*\))?)\s*=", re.I)
#: the day of the week counted from Monday whatever the server's first day is: the setting makes no difference to it
_MONDAY = re.compile(r"\(\s*DATEPART\s*\(\s*(?:WEEKDAY|DW)\s*,\s*(?:GETDATE\s*\(\s*\)|[@\w.]+)\s*\)\s*\+\s*@@DATEFIRST\s*-\s*\d\s*\)\s*%\s*7", re.I)


def _one_select(sql: str) -> str:
    """A SQL Server query that sets a few values first, as the one SELECT it amounts to: each `DECLARE @x date = …`
    is written where @x is read. Anything else in front is left alone, and the usual check refuses it."""
    at, given, whole = 0, [], sql
    while True:
        blank = _BLANK.match(sql, at)
        at = blank.end() if blank else at
        if sql[at:at + 1] == ";":
            at += 1
            continue
        first = re.compile(r"SET\s+DATEFIRST\s+[1-7]\b", re.I).match(sql, at)
        if first:
            plain = _MONDAY.sub("", _BLANK.sub(" ", sql[first.end():]))
            if re.search(r"@@DATEFIRST|\b(?:DATEPART|DATENAME)\s*\(\s*(?:WEEKDAY|DW|WEEK|WK|WW)\b", plain, re.I):
                return whole
            at = first.end()
            continue
        said = _DECLARE.match(sql, at)
        if not said:
            break
        deep, end = 0, said.end()
        for m in re.compile(r"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|[(),;]|\b(?:DECLARE|WITH|SELECT|SET)\b", re.S | re.I).finditer(sql, said.end()):
            end = m.start()
            if m[0] in "()":
                deep += 1 if m[0] == "(" else -1
            elif not deep and m[0] == ",":                 # several in one DECLARE
                return whole
            elif not deep and m[0][:2] not in ("--", "/*") and m[0][0] != "'":
                break
        else:
            return whole
        value = _BLANK.sub(" ", sql[said.end():end]).strip()
        for name, text in given:
            value = _put(value, name, text)
        given.append((said[1], f"CAST({value} AS {said[2]})"))
        at = end
    rest = sql[at:]
    for name, text in given:
        rest = _put(rest, name, text)
    return rest if given or ";" in _BLANK.sub(" ", sql[:at]) else whole


def _put(sql: str, name: str, text: str) -> str:
    """`@name` replaced, except inside words and comments."""
    return re.sub(rf"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'|(?<!@)@{name}\b", lambda m: text if m[0][0] == "@" else m[0], sql, flags=re.S | re.I)


_ORACLE = {"DD": "dd", "MM": "MM", "YYYY": "yyyy", "YY": "yy", "HH24": "HH", "MI": "mm", "SS": "ss"}


def _bound(sql: str, wanted: list, scope: dict) -> str:
    """The query with a marker where it waits for a value: `:JOUR`, `@Year`, or `?` in their order."""
    marks = {}
    for name, value in wanted:
        words = value if value.startswith("=") else '="' + value.replace('"', '""') + '"'
        marks[name.lstrip(":@").lower()] = "{{ " + _asked(words, scope) + " }}"
    order, turn = list(marks.values()) if len(marks) == len(wanted) else [], [0]

    def one(m):
        if m[0] == "?":
            turn[0] += 1
            return order[(turn[0] - 1) % len(order)] if order else "?"
        return marks.get(m[1].lower(), m[0])

    def plain(text):
        return re.sub(r"(?<![:@\w])[:@](\w+)|\?", one, text)
    out, at = [], 0
    for m in _scan("").finditer(sql):
        out += [plain(sql[at:m.start()]), m[0]]
        at = m.end()
    sql = "".join(out) + plain(sql[at:])

    def dated(m):                                          # TO_DATE wants the words of a date, not a date
        name, how = m[2], m[4]
        if scope["kinds"].get(name) != "date":
            scope["hints"].setdefault(name, how)
            return m[0]
        said = re.sub("YYYY|YY|DD|MM|HH24|MI|SS", lambda k: _ORACLE[k[0]], how.upper())
        return f'{m[1]}{{{{ TEXTE(PARAMETRE("{name}"); "{said}") }}}}{m[3]}'
    return re.sub(r"""(TO_DATE\(\s*)\{\{ PARAMETRE\("(\w+)"\) \}\}(\s*,\s*'([^']+)')""", dated, sql, flags=re.I)


_KINDS_ASKED = {"datetime": "date", "integer": "number", "float": "number", "boolean": "bool"}


def _params_of(root) -> tuple[list, dict]:
    """What the report asks its reader, before anything reads it, and the scope its formulas are read in."""
    scope = {"dataset": "", "datasets": set(), "others": {}, "params": {}, "kinds": {}, "hints": {},
             "code": functions(next((_text(e) for e in _kids(root, "Code")), ""))}
    found = [p for p in _all(root, "ReportParameter") if re.fullmatch(r"\w+", p.get("Name") or "")]
    for p in found:
        scope["params"][p.get("Name").lower()] = p.get("Name")
        scope["kinds"][p.get("Name")] = _KINDS_ASKED.get(_text(p, "DataType").lower(), "text")
    return found, scope


def _param(p, scope: dict, datasets: dict) -> tuple[dict, list]:
    """One question of the report, and what could not be carried over from it."""
    name, notes = p.get("Name"), []
    kind = scope["kinds"][name]
    out = {"name": name, "label": " ".join(_text(p, "Prompt").split()).rstrip(" :") or name, "type": kind}

    def yes(what):
        return _text(p, what).lower() == "true"
    if yes("MultiValue"):
        out["multi"] = True
    if yes("Nullable") or yes("AllowBlank"):
        out["optional"] = True
    if yes("Hidden") or not _text(p, "Prompt"):
        out["hidden"] = True
    if scope["hints"].get(name):
        out["hint"] = scope["hints"][name]

    def said(words):
        if words.startswith("="):
            return _asked(words, scope)
        return words if kind == "number" and re.fullmatch(r"-?\d+(\.\d+)?", words) else '"' + words.replace('"', "") + '"'

    def asked_of(e):
        there = _kid(e, "DataSetReference")
        if there is None:
            return None
        d = datasets.get(_text(there, "DataSetName"))
        value, label = (d["names"].get(_text(there, k).lower()) if d else None for k in ("ValueField", "LabelField"))
        if not value or d["problem"]:
            raise Unsaid("la requête qui les donne n’est pas reprise")
        return {"dataset": _text(there, "DataSetName"), "value": value} | ({"label": label} if label and label != value else {})
    try:
        valid = _kid(p, "ValidValues")
        found = asked_of(valid)
        listed = [(_text(v, "Value"), _text(v, "Label")) for v in _all(valid, "ParameterValue")]
        if found:
            out["options"] = found
        elif listed and not any(v.startswith("=") for pair in listed for v in pair):
            out["options"] = [{"value": v, "label": label or v} for v, label in listed]
        elif listed:
            raise Unsaid("ils sont écrits par une formule")
    except Unsaid as why:
        notes.append(f"Les choix de « {out['label']} » ne sont pas repris : {why}. La valeur se saisit.")
    try:
        first = _kid(p, "DefaultValue")
        found = asked_of(first)
        values = [(v.text or "").strip() for v in _all(_kid(first, "Values"), "Value")]
        values = [v for v in values if v]
        if found:
            out["default"] = found
        elif values:
            out["default"] = [said(v) for v in values]
    except Unsaid as why:
        notes.append(f"La valeur proposée pour « {out['label']} » n’est pas reprise : {why}.")
        out.pop("hidden", None)                            # nobody else can give it
    if out.get("hidden") and not out.get("default") and not out.get("optional"):
        out.pop("hidden")
    return out, notes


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


def _one_where(sql: str) -> str:
    """`WHERE WHERE x = 1`: a slip of the pen no database runs, and with one meaning only."""
    kept = _scan("hive").sub(lambda m: re.sub(r"\S", "\0", m[0]), sql)            # words in quotes and comments are not looked at
    for m in reversed(list(re.finditer(r"\bWHERE(\s+WHERE)\b", kept, re.I))):
        sql = sql[:m.start(1)] + sql[m.end(1):]
    return sql


def tidy(sql: str) -> str:
    """The query without what follows it. `… ; -- old filter` is one statement to a parser, and a syntax
    error once wrapped in parentheses, which is how every definition runs. Only whole comment lines and
    semicolons at the very end go; a comment inside the query is left where it is."""
    while True:
        cut = re.sub(r"(?:;\s*--[^\n]*|;|\n[ \t]*--[^\n]*|;\s*/\*(?:(?!\*/).)*\*/)\s*\Z", "", sql.rstrip(), flags=re.S)
        if cut == sql.rstrip():
            return cut.strip()
        sql = cut


def _made(value: str) -> str:
    """A field the report writes itself: a formula, or, without its `=`, the same words on every line."""
    return value if value.startswith("=") else '="' + value.replace('"', '""') + '"'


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


def _above(e, parents: dict):
    while (e := parents.get(e)) is not None:
        yield e


def _title_above(item, parents: dict) -> str:
    """The words the author put over this table: the nearest text box above it, on the same surface. One that
    sits right over the table wins over one that is off to the side."""
    here, left = _length(_text(item, "Top")), _length(_text(item, "Left"))
    right, best = left + (_length(_text(item, "Width")) or 1), None
    for box in _kids(parents.get(item), "Textbox"):
        words, top, at = _cell_value(box), _length(_text(box, "Top")), _length(_text(box, "Left"))
        if words and not words.startswith("=") and top <= here + .05:
            over = at < right and at + _length(_text(box, "Width")) > left
            if best is None or (over, top) >= best[0]:
                best = ((over, top), words)
    return " ".join(best[1].split())[:120] if best else ""


def _format(cell) -> dict:
    """How the figures of a cell are written: `N2` and `#,0.00` are two decimals, `0.00%` a percentage."""
    code = next((_text(s, "Format") for s in _all(cell, "Style") if _text(s, "Format")), "")
    named = re.fullmatch(r"([NnFfPpCc])(\d*)", code)
    if named:
        return {"dec": min(int(named[2] or 2), 4)} | ({"pct": True} if named[1] in "Pp" else {})
    first = code.split(";")[0]
    if code.startswith("=") or not re.search(r"[0#]", first):
        return {}
    after = re.search(r"\.([0#]+)", first)
    return {"dec": min(len(after[1]) if after else 0, 4)} | ({"pct": True} if re.search(r"%(?!')", first) and "'" not in first else {})


def _leaves(hierarchy) -> list[list]:
    """For each line (or column) of the body, the members it sits under, from the outside in."""
    out = []

    def walk(member, above):
        inner = _kids(_kid(member, "TablixMembers"), "TablixMember")
        for m in inner:
            walk(m, above + [member])
        if not inner:
            out.append(above + [member])

    for member in _kids(_kid(hierarchy, "TablixMembers"), "TablixMember"):
        walk(member, [])
    return out


def _group_of(member, what: str = "TablixMember") -> tuple[bool, list]:
    """(whether this member repeats, the expressions it repeats on). It repeats on nothing for detail lines."""
    group = _kid(member, "Group")
    return group is not None, [(g.text or "").strip() for g in _all(_kid(group, "GroupExpressions"), "GroupExpression")]


def _sorts_of(e) -> list[tuple]:
    return [(_text(s, "Value"), "desc" if _text(s, "Direction") == "Descending" else "asc")
            for s in _all(_kid(e, "SortExpressions"), "SortExpression") if _text(s, "Value")]


def _filters_of(e) -> list[tuple]:
    return [(_text(f, "FilterExpression"), _text(f, "Operator"), [(v.text or "").strip() for v in _all(f, "FilterValue")])
            for f in _all(_kid(e, "Filters"), "Filter")]


_OPS = {"Equal": "=", "NotEqual": "!=", "GreaterThan": ">", "GreaterThanOrEqual": ">=", "LessThan": "<",
        "LessThanOrEqual": "<=", "In": "in", "Between": "between"}
_SAME_AS = re.compile(r"\s*=\s*IIF\(\s*Fields!(\w+)\.Value\s*=\s*Fields!(\w+)\.Value\s*,\s*1\s*,\s*0\s*\)\s*", re.I)


def _rules(box) -> list[tuple]:
    """The colour rules of a cell: `fill` for its background, `ink` for its text. A fixed colour is not one."""
    found = []
    for style in _all(box, "Style"):
        for tag, what in (("BackgroundColor", "fill"), ("Color", "ink")):
            source = _text(style, tag)
            if source.startswith("="):
                found.append((what, source, style))
    return found


def _stripe(source: str) -> bool:
    """One line in two, whatever the data: the table has its own way of telling lines apart."""
    if re.fullmatch(r'=\s*IIf\([^,?]*\bMod\s+2\)?\s*(=|<>)\s*[01]\s*,\s*"[^"]*"\s*,\s*"[^"]*"\s*\)\s*', source, re.I):
        return True
    return not FIELD.search(source) and bool(re.search(r"\b(RowNumber|RunningValue)\s*\(", source, re.I))


class _Maker:
    """The columns of one table, gathered as its cells, filters and sorts are read."""

    def __init__(self, dataset: dict, scope: dict):
        self.names, self.made, self.scope = dataset["names"], dataset["made"], dict(scope, bring=self.bring)
        self.known = {c["name"]: c for c in dataset["columns"]}
        self.columns, self.notes, self.filters, self.sort = [], [], [], []
        self.row, self.keys, self.local = True, [], False
        self.read = []                     # the colour rules dealt with, carried or said not to be
        self.boxes = []                    # the cells of the original, and the column each one became
        self.taken = {c["name"].casefold() for c in dataset["columns"]} | set(dataset["made"])

    def get(self, name: str) -> dict | None:
        return next((c for c in self.columns if c["name"] == name), None)

    def hide(self, real: str) -> str:
        """A column something reads: there, and not shown unless a cell shows it too."""
        if not self.get(real):
            self.columns.append({"name": real, "agg": "none", "label": real, "hidden": True})
        return real

    def show(self, column: dict, **look) -> str:
        """Put a column where the cell is. One that was only being read becomes visible, here."""
        there = self.get(column["name"])
        if there is None:
            self.columns.append(column | look)
        elif there.get("hidden"):
            self.columns.remove(there)
            self.columns.append({k: v for k, v in there.items() if k != "hidden"} | column | look)
        return column["name"]

    def bring(self, spec: dict, refs: list) -> str:
        """A value found in another query of the report, as a column of its own that nobody sees."""
        same = next((c for c in self.columns if c.get("lookup") == spec), None)
        if same:
            return same["name"]
        for real in refs:
            self.hide(real)
        name = self.free(f"Recherche {spec['dataset']}")
        self.columns.append({"name": name, "agg": "none", "label": name, "lookup": spec, "hidden": True})
        return name

    def heading(self, member, key: str) -> str:
        """What a chart writes for one of its groups: its label when that says something else than the key."""
        source, on = _text(member, "Label"), [g.strip().lower() for g in _group_of(member)[1]]
        if len(on) != 1 or not source.startswith("=") or not FIELD.search(source) or source.strip().lower() == on[0]:
            return key
        words, held = self.get(key)["label"], self.local
        got = self.cell(source, words, False)
        if not got:
            return key
        try:                       # worked out from the key alone, it changes nothing to what the database groups
            read = translate(source, self.names, self.made, self.scope, False, self.keys)
            self.local = self.local if read.over or not set(read.refs) <= set(self.keys) else held
        except Unsaid:
            pass
        return got

    def free(self, words: str) -> str:
        base = " ".join(re.sub(r"[\[\]]", " ", words).split())[:70] or "Calcul"
        name, n = base, 2
        while name.casefold() in self.taken:
            name, n = f"{base} {n}", n + 1
        self.taken.add(name.casefold())
        return name

    def formula(self, source: str, label: str, row: bool, hidden: bool = False, again: bool = False, **look) -> str:
        """A column worked out from the others. The same expression twice is the same column."""
        said = translate(source, self.names, self.made, self.scope, row, self.keys)
        return self.add_formula(said, label, hidden, again, **look)

    def add_formula(self, said, label: str, hidden: bool, again: bool, **look) -> str:
        same = None if again else next((c for c in self.columns if c.get("formula") == said.text and bool(c.get("hidden")) == hidden), None)
        if same:
            return same["name"]
        for real in said.refs:
            self.hide(real)
        column = {"name": self.free(label or _named_after(said)), "agg": "none", "label": label or "", "formula": said.text}
        column["label"] = label or column["name"]
        self.columns.append(column | ({"zero": True} if said.zero else {}) | ({"hidden": True} if hidden else {}) | look)
        self.tout |= said.tout
        return column["name"]

    tout = False

    def cell(self, source: str, label: str, row: bool, **look) -> str | None:
        """The column that shows what a cell shows, or None with a note saying why it is not there."""
        plain, agg = PLAIN.fullmatch(source), AGG.fullmatch(source)
        real = self.names.get((plain or agg).group(1 if plain else 2).lower()) if plain or agg else None
        if real and plain:
            there = self.get(real)
            if there and there["agg"] != "none":
                return self.formula(source, label or real, row, **look)
            if not row and real not in self.keys:
                self.local = True                                         # the first value of the group
            return self.show({"name": real, "agg": "none", "label": label or real}, **look)
        if real and agg:
            how = AGGS[agg.group(1).lower()]
            if row:                                                      # a sum over one line is that line
                if not (there := self.get(real)) or there["agg"] == "none":
                    if how != "count" and how != "count_distinct":
                        return self.show({"name": real, "agg": "none", "label": label or real}, **look)
            elif how != "none" and how in self.known[real]["aggs"] and (
                    self.get(real) is None or self.get(real).get("hidden") or self.get(real)["agg"] == how) and real not in self.keys:
                return self.show({"name": real, "agg": how, "label": label or real}, **look)
        try:
            name = self.formula(source, label, row, **look)
        except Unsaid as why:
            self.notes.append(f"« {label or _words_of(source) or 'sans titre'} » n’est pas repris : {why}.")
            return None
        self.local |= not row
        return name

    def group_filter(self, member, what: str, plain: bool) -> None:
        """The filters of one group. On its own key, a group is kept or dropped exactly as its lines are;
        on anything else, SSRS judges the group as a whole."""
        keys = [g.strip().lower() for g in _group_of(member)[1]]
        over = [k for g in _group_of(member)[1] if g and (k := self.key(g))]
        for expression, operator, wanted in _filters_of(_kid(member, "Group")):
            if (plain and expression.strip().lower() in keys) or not keys:
                self.filter(expression, operator, wanted, what)
                continue
            at, row, held = len(self.filters), self.row, self.keys
            self.row, self.keys, self.whole = False, over, True
            self.filter(expression, operator, wanted, what)
            self.row, self.keys, self.whole = row, held, False
            for f in self.filters[at:]:
                f["over"] = over
                self.local = True

    whole = False              # reading a filter that judges a group, not a line
    first = False              # reading a filter of the query itself: it comes before everything else

    def filter(self, expression: str, operator: str, values: list, what: str = "Le filtre de ce tableau") -> None:
        """One SSRS filter: asked of the database when it is a plain comparison, worked out here otherwise."""
        try:
            self._filter(expression, operator, values)
        except Unsaid as why:
            self.notes.append(f"{what} n’est pas repris : {why}. Plus de lignes peuvent s’afficher.")

    def _filter(self, expression: str, operator: str, values: list) -> None:
        plain = PLAIN.fullmatch(expression)
        real = self.names.get(plain.group(1).lower()) if plain else None
        joined = " ".join(values)
        if real and operator in _OPS and not FIELD.search(joined) and (
                re.search(r"\bParameters!", joined, re.I) or (self.first and any(v.startswith("=") for v in values))):
            if self.whole:
                self.hide(real)
            said = [{"formula": _asked(v if v.startswith("=") else f'="{v}"', self.scope)} for v in values]
            self.filters.append({"name": real, "op": _OPS[operator], "value": said if len(said) > 1 else said[0]})
            return
        given = []
        for v in values:
            quoted = re.fullmatch(r'\s*=\s*(?:"([^"]*)"|(-?\d+(?:\.\d+)?))\s*', v)
            given.append((quoted[1] if quoted[1] is not None else quoted[2]) if quoted else v)
        plain, same = PLAIN.fullmatch(expression), _SAME_AS.fullmatch(expression)
        real = self.names.get(plain.group(1).lower()) if plain else None
        worked = any(v.startswith("=") for v in given)
        if operator in ("TopN", "BottomN"):
            if worked or not given[0].isdigit():
                raise Unsaid("le nombre de lignes gardées est une formule")
            name = self.hide(real) if real else self.formula(expression, "Classement", not self.whole, hidden=True)
            self.local |= not self.row
            self.filters.append({"name": name, "op": "top" if operator == "TopN" else "bottom", "value": int(given[0])})
            return
        if same and operator == "Equal" and given == ["1"] and not self.whole:
            a, b = (self.names.get(same.group(i).lower()) for i in (1, 2))
            if a and b:
                self.filters.append({"name": a, "op": "=", "value": {"column": b}})
                return
        like = operator == "Like" and not worked and re.fullmatch(r"(\*?)([^*?#\[\]]*)(\*?)", given[0])
        op = _OPS.get(operator) or ("~" if like and like[1] else "^" if like and like[3] else "=" if like else None)
        if op is None:
            raise Unsaid(f"l’opérateur {operator} n’a pas d’équivalent")
        if like:
            given = [like[2]]
        if real and not worked:
            if self.whole:
                self.hide(real)
            if given == [""] and op in ("=", "!="):
                self.filters.append({"name": real, "op": "null" if op == "=" else "notnull", "value": None})
            else:
                self.filters.append({"name": real, "op": op, "value": given if op in ("in", "between") else given[0]})
            return
        if worked:
            if op not in ("=", "!=", "<", "<=", ">", ">="):
                raise Unsaid("ses valeurs sont des formules")
            sign = "<>" if op == "!=" else op
            name = self.formula(f"=({expression.strip().lstrip('=')}) {sign} ({given[0].lstrip('=')})", "Filtre", not self.whole, hidden=True)
            self.filters.append({"name": name, "op": "=", "value": "Oui"})
        else:
            name = self.formula(expression, "Filtre", not self.whole, hidden=True)
            self.filters.append({"name": name, "op": op, "value": given if op in ("in", "between") else given[0]})
        self.local |= not self.row

    def order(self, source: str, way: str, row: bool = True) -> None:
        plain = PLAIN.fullmatch(source)
        real = self.names.get(plain.group(1).lower()) if plain else None
        try:
            if real:
                there = self.get(real)
                if there and there["agg"] != "none":
                    return
                name = self.hide(real)
                self.local |= not self.row and real not in self.keys
            else:
                name = self.formula(source, "Tri", row and not re.search(r"\b(sum|avg|count|min|max)\s*\(", source, re.I), hidden=True)
                self.local |= not self.row
        except Unsaid as why:
            self.notes.append(f"L’ordre des lignes n’est pas repris en entier : {why}.")
            return
        if all(s["name"] != name for s in self.sort):
            self.sort.append({"name": name, "dir": way})

    def key(self, expression: str) -> str | None:
        if not expression.strip("= "):                     # a group on nothing: one group, the whole table
            return None
        plain = PLAIN.fullmatch(expression)
        real = self.names.get(plain.group(1).lower()) if plain else None
        if real:
            name = self.hide(real)
        else:
            try:
                name = self.formula(expression, "Groupe", True, hidden=True)
            except Unsaid as why:
                self.notes.append(f"Un regroupement n’est pas repris : {why}.")
                return None
            self.local = True
        if name not in self.keys:
            self.keys.append(name)
        return name

    def colour(self, pivot: dict | None) -> None:
        """The colour rules, once the table is settled. They say what they read; `calc.Table` fetches it beside
        the figures, so a colour adds no column here and never changes how a table is asked or grouped."""
        ours = not self.row and not self.local
        for box, name in self.boxes:
            column = self.get(name)
            for what, source, style in _rules(box):
                if column is None or _stripe(source):
                    continue
                self.read.append((what, style))
                try:
                    said = translate(source, self.names, self.made, self.scope, self.row, self.keys)
                    looked = [r for r in said.refs if (self.get(r) or {}).get("lookup")]
                    if ours and (said.tout or looked):
                        raise Unsaid("elle lit plus que les lignes de son groupe")
                    if ours and pivot and pivot["cols"] and name in pivot["rows"] and set(said.refs) - set(pivot["rows"]):
                        raise Unsaid("elle lit toute la ligne d’un tableau croisé")
                    if column.get(what, said.text) != said.text:
                        raise Unsaid("deux cellules de l’original la colorent autrement")
                except Unsaid as why:
                    self.notes.append(f"La couleur de « {column['label']} » n’est pas reprise : {why}.")
                    continue
                column[what] = said.text

    def done(self, pivot: dict | None) -> dict:
        """The block. A table the database can group by itself stays one; the others group their own lines."""
        if self.tout:              # a figure of the whole query reads the lines the filters leave out
            for at, f in enumerate(self.filters):
                if f.get("over") or f["op"] in ("top", "bottom") or worked(self.get(f["name"]) or {}):
                    continue
                name, value = self.hide(f["name"]), f["value"]
                other = f"[{self.hide(value['column'])}]" if isinstance(value, dict) and "column" in value else None
                self.columns.append({"name": (made := self.free("Filtre")), "agg": "none", "label": made, "hidden": True,
                                     "formula": f"[{name}] = {other}" if other else f"SIVIDE([{name}]; RIEN)"})
                self.filters[at] = {"name": made, "op": "=" if other else f["op"], "value": "Oui" if other else value}
        if not self.row and any(c.get("total") or c.get("head") for c in self.columns):
            self.local = True                      # they read the lines themselves, not the sums of the groups
        self.colour(pivot)
        block = {"columns": self.columns, "pivot": pivot, "filters": self.filters, "sort": self.sort, "notes": self.notes}
        if not self.row and self.local:
            block["group"] = self.keys
        elif not self.row:                # nothing hidden may split the lines the database groups
            block["columns"] = [c for c in self.columns if not c.get("hidden") or c["name"] in self.keys]
            names = {c["name"] for c in block["columns"]}
            block["sort"] = [s for s in self.sort if s["name"] in names]
        return block


def _total(make: _Maker, i: int, said: list, rows: list, placed: dict) -> bool:
    """The « Total » line under a table: what each of its cells adds up, on the column above it."""
    found = {}
    for n, source in enumerate(said[i]):
        if source.startswith("=") and FIELD.search(source):
            try:
                read = translate(source, make.names, make.made, make.scope, False, ())
            except Unsaid:
                return False
            if n not in placed:
                return False
            for real in read.refs:
                make.hide(real)
            found[placed[n]] = read.text
    for name, text in found.items():
        make.get(name)["total"] = text
    return True


def _words_of(source: str) -> str:
    """The words written in an expression, for a heading like `="S-1 " & First(…)`."""
    return " ".join(" ".join(w for w in re.findall(r'"([^"]*)"', source) if re.search(r"[^\W\d_]{2}|\w-\d", w) and "<" not in w).split())[:60] \
        if "&" in source and "(" in source else ""


def _named_after(said) -> str:
    """A heading for a cell whose author gave none."""
    what = said.refs[0].replace("_", " ").strip() if said.refs else ""
    if said.line:
        return "N°"
    if re.search(r'"D[ée]gradation"', said.text, re.I):
        return f"Tendance {what}"
    if re.search(r"\) ?/ ?", said.text) and " - " in said.text:
        figure = re.search(r"\((?:PREMIER\()?\[([^\]]+)\]\)? - ", said.text)
        return f"Évolution {figure[1].replace('_', ' ') if figure else what}"
    return what or "Calcul"


def _hidden(member) -> bool:
    """Hidden by its author, with nothing on the page to bring it back."""
    v = _kid(member, "Visibility")
    return _text(v, "Hidden").lower() == "true" and not _text(v, "ToggleItem") if v is not None else False


def _block(tablix, dataset: dict, scope: dict) -> dict:
    """One table: which columns, in which order, under which headings, and whether it is a cross-table."""
    make = _Maker(dataset, scope)
    rows = [_kids(_kid(r, "TablixCells"), "TablixCell") for r in _kids(_kid(tablix, "TablixBody", "TablixRows"), "TablixRow")]
    said = [[_cell_value(c) for c in r] for r in rows]
    corner = [_cell_value(c) for r in _all(tablix, "TablixCornerRow")[-1:] for c in _kids(r, "TablixCornerCell")]
    down, across = _leaves(_kid(tablix, "TablixRowHierarchy")), _leaves(_kid(tablix, "TablixColumnHierarchy"))
    down += [[]] * (len(rows) - len(down))

    # The line that holds the data is the one that repeats and shows the most fields as they are; a table made
    # only of subtotals has none, and then the line with the most calculations is the data.
    def score(i: int):
        cells = said[i]
        return (any(_group_of(m)[0] for m in down[i]) and any(c.startswith("=") for c in cells + [
                    _cell_value(_kid(m, "TablixHeader")) for m in down[i] if _kid(m, "TablixHeader") is not None]),
                sum(bool(PLAIN.fullmatch(c)) for c in cells), sum(bool(FIELD.search(c)) for c in cells))
    data = max(range(len(rows)), key=score) if rows else None
    path = down[data] if data is not None else []

    def heading(i: int) -> str:
        for r in range((data or 0) - 1, -1, -1):
            if i < len(said[r]) and said[r][i]:
                words = said[r][i] if not said[r][i].startswith("=") else _words_of(said[r][i])
                if words:
                    return " ".join(words.split())[:120]
        for m in reversed(across[i] if i < len(across) else []):
            words = _cell_value(_kid(m, "TablixHeader")) if _kid(m, "TablixHeader") is not None else ""
            words = _words_of(words) if words.startswith("=") else words
            if words:
                return " ".join(words.split())[:120]
        return ""

    def heading_figure(i: int) -> str:
        """The expression of a heading that says more than words, like `="S-1 " & First(Fields!Semaine.Value)`."""
        for r in range((data or 0) - 1, -1, -1):
            if i < len(said[r]) and said[r][i]:
                return said[r][i] if said[r][i].startswith("=") and FIELD.search(said[r][i]) else ""
        for m in reversed(across[i] if i < len(across) else []):
            words = _cell_value(_kid(m, "TablixHeader")) if _kid(m, "TablixHeader") is not None else ""
            if words:
                return words if words.startswith("=") and FIELD.search(words) and not _group_of(m)[0] else ""
        return ""

    repeats = [_group_of(m) for m in path]
    detail = any(on and not expressions for on, expressions in repeats)
    crossing = [m for leaf in across for m in leaf if _group_of(m)[0]]
    crossing = list(dict.fromkeys(crossing))
    make.row = detail and not crossing
    make.scope = dict(make.scope, group=next((_kid(m, "Group").get("Name") or "" for m in reversed(path) if _group_of(m)[0]), ""))

    row_keys = [k for on, expressions in repeats for e in expressions if not make.row and (k := make.key(e))]
    col_keys = [k for m in crossing for e in _group_of(m)[1] if (k := make.key(e))]

    # the columns down the side, one per heading cell, then the body
    sides, lead = [], 0
    for m in path:
        head = _kid(m, "TablixHeader")
        if head is None:
            continue
        source, words = _cell_value(head), corner[lead] if lead < len(corner) else ""
        lead += 1
        if source.startswith("=") and not _hidden(m):
            got = make.cell(source, " ".join(("" if words.startswith("=") else words).split())[:120], make.row, **_format(head))
            sides += [got] if got and got not in sides else []
            make.boxes += [(head, got)] if got else []
        elif not source and _group_of(m)[1] and (k := make.key(_group_of(m)[1][0])) and not make.row:
            sides += [make.show({"name": k, "agg": "none", "label": make.get(k)["label"]})] if k not in sides else []
    if not sides and crossing and row_keys:             # a cross-table without a heading column: its groups say which line is which
        sides = [make.show({k: v for k, v in make.get(n).items() if k != "hidden"}) for n in row_keys]

    first = list(sides)
    values, after, picked, seen_cross, placed, fixed = [], [], list(sides), False, {}, False
    for i, source in enumerate(said[data] if data is not None else []):
        leaf = across[i] if i < len(across) else []
        moving = any(_group_of(m)[0] for m in leaf)
        seen_cross |= moving
        if not source.startswith("="):
            continue
        if any(_hidden(m) for m in leaf):
            continue
        got = make.cell(source, heading(i), make.row, **_format(rows[data][i]))
        if got:
            placed[i] = got
        if got and crossing and got in (values if not moving else after + sides[len(first):]):
            try:                       # the same figure, once per heading and once for the whole line: two columns
                got = make.formula(source, heading(i), False, again=True, **_format(rows[data][i]))
            except Unsaid:
                got = None
        if got:
            make.boxes.append((rows[data][i], got))
        if not got or got in picked:
            continue
        picked.append(got)
        if (figure := heading_figure(i)) and make.get(got):
            try:
                read = translate(figure, make.names, make.made, make.scope, False, ())
                for real in read.refs:
                    make.hide(real)
                make.get(got)["head"] = read.text
            except Unsaid:
                make.notes.append(f"L’en-tête « {heading(i)} » portait aussi une valeur, qui n’est pas reprise.")
        if got in col_keys:
            continue
        if crossing and not moving:
            make.local = fixed = True                   # the same figure over the whole line: another grouping
            (after if seen_cross else sides).append(got)
        else:
            values.append(got)

    # the other lines that show figures: the same records carried on, or the totals under them
    def groups_of(i: int) -> list:
        return [m for m in down[i] if _group_of(m)[0]]

    others = [i for i in range(len(rows)) if any(FIELD.search(c) for c in said[i])
              and (i > data or (i < data and groups_of(i)) or (i < data and any(AGG.fullmatch(c) for c in said[i])))]
    alike = [i for i in others if len(groups_of(i)) == len(groups_of(data))]
    lines = sorted(alike + [data]) if alike else []
    stack = None
    if lines and all(sum(c.startswith("=") for c in said[i]) == 1 for i in lines) and not after:
        where = next(n for n, c in enumerate(said[data]) if c.startswith("="))
        for got in values:                      # read again, each line under its own name
            make.columns = [c for c in make.columns if c["name"] != got]
        values, stack = [], heading(where) if not crossing else ""
        for i in lines:
            words = next((c for c in said[i] if c and not c.startswith("=")), "") or next(
                (w for m in reversed(down[i]) if _kid(m, "TablixHeader") is not None
                 and (w := _cell_value(_kid(m, "TablixHeader"))) and not w.startswith("=")), "")
            n = next(n for n, c in enumerate(said[i]) if c.startswith("="))
            got = make.cell(said[i][n], " ".join(words.split())[:120], make.row, **_format(rows[i][n]))
            if got:
                make.boxes.append((rows[i][n], got))
            if got and got not in values and got not in sides + col_keys:
                values.append(got)
        picked = sides + values
        if len(values) < 2:
            stack = None
    elif lines:
        make.notes.append(f"L’original présente chaque enregistrement sur {len(lines)} lignes ; seule la plus complète est reprise.")
    totals = [i for i in others if i not in alike]
    if totals:
        if len(totals) > 1 or crossing or groups_of(totals[0]) or not all(_total(make, i, said, rows, placed) for i in totals):
            make.notes.append(f"{len(totals)} ligne(s) de total de l’original ne sont pas reprises.")

    for m in path:
        make.group_filter(m, "Le filtre d’un groupe", True)
    for m in crossing:
        make.group_filter(m, "Le filtre d’un groupe", not fixed)
    for expression, operator, wanted in _filters_of(tablix):
        make.filter(expression, operator, wanted)
    for m in path:
        for source, way in _sorts_of(m):
            make.order(source, way)
    for source, way in _sorts_of(tablix):
        make.order(source, way)

    if not picked and not any(FIELD.search(c) for r in said for c in r):
        return {"columns": []}
    if not picked:
        make.columns = [{"name": c["name"], "agg": "none", "label": c["name"]} for c in dataset["columns"]]
        make.notes.append("Aucune colonne n’a pu être lue dans le tableau : toutes celles de la requête sont affichées.")
        make.row, make.filters, make.sort, col_keys = True, [], [], []

    pivot = None
    if stack is not None:
        for k in col_keys:
            make.show({n: v for n, v in make.get(k).items() if n != "hidden"})
        pivot = {"rows": sides, "cols": col_keys, "values": values, "stack": True, "head": stack}
    elif col_keys and values and sides:
        for k in col_keys:
            make.show({n: v for n, v in make.get(k).items() if n != "hidden"})
        pivot = {"rows": sides, "cols": col_keys, "values": values}
        if after:
            pivot["side"] = after
        orders = [(m, s) for m in crossing for s in _sorts_of(m)]
        if any(way == "desc" or source.strip().lower() not in {g.lower() for g in _group_of(m)[1]} for m, (source, way) in orders):
            by = []
            for _m, (source, way) in orders:
                plain = PLAIN.fullmatch(source)
                real = make.names.get(plain.group(1).lower()) if plain else None
                if not real or (make.get(real) or {}).get("agg", "none") != "none":
                    make.notes.append("L’ordre des colonnes n’est pas repris en entier.")
                    continue
                if real not in make.keys:
                    make.local = True
                make.show({"name": real, "agg": "none", "label": real})
                by.append({"name": real, "dir": way})
            if by:
                pivot["by"] = by
    elif col_keys:
        for k in col_keys:
            make.show({n: v for n, v in make.get(k).items() if n != "hidden"})
    block = make.done(pivot)
    dealt = {(what, id(style)) for what, style in make.read}
    if any((what, id(style)) not in dealt and not _stripe(source) for what, source, style in _rules(tablix)):
        block["notes"].append("L’original colore aussi un en-tête ou un total : cette couleur n’est pas reprise.")
    return block


_KINDS = {"line": "line", "column": "column", "bar": "bar", "area": "area", "range": None, "scatter": "points", "polar": None}


def _chart(item, dataset: dict, scope: dict) -> dict | None:
    """A chart as a table of its points, plus how to draw it. None when its shape has no equivalent here."""
    make = _Maker(dataset, scope)
    make.row = False
    series = [s for s in _all(_kid(item, "ChartData"), "ChartSeries") if not _hidden(s)]
    if not series:
        return None

    def members(which: str) -> list:
        return [m for m in _all(_kid(item, which), "ChartMember") if _group_of(m)[1]]
    cats, sers = members("ChartCategoryHierarchy"), members("ChartSeriesHierarchy")

    def shown(k: str) -> str:
        return make.show({n: v for n, v in make.get(k).items() if n != "hidden"})
    on = [(m, k) for m in cats for e in _group_of(m)[1] if (k := make.key(e))]
    over = [(m, k) for m in sers for e in _group_of(m)[1] if (k := make.key(e)) and k not in [x for _m, x in on]]
    axis = [shown(make.heading(m, k)) for m, k in on]
    split = [shown(make.heading(m, k)) for m, k in over]
    labels = [_text(m, "Label") for m in _all(_kid(item, "ChartSeriesHierarchy"), "ChartMember") if not _group_of(m)[0]]

    kinds, values, lines, stacked = [], [], [], False
    for n, s in enumerate(series):
        kind, sub = _text(s, "Type").lower() or "column", _text(s, "Subtype").lower()
        kind = (sub if sub in ("pyramid", "funnel") else "pie") if kind == "shape" else _KINDS.get(kind)
        if kind is None:
            return None
        stacked |= "stacked" in sub
        source = next((_text(v, "Y") for v in _all(s, "ChartDataPointValues") if _text(v, "Y")), "")
        words = labels[n] if n < len(labels) and not labels[n].startswith("=") else ""
        got = make.cell(source, " ".join(words.split())[:120], False) if FIELD.search(source) else None
        if got and got not in values and got not in axis + split:
            values.append(got)
            kinds.append(kind)
    if not values:
        return None
    for m in cats + sers:
        make.group_filter(m, "Le filtre d’un groupe de ce graphique", True)
    for expression, operator, wanted in _filters_of(item):
        make.filter(expression, operator, wanted, "Le filtre de ce graphique")
    for m in cats:
        for source, way in _sorts_of(m):
            make.order(source, way)
    if axis and not make.sort:
        make.sort = [{"name": k, "dir": "asc"} for _m, k in on]
    points = set(kinds) == {"points"}
    kinds = ["line" if k == "points" else k for k in kinds]
    main = next((k for k in kinds if k != "line"), "line")
    lines = [v for v, k in zip(values, kinds) if k == "line"] if main != "line" else []
    pivot = {"rows": axis, "cols": split, "values": values} if split and axis else None
    if pivot and split != [k for _m, k in over]:             # the headings read otherwise, and keep the order of their keys
        pivot["by"] = [{"name": shown(k), "dir": "asc"} for _m, k in over]
        pivot["cols_on"] = [k for _m, k in over]
    if pivot and axis != [k for _m, k in on]:                # two keys may read the same: they stay two lines
        pivot["rows_on"] = [shown(k) for _m, k in on]
    block = make.done(pivot)
    if not make.keys:
        block["group"] = []
    block["chart"] = {"type": main, "x": axis} | ({"stacked": True} if stacked else {}) | ({"points": True} if points else {}) | ({"lines": lines} if lines else {})
    return block


def _words(box) -> list:
    return [_text(r, "Value") for r in _all(box, "TextRun") if _text(r, "Value")]


def _without_a_table(root, datasets: dict, reading: dict) -> tuple[list, str]:
    """A report made of text boxes only. The figures they show, on one line; or, when they show none, what its
    queries return. Answers the tables, and what the reader is told about them."""
    boxes = [b for b in _all(root, "Textbox")]
    names, found = {n.lower(): n for n in datasets}, {}
    for box in boxes:
        for source in _words(box):
            if source.startswith("=") and FIELD.search(source):
                said = next((names[w.lower()] for w in re.findall(r'"([^"]+)"', source) if w.lower() in names), next(iter(names.values())))
                found.setdefault(said, []).append((box.get("Name") or "", source))
    start = _shared([n for cells in found.values() for n, _s in cells])
    big = max((b for b in boxes if (w := _words(b)) and not w[0].startswith("=")),
              key=lambda b: max([_length(_text(r, "FontSize")) for r in b.iter()], default=0), default=None)
    title, blocks = _words(big)[0] if big is not None else "", []
    for ds, cells in found.items():
        make = _Maker(datasets[ds], _scope_of(ds, datasets, reading))
        make.row, make.local = False, True
        for name, source in cells:
            words = re.sub(r"[_\s]+", " ", re.sub(r"(?<=[a-zà-ü])(?=[A-Z])", " ", name[len(start):])).strip() or name
            n = sum(c["label"].split(" ·")[0] == words for c in make.columns)
            make.cell(source, f"{words} · {n + 1}" if n else words, False)
        if make.columns:
            blocks.append(make.done(None) | {"dataset": ds, "words": [title or ds]})
    if blocks:
        return blocks, ""
    asked = {p[k]["dataset"] for p in reading["read"](datasets) for k in ("options", "default") if isinstance(p.get(k), dict)}
    return [{"columns": [{"name": c["name"], "agg": "none", "label": c["name"]} for c in d["columns"]], "pivot": None, "filters": [],
             "sort": [], "notes": [], "dataset": n, "words": [n.replace("_", " ")]} for n, d in datasets.items() if n not in asked and d["columns"]], EMPTY


#: said under the title of a report whose original has queries and nothing on its page
EMPTY = "Dans SSRS, ce rapport s’ouvre sur une page vide : aucun tableau n’y a été posé. Voici ce que renvoient ses requêtes."


def _shared(names: list) -> str:
    """The words every name starts with: `ProbeResult`, `ProbeStatus` → `Probe`."""
    start = names[0] if len(set(names)) > 1 else ""
    while start and not all(n.startswith(start) and n[len(start):len(start) + 1].isupper() for n in names):
        start = start[:-1]
    return start


def _scope_of(ds: str, datasets: dict, reading: dict) -> dict:
    return reading | {"dataset": ds, "datasets": {n.lower() for n in datasets},
                      "others": {n.lower(): {"name": n, "names": x["names"], "made": x["made"]} for n, x in datasets.items()}}


def _first_filters(dataset: dict, scope: dict) -> tuple[list, list]:
    """The filters set on the query itself. They act before any table reads it, totals of the whole included."""
    make = _Maker(dataset, scope)
    make.first = True
    for expression, operator, wanted in dataset["filters"]:
        if operator in ("TopN", "BottomN", "TopPercent", "BottomPercent") or not PLAIN.fullmatch(expression):
            make.notes.append("Le filtre posé sur ces données n’est pas repris : plus de lignes peuvent s’afficher.")
        else:
            make.filter(expression, operator, wanted, "Le filtre posé sur ces données")
    return ([], make.notes or ["Le filtre posé sur ces données n’est pas repris."]) if make.columns else (make.filters, make.notes)


def _read_by(blocks: list) -> set:
    return {b["dataset"] for b in blocks} | {c["lookup"]["dataset"] for b in blocks for c in b["columns"] if c.get("lookup")}


def _place(item, parents: dict) -> tuple:
    """Where an item sits on the page: which body, how far down, how far across."""
    x = y = 0.0
    e, body = item, 0
    while e is not None:
        y += _length(_text(e, "Top"))
        x += _length(_text(e, "Left"))
        if _tag(e) == "ReportSection":
            body = _kids(parents.get(e), "ReportSection").index(e)
        e = parents.get(e)
    return body, round(y, 1), x


def _length(words: str) -> float:
    m = re.match(r"(-?[\d.]+)\s*(cm|mm|in|pt|pc)?", words)
    return float(m.group(1)) * {"mm": .1, "in": 2.54, "pt": .0353, "pc": .4233}.get(m.group(2) or "cm", 1) if m else 0.0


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
    asked, reading = _params_of(root)
    datasets = {}
    for d in _all(root, "DataSet"):
        if not d.get("Name"):
            continue
        sql = next(((c.text or "") for c in _all(d, "CommandText")), "")
        cols, names = _view_columns(d)
        problem = None
        try:
            if sql.lstrip().startswith("="):
                sql = _literal_sql(sql) or _spelled_out(sql, reading)
            wanted = [(q.get("Name") or "", _text(q, "Value")) for q in _all(d, "QueryParameter")]
            if wanted:
                sql = _bound(sql, wanted, reading)
            sql = _one_where(_one_select(sql))
        except Unsaid as why:
            sql, problem = "", f"La requête est construite par une formule du rapport : {why}. Elle est à réécrire."
        if problem:
            pass
        elif _text(d, "Query", "CommandType") not in ("", "Text"):
            problem = "La requête appelle une procédure stockée. Ce cas n’est pas repris."
        if not problem and not cols:
            problem = "Le rapport ne déclare aucune colonne pour cette requête."
        datasets[d.get("Name")] = {
            "sql": tidy(sql), "columns": cols, "names": names, "problem": problem,
            "made": {(f.get("Name") or "").lower(): _made(_text(f, "Value")) for f in _all(d, "Field") if _text(f, "Value")},
            "filters": _filters_of(d),
            "source": where.get(_text(d, "Query", "DataSourceName"), "?")}

    blocks, shown, lost = [], set(), 0
    items = [e for e in root.iter() if _tag(e) in ("Tablix", "Chart")]
    items = [e for e in items if not any(_tag(p) in ("Tablix", "Chart") for p in _above(e, parents))]
    for t in sorted(items, key=lambda e: _place(e, parents)):
        ds = _text(t, "DataSetName") or (next(iter(datasets)) if len(datasets) == 1 else "")
        d = datasets.get(ds)
        if d is None:
            continue
        chart = _tag(t) == "Chart"
        scope = _scope_of(ds, datasets, reading)
        block = None
        if d["columns"]:
            block = _chart(t, d, scope) if chart else _block(t, d, scope)
        if chart and block is None:
            lost += 1
            if ds in shown:
                continue
            block = {"columns": [{"name": x["name"], "agg": "none", "label": x["name"]} for x in d["columns"]],
                     "pivot": None, "filters": [], "sort": [], "notes": ["Le graphique d’origine est remplacé par ses données."]}
        if block is not None and not chart and not block["columns"]:       # words or colours only: a legend, not a table
            continue
        block = block or {"columns": [], "pivot": None, "filters": [], "sort": [], "notes": []}
        shown.add(ds)
        kept, lost_here = _first_filters(d, scope)
        block["filters"], block["notes"] = block["filters"] + kept, block["notes"] + lost_here
        for c in block["columns"]:
            if c.get("lookup"):
                kept, lost_here = _first_filters(datasets[c["lookup"]["dataset"]], scope)
                block["notes"] += lost_here
                if kept:
                    c["lookup"]["filters"] = kept
        page = _text(t, "PageName")
        caption = " ".join(_text(c, "Caption") for c in _all(_kid(t, "ChartTitles"), "ChartTitle")[:1]) if chart else ""
        block["words"] = [w for w in (caption if not caption.startswith("=") and caption != "Chart Title" else "", _title_above(t, parents),
                                      "" if page.startswith("=") else page.strip()) if w]
        block["dataset"] = ds
        blocks.append(block)

    about = ""
    if not items and datasets and not any(_tag(e) in ("GaugePanel", "Map", "Subreport", "CustomReportItem") for e in root.iter()):
        blocks, about = _without_a_table(root, datasets, reading | {"read": lambda ds: [_param(p, reading, ds)[0] for p in asked]})

    # One heading over three tables: the first keeps it, the others say what they show.
    given: dict[str, int] = {}
    for n, b in enumerate(blocks, 1):
        d, words = datasets[b["dataset"]], b.pop("words")
        base = next((w for w in words if w not in given), "")
        if not base:
            figures = [c["label"] for c in b["columns"] if not c.get("hidden")
                       and c["name"] in ((b.get("pivot") or {}).get("values") or [x["name"] for x in b["columns"] if x["agg"] != "none"])]
            what = " · ".join(f.replace("_", " ") for f in figures[:2])
            what = what if what and what.casefold() not in {w.casefold() for w in given} else ""
            base = what[:120] or (f"{words[0]} · {b['dataset'].replace('_', ' ')}"[:120] if words else f"Tableau {n}")
        given[base] = given.get(base, 0) + 1
        b["title"] = base if given[base] == 1 else f"{base} ({given[base]})"
        b["notes"] = list(dict.fromkeys(b["notes"]))
        b["problem"] = d["problem"]
    notes = []
    if lost:
        notes.append(f"{lost} graphique(s) non repris : leur forme n’existe pas ici.")
    # only what something reads is asked: the defaults of what is asked count, and the choices of nobody else
    questions, reads = {}, repr(blocks) + " ".join(d["sql"] for n, d in datasets.items() if n in _read_by(blocks))
    while True:
        more = [p for p in asked if p.get("Name") not in questions and f'PARAMETRE("{p.get("Name")}")' in reads]
        if not more:
            break
        for p in more:
            questions[p.get("Name")], why = _param(p, reading, datasets)
            notes += why
            reads += repr(questions[p.get("Name")].get("default")).replace("\\", "")
            for k in ("options", "default"):
                there = questions[p.get("Name")].get(k)
                if isinstance(there, dict):
                    reads += datasets[there["dataset"]]["sql"]
    for q in questions.values():                           # a date asked with its hour
        if q["type"] == "date" and (re.search(r"\d\d?:\d\d|hh", q["label"], re.I)
                                    or re.search(rf'PARAMETRE\("{q["name"]}"\); \\*"[^"]*HH', reads)):
            q["time"] = True
    return {"name": name, "about": about, "params": [questions[p.get("Name")] for p in asked if p.get("Name") in questions], "folder": "/".join(parts[:-1]), "path": "/".join(parts), "blocks": blocks,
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
