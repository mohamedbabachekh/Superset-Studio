"""An SSRS expression written as an Atelier formula: `=IIf(IsNothing(Avg(Fields!X.Value)), 0, …)` becomes
`SIVIDE(MOYENNE([X]); 0)`.

Only what can be said exactly is translated. A parameter, a function written in the report's own VB, a value
looked up in another query: each is refused with its reason, which becomes the note on the table.

SCOPE. In SSRS a bare field inside a group is the first value of the group, `Sum(x)` adds up the group, and
`Sum(x, "DataSet")` the whole query. The formula says the same with `PREMIER`, `SOMME` and `; TOUT`.
"""

from __future__ import annotations

import re


class Unsaid(Exception):
    """No formula says this. The message completes « … : »."""


_TOKEN = re.compile(r"""\s*(?:
    (?P<text>"(?:[^"]|"")*")
  | (?P<field>Fields!(\w+)(?:\.(?:Value|IsMissing))?)
  | (?P<num>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?|\.\d+)
  | (?P<word>[A-Za-z_][\w!]*(?:\.[A-Za-z_]\w*)*)
  | (?P<op><=|>=|<>|\.|[-+*/\\^&=<>(),])
)""", re.X | re.I)

_AGG = {"sum": "SOMME", "avg": "MOYENNE", "min": "MINI", "max": "MAXI", "count": "NOMBRE",
        "countdistinct": "NOMBREDISTINCT", "first": "PREMIER", "last": "DERNIER"}
_SAME = {"cdec", "cdbl", "csng", "cdate", "val", "convert.todouble", "convert.todecimal", "convert.todatetime"}
_TEXT = {"ucase": "MAJUSCULE", "lcase": "MINUSCULE", "trim": "SUPPRESPACE", "left": "GAUCHE", "right": "DROITE",
         "mid": "EXTRAIRE", "replace": "REMPLACER"}
_LINES = {"vbcrlf", "vblf", "vbcr", "environment.newline", "constants.vbcrlf", "vbnewline"}
_DATES = {"dateformat.shortdate": "dd/MM/yyyy", "dateformat.longdate": "dddd dd MMMM yyyy",
          "dateformat.generaldate": "dd/MM/yyyy HH:mm", "dateformat.shorttime": "HH:mm", "microsoft.visualbasic.dateformat.shortdate": "dd/MM/yyyy"}
JOIN, SUM, TIMES, ATOM = 2, 3, 4, 5


class Said:
    """A formula, and what it reads."""

    def __init__(self, text: str, refs: list, over: bool, tout: bool, zero: bool, line: bool):
        self.text, self.refs, self.over, self.tout, self.zero, self.line = text, refs, over, tout, zero, line


