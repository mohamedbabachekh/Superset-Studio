"""What a report asks its reader before it runs: a date, an hour, a site, a list of choices.

WHERE EACH THING LIVES. The report holds the questions (`state.params`): name, label, type, choices, default.
A query says where an answer goes with a marker, `{{ PARAMETRE("Jour") }}`, and a marker may work on it:
`'{{ TEXTE(PARAMETRE("Jour"); "yyyyMMdd") }}'`. Two reports sharing a query can then ask it differently.

NOTHING A READER TYPES IS EVER PASTED INTO SQL AS TEXT. A marker is a formula of the Atelier (`calc.py`): its
answer is handed to the driver as a bound value. Written in the statement are digits, for a number and for a date
between quotes (`DATE '2026-12-27'` and a table name that ends in a day number accept no bound value), and, inside
a column name between double quotes, letters, figures and ` _:/.()%-` only: neither can end what it is written in.

Defaults are formulas too, worked out on each run: « hier » stays yesterday. One may read another.
"""

from __future__ import annotations

import datetime as dt
import math
import re

from . import calc
from .compiler import Refused

TYPES = ("date", "number", "text", "bool")
MAX_PARAMS, MAX_TEXT, MAX_CHOSEN = 60, 1000, 1000      # Oracle takes 1 000 values in one list
MARK = re.compile(r"\{\{(.*?)\}\}", re.S)
#: only the letters every connector agrees on; it survives a parser as the name of a column
TOKEN = re.compile(r"\bATLR(\d+)V\b")
_ONE = re.compile(r'\s*PARAMETRE\(\s*"([^"]+)"\s*\)\s*', re.I)
_DIGITS = re.compile(r"[0-9][0-9 .:/T-]*")
_COMMENT = r"--[^\n]*|/\*.*?\*/"
_SCAN = re.compile(_COMMENT + r"""|'(?:\{\{.*?\}\}|''|[^'])*'|"(?:\{\{.*?\}\}|[^"])*"|\{\{.*?\}\}""", re.S)
_SCAN_HIVE = re.compile(_COMMENT + r"""|'(?:\{\{.*?\}\}|\\.|[^'\\])*'|"(?:\{\{.*?\}\}|\\.|[^"\\])*"|\{\{.*?\}\}""", re.S)
HIVE = ("hive", "yacht", "sparksql", "databricks")


def has_marks(sql) -> bool:
    return "{{" in (sql or "")


def _scan(backend: str):
    return _SCAN_HIVE if backend in HIVE else _SCAN


def written(v) -> str:
    """A date as a database reads it in text, anything else as itself."""
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?", v):
        v = v if len(v) == 19 else v + ":00"
        return v[:10] if v.endswith("T00:00:00") else v.replace("T", " ")
    return calc._text(v) if not isinstance(v, float) else repr(v)


def sample(sql: str, backend: str = "") -> str:
    """The query with something plausible in place of each marker, for a parser to read."""
    def one(m):
        t = m[0]
        if "{{" not in t:
            return t
        if t.startswith("{{"):
            return "1"
        return MARK.sub("2026" if t[0] in "'\"" else " ", t)
    return _scan(backend).sub(one, sql) if has_marks(sql) else sql


