"""The rules of the reports' cache, on the kit's Redis under names of their own; sources are stand-ins that count.
  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_cache.py
"""
import datetime as dt
import decimal
import sys
import threading
import time
import types
import uuid

sys.path.insert(0, "/app/pythonpath")
from atelier import cache  # noqa: E402
from atelier.compiler import Compiled, Refused  # noqa: E402

bad = 0


def ok(what, cond, saw=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {saw!r}"), flush=True)


mark = f"atelier_test:{uuid.uuid4().hex[:8]}:"
for n in ("DATA", "LOCK", "FAILED", "SIZES", "TIMES"):
    setattr(cache, n, mark + n.lower() + (":" if n in ("DATA", "LOCK", "FAILED") else ""))
kept = cache.Cache()
base = lambda n, name, back, **k: types.SimpleNamespace(id=n, database_name=name, backend=back, sqlalchemy_uri=back + "://x", **k)  # noqa: E731
cem, ora, pg = base(2, "cem", "yacht"), base(11, "Oracle", "oracle"), base(1, "Local", "postgresql")
How = cache.How
sent = []


def q(sql="select 1", **p):
    return Compiled(sql=sql, params=p, grouped=False, cap=100)


def source(value="a", wait=0, fail=False):
    def ask():
        sent.append(value)
        time.sleep(wait)
        if fail:
            raise RuntimeError("the source is down")
        return ["x"], [(value,)], 5, False
    return ask


def rows_of(*a):
    names, rows, ms, cut = kept.read(*a)
    return names, [list(r) for r in rows], ms, cut


try:
    rows = [(decimal.Decimal("1.50"), dt.date(2026, 1, 2), dt.datetime(2026, 1, 2, 3, 4, 5, 6), None, "é", 1.5, True, b"\x00", dt.time(1, 2), 7, uuid.UUID(int=5))]
    back = cache.unpack(cache.pack(["a"], rows, 3, True, 9.5))
    ok("types come back as they went", [(type(x), x) for x in back[1][0]] == [(type(x), x) for x in rows[0]] and back[3:] == [True, 9.5], back)

    how = How("a")
    ok("any reader's first opening reads the CEM, and Oracle", rows_of(cem, q(), how, source("one"))[1] == [["one"]] and rows_of(ora, q(), How("a"), source("ora"))[1] == [["ora"]] and sent == ["one", "ora"])
    how2 = How("b")
    ok("the next one gets that answer, with its date", rows_of(cem, q(), how2, source("two"))[1] == [["one"]] and len(sent) == 2 and how2.at == how.at)
    rows_of(cem, q(d="2026-01-01"), How("b"), source("other"))
    ok("another value is another question", sent[-1] == "other")
    ok("1 and '1' are two questions", kept.key(cem, q(a=1)) != kept.key(cem, q(a="1")))
    ok("each person their own when the source knows who asks", kept.key(base(3, "x", "y", impersonate_user=True), q(), "a") != kept.key(base(3, "x", "y", impersonate_user=True), q(), "b"))

    time.sleep(0.02)
    click = time.time()
    rows_of(cem, q(), How("b", click), source("two"))
    ok("any reader's fresh reading replaces it, for everybody", rows_of(cem, q(), How("a"), source())[1] == [["two"]])
    n = len(sent)
    rows_of(cem, q(), How("b", click), source("three"))
    ok("one click reads each question once", len(sent) == n)
    late = How("b", time.time() + 1)
    ok("source down: the answer before is served, and said", rows_of(cem, q(), late, source(fail=True))[1] == [["two"]] and late.late)

    # ── the next day ──
    def yesterday(c, said):
        kept.put(kept.key(cem, c), [["x"], [(said,)], 5, False, cache.midnight() - 60])
    yesterday(q("select j"), "j")
    ok("an answer read yesterday at 23:59 is read again today", rows_of(cem, q("select j"), How("a"), source("j+1"))[1] == [["j+1"]] and rows_of(cem, q("select j"), How("b"), source("no"))[1] == [["j+1"]])
    yesterday(q("select k"), "k")
    one, two, n = How("a"), How("b"), len(sent)
    ok("the source down that morning: yesterday's, and said", rows_of(cem, q("select k"), one, source(fail=True))[1] == [["k"]] and one.late and one.at < cache.midnight())
    ok("the next reader is not made to wait for it again", rows_of(cem, q("select k"), two, source("k+1"))[1] == [["k"]] and two.late and len(sent) == n + 1)
    ok("unless they ask", rows_of(cem, q("select k"), How("b", time.time()), source("k+1"))[1] == [["k+1"]])
    three = How("a")
    ok("and then all is well", rows_of(cem, q("select k"), three, source())[1] == [["k+1"]] and not three.late)
    try:
        rows_of(cem, q("select never"), How("a"), source(fail=True))
        ok("nothing kept and the source down: said", False)
    except RuntimeError:
        ok("nothing kept and the source down: said", True)

    # ── the CEM's three places ──
    now, most, gate = 0, 0, threading.Lock()

    def busy():
        global now, most
        with gate:
            now += 1
            most = max(most, now)
        time.sleep(0.25)
        with gate:
            now -= 1
        return ["x"], [(1,)], 5, False

    def crowd(db, name):
        global most
        most = 0
        crew = [threading.Thread(target=lambda i=i: kept.read(db, q(f"{name} {i}"), How(str(i)), busy)) for i in range(9)]
        [t.start() for t in crew]
        [t.join() for t in crew]
        return most
    ok("nine reports on the CEM at once: three at a time, all served", crowd(cem, "crowd") == 3 and all(kept.get(kept.key(cem, q(f"crowd {i}"))) for i in range(9)), most)
    ok("PostgreSQL is not held back", crowd(pg, "crowd") > 3, most)

    n, got = len(sent), []
    crew = [threading.Thread(target=lambda: got.append(kept.read(pg, q("select slow"), How("c"), source("slow", 0.8))[1][0][0])) for _ in range(12)]
    [t.start() for t in crew]
    [t.join() for t in crew]
    ok("twelve people at once, one question", len(sent) == n + 1 and got == ["slow"] * 12, (len(sent) - n, got))
    ok("no lock left behind", not list(kept.store.scan_iter(cache.LOCK + "*")))

    left = kept.store.ttl(cache.DATA + kept.key(cem, q()))
    ok("kept to the end of tomorrow, should the source be down", abs(left - (cache.midnight(2) - time.time())) < 5, left)
    at = lambda *a: dt.datetime(*a, tzinfo=cache.zone()).timestamp()  # noqa: E731
    ok("the day turns at midnight here", cache.midnight(0, at(2026, 12, 28, 0, 0)) == cache.midnight(0, at(2026, 12, 28, 23, 59)) == at(2026, 12, 28) and cache.midnight(1, at(2026, 12, 31, 12)) == at(2027, 1, 1))

    cache.ENTRY_MAX, was = 10, cache.ENTRY_MAX
    ok("too big is answered, not kept", kept.read(pg, q("big"), How("c"), source("big"))[1] and not kept.get(kept.key(pg, q("big"))))
    cache.ENTRY_MAX = was
    cache.TOTAL_MAX, was = 200_000, cache.TOTAL_MAX
    for i in range(6):
        kept.read(pg, q(f"room {i}"), How("c"), lambda: (["x"], [(uuid.uuid4().hex,) for _ in range(3000)], 1, False))
    there = [bool(kept.get(kept.key(pg, q(f"room {i}")))) for i in range(6)]
    total = sum(int(v) for v in kept.store.hvals(cache.SIZES))
    ok("the reports keep to their part: the oldest go", there[-1] and not there[0] and total <= 200_000, (there, total))
    cache.TOTAL_MAX = was

    off = cache.Cache(types.SimpleNamespace())           # a Redis that answers nothing
    ok("without Redis a reader still reads", off.read(cem, q(), How("a"), source("bare"))[1] == [("bare",)])
finally:
    for k in list(kept.store.scan_iter(mark + "*")):
        kept.store.delete(k)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
