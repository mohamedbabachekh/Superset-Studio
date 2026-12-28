"""Calculated columns: a formula over the other columns of a table, worked out on the rows that came back.

WHY HERE AND NOT IN THE DATABASE. The kit reads Oracle, SQL Server, PostgreSQL and CEM. `a / b` is an
integer division on two of them, an error on zero on all of them, and `round` takes different arguments.
Worked out here, one formula gives one answer everywhere, and nothing a reader types ever becomes SQL.

WHAT IT IS WORKED OUT ON is the table as shown: after the sums and averages. `[Coupures] / [Appels]` is
therefore a ratio of sums, which is the right one, and the « Ensemble » line applies the same formula to
the totals instead of adding percentages up.

TABLES THAT GROUP THEIR OWN LINES. A report carried over from SSRS shows, in one group, the first value of a
column beside the average of another, and a figure of the whole table beside both. No single GROUP BY says
that. Such a table carries `group`, the columns that make a line: the database is asked for its rows as they
are, and they are filtered, grouped and added up here, in the order SSRS does it (filter, sort, group, add
up). When the rows were cut at the cap, a sum over them would be wrong, so it is refused, never shown.

A formula is read by the small grammar below into nested functions. There is no `eval`, no attribute, no
name but the columns of the table and the functions listed in `FUNCTIONS`.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re

from .colours import RULES, Paint, pair
from .compiler import HARD_MAX_ROWS, IMPORTED_MAX_COLUMNS, MAX_COLUMNS, Refused, is_imported, most_rows, said_rows

MAX_FORMULA = 1000
IMPORTED_MAX_FORMULA = 4000      # a chain of SSRS conditions, written out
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


def _math(work, zero=False):
    """Nothing in, nothing out: an empty cell or an impossible operation leaves the cell empty. With `zero`,
    an empty cell counts for 0, which is how SSRS reads one."""
    def run(*args):
        n = [0 if zero and a is None else _num(a) for a in args]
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


def _compare(op, a, b, zero=False):
    if zero:
        a, b = ("" if isinstance(b, str) else 0) if a is None else a, ("" if isinstance(a, str) else 0) if b is None else b
    if a is None or b is None:
        return None
    x, y = _num(a), _num(b)
    if x is None or y is None:
        x, y = (_text(v).casefold().removesuffix("t00:00:00") for v in (a, b))         # a day is a day, midnight or not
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


def _date(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v
    try:
        return dt.datetime.fromisoformat(str(v).strip()[:19])
    except ValueError:
        return None


def _on_date(work):
    def run(v, *rest):
        d = _date(v) if v is not None else None
        try:
            out = work(d, *[_num(x) for x in rest]) if d is not None and None not in [_num(x) for x in rest] else None
        except (ArithmeticError, ValueError):
            return None
        return _value(out)
    return run


def _between(a, b, count):
    """How many days, or months, from `a` to `b`: the calendar's, as DateDiff counts them."""
    a, b = _date(a) if a is not None else None, _date(b) if b is not None else None
    return None if a is None or b is None else count(b) - count(a)