# ── reading definitions ──────────────────────────────────────────────────────────────────────────────
def read(raw, where: str = "") -> list[dict]:
    """The questions of a report as a file or an import gives them, or a Refused saying what is wrong."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_PARAMS:
        raise Refused(f"{where}« parameters » doit être une liste de {MAX_PARAMS} paramètres au maximum.")
    out, seen = [], set()
    for p in raw:
        name = str((p or {}).get("name") or "").strip() if isinstance(p, dict) else ""
        if not re.fullmatch(r"\w{1,80}", name):
            raise Refused(f"{where}un paramètre a un nom fait de lettres, de chiffres et de « _ ».")
        if name.casefold() in seen:
            raise Refused(f"{where}le paramètre « {name} » est écrit deux fois.")
        seen.add(name.casefold())
        kind = str(p.get("type") or "text")
        if kind not in TYPES:
            raise Refused(f"{where}paramètre « {name} » : le type est {', '.join(TYPES)}.")
        one = {"name": name, "label": " ".join(str(p.get("label") or name).split())[:200], "type": kind}
        for k in ("multi", "optional", "hidden", "time"):
            if p.get(k):
                one[k] = True
        if p.get("hint"):
            one["hint"] = str(p["hint"])[:80]
        for k in ("options", "default"):
            v = p.get(k)
            if isinstance(v, dict):
                if not v.get("view") or not v.get("value"):
                    raise Refused(f"{where}paramètre « {name} » : « {k} » dit dans quelle vue lire (view) et quelle colonne (value).")
                one[k] = {x: str(v[x]) for x in ("view", "value", "label") if v.get(x)}
            elif v is not None:
                v = v if isinstance(v, list) else [v]
                if k == "options":
                    one[k] = [{"value": o.get("value"), "label": str(o.get("label") or o.get("value") or "")} if isinstance(o, dict)
                              else {"value": o, "label": str(o)} for o in v[:MAX_CHOSEN]]
                elif v:
                    one[k] = [str(x) for x in v[:MAX_CHOSEN]]
                    for f in one[k]:
                        _formula(f, None)
        out.append(one)
    return out


def views_of(params) -> list[str]:
    """The views that give a parameter its choices or its default."""
    return [p[k]["view"] for p in params or [] for k in ("options", "default") if isinstance(p.get(k), dict)]


# ── answers ──────────────────────────────────────────────────────────────────────────────────────────
class _Any(dict):
    """Stands for the answers while only the writing of a formula is checked."""
    def __contains__(self, _k):
        return True

    def __missing__(self, _k):
        return None


def _formula(text: str, values):
    return calc._Reader(text, longest=calc.IMPORTED_MAX_FORMULA, given=_Any() if values is None else values).whole()


def _typed(p: dict, v):
    """One answer, checked against its type, as the formulas hold values (a date is text, ISO)."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if p["type"] == "date":
        day = calc._date(v)
        if day is None:                                   # typed by hand in a file or an address
            for how in ("%d/%m/%Y %H:%M", "%d/%m/%Y"):
                try:
                    day = dt.datetime.strptime(str(v).strip(), how)
                    break
                except ValueError:
                    continue
        if day is None:
            raise Refused(f"« {p['label']} » attend une date.", 422)
        return dt.datetime(day.year, day.month, day.day, getattr(day, "hour", 0), getattr(day, "minute", 0),
                           getattr(day, "second", 0)).isoformat()
    if p["type"] == "number":
        n = calc._num(v)
        if n is None:
            raise Refused(f"« {p['label']} » attend un nombre.", 422)
        return int(n) if float(n).is_integer() and abs(n) < 1e15 else n
    if p["type"] == "bool":
        return v if isinstance(v, bool) else str(v).strip().casefold() in ("true", "1", "oui", "vrai")
    v = calc._text(v)
    if len(v) > MAX_TEXT:
        raise Refused(f"« {p['label']} » : {MAX_TEXT} caractères au maximum.", 422)
    return v


def _names(text: str) -> set:
    """The parameters a formula, or a query full of them, reads."""
    return {n.casefold() for n in re.findall(r'PARAMETRE\(\s*"([^"]+)"', text, re.I)}


def order_of(sql: str, names: list) -> list:
    """The order a query ends on, when it is on columns of `names`. « The first line » of a query of choices is its
    usual value, and some databases forget the order of a query read through another."""
    said = re.search(r"\border\s+by\s+([\w\s,]+?)\s*;?\s*\Z", sql or "", re.I)
    known, out = {n.casefold(): n for n in names}, []
    for one in said[1].split(",") if said else []:
        word = one.split()
        if len(word) not in (1, 2) or word[0].casefold() not in known or word[1:] and word[1].lower() not in ("asc", "desc"):
            return []
        out.append({"name": known[word[0].casefold()], "dir": word[1].lower() if word[1:] else "asc"})
    return out


