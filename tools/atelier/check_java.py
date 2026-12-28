"""What the CEM's Java driver hands over becomes plain Python: real Java objects, a real JVM, no connection.
Run inside the kit:  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_java.py
"""
import datetime as dt
import decimal
import json
import sys

sys.path.insert(0, "/app/pythonpath")
import jpype  # noqa: E402

from atelier.api import _jsonable, _native, _python  # noqa: E402

bad = 0


def ok(what, cond, saw=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {saw!r}"))


jpype.startJVM("-Xmx64m", convertStrings=False)
J = jpype.JPackage("java")
box = lambda cls, v: jpype.JObject(v, cls)  # noqa: E731
given = [(J.math.BigDecimal("98.7654"), decimal.Decimal("98.7654")), (J.math.BigDecimal("1E+3"), decimal.Decimal("1E+3")),
         (J.math.BigInteger("12345678901234567890"), 12345678901234567890), (box(J.lang.Long, 7), 7), (box(J.lang.Integer, -3), -3),
         (box(J.lang.Double, 1.5), 1.5), (box(J.lang.Boolean, True), True), (box(J.lang.Boolean, False), False),
         (J.lang.String("Rabat"), "Rabat"), (J.sql.Timestamp.valueOf("2026-12-27 13:05:00"), dt.datetime(2026, 12, 27, 13, 5)),
         (J.sql.Date.valueOf("2026-12-27"), dt.date(2026, 12, 27))]
for java, want in given:
    got = _python(java)
    ok(f"{type(java).__name__} {want}", got == want and type(got) is type(want), (got, type(got)))
try:
    json.dumps([_jsonable(J.math.BigDecimal("1.5"))])
    ok("the failure seen on .119 is reproduced", False)
except TypeError as exc:
    ok("the failure seen on .119 is reproduced", "BigDecimal" in str(exc), str(exc))
ok("a page can write them all", json.loads(json.dumps([_jsonable(_python(j)) for j, _w in given]))[0] == 98.7654)
ok("so can a workbook", all(type(_native(_python(j))) in (int, float, str, bool, dt.date, dt.datetime) for j, _w in given))
same = [None, "x", 1, 1.5, True, decimal.Decimal("2"), dt.date(2026, 1, 1), b"z"]
ok("what is already plain is left alone", all(_python(v) is v for v in same))
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
