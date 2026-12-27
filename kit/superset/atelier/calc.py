"""Calculated columns: a formula over the other columns of a table, worked out on the rows that came back.

WHY HERE AND NOT IN THE DATABASE. The kit reads Oracle, SQL Server, PostgreSQL and CEM. `a / b` is an
integer division on two of them, an error on zero on all of them, and `round` takes different arguments.
Worked out here, one formula gives one answer everywhere, and nothing a reader types ever becomes SQL.

WHAT IT IS WORKED OUT ON is the table as shown: after the sums and averages. `[Coupures] / [Appels]` is
therefore a ratio of sums, which is the right one, and the « Ensemble » line applies the same formula to
the totals instead of adding percentages up.

A formula is read by the small grammar below into nested functions. There is no `eval`, no attribute, no
name but the columns of the table and the functions listed in `FUNCTIONS`.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re

from .compiler import HARD_MAX_ROWS, MAX_COLUMNS, Refused

MAX_FORMULA = 1000
MAX_CALCULATED = MAX_COLUMNS
MAX_DEPTH = 30
MAX_TEXT = 1000            # `&` in a chain of columns doubles a text at each step; it stops here

_TOKEN = re.compile(r"""\s*(?:
    (?P<num>\d+(?:[.,]\d+)?)
  | \[(?P<ref>[^\]\[]+)\]
  | "(?P<text>[^"]*)"
  | (?P<word>[^\W\d_]\w*)
  | (?P<op><=|>=|<>|!=|[-+*/&=<>();])
)""", re.X)


# ── values ───────────────────────────────────────────────────────────────────────────────────────────
def _value(v):
    if isinstance(v, decimal.Decimal):
        v = float(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()[:19]
    return v


def _num(v):
    """A number, or nothing. Some sources hand figures over as text, with either decimal mark."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    try:
        n = float(str(v).strip().replace("\u202f", "").replace(" ", "").replace(",", "."))
        return n if math.isfinite(n) else None
    except ValueError:
        return None


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Oui" if v else "Non"
    if isinstance(v, float):
        v = int(v) if v.is_integer() and abs(v) < 1e15 else round(v, 10)
    return str(v).replace(".", ",") if isinstance(v, float) else str(v)


def _math(work):
    """Nothing in, nothing out: an empty cell or an impossible operation leaves the cell empty."""
    def run(*args):
        n = [_num(a) for a in args]
        if any(x is None for x in n):
            return None
        try:
            out = work(*n)
            if isinstance(out, int) and abs(out) > 1e15:
                out = float(out)         # whole numbers have no limit here: squared from column to column, they fill the memory
        except (ArithmeticError, ValueError):
            return None
        return out if not isinstance(out, float) or math.isfinite(out) else None
    return run


