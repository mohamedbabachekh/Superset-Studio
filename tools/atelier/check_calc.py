"""The formula reader on its own: what it computes, what it refuses, and in which words.

Run inside the kit:  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_calc.py
"""
import datetime as dt
import sys
from decimal import Decimal

sys.path.insert(0, "/app/pythonpath")
from atelier.calc import Table  # noqa: E402
from atelier.compiler import Refused  # noqa: E402

VIEW = {"columns": [{"name": n, "label": n.title(), "type": t} for n, t in
                    (("region", "string"), ("a", "number"), ("b", "number"), ("d", "date"))]}
BASE = [{"name": "region"}, {"name": "a", "agg": "sum"}, {"name": "b", "agg": "sum"}, {"name": "d"}]
ROW = ["Casa", Decimal("10"), 4, dt.date(2026, 7, 27)]
bad = 0


def ok(what, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {extra!r}"))


def calc(formula, row=ROW):
    t = Table(VIEW, BASE + [{"name": "x", "label": "X", "formula": formula}])
    return t.finish([row])[0][0][-1]


for formula, want in {
    "[a] / [b]": 2.5, "=[a]+[b]*2": 18, "([a]+[b])*2": 28, "-[a] + 1": -9, "10 - 4 - 3": 3, "1,5 * 2": 3.0, "2.5*2": 5.0,
    "[a] / 0": None, "[a] / ([b]-4)": None, "ARRONDI([a]/3; 2)": 3.33, "arrondi(2,5)": 3, "ROUND(1234;-2)": 1200,
    "SI([a] > 5; \"Haut\"; \"Bas\")": "Haut", "IF([a]<5;1)": None, "SI([region]=\"CASA\";1;0)": 1, "[region] & \" \" & [b]": "Casa 4",
    "MIN([a];[b];7)": 4, "MAX([a];[b])": 10, "ABS(-[b])": 4, "[a] >= 10": "Oui", "[region] * 2": None,
    "SI(ET([a]>1;[b]>1);1;0)": 1, "SI(OU([a]>99;[b]>99);1;0)": 0, "SI(NON([a]>99);1;0)": 1, "[d] & \" !\"": "2026-07-27 !",
}.items():
    got = calc(formula)
    ok(formula, got == want, got)
ok("an empty cell stays empty", calc("[a] + 1", ["Casa", None, 4, None]) is None)
ok("SIVIDE fills it", calc("SIVIDE([a]; 0) + 1", ["Casa", None, 4, None]) == 1)
ok("figures that arrive as text", calc("[a] * 2", ["Casa", "12,5", 4, None]) == 25)

for formula, word in {
    "  ": "Écrivez", "[a] +": "manque une valeur", "[a] [b]": "manque peut-être un signe", "SI(1, 2, 3)": "point-virgule", "[a": "crochet",
    "\"abc": "guillemet", "SOMMES([a])": "pas une fonction", "SOMME([a]; 2)": "TOUT", "[zz]": "pas dans ce tableau", "[x]": "l’une l’autre", "ABS(1;2)": "attend",
    "(" * 60 + "1" + ")" * 60: "imbriquées", "1+" * 600 + "1": "trop longue", "__import__(\"os\")": "", "[a].b": "", "1;2": "pas à sa place",
}.items():
    try:
        ok("refused: " + formula[:24], False, calc(formula))
    except Refused as exc:
        ok("refused: " + formula[:24], word in exc.message, exc.message)

cols = [{"name": "y", "label": "Y", "formula": "[x] * 2"}, *BASE, {"name": "x", "label": "X", "formula": "[a] / [b]"}]
t = Table(VIEW, cols)
rows, totals, _ = t.finish([ROW, ["Rabat", 1, 4, None]], [None, 11, 8, None])
ok("a formula may read another one, whatever the order", rows[0][0] == 5 and rows[0][-1] == 2.5, rows)
ok("the total is the formula of the totals", totals[-1] == 11 / 8 and totals[0] == 11 / 4 and totals[1] is None, totals)
t = Table(VIEW, BASE + [{"name": "x", "formula": "[region] & [a]"}])
ok("no total for a text", t.finish([ROW], [None, 11, 8, None])[1][-1] is None)
t = Table(VIEW, BASE + [{"name": "x", "formula": "[a]"}], [{"name": "x", "dir": "desc"}], 2)
rows, _, cut = t.finish([["r", v, 0, None] for v in (1, None, 3, 2)])
ok("sorted on a formula before it is cut", [r[1] for r in rows] == [3, 2] and cut and t.sort == [] and t.limit == 10000, rows)
grow = [{"name": "c0", "formula": "[a]*[a]*[a]*[a]*[a]*[a]*[a]*[a]"}] + [
    {"name": f"c{n}", "formula": "*".join([f"[c{n-1}]"] * 40)} for n in range(1, 20)]
ok("numbers cannot grow without end", Table(VIEW, BASE + grow).finish([ROW])[0][0][-1] is None)
grow = [{"name": "c0", "formula": "\"" + "z" * 900 + "\""}] + [{"name": f"c{n}", "formula": "&".join([f"[c{n-1}]"] * 40)} for n in range(1, 20)]
ok("nor texts", len(Table(VIEW, BASE + grow).finish([ROW])[0][0][-1]) == 1000)
for name, cs in {"the name of a real column": BASE[:2] + [{"name": "b", "formula": "1"}], "nothing from the data": [{"name": "x", "formula": "1"}]}.items():
    try:
        Table(VIEW, cs)
        ok("refused: " + name, False)
    except Refused:
        ok("refused: " + name, True)
plain = [list(ROW)]
ok("without a formula nothing is touched", Table(VIEW, BASE, None, 5).finish(plain, None, True) == (plain, None, True))
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