def _empty(v) -> bool:
    return v is None or v == [] or v == ""


class Given:
    """The answers of one run. `ask(view_id, columns, given)` reads the lines of a view, for the defaults that come
    from a query, and for the choices when `choices` is set; without it nothing is asked and such an answer stays
    missing. What could not be read is said in `trouble`: the reader can still type a value."""

    def __init__(self, params=None, sent=None, ask=None, choices=False):
        self.params, self.values, self.missing, self.choices, self.trouble = list(params or []), {}, [], {}, {}
        sent = {str(k).casefold(): v for k, v in (sent if isinstance(sent, dict) else {}).items()}
        self.types = {p["name"].casefold(): p["type"] for p in self.params}
        waiting = list(self.params)
        for _turn in range(len(waiting) + 1):             # a default may read another answer: those first
            later = []
            for p in waiting:
                key = p["name"].casefold()
                if key in sent and not p.get("hidden"):
                    self.values[key] = self._taken(p, sent[key])
                elif not self._default(p, key, ask):
                    later.append(p)
            if not later or len(later) == len(waiting):
                break
            waiting = later
        for p in self.params:
            key = p["name"].casefold()
            self.values.setdefault(key, [] if p.get("multi") else None)
            if ask and choices and isinstance(p.get("options"), dict) and not p.get("hidden"):
                self.choices[key] = self._from_view(p, p["options"], ask)
            elif isinstance(p.get("options"), list):
                self.choices[key] = p["options"]
            if _empty(self.values[key]) and not p.get("optional"):
                self.missing.append(p)

    def _taken(self, p: dict, v):
        v = v if isinstance(v, list) else [v]
        if len(v) > MAX_CHOSEN:
            raise Refused(f"« {p['label']} » : {MAX_CHOSEN} valeurs au maximum.", 422)
        several = [x for x in (_typed(p, one) for one in v) if x is not None]
        if isinstance(p.get("options"), list) and p["options"]:
            allowed = [_typed(p, o["value"]) for o in p["options"]]
            wrong = next((x for x in several if x not in allowed), None)
            if wrong is not None:
                raise Refused(f"« {written(wrong)} » n’est pas un choix de « {p['label']} ».", 422)
        return several if p.get("multi") else (several[0] if several else None)

    def _default(self, p: dict, key: str, ask) -> bool:
        """Work out a default. False when it reads an answer that is not known yet."""
        d = p.get("default")
        if isinstance(d, dict):
            if not ask:
                return True
            found = [o["value"] for o in self._from_view(p, d, ask)]
            self.values[key] = found if p.get("multi") else (found[0] if found else None)
        elif d:
            reads = {n for f in d for n in _names(f)}
            if reads & set(self.types) - set(self.values):
                return False
            got = [_typed(p, self._work(f)) for f in d]
            self.values[key] = [x for x in got if x is not None] if p.get("multi") else got[0]
        else:
            self.values[key] = [] if p.get("multi") else None
        return True

    def _from_view(self, p: dict, where: dict, ask) -> list[dict]:
        names = list(dict.fromkeys([where["value"], where.get("label") or where["value"]]))
        out, seen = [], set()
        try:
            lines = ask(where["view"], names, self)
        except Refused as why:
            self.trouble[p["name"].casefold()] = why.message
            return []
        for row in lines:
            v = _typed(p, row[0])
            if v is not None and v not in seen:
                seen.add(v)
                out.append({"value": v, "label": calc._text(row[-1]) if where.get("label") else ""})
        return out[:5000]

    # ── putting them in place ──
    def _work(self, formula: str):
        line = calc._plain_line({})
        line.all = line.mine
        return calc._value(_formula(formula, self.values)(line))

    def answer(self, formula: str):
        """(value, whether it is a date): a parameter alone keeps its type and its several values."""
        one = _ONE.fullmatch(formula)
        if not one:
            return self._work(formula), False
        key = one[1].casefold()
        if key not in self.values:
            raise Refused(f"Ce tableau attend le paramètre « {one[1]} », que ce rapport ne demande pas.", 422)
        return self.values[key], self.types.get(key) == "date"

    def need(self, reads: str | None = None) -> None:
        """Refuse when an answer is missing: any of them, or only those that `reads`, a query or a filter, uses."""
        missing = self.missing
        if reads is not None:
            used, more = set(), _names(reads)
            while more:                                    # an answer worked out from another needs that one too
                used |= more
                more = {n for p in self.params if p["name"].casefold() in more and isinstance(p.get("default"), list)
                        for f in p["default"] for n in _names(f)} - used
            missing = [p for p in missing if p["name"].casefold() in used]
        lost = next((p for p in missing if p.get("hidden") and p["name"].casefold() in self.trouble), None)
        if lost:                                           # nobody can type it: say why it is not there
            raise Refused(self.trouble[lost["name"].casefold()], 503)
        if missing:
            names = ", ".join(f"« {p['label']} »" for p in [p for p in missing if not p.get("hidden")] or missing)
            raise Refused(f"Renseignez {names} pour afficher ce rapport.", 422)

    def view(self, view: dict | None, backend: str = "") -> dict | None:
        """The view with its markers answered: ready to compile, its values beside it."""
        sql = (view or {}).get("definition_sql")
        if not has_marks(sql):
            return view
        self.need(sql)
        text, binds = self.fill(sql, backend)
        return dict(view, definition_sql=text, binds=binds)

    def fill(self, sql: str, backend: str) -> tuple[str, dict]:
        binds, known = {}, {}

        def bind(v, dated=False):
            if dated and v is not None:
                v = dt.datetime.fromisoformat(v) if backend not in HIVE + ("sqlite",) else written(v)
            key = (type(v).__name__, v)
            if key not in known:                          # the same answer keeps one name: a GROUP BY must match its SELECT
                known[key] = f"ATLR{len(binds)}V"
                binds[known[key].lower()] = v
            return known[key]

        def place(m):
            t = m[0]
            if "{{" not in t:
                return t
            if t.startswith(("--", "/*")):
                return MARK.sub(" ", t)
            if t.startswith("{{"):
                v, dated = self.answer(MARK.fullmatch(t)[1])
                alone = bool(_ONE.fullmatch(MARK.fullmatch(t)[1]))
                if isinstance(v, str) and not alone:
                    if re.fullmatch(r"[0-9]+", v):         # digits the report itself wrote in its SQL
                        return v
                    dated = bool(re.fullmatch(r"\d{4}-\d\d-\d\d(T[\d:]+)?", v))
                glued = bool(re.search(r"\w\Z", sql[:m.start()])) or bool(re.match(r"\w", sql[m.end():]))
                if glued and not (isinstance(v, int) and not isinstance(v, bool) and v >= 0):
                    raise Refused("Un paramètre collé à un nom de table doit être un nombre entier.", 422)
                if isinstance(v, list):
                    return ", ".join(bind(x, dated) for x in v) or "null"
                if isinstance(v, bool):
                    return "1" if v else "0"
                if isinstance(v, (int, float)):
                    if not math.isfinite(v):
                        raise Refused("Un paramètre donne un nombre infini.", 422)
                    return str(v) if v >= 0 else f"({v})"
                return "null" if v is None else bind(v, dated)
            inner, quote = t[1:-1], t[0]
            alone = MARK.fullmatch(inner)
            if alone and quote == "'":
                v, dated = self.answer(alone[1])
                if isinstance(v, list):                    # 'a','b','c' was written by the report itself
                    return ", ".join(bind(written(x)) for x in v) or "null"
            parts, at = [], 0
            for k in MARK.finditer(inner):
                still = inner[at:k.start()]
                if "\\" in still and backend in HIVE:
                    raise Refused("Un texte de cette requête mélange un paramètre et une barre oblique inverse.", 422)
                v, _dated = self.answer(k[1])
                parts += [still.replace("''", "'"), ", ".join(map(written, v)) if isinstance(v, list) else written(v)]
                at = k.end()
            value = "".join(parts) + inner[at:].replace("''", "'")
            if quote == '"':                               # a name, on most databases: nothing can be bound there
                if not re.fullmatch(r"[\w :/.()%-]*", value):
                    raise Refused("Un paramètre utilisé dans un nom de colonne contient un caractère interdit.", 422)
                return f'"{value}"'
            return f"'{value}'" if _DIGITS.fullmatch(value) else bind(value)
        return _scan(backend).sub(place, sql), binds

    def spec(self, spec: dict) -> dict:
        """A table with the answers in its filters, and at hand for its formulas."""
        def settle(value):
            if isinstance(value, dict) and "formula" in value:
                v, _dated = self.answer(str(value["formula"]))
                return [written(x) for x in v] if isinstance(v, list) else None if v is None else written(v) if isinstance(v, str) else v
            if isinstance(value, list):
                out = [settle(v) for v in value]
                return [x for v in out for x in (v if isinstance(v, list) else [v])]
            return value
        filters = []
        for f in spec.get("filters") or []:
            if isinstance(f, dict) and re.search(r"'formula'", repr(f.get("value"))):
                self.need(repr(f["value"]))
                f = dict(f, value=settle(f["value"]))
                if f["value"] in (None, "", []):           # left empty by the reader: never the same as no filter at all
                    if f.get("op") in ("~", "^"):              # every text contains nothing: the reader is not searching
                        continue
                    if f.get("op", "=") not in ("=", "!="):
                        raise Refused(f"Le filtre sur « {f.get('name')} » attend un paramètre laissé vide.", 422)
                    f = dict(f, op="null" if f.get("op", "=") == "=" else "notnull", value=None)
            filters.append(f)
        columns = [dict(c, lookup=dict(c["lookup"], filters=self.spec({"filters": c["lookup"]["filters"]})["filters"]))
                   if isinstance(c, dict) and isinstance(c.get("lookup"), dict) and c["lookup"].get("filters") else c
                   for c in spec.get("columns") or []]
        return dict(spec, filters=filters, columns=columns, given=self.values)

    def asked(self) -> list[dict]:
        """What the page draws: each question with its choices and the value it starts on."""
        out = []
        for p in self.params:
            key = p["name"].casefold()
            if not p.get("hidden"):
                out.append({k: p[k] for k in ("name", "label", "type", "multi", "optional", "hint", "time") if p.get(k)}
                           | {"value": self.values.get(key), "choices": self.choices.get(key) or None, "trouble": self.trouble.get(key)})
        return out

    def said(self) -> list[tuple[str, str]]:
        """The answers in words, for a file that leaves the screen."""
        out = []
        for p in self.params:
            if p.get("hidden"):
                continue
            v = self.values.get(p["name"].casefold())
            names = {str(o["value"]): o.get("label") for o in self.choices.get(p["name"].casefold()) or []}
            words = [names.get(str(x)) or (calc._written(x, "dd/MM/yyyy HH:mm" if not x.endswith("T00:00:00") else "dd/MM/yyyy")
                                           if p["type"] == "date" else calc._text(x))
                     for x in (v if isinstance(v, list) else [v]) if x is not None]
            out.append((p["label"], ", ".join(words) or "(vide)"))
        return out


def rehearsal(params) -> Given:
    """Answers that only serve to check that a report holds together. Nothing is asked of a source."""
    some = {"date": "2026-01-02", "number": 1, "text": "x", "bool": True}
    out = Given([dict(p, optional=True) for p in params or []])
    for p in params or []:
        key = p["name"].casefold()
        if _empty(out.values.get(key)):
            v = p["options"][0]["value"] if isinstance(p.get("options"), list) and p["options"] else some[p["type"]]
            v = _typed(p, v)
            out.values[key] = [v] if p.get("multi") else v
    out.missing = []
    return out