def _months_on(d, n: int):
    at = d.year * 12 + d.month - 1 + n
    first = d.replace(year=at // 12, month=at % 12 + 1, day=1)
    last = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    return first.replace(day=min(d.day, last.day))


def _only(v: str, kept: str) -> str:
    """The characters of `v` that are listed: letters, figures, and ranges such as A-Z."""
    listed = set()
    for m in re.finditer(r"(\w)-(\w)|(.)", kept, re.S):
        listed |= {chr(c) for c in range(ord(m[1]), min(ord(m[2]), ord(m[1]) + 200) + 1)} if m[1] else {m[3]}
    return "".join(c for c in v if c in listed)


_DAYS = "lundi mardi mercredi jeudi vendredi samedi dimanche".split()
_MONTHS = "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split()


def _short(word: str) -> str:
    return word if len(word) <= 4 else word[:4] + "." if word.startswith("jui") else word[:3] + "."


def _written(v, how) -> str | None:
    """A value written out: `TEXTE([Jour]; "dd/MM")`, `TEXTE([Taux]; "0,0%")`. The codes are those SSRS and
    a spreadsheet share. A date reads d, M, y, H, m, s; a number reads 0, #, a separator, % and N1, P2."""
    how = _text(how)
    if v is None:
        return None
    n, day = _num(v), _date(v) if isinstance(v, str) and re.match(r"\d{4}-\d\d-\d\d", v) else None
    if day:
        said = {"dddd": _DAYS[day.weekday()], "ddd": _short(_DAYS[day.weekday()]), "dd": f"{day:%d}", "d": str(day.day),
                "MMMM": _MONTHS[day.month - 1], "MMM": _short(_MONTHS[day.month - 1]), "MM": f"{day:%m}", "M": str(day.month),
                "yyyy": f"{day.year:04}", "yy": f"{day:%y}", "HH": f"{day:%H}", "H": str(day.hour), "hh": f"{day:%I}",
                "mm": f"{day:%M}", "ss": f"{day:%S}"}
        return re.sub("dddd|ddd|dd|d|MMMM|MMM|MM|M|yyyy|yy|HH|H|hh|mm|ss", lambda m: said[m[0]],
                      {"d": "dd/MM/yyyy", "g": "dd/MM/yyyy HH:mm", "D": "dd MMMM yyyy"}.get(how, how))
    if n is None:
        return _text(v)
    parts = how.split(";")
    if len(parts) > 1 and n < 0:
        n, how = -n, parts[1]
    elif len(parts) > 2 and n == 0:
        how = parts[2]
    else:
        how = parts[0]
    named = re.fullmatch(r"([NnFfPp])(\d?)", how.strip())
    if named:
        many = int(named[2] or 2)
        how = ("#,0" if named[1] in "NnPp" else "0") + ("." + "0" * many if many else "") + ("%" if named[1] in "Pp" else "")
    m = re.search(r"[#0][#0,.]*", how)
    if not m:
        return how
    whole, _dot, after = m[0].rpartition(".") if "." in m[0] else (m[0], "", "")
    digits = f"{_round(abs(n) * (100 if '%' in how else 1), len(after)):,.{min(len(after), 12)}f}"
    left, _dot, right = digits.partition(".")
    while right and len(right) > after.count("0") and right.endswith("0"):
        right = right[:-1]
    left = left.replace(",", "\u202f" if "," in whole else "")
    return (("-" if n < 0 and float(digits.replace(",", "")) else "") + how[:m.start()] + left + ("," + right if right else "")
            + how[m.end():]).replace("'", "").replace("\\", "")


def _cut(v, start, many=None):
    at, n = _num(start), None if many is None else _num(many)
    if v is None or at is None or at < 1:
        return None
    text = _text(v)[int(at) - 1:]
    return text if n is None else text[:max(0, int(n))]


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
    "RESTE": (2, 2, _math(lambda x, y: x - y * math.trunc(x / y))),
    "QUOTIENT": (2, 2, _math(lambda x, y: math.trunc(round(x) / round(y)))),
    "TEXTE": (2, 2, _written),
    "MAJUSCULE": (1, 1, lambda v: None if v is None else _text(v).upper()),
    "MINUSCULE": (1, 1, lambda v: None if v is None else _text(v).lower()),
    "SUPPRESPACE": (1, 1, lambda v: None if v is None else _text(v).strip()),
    "GAUCHE": (2, 2, lambda v, n: _cut(v, 1, n)),
    "DROITE": (2, 2, lambda v, n: None if v is None or _num(n) is None else _text(v)[-int(_num(n)):] if _num(n) >= 1 else ""),
    "EXTRAIRE": (2, 3, _cut),
    "TROUVER": (2, 2, lambda what, v: _text(v).find(_text(what)) + 1),
    "REMPLACER": (3, 3, lambda v, a, b: None if v is None else _text(v).replace(_text(a), _text(b))[:MAX_TEXT] if _text(a) else _text(v)),
    "AUJOURDHUI": (0, 0, lambda: dt.date.today().isoformat()),
    "DATE": (3, 3, _math(lambda y, m, d: dt.date(int(y), int(m), int(d)).isoformat())),
    "AJOUTJOURS": (2, 2, _on_date(lambda d, n: d + dt.timedelta(days=n))),
    "JOURSEMAINE": (1, 1, _on_date(lambda d: d.weekday() + 1)),
    "NUMSEMAINE": (1, 1, _on_date(lambda d: (d.timetuple().tm_yday + dt.date(d.year, 1, 1).isoweekday() % 7 - 1) // 7 + 1)),
    "SANSHEURE": (1, 1, _on_date(lambda d: dt.date(d.year, d.month, d.day))),
    "AJOUTHEURES": (2, 2, _on_date(lambda d, n: dt.datetime(d.year, d.month, d.day, getattr(d, "hour", 0), getattr(d, "minute", 0))
                                   + dt.timedelta(hours=n))),
    "AJOUTMOIS": (2, 2, _on_date(lambda d, n: _months_on(d, int(n)))),
    "ECARTJOURS": (2, 2, lambda a, b: _between(a, b, lambda x: dt.date(x.year, x.month, x.day).toordinal())),
    "ECARTMOIS": (2, 2, lambda a, b: _between(a, b, lambda x: x.year * 12 + x.month)),
    "LONGUEUR": (1, 1, lambda v: len(_text(v))),
    "GARDER": (2, 2, lambda v, kept: None if v is None else _only(_text(v), _text(kept))),
    "JOUR": (1, 1, _on_date(lambda d: d.day)),
    "MOIS": (1, 1, _on_date(lambda d: d.month)),
    "ANNEE": (1, 1, _on_date(lambda d: d.year)),
}
ALIASES = {"IF": "SI", "ROUND": "ARRONDI", "AND": "ET", "OR": "OU", "NOT": "NON", "COALESCE": "SIVIDE",
           "TEXT": "TEXTE", "UPPER": "MAJUSCULE", "LOWER": "MINUSCULE", "LEFT": "GAUCHE", "RIGHT": "DROITE", "MID": "EXTRAIRE",
           "REPLACE": "REMPLACER", "TODAY": "AUJOURDHUI", "MOD": "RESTE", "SUM": "SOMME", "AVERAGE": "MOYENNE",
           "COUNT": "NOMBRE", "FIRST": "PREMIER", "LAST": "DERNIER", "ROW": "LIGNE"}


CONSTANTS = {"RIEN": None, "VRAI": True, "FAUX": False}


def _rank(v):
    v = _value(v)
    return (0, v, "") if isinstance(v, (int, float)) else (1, 0, str(v).casefold())


def _some(work):
    def run(values):
        n = [x for x in (_num(v) for v in values if v is not None) if x is not None]
        return _value(work(n)) if n else None
    return run


def _end(pick):
    def run(values):
        said = [v for v in values if v is not None]
        return pick(said, key=_rank) if said else None
    return run


#: these read a whole column, not one cell: `SOMME([CA])` over the lines of the group, `SOMME([CA]; TOUT)`
#: over every line of the table.
OVER = {
    "SOMME": _some(math.fsum),
    "MOYENNE": _some(lambda n: math.fsum(n) / len(n)),
    "MINI": _end(min),
    "MAXI": _end(max),
    "NOMBRE": lambda values: sum(v is not None for v in values),
    "NOMBREDISTINCT": lambda values: len({_value(v) for v in values if v is not None}),
    "PREMIER": lambda values: values[0] if values else None,
    "DERNIER": lambda values: values[-1] if values else None,
}
AGG = {"sum": "SOMME", "avg": "MOYENNE", "min": "MINI", "max": "MAXI", "count": "NOMBRE", "count_distinct": "NOMBREDISTINCT",
       "none": "PREMIER"}


class _Lines(list):
    """Some lines of a table, and what was already worked out over them."""
    memo = None


class _Line(dict):
    """One line. `mine` are the lines it stands for (itself, or its group), `all` the lines of the table."""
    __slots__ = ("mine", "all", "raw", "at", "read", "wide")


# ── reading a formula ────────────────────────────────────────────────────────────────────────────────
class _Reader:
    def __init__(self, formula: str, zero: bool = False, longest: int = MAX_FORMULA, given=None):
        self.given = given                               # what the reader of the report answered
        self.items, self.at, self.depth, self.refs = [], 0, 0, []
        self.zero, self.over, self.tout, self.line = zero, set(), False, False      # which scopes it reads
        at, formula = 0, formula.strip()
        if formula.startswith("="):                      # the habit of a spreadsheet
            formula = formula[1:].strip()
        if not formula:
            raise Refused("Écrivez une formule.")
        if len(formula) > longest:
            raise Refused(f"Cette formule est trop longue ({longest} caractères au maximum).")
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
                         lambda op, a, b: lambda r: _compare(op, a(r), b(r), self.zero))
        self.depth -= 1
        return out

    def join(self):
        return self.chain(self.sum, ("&",), lambda _op, a, b: lambda r: (_text(a(r)) + _text(b(r)))[:MAX_TEXT])

    def sum(self):
        plus, minus = _math(lambda x, y: x + y, self.zero), _math(lambda x, y: x - y, self.zero)
        return self.chain(self.product, ("+", "-"), lambda op, a, b: (
            (lambda r: plus(a(r), b(r))) if op == "+" else (lambda r: minus(a(r), b(r)))))

    def product(self):
        times, over = _math(lambda x, y: x * y, self.zero), _math(lambda x, y: x / y, self.zero)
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

    def reads_lines(self, name: str):
        """`SOMME(…)` over the lines of the group, or `SOMME(…; TOUT)` over the table. Asked once for each."""
        self.take("(")
        inner, tout, work, key = self.compare(), False, OVER[name], self.at
        if self.peek(";"):
            self.at += 1
            kind, what = self.items[self.at] if self.at < len(self.items) else (None, "")
            if kind != "word" or what.upper() not in ("TOUT", "ALL"):
                raise Refused(f"{name} n’accepte que TOUT après le point-virgule : {name}([Colonne]; TOUT).")
            self.at, tout = self.at + 1, True
        self.take(")")
        self.over.add(name)
        self.tout |= tout
        mark = (id(self), key)

        def run(r):
            lines = r.all if tout else r.mine
            if lines.memo is None:
                lines.memo = {}
            if mark not in lines.memo:
                lines.memo[mark] = work([inner(x) for x in lines])
            return lines.memo[mark]
        return run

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
            if name in OVER:
                return self.reads_lines(name)
            if name in CONSTANTS and not self.peek("("):
                return lambda _r: CONSTANTS[name]
            if name in ("LIGNE", "LIGNELUE"):        # the line shown, or how many lines of the query it took to get there
                self.take("("), self.take(")")
                self.line = True
                return (lambda r: r.at) if name == "LIGNE" else (lambda r: r.read)
            if name == "PARAMETRE":
                self.take("(")
                kind, asked = self.items[self.at] if self.at < len(self.items) else (None, "")
                self.at += 1
                self.take(")")
                key = str(asked).strip().casefold()
                if kind != "text" or self.given is None or key not in self.given:
                    raise Refused(f"« {asked} » n’est pas un paramètre de ce rapport.")
                v = self.given[key]
                v = ", ".join(_text(x) for x in v) if isinstance(v, list) else v
                return lambda _r: v
            if name not in FUNCTIONS:
                raise Refused(f"« {what} » n’est pas une fonction connue. Une colonne s’écrit entre crochets : [{what}].")
            low, high, work = FUNCTIONS[name]
            self.take("(")
            args = [] if self.peek(")") else [self.compare()]
            while args and self.peek(";"):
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
#: filters that need the table itself: they are never sent to a database
TOPS = {"top": True, "bottom": False}


def _keeps(f: dict):
    """One filter on a column worked out here, as a test over a line. It answers as the database would."""
    name, op, given = f.get("name"), f.get("op", "="), f.get("value")
    values = [v for v in (given if isinstance(given, list) else [given]) if v is not None and str(v).strip() != ""]
    yes = {"oui", "true", "1", "vrai"}
    if op in ("null", "notnull"):
        return lambda r: (r[name] is None or r[name] == "") == (op == "null")
    if not values:
        return None                                       # an empty filter is not a filter
    if op == "between" and len(values) != 2:
        raise Refused(f"« entre » demande deux valeurs pour « {name} ».")

    def same(v, want):
        if isinstance(v, bool):
            return v == (str(want).strip().casefold() in yes)
        return _compare("=", v, want)

    def test(r):
        v = r[name]
        if op in ("in", "nin"):
            return v is not None and any(same(v, w) for w in values) == (op == "in")
        if op == "between":
            return bool(_compare(">=", v, values[0]) and _compare("<=", v, values[1]))
        if op in ("~", "^"):
            said, want = _text(v).casefold(), _text(values[0]).casefold()
            return v is not None and (want in said if op == "~" else said.startswith(want))
        if op in ("=", "!="):
            return v is not None and bool(same(v, values[0])) == (op == "=")
        if op not in ("<", "<=", ">", ">="):
            raise Refused(f"Opérateur non reconnu : « {op} ».")
        return bool(_compare(op, v, values[0]))
    return test


_FIGURE = re.compile(r"-?(?:0|[1-9]\d{0,14}|(?:0|[1-9]\d{0,8})?\.\d{0,5}[1-9])")


def as_figures(rows: list, at: int) -> None:
    """Turn a column of figures written as text into numbers, all of it or none: a code such as 0042, a figure its
    author wrote out (« 12.50 ») or one stray word leaves the column as it came."""
    said = [r[at] for r in rows if r[at] is not None]
    if any(isinstance(v, str) for v in said) and all(
            _FIGURE.fullmatch(v) if isinstance(v, str) else isinstance(v, (int, float)) and not isinstance(v, bool) for v in said):
        for r in rows:
            if isinstance(r[at], str):
                r[at] = float(r[at]) if "." in r[at] else int(r[at])


def worked(c: dict) -> bool:
    """Whether a column is worked out here rather than read from the view."""
    return bool(c.get("formula") or c.get("lookup"))


class Other:
    """What a table looks up in another view: `match` finds the line there, `value` is what to bring back.
    Without `match`, `value` is one figure over that whole view. With `count`, how many lines match."""

    def __init__(self, spec: dict, longest: int, given=None):
        self.view, self.found, self.one = str(spec.get("view") or ""), {}, None
        match = str(spec.get("match") or "")
        self.count = bool(match) and spec.get("count") is True
        self.match, self.value = _Reader(match, longest=longest, given=given) if match else None, _Reader(str(spec.get("value") or ""), longest=longest, given=given)
        self._match, self._value = self.match.whole() if match else None, self.value.whole()
        names = dict.fromkeys((self.match.refs if match else []) + self.value.refs)
        if not self.view or not names:
            raise Refused("Une recherche dit dans quelle vue chercher, et quoi.")
        self.columns, self.filters = [{"name": n, "agg": "none"} for n in names], spec.get("filters") or []

    def give(self, rows: list, truncated: bool) -> None:
        if truncated:
            raise Refused(f"Ce tableau cherche dans une autre requête, qui renvoie plus de {said_rows(len(rows))} lignes.", 422)
        every = _Lines(_plain_line({c["name"]: _value(v) for c, v in zip(self.columns, r)}) for r in rows)
        for r in every:
            r.all = every
        if self._match is None:
            self.one = self._value(every[0]) if every else None
            return
        for r in every:
            key = self._match(r)
            if key is not None and self.count:
                self.found[_rank(key)] = self.found.get(_rank(key), 0) + 1
            elif key is not None:
                self.found.setdefault(_rank(key), self._value(r))              # the first one that matches, as SSRS does

    def find(self, key):
        return self.one if self._match is None else None if key is None else self.found.get(_rank(key), 0 if self.count else None)


def _plain_line(values: dict) -> _Line:
    line = _Line(values)
    line.mine, line.all, line.raw, line.at, line.read = _Lines([line]), None, {}, 0, 0
    return line


class Table:
    """The columns somebody asked for, split into what the database answers and what is worked out after.

    `base`, `sort`, `limit` and `filters` are what to ask the database. `finish` puts everything back in the
    order asked for, `shown` is what it answers. A table with nothing to work out goes through unchanged.
    """

    def __init__(self, view: dict, columns: list, sort=None, limit: int = 0, filters=None, group=None, pivot=None, given=None):
        self.columns = [c for c in columns or [] if isinstance(c, dict)]
        self.shown = [c for c in self.columns if not c.get("hidden")]
        self.grouping = isinstance(group, list)
        # a table that groups here asks for its rows as they are
        self.base = [dict(c, agg="none") if self.grouping else c for c in self.columns if not worked(c)]
        extra = [c for c in self.columns if worked(c)]
        self.sorts = [s for s in (sort if isinstance(sort, list) else [sort] if sort else []) if s]
        self.filters = list(filters or [])
        self.sort, self.limit, self.order, self.late, self.wanted = sort, limit, [], False, limit
        self.tests, self.tops, self.tout, self.over, self.lined = [], [], False, set(), set()
        self.others, self.whole, self.heads, self.groups_kept = [], [], {}, []
        longest = IMPORTED_MAX_FORMULA if is_imported(view) else MAX_FORMULA
        self.active = bool(extra) or self.grouping or len(self.shown) < len(self.columns)
        if self.columns and not self.shown:
            raise Refused("Un tableau garde au moins une colonne visible.")
        most = IMPORTED_MAX_COLUMNS if is_imported(view) else MAX_COLUMNS
        if len(extra) > most:
            raise Refused(f"{most} colonnes calculées au maximum dans un tableau.")
        if (extra or self.grouping) and not self.base:
            raise Refused("Un tableau garde au moins une colonne venant des données.")
        known, real = {c.get("name") for c in self.base}, {c["name"] for c in view.get("columns") or []}
        self.said = {c.get("name"): str(c.get("label") or c.get("name")) for c in self.columns}
        self.words = self.said | {c["name"]: c.get("label") or c["name"] for c in view.get("columns") or []
                                  if c["name"] not in self.said}
        waiting, formulas = {}, {}
        for c in extra:
            name = str(c.get("name") or "")
            if not name or len(name) > 80 or re.search(r"[\[\]]", name):
                raise Refused("Une colonne calculée n’a pas de nom utilisable.")
            if name in real or name in known or name in waiting:
                raise Refused(f"« {name} » est déjà le nom d’une autre colonne.")
            try:
                if c.get("lookup"):
                    spec = c["lookup"] if isinstance(c["lookup"], dict) else {}
                    reader, other = _Reader(str(spec.get("key") or "0"), longest=longest, given=given), Other(spec, longest, given)
                    self.others.append(other)
                    waiting[name] = ((lambda key, o: lambda r: o.find(key(r)))(reader.whole(), other), reader.refs)
                else:
                    reader = _Reader(str(c["formula"]), bool(c.get("zero")), longest, given)
                    waiting[name] = (reader.whole(), reader.refs)
            except Refused as exc:
                raise Refused(f"Colonne « {self.said[name]} » : {exc.message}") from None
            formulas[name] = reader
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
                if formulas[n].line or self.lined & set(refs):
                    self.lined.add(n)
                if formulas[n].over or self.over & set(refs):
                    self.over.add(n)
                known.add(n)
        self.tout = any(f.tout for f in formulas.values())
        self.sums = any(f.over - {"PREMIER"} for f in formulas.values()) or (
            self.grouping and any((c.get("agg") or "none") != "none" for c in self.columns))
        made = {n for n, _w in self.order}
        for c in self.columns:                 # the « Total » line and a heading that carries a figure: read over the table
            for what in ("total", "head"):
                if c.get(what) and not c.get("hidden"):
                    reader = _Reader(str(c[what]), what == "total", longest, given)
                    work = reader.whole()
                    if not set(reader.refs) <= known:
                        raise Refused(f"Colonne « {self.said[c['name']]} » : son total lit une colonne absente du tableau.")
                    self.whole.append((c["name"], what, work))
        self.active = self.active or bool(self.whole)
        # Colours are worked out last, on the lines shown: a rule changes nothing to what is asked, grouped or cut,
        # and one that cannot be read leaves its column plain.
        self.rules, self.paint, self.lost, self.beside = [], None, [], []
        self.why = ""
        for at, c in enumerate(self.shown):
            for what in RULES:
                if c.get(what):
                    try:
                        self._rule(at, what, str(c[what]), view, known, pivot, longest, given)
                    except Refused as exc:
                        self.lost.append(self.said[c["name"]])
                        self.why = f"Couleur de « {self.said[c['name']]} » : {exc.message}"
        self.active = self.active or bool(self.rules or self.lost)
        # A cross-table has cells no line fills. They wear a colour only if the rule says what an empty one wears:
        # « < 80, green » would otherwise paint green what was never measured.
        inside = set((pivot.get("values") or []) if isinstance(pivot, dict) and pivot.get("cols") else [])
        self.hollow = {at for at, c in enumerate(self.shown) if c["name"] in inside
                       and any(re.search(r"\b(?:SI)?VIDE\s*\(", str(c.get(what) or "")) for what in RULES)}
        self.base = self.base + self.beside
        self.cap = most_rows(view, self.wanted, len(self.base))            # what is shown at most
        self.most = most_rows(view, None, len(self.base))                  # what is read at most, to work it out
        # Some sources send figures as text. A column the view calls a number is shown as one when all it holds are
        # plain figures; not the headings of a cross-table: a year there would be written « 2 026 ».
        kinds, pivoted = {c["name"]: c.get("type") for c in view.get("columns") or []}, pivot if isinstance(pivot, dict) else {}
        heading = set(pivoted.get("cols") or []) | set(pivoted.get("cols_on") or [])
        self.figures = [at for at, c in enumerate(self.shown) if is_imported(view) and not worked(c)
                        and kinds.get(c.get("name")) == "number" and c.get("name") not in heading]

        asked, self.filters = self.filters, []
        for f in asked:
            if not isinstance(f, dict):
                continue
            if f.get("op") in TOPS:
                if f.get("name") not in known:
                    raise Refused(f"Filtre sur une colonne absente de ce tableau : « {f.get('name')} ».")
                n = _num(f.get("value"))
                if n is not None and f.get("over") and self.grouping:
                    self._over(f, None, (max(1, int(n)), TOPS[f["op"]]), known, pivot)
                elif n is not None:
                    self.tops.append((f["name"], max(1, int(n)), TOPS[f["op"]]))
            elif f.get("over") and self.grouping and f.get("name") in known:
                self._over(f, _keeps(f), None, known, pivot)
            elif f.get("name") in made:
                if f["name"] in self.lined:
                    raise Refused("Le numéro de ligne n’est connu qu’à la fin : il ne sert pas à filtrer.")
                test = _keeps(f)
                if test:
                    self.tests.append(test)
            else:
                self.filters.append(f)
        self.active = self.active or bool(self.tops)
        for s in self.sorts:
            if s.get("name") in self.lined:
                raise Refused("Le numéro de ligne n’est connu qu’à la fin : il ne sert pas à trier.")
        self.late = any(s.get("name") in made for s in self.sorts)
        if self.grouping:
            if not all(isinstance(g, str) and g in known for g in group):
                raise Refused("Ce tableau est regroupé sur une colonne qu’il n’a plus.")
            self.keys, self.sort, self.limit, self.late = list(group), [], HARD_MAX_ROWS, True
            # in a cross-table, the headings and the fixed columns are worked out over the whole line
            pivot = pivot if isinstance(pivot, dict) else {}
            over = set(pivot.get("cols") or []) | set(pivot.get("cols_on") or [])
            wide = (set(pivot.get("rows") or []) | set(pivot.get("side") or [])) - set(self.keys)
            self.wide, self.side_keys = wide if over else set(), [k for k in self.keys if k not in over]
            self.aside = {n for n, c in enumerate(self.shown) if c["name"] in wide | set(self.side_keys)} if over else set()
        elif self.late or self.tests or self.tops or self.tout:
            # the right first lines are only known once every line is worked out
            self.sort = [s for s in self.sorts if s.get("name") not in made]
            self.limit, self.late = HARD_MAX_ROWS, self.late or bool(self.tests or self.tops or self.tout)

    def _rule(self, at: int, what: str, text: str, view: dict, known: set, pivot, longest: int, given) -> None:
        """One colour rule, and what it reads that the table does not show: asked beside the figures, never shown."""
        kinds, alike = {c["name"]: c for c in view.get("columns") or []}, []
        shows = {c.get("name"): c.get("agg") or "none" for c in self.base}
        extra = {c["name"]: c for c in self.beside}
        ours = not self.grouping and any(agg != "none" for agg in shows.values())       # the database groups the lines

        def beside(real: str, agg: str) -> str:
            if agg not in (kinds.get(real) or {}).get("aggs", ()) or not is_imported(view):
                raise Refused("Cette couleur lit une valeur que la vue ne donne pas.")
            name = f"ss_{agg}_{list(kinds).index(real)}"
            extra.setdefault(name, {"name": name, "of": real, "agg": agg})
            return f"[{name}]"

        def one(m):
            how, real = m[1].upper(), m[2].strip()
            if shows.get(real) == "none" and how in ("PREMIER", "DERNIER", "MINI", "MAXI") or AGG.get(shows.get(real, ""), "") == how != "PREMIER":
                return f"[{real}]"
            if how in ("PREMIER", "DERNIER"):          # the first value, when they are all the same: checked on each line
                alike.append((beside(real, "min")[1:-1], beside(real, "max")[1:-1]))
                return f"[{alike[-1][0]}]"
            return beside(real, next(a for a, f in AGG.items() if f == how))
        if ours:
            text = re.sub(r"\b(\w+)\(\[([^\]\[]+)\]\)", lambda m: one(m) if m[1].upper() in OVER else m[0], text)
        reader = _Reader(text, True, longest + 1000, given)
        work, refs = reader.whole(), set(reader.refs)
        if ours and reader.over and not reader.tout:
            raise Refused("Cette couleur additionne ce que la base a déjà regroupé.")
        crossed = pivot if isinstance(pivot, dict) and pivot.get("cols") else {}
        lines = set(crossed.get("rows") or []) | set(crossed.get("side") or [])
        if ours and self.shown[at]["name"] in lines and not refs <= lines:
            raise Refused("Cette couleur lit toute la ligne d’un tableau croisé.")
        for real in refs - known - set(extra):
            if ours or real not in kinds or not is_imported(view):
                raise Refused("Cette couleur lit une colonne absente du tableau.")
            extra[real] = {"name": real, "agg": "none"}
        self.beside = list(extra.values())
        self.rules.append((at, what, work, reader.tout or (not ours and bool(reader.over - {"PREMIER"})), alike))

    def _over(self, f: dict, test, top, known: set, pivot):
        """A filter on whole groups: `over` names the columns that make them."""
        keys = [str(k) for k in f["over"]] if isinstance(f["over"], list) else []
        if not keys or not set(keys) <= known:
            raise Refused("Un filtre porte sur un groupe que ce tableau n’a plus.")
        cols = set((pivot or {}).get("cols") or []) if isinstance(pivot, dict) else set()
        if test or top:
            self.groups_kept.append((f["name"], keys, test, top, bool(cols & set(keys))))

    def _explain(self, waiting: dict, known: set):
        for name, (_w, refs) in waiting.items():
            for r in refs:
                if r not in known and r not in waiting:
                    raise Refused(f"Colonne « {self.said[name]} » : « {self.words.get(r, r)} » n’est pas dans ce "
                                  "tableau. Ajoutez-la d’abord, ou corrigez son nom.")
        raise Refused("Ces colonnes calculées se lisent l’une l’autre : "
                      + ", ".join(f"« {self.said[n]} »" for n in waiting) + ".")

    # ── working it out ──
    def _work_out(self, line: _Line, skip=frozenset()) -> _Line:
        for n, work in self.order:
            if n not in skip:
                line[n] = work(line)
        return line

    def _sorted(self, lines: list, sorts: list) -> list:
        for s in reversed(sorts):
            name, down = s["name"], str(s.get("dir", "asc")).lower() == "desc"
            full = [r for r in lines if r.get(name) is not None]
            full.sort(key=lambda r: _rank(r[name]), reverse=down)
            lines = full + [r for r in lines if r.get(name) is None]          # nothing sorts last, both ways
        return lines

    @staticmethod
    def _edge(values: list, n: int, down: bool):
        """What the last one kept is worth: its equals stay too."""
        said = sorted((_rank(v) for v in values if v is not None), reverse=down)
        edge = said[min(n, len(said)) - 1] if said else None
        return lambda v: edge is not None and v is not None and (_rank(v) >= edge if down else _rank(v) <= edge)

    def _grouped(self, lines: list, every: _Lines) -> list:
        """One line per group, in the order the groups first appear in the sorted lines."""
        def gather(some, keys):
            found = {}
            for r in some:
                found.setdefault(tuple(r[k] for k in keys), _Lines()).append(r)
            return found if some or self.keys else {(): _Lines()}

        def stand_for(mine, names):
            line = _Line()
            line.mine, line.all, line.raw, line.at, line.read = mine, every, {}, 0, 0
            for c in names:
                agg, name = c.get("agg") or "none", c["name"]
                if len(mine) == 1 and agg in ("none", "min", "max"):  # most groups of a long cross-table
                    line[name], line.raw[name] = mine[0][name], mine[0].raw[name]
                elif agg in ("none", "min", "max"):                     # one of the values, kept as the source gave it
                    pick = [r for r in mine if r.get(name) is not None]
                    one = (mine[0] if mine else None) if agg == "none" else (min if agg == "min" else max)(
                        pick, key=lambda r: _rank(r[name])) if pick else None
                    line[name], line.raw[name] = (one[name], one.raw[name]) if one is not None else (None, None)
                else:
                    line[name] = line.raw[name] = OVER[AGG[agg]]([r[name] for r in mine])
            return self._work_out(line, self.lined)

        columns, whole = [c for c in self.columns if not worked(c)] + self.beside, lines
        for name, keys, test, top, across in self.groups_kept:
            groups = {k: (mine, stand_for(mine, columns)) for k, mine in gather(lines, keys).items()}
            good = (lambda r, keep=self._edge([g[1][name] for g in groups.values()], *top): keep(r[name])) if top else test
            kept = {id(r) for mine, stands in groups.values() if good(stands) for r in mine}
            lines = [r for r in lines if id(r) in kept]
            if not across:            # a filter on the headings leaves the fixed columns alone
                whole = [r for r in whole if id(r) in kept]
        out = [stand_for(mine, columns) for mine in gather(lines, self.keys).values()]
        if self.wide or (self.aside and self.rules):
            sides = {k: stand_for(mine, columns) for k, mine in gather(whole, self.side_keys).items()}
            for r in out:
                w = r.wide = sides[tuple(r[k] for k in self.side_keys)]
                for name in self.wide & set(r):
                    r[name] = w[name]
                    if name in w.raw:
                        r.raw[name] = w.raw[name]
        return out

    def finish(self, rows: list, totals: list | None = None, truncated: bool = False):
        out = self._finished(rows, totals, truncated)
        for at in self.figures:
            as_figures(out[0], at)
        return out

    def _finished(self, rows: list, totals: list | None, truncated: bool):
        if not self.active:
            return rows, totals, truncated
        own = False
        if truncated and (self.tout or self.tops or (self.grouping and self.sums)):
            raise Refused(f"Ce tableau se calcule sur toutes les lignes de sa requête, et elle en renvoie plus de "
                          f"{said_rows(self.most)}. Ajoutez un filtre pour en lire moins.", 422)
        names, every, lines = [c.get("name") for c in self.base], _Lines(), []
        for row in rows:
            line = _plain_line({n: _value(v) for n, v in zip(names, row)})
            line.all, line.raw = every, dict(zip(names, row))
            lines.append(line)
        every.extend(lines)
        dated = any(isinstance(v, dt.date) for row in rows[:50] for v in row)
        for line in lines:
            self._work_out(line, self.lined)
        for test in self.tests:
            lines = [r for r in lines if test(r)]
        for name, n, down in self.tops:
            keep = self._edge([r[name] for r in lines], n, down)
            lines = [r for r in lines if keep(r[name])]
        if self.whole:
            top = _plain_line(lines[0] if lines else dict.fromkeys(self.said))
            top.mine, top.all = _Lines(lines), every
            said = {(name, what): work(top) for name, what, work in self.whole}
            self.heads = {name: _text(v) for (name, what), v in said.items() if what == "head"}
            if any(what == "total" for _n, what in said) and not truncated:
                totals, own = [said.get((c["name"], "total")) for c in self.shown], True
        if self.grouping:
            summed = {c["name"] for c in self.columns if (c.get("agg") or "none") != "none"} | self.over
            known = {c["name"] for c in self.columns}
            sorts = [s for s in self.sorts if s.get("name") in known]
            lines = self._sorted(lines, [s for s in sorts if s["name"] not in summed])
            lines = self._grouped(lines, every)
            lines = self._sorted(lines, [s for s in sorts if s["name"] in summed])
        elif any(s.get("name") in self.needs for s in self.sorts):
            lines = self._sorted(lines, [s for s in self.sorts if s.get("name") in self.said])
        if self.late:
            truncated, lines = truncated or len(lines) > self.cap, lines[:self.cap]

        shown, out = [c.get("name") for c in self.shown], []
        read = 0
        for n, line in enumerate(lines, 1):
            read += len(line.mine)
            line.at, line.read = n, read
            if self.lined:
                line.mine.memo = None
                for name, work in self.order:
                    if name in self.lined:
                        line[name] = work(line)
            out.append([line.raw[n] if n in line.raw else self._said(line[n], dated) for n in shown])
        self.paint = self._painted(lines, truncated)
        if totals and not own:
            line, had = _plain_line({n: _value(v) for n, v in zip(names, totals)}), dict(zip(names, totals))
            line.all, line.at, line.read = line.mine, None, None
            self._work_out(line)
            for n, _w in self.order:
                # a total only where every column read has one: the total of a region's name means nothing
                if (not self.needs[n] or n in self.lined | self.over or any(had.get(r) is None for r in self.needs[n])
                        or isinstance(line[n], (str, bool))):
                    line[n] = None
            totals = [had[n] if n in had else line[n] for n in shown]
        return out, totals, truncated

    def _painted(self, lines: list, truncated: bool) -> Paint | None:
        """The colours of the lines shown. A sum over lines that were cut would paint the wrong one: no colour then."""
        lost, columns, empty = list(self.lost), {}, {}
        for at, what, work, over, alike in self.rules:
            if (over and truncated) or any(line[a] != line[b] for a, b in alike for line in lines):
                lost.append(self.said[self.shown[at]["name"]])
                continue
            cells = columns.setdefault(at, {})
            for line in lines:
                on = line
                if self.grouping and at in self.aside:            # a fixed column is coloured by its whole line
                    on = line.wide
                    on.at, on.read = line.at, line.read
                line.mine.memo = on.mine.memo = None
                cells.setdefault(line.at, {})[what] = work(on)
            if at in self.hollow and lines:
                none = _plain_line(dict.fromkeys(lines[0]))
                none.mine, none.all = _Lines(), lines[0].all
                empty.setdefault(at, {})[what] = work(none)
        paint = Paint({at: [pair(c.get("fill"), c.get("ink")) for c in cells.values()] for at, cells in columns.items()},
                      list(dict.fromkeys(lost)), {at: pair(c.get("fill"), c.get("ink")) for at, c in empty.items()})
        return paint if paint.cols or paint.empty or paint.lost else None

    @staticmethod
    def _said(v, dated: bool):
        if isinstance(v, bool):
            return "Oui" if v else "Non"
        if dated and isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(T\d\d:\d\d:\d\d)?", v):
            return _date(v)                    # the source gave dates: what comes from them is one too
        return v

    def describe(self, view: dict, rows: list) -> dict:
        """The view as the exporters need it: with the calculated columns in it, and the headings this
        table gives its columns."""
        mine = {c.get("name"): c for c in self.columns}
        cols = [dict(c, label=mine[c["name"]]["label"]) if mine.get(c["name"], {}).get("label") else dict(c)
                for c in view.get("columns") or []]
        for c in cols:
            if c["name"] in self.heads:
                c["label"] = self.heads[c["name"]]
        for at, c in enumerate(self.shown):
            if worked(c):
                seen = [r[at] for r in rows if r[at] is not None]
                whole = all(isinstance(v, int) or (isinstance(v, float) and v.is_integer()) for v in seen)
                cols.append({"name": c["name"], "label": self.said[c["name"]], "decimals": 0 if whole else 2,
                             "type": "string" if any(isinstance(v, (str, dt.date)) for v in seen) else "number"})
        return dict(view, columns=cols)

    def formulas(self) -> list[str]:
        return [f"{self.said[c['name']]} = " + re.sub(r"\[([^\]\[]+)\]", lambda m: f"[{self.words.get(m[1].strip(), m[1])}]",
                                                      str(c["formula"])) for c in self.shown if c.get("formula")]


def of(view: dict, spec: dict, limit: int = 0) -> Table:
    """The table a saved block, a request or a file describes."""
    return Table(view, spec.get("columns"), spec.get("sort"), int(limit or spec.get("limit") or view["max_rows"]),
                 spec.get("filters"), spec.get("group"), spec.get("pivot"), spec.get("given"))