def _compare(op, a, b):
    if a is None or b is None:
        return None
    x, y = _num(a), _num(b)
    if x is None or y is None:
        x, y = _text(a).casefold(), _text(b).casefold()
    return {"=": x == y, "<>": x != y, "!=": x != y, "<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]


def _round(x, n=0):
    n = max(-12, min(int(n), 12))
    d = decimal.Decimal(repr(x)).quantize(decimal.Decimal(1).scaleb(-n), rounding=decimal.ROUND_HALF_UP)
    return int(d) if n <= 0 else float(d)


def _best(pick):
    def run(*args):
        n = [x for x in (_num(a) for a in args if a is not None) if x is not None]
        return pick(n) if n else None
    return run


#: name → (fewest arguments, most, work). `SI` and `SIVIDE` are handed values already worked out: nothing
#: here has an effect or can fail, so there is nothing to protect by waiting.
FUNCTIONS = {
    "SI": (2, 3, lambda c, a, b=None: a if c else b),
    "ARRONDI": (1, 2, _math(_round)),
    "ABS": (1, 1, _math(abs)),
    "MIN": (1, 20, _best(min)),
    "MAX": (1, 20, _best(max)),
    "VIDE": (1, 1, lambda v: v is None or v == ""),
    "SIVIDE": (2, 2, lambda v, other: other if v is None or v == "" else v),
    "ET": (1, 20, lambda *v: all(v)),
    "OU": (1, 20, lambda *v: any(v)),
    "NON": (1, 1, lambda v: not v),
}
ALIASES = {"IF": "SI", "ROUND": "ARRONDI", "AND": "ET", "OR": "OU", "NOT": "NON", "COALESCE": "SIVIDE"}


# ── reading a formula ────────────────────────────────────────────────────────────────────────────────
class _Reader:
    def __init__(self, formula: str):
        self.items, self.at, self.depth, self.refs = [], 0, 0, []
        at, formula = 0, formula.strip()
        if formula.startswith("="):                      # the habit of a spreadsheet
            formula = formula[1:].strip()
        if not formula:
            raise Refused("Écrivez une formule.")
        if len(formula) > MAX_FORMULA:
            raise Refused(f"Cette formule est trop longue ({MAX_FORMULA} caractères au maximum).")
        while at < len(formula):
            m = _TOKEN.match(formula, at)
            if not m:
                rest = formula[at:].strip()
                if rest.startswith(","):
                    raise Refused("Séparez les arguments par un point-virgule : SI(a > b; 1; 0).")
                if rest.startswith("["):
                    raise Refused("Il manque un crochet : une colonne s’écrit [Nom de la colonne].")
                if rest.startswith('"'):
                    raise Refused("Il manque un guillemet à la fin d’un texte.")
                raise Refused(f"Caractère non reconnu : « {rest[:1]} ».")
            self.items.append((m.lastgroup, m.group(m.lastgroup)))
            at = m.end()

    def peek(self, *ops):
        kind, what = self.items[self.at] if self.at < len(self.items) else (None, None)
        return what if kind == "op" and what in ops else None

    def take(self, op):
        if not self.peek(op):
            found = f"« {self.items[self.at][1]} »" if self.at < len(self.items) else "la fin de la formule"
            raise Refused(f"« {op} » attendu, {found} trouvé.")
        self.at += 1

    def whole(self):
        work = self.compare()
        if self.at < len(self.items):
            raise Refused(f"« {self.items[self.at][1]} » n’est pas à sa place. Il manque peut-être un signe avant.")
        return work

    def chain(self, below, ops, make):
        left = below()
        while (op := self.peek(*ops)):
            self.at += 1
            left = make(op, left, below())
        return left

    def compare(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise Refused("Cette formule contient trop de parenthèses imbriquées.")
        out = self.chain(self.join, ("=", "<>", "!=", "<", "<=", ">", ">="),
                         lambda op, a, b: lambda r: _compare(op, a(r), b(r)))
        self.depth -= 1
        return out

    def join(self):
        return self.chain(self.sum, ("&",), lambda _op, a, b: lambda r: (_text(a(r)) + _text(b(r)))[:MAX_TEXT])

    def sum(self):
        plus, minus = _math(lambda x, y: x + y), _math(lambda x, y: x - y)
        return self.chain(self.product, ("+", "-"), lambda op, a, b: (
            (lambda r: plus(a(r), b(r))) if op == "+" else (lambda r: minus(a(r), b(r)))))

    def product(self):
        times, over = _math(lambda x, y: x * y), _math(lambda x, y: x / y)
        return self.chain(self.sign, ("*", "/"), lambda op, a, b: (
            (lambda r: times(a(r), b(r))) if op == "*" else (lambda r: over(a(r), b(r)))))

    def sign(self):
        flip = False
        while (op := self.peek("+", "-")):
            self.at += 1
            flip ^= op == "-"
        inner = self.atom()
        if not flip:
            return inner
        minus = _math(lambda x: -x)
        return lambda r: minus(inner(r))

    def atom(self):
        if self.at >= len(self.items):
            raise Refused("La formule s’arrête trop tôt : il manque une valeur.")
        kind, what = self.items[self.at]
        self.at += 1
        if kind == "num":
            n = float(what.replace(",", "."))
            n = int(n) if n.is_integer() and abs(n) < 1e15 else n
            return lambda _r: n
        if kind == "text":
            return lambda _r: what
        if kind == "ref":
            name = what.strip()
            self.refs.append(name)
            return lambda r: r[name]
        if kind == "word":
            name = ALIASES.get(what.upper(), what.upper())
            if name not in FUNCTIONS:
                raise Refused(f"« {what} » n’est pas une fonction connue. Une colonne s’écrit entre crochets : [{what}].")
            low, high, work = FUNCTIONS[name]
            self.take("(")
            args = [self.compare()]
            while self.peek(";"):
                self.at += 1
                args.append(self.compare())
            self.take(")")
            if not low <= len(args) <= high:
                raise Refused(f"{name} attend {low if low == high else f'{low} à {high}'} valeur(s), pas {len(args)}.")
            return lambda r: work(*[a(r) for a in args])
        if what == "(":
            out = self.compare()
            self.take(")")
            return out
        raise Refused(f"« {what} » n’est pas à sa place : une valeur est attendue.")


# ── a table with calculated columns ──────────────────────────────────────────────────────────────────
class Table:
    """The columns somebody asked for, split into what the database answers and what is worked out after.

    `base`, `sort` and `limit` are what to ask the database. `finish` puts everything back in the order
    asked for. Without a calculated column it changes nothing.
    """

    def __init__(self, view: dict, columns: list, sort=None, limit: int = 0):
        self.columns = [c for c in columns or [] if isinstance(c, dict)]
        self.base = [c for c in self.columns if not c.get("formula")]
        extra = [c for c in self.columns if c.get("formula")]
        self.sorts = [s for s in (sort if isinstance(sort, list) else [sort] if sort else []) if s]
        self.sort, self.limit, self.order, self.late = sort, limit, [], False
        if not extra:
            return
        if len(extra) > MAX_CALCULATED:
            raise Refused(f"{MAX_CALCULATED} colonnes calculées au maximum dans un tableau.")
        if not self.base:
            raise Refused("Un tableau garde au moins une colonne venant des données.")
        known, real = {c.get("name") for c in self.base}, {c["name"] for c in view.get("columns") or []}
        self.said = {c.get("name"): str(c.get("label") or c.get("name")) for c in self.columns}
        self.words = self.said | {c["name"]: c.get("label") or c["name"] for c in view.get("columns") or []
                                  if c["name"] not in self.said}
        waiting = {}
        for c in extra:
            name = str(c.get("name") or "")
            if not name or len(name) > 80 or re.search(r"[\[\]]", name):
                raise Refused("Une colonne calculée n’a pas de nom utilisable.")
            if name in real or name in known or name in waiting:
                raise Refused(f"« {name} » est déjà le nom d’une autre colonne.")
            try:
                reader = _Reader(str(c["formula"]))
                waiting[name] = (reader.whole(), reader.refs)
            except Refused as exc:
                raise Refused(f"Colonne « {self.said[name]} » : {exc.message}") from None
        # what a formula reads is worked out before it, whatever the order of the columns on screen
        self.needs = {}
        while waiting:
            ready = [n for n, (_w, refs) in waiting.items() if set(refs) <= known]
            if not ready:
                self._explain(waiting, known)
            for n in ready:
                work, refs = waiting.pop(n)
                self.order.append((n, work))
                self.needs[n] = set().union(*[self.needs.get(r, {r}) for r in refs]) if refs else set()
                known.add(n)
        made = {n for n, _w in self.order}
        self.late = any(s.get("name") in made for s in self.sorts)
        if self.late:                 # the right first lines are only known once every line is worked out
            self.sort, self.limit = [s for s in self.sorts if s.get("name") not in made], HARD_MAX_ROWS
        self.wanted = limit

    def _explain(self, waiting: dict, known: set):
        for name, (_w, refs) in waiting.items():
            for r in refs:
                if r not in known and r not in waiting:
                    raise Refused(f"Colonne « {self.said[name]} » : « {self.words.get(r, r)} » n’est pas dans ce "
                                  "tableau. Ajoutez-la d’abord, ou corrigez son nom.")
        raise Refused("Ces colonnes calculées se lisent l’une l’autre : "
                      + ", ".join(f"« {self.said[n]} »" for n in waiting) + ".")

    def finish(self, rows: list, totals: list | None = None, truncated: bool = False):
        if not self.order:
            return rows, totals, truncated
        names = [c.get("name") for c in self.base]
        shown = [c.get("name") for c in self.columns]

        def work_out(values):
            line = {n: _value(v) for n, v in zip(names, values)}
            for n, work in self.order:
                line[n] = work(line)
            return line

        out = []
        for row in rows:
            line, raw = work_out(row), dict(zip(names, row))
            made = {n: ("Oui" if line[n] else "Non") if isinstance(line[n], bool) else line[n] for n, _w in self.order}
            out.append([raw[n] if n in raw else made[n] for n in shown])
        if self.late:
            for s in reversed(self.sorts):
                if s.get("name") in shown:
                    at, down = shown.index(s["name"]), str(s.get("dir", "asc")).lower() == "desc"
                    full = [r for r in out if r[at] is not None]
                    full.sort(key=lambda r: self._rank(r[at]), reverse=down)
                    out = full + [r for r in out if r[at] is None]          # nothing sorts last, both ways
            keep = max(1, min(int(self.wanted or HARD_MAX_ROWS), HARD_MAX_ROWS))
            truncated, out = truncated or len(out) > keep, out[:keep]
        if totals:
            line, had = work_out(totals), dict(zip(names, totals))
            for n, _w in self.order:
                # a total only where every column read has one: the total of a region's name means nothing
                if not self.needs[n] or any(had.get(r) is None for r in self.needs[n]) or isinstance(line[n], (str, bool)):
                    line[n] = None
            totals = [had[n] if n in had else line[n] for n in shown]
        return out, totals, truncated

    @staticmethod
    def _rank(v):
        v = _value(v)
        return (0, v, "") if isinstance(v, (int, float)) else (1, 0, str(v).casefold())

    def describe(self, view: dict, rows: list) -> dict:
        """The view as the exporters need it: with the calculated columns in it, and the headings this
        table gives its columns."""
        mine = {c.get("name"): c for c in self.columns}
        cols = [dict(c, label=mine[c["name"]]["label"]) if mine.get(c["name"], {}).get("label") else c
                for c in view.get("columns") or []]
        for at, c in enumerate(self.columns):
            if c.get("formula"):
                seen = [r[at] for r in rows if r[at] is not None]
                whole = all(isinstance(v, int) or (isinstance(v, float) and v.is_integer()) for v in seen)
                cols.append({"name": c["name"], "label": self.said[c["name"]], "decimals": 0 if whole else 2,
                             "type": "string" if any(isinstance(v, str) for v in seen) else "number"})
        return dict(view, columns=cols)

    def formulas(self) -> list[str]:
        return [f"{self.said[c['name']]} = " + re.sub(r"\[([^\]\[]+)\]", lambda m: f"[{self.words.get(m[1].strip(), m[1])}]",
                                                      str(c["formula"])) for c in self.columns if c.get("formula")]