class _Vb:
    def __init__(self, source: str, names: dict, made: dict, scope: dict, row: bool, keys=()):
        self.items, at, body = [], 0, source.strip().lstrip("=").strip()
        while at < len(body):
            m = _TOKEN.match(body, at)
            if not m:
                raise Unsaid(f"signe non reconnu « {body[at:at + 12].strip()} »")
            self.items.append(m)
            at = m.end()
        self.at, self.names, self.made, self.scope, self.row, self.keys = 0, names, made, scope, row, set(keys)
        self.refs, self.over, self.tout, self.zero, self.line, self.inside, self.deep = [], False, False, False, False, False, 0

    # ── tokens ──
    def kind(self):
        if self.at >= len(self.items):
            return None, ""
        m = self.items[self.at]
        for k in ("text", "field", "num", "word", "op"):
            if m.group(k) is not None:
                return k, m.group(k)
        return None, ""

    def word(self, *any_of) -> str | None:
        k, v = self.kind()
        if k == "word" and v.lower() in any_of:
            self.at += 1
            return v.lower()
        return None

    def op(self, *any_of) -> str | None:
        k, v = self.kind()
        if k == "op" and v in any_of:
            self.at += 1
            return v
        return None

    def need(self, what: str):
        if not self.op(what):
            raise Unsaid(f"« {what} » attendu, « {self.kind()[1] or 'fin'} » trouvé")

    # ── grammar, weakest binding first; each answers (text, how tightly it binds) ──
    def whole(self) -> str:
        out = self.either()
        if self.at < len(self.items):
            raise Unsaid(f"« {self.kind()[1]} » n’est pas compris")
        return out[0]

    @staticmethod
    def tie(x, level: int) -> str:
        return x[0] if x[1] >= level else f"({x[0]})"

    def either(self):
        parts = [self.both()]
        while self.word("or", "orelse"):
            parts.append(self.both())
        return parts[0] if len(parts) == 1 else ("OU(" + "; ".join(p[0] for p in parts) + ")", ATOM)

    def both(self):
        parts = [self.no()]
        while self.word("and", "andalso"):
            parts.append(self.no())
        return parts[0] if len(parts) == 1 else ("ET(" + "; ".join(p[0] for p in parts) + ")", ATOM)

    def no(self):
        if self.word("not"):
            return f"NON({self.no()[0]})", ATOM
        return self.compared()

    def compared(self):
        left = self.joined()
        while True:
            sign = self.op("=", "<>", "<", "<=", ">", ">=")
            if not sign:
                if self.word("is"):
                    if self.word("not"):
                        self.word("nothing")
                        left = (f"NON(VIDE({left[0]}))", ATOM)
                    elif self.word("nothing"):
                        left = (f"VIDE({left[0]})", ATOM)
                    else:
                        raise Unsaid("« Is » n’est pas compris")
                    continue
                return left
            self.zero = True
            left = (f"{self.tie(left, JOIN)} {sign} {self.tie(self.joined(), JOIN)}", 1)

    def joined(self):
        left = self.added()
        while self.op("&"):
            left = (f"{self.tie(left, JOIN)} & {self.tie(self.added(), SUM)}", JOIN)
        return left

    def added(self):
        left = self.rest()
        while (sign := self.op("+", "-")):
            right = self.rest()
            if sign == "+" and ('"' in (left[0][:1], right[0][:1]) or left[0].endswith('"')):
                left = (f"{self.tie(left, JOIN)} & {self.tie(right, SUM)}", JOIN)         # `+` between words joins them
                continue
            self.zero = True
            left = (f"{self.tie(left, SUM)} {sign} {self.tie(right, TIMES)}", SUM)
        return left

    def rest(self):
        left = self.times()
        while self.word("mod"):
            left = (f"RESTE({left[0]}; {self.times()[0]})", ATOM)
        return left

    def times(self):
        left = self.signed()
        while (sign := self.op("*", "/")):
            self.zero = True
            left = (f"{self.tie(left, TIMES)} {sign} {self.tie(self.signed(), ATOM)}", TIMES)
        return left

    def signed(self):
        if self.op("-"):
            return f"-{self.tie(self.signed(), ATOM)}", TIMES
        self.op("+")
        return self.member(self.atom())

    def member(self, value):
        """`.Date`, `.ToString("…")` after a value."""
        while self.op("."):
            k, v = self.kind()
            self.at += 1
            if k == "word" and v.lower() in ("date", "value"):
                continue
            if k == "word" and v.lower() == "tostring":
                self.need("(")
                how = None if self.op(")") else self.either()[0]
                if how:
                    self.need(")")
                value = (f"TEXTE({value[0]}; {how})", ATOM) if how else (f'{self.tie(value, JOIN)} & ""', JOIN)
                continue
            raise Unsaid(f"« .{v} » n’est pas compris")
        return value

    def field(self, name: str):
        low = name.lower()
        if low in self.made:                                  # a field the report computes: its formula, in place
            self.deep += 1
            if self.deep > 10:
                raise Unsaid("champ calculé qui se lit lui-même")
            inner = _Vb(self.made[low], self.names, self.made, self.scope, self.row or self.inside, self.keys)
            inner.deep = self.deep
            text = inner.whole()
            self.take_in(inner)
            self.deep -= 1
            return f"({text})", ATOM
        real = self.names.get(low)
        if real is None:
            raise Unsaid(f"le champ « {name} » n’est pas dans cette requête")
        if "[" in real or "]" in real:
            raise Unsaid(f"le nom « {real} » contient un crochet")
        self.refs.append(real)
        if self.row or self.inside or real in self.keys:
            return f"[{real}]", ATOM
        self.over = True
        return f"PREMIER([{real}])", ATOM

    def take_in(self, other):
        self.refs += other.refs
        for what in ("over", "tout", "zero", "line"):
            setattr(self, what, getattr(self, what) or getattr(other, what))

    def atom(self):
        k, v = self.kind()
        if k is None:
            raise Unsaid("l’expression s’arrête trop tôt")
        self.at += 1
        if k == "field":
            m = self.items[self.at - 1]
            if v.lower().endswith(".ismissing"):
                return "FAUX", ATOM
            return self.field(m.group(3))
        if k == "num":
            n = float(v)
            return (str(int(n)) if n.is_integer() else repr(n)), ATOM
        if k == "text":
            said = re.sub(r"<[a-zA-Z/][^>]*>", "", v[1:-1].replace('""', '"')).replace("&nbsp;", " ")
            if '"' in said:
                raise Unsaid("un texte contient un guillemet")
            return f'"{said}"', ATOM
        if v == "(":
            inner = self.either()
            self.need(")")
            return f"({inner[0]})" if inner[1] < ATOM else inner[0], ATOM
        if k == "word":
            return self.named(v)
        raise Unsaid(f"« {v} » n’est pas compris")

    def many(self) -> list:
        out = []
        if self.op(")"):
            return out
        while True:
            out.append(self.either())
            if self.op(")"):
                return out
            self.need(",")

    def named(self, word: str):
        low = word.lower()
        if low.startswith("parameters!"):
            raise Unsaid("dépend d’un paramètre saisi par le lecteur")
        if low.startswith(("globals!", "user!", "reportitems!", "variables!")):
            raise Unsaid(f"lit « {word} », qui n’existe que dans SSRS")
        if low.startswith("code."):
            raise Unsaid("utilise du code VB écrit dans le rapport")
        if low in _LINES:
            return '" "', ATOM
        if low == "nothing":
            return "RIEN", ATOM
        if low in ("true", "false"):
            return "VRAI" if low == "true" else "FAUX", ATOM
        if low in ("today", "now", "datetime.today", "datetime.now", "date.today"):
            if self.op("("):
                self.need(")")
            return "AUJOURDHUI()", ATOM
        if low in _DATES:
            return f'"{_DATES[low]}"', ATOM
        if not self.op("("):
            raise Unsaid(f"« {word} » n’est pas compris")
        if low in _AGG:
            return self.added_up(low)
        if low == "rownumber":
            self.many()
            self.line = True
            return "LIGNE()" if self.row else "LIGNELUE()", ATOM
        if low == "lookup":
            return self.looked_up()
        if low in ("lookupset", "multilookup"):
            raise Unsaid("réunit plusieurs lignes d’une autre requête")
        a = self.many()
        t = [x[0] for x in a]
        n = len(a)

        def say(name, *args):
            return f"{name}({'; '.join(args)})", ATOM
        if low in ("iif", "if") and n == 3:
            empty = re.fullmatch(r"VIDE\((.*)\)", t[0], re.S)
            if empty and empty[1] == t[2]:
                return say("SIVIDE", t[2], t[1])
            return say("SI", t[0], t[1]) if t[2] == "RIEN" else say("SI", *t)
        if low in ("isnothing", "isdbnull") and n == 1:
            return say("VIDE", t[0])
        if low == "switch" and n and n % 2 == 0:
            out = "RIEN"
            for c, v in reversed(list(zip(t[::2], t[1::2]))):
                out = f"SI({c}; {v})" if out == "RIEN" else f"SI({c}; {v}; {out})"
            return out, ATOM
        if low == "choose" and n > 1:
            out = "RIEN"
            for i in range(n - 1, 0, -1):
                out = f"SI({self.tie(a[0], JOIN)} = {i}; {t[i]}" + (")" if out == "RIEN" else f"; {out})")
            return out, ATOM
        if low in _SAME and n == 1:
            return a[0]
        if low in ("cstr", "str") and n == 1:
            return f'{self.tie(a[0], JOIN)} & ""', JOIN
        if low in ("cint", "clng", "math.round", "round") and n in (1, 2):
            return say("ARRONDI", t[0], t[1] if n == 2 else "0")
        if low in ("abs", "math.abs") and n == 1:
            return say("ABS", t[0])
        if low in _TEXT:
            return say(_TEXT[low], *t)
        if low == "instr" and n == 2:
            return say("TROUVER", t[1], t[0])
        if low == "format" and n == 2:
            return say("TEXTE", *t)
        if low == "formatdatetime" and n in (1, 2):
            return say("TEXTE", t[0], t[1] if n == 2 else '"dd/MM/yyyy"')
        if low in ("formatpercent", "formatnumber") and n in (1, 2) and (n == 1 or t[1].isdigit()):
            return say("TEXTE", t[0], f'"{"P" if low == "formatpercent" else "N"}{t[1] if n == 2 else 2}"')
        if low == "dateadd" and n == 3:
            step = {'"d"': 1, "dateinterval.day": 1, '"ww"': 7}.get(t[0].lower())
            if step:
                return say("AJOUTJOURS", t[2], t[1] if step == 1 else f"({t[1]}) * {step}")
        if low == "dateserial" and n == 3:
            return say("DATE", *t)
        if low == "datepart" and n == 2 and t[0].lower() == '"ww"':
            return say("NUMSEMAINE", t[1])
        if low == "weekday" and n in (1, 2):
            if n == 2 and t[1] == "2":
                return say("JOURSEMAINE", t[0])
            if n == 1 or t[1] == "1":
                return f"RESTE(JOURSEMAINE({t[0]}); 7) + 1", SUM
        if low in ("day", "month", "year") and n == 1:
            return say({"day": "JOUR", "month": "MOIS", "year": "ANNEE"}[low], t[0])
        raise Unsaid(f"la fonction « {word} » n’a pas d’équivalent")

    def elsewhere(self, dataset: str, work):
        """Read something with the names of another query, line by line."""
        there = self.scope.get("others", {}).get(dataset.lower())
        if there is None:
            raise Unsaid(f"lit une requête que le rapport n’a plus (« {dataset} »)")
        kept = self.names, self.made, self.row, self.inside, self.keys, self.refs, self.over, self.tout, self.zero
        self.names, self.made, self.row, self.inside, self.keys, self.refs = there["names"], there["made"], True, False, set(), []
        try:
            return work(), there["name"]
        finally:
            self.names, self.made, self.row, self.inside, self.keys, self.refs, self.over, self.tout, self.zero = kept

    def ahead(self) -> str:
        """The name of the query a Lookup reads: its last argument, looked at before the others."""
        deep, at = 1, self.at
        while at < len(self.items) and deep:
            deep += {"(": 1, ")": -1}.get(self.items[at].group("op") or "", 0)
            at += 1
        name = self.items[at - 2].group("text") if at - 2 >= self.at else None
        if not name:
            raise Unsaid("la requête à lire n’est pas nommée")
        return name[1:-1]

    def looked_up(self):
        """`Lookup(here, there, value, "DataSet")`: a column of its own, which the formula then reads."""
        dataset = self.ahead()
        key = self.either()[0]
        self.need(",")

        def there():
            match = self.either()[0]
            self.need(",")
            return match, self.either()[0]
        (match, value), name = self.elsewhere(dataset, there)
        self.need(",")
        self.at += 1
        self.need(")")
        return self.brought({"dataset": name, "key": key, "match": match, "value": value})

    def brought(self, spec: dict):
        name = self.scope["bring"](spec, list(self.refs))
        self.refs.append(name)
        return f"[{name}]", ATOM

    def added_up(self, low: str):
        if self.inside:
            raise Unsaid("un total dans un total")
        try:
            other = self.ahead().lower()
        except Unsaid:
            other = ""
        if other in self.scope["datasets"] and other != self.scope["dataset"].lower():
            value, name = self.elsewhere(other, lambda: self.either()[0])
            self.need(",")
            self.at += 1
            self.need(")")
            return self.brought({"dataset": name, "value": f"{_AGG[low]}({value}; TOUT)"})
        self.inside = True
        value = self.either()[0]
        self.inside = False
        tout = False
        if self.op(","):
            k, v = self.kind()
            self.at += 1
            name = v[1:-1].lower() if k == "text" else v.lower()
            if name == self.scope["dataset"].lower():
                tout = True
            elif name != self.scope.get("group", "").lower():
                raise Unsaid(f"total sur un autre groupe (« {v.strip(chr(34))} »)")
            if self.op(","):
                self.either()
        self.need(")")
        self.over = True
        self.tout |= tout
        return f"{_AGG[low]}({value}{'; TOUT' if tout else ''})", ATOM


def translate(source: str, names: dict, made: dict, scope: dict, row: bool, keys=()) -> Said:
    """`source` as a formula. `row`: read line by line; otherwise over a group whose own columns are `keys`."""
    vb = _Vb(source, names, made, scope, row, keys)
    text = vb.whole()
    return Said(text, list(dict.fromkeys(vb.refs)), vb.over, vb.tout, vb.zero, vb.line)
