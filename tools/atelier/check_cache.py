"""The rules of the reports' cache, on the kit's Redis under names of their own; sources are stand-ins that count.
  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_cache.py
"""
import datetime as dt
import decimal
import json
import sys
import threading
import time
import types
import uuid

sys.path.insert(0, "/app/pythonpath")
from atelier import cache, refresh  # noqa: E402
from atelier.compiler import Compiled, Refused  # noqa: E402

bad = 0


def ok(what, cond, saw=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {saw!r}"), flush=True)


mark = f"atelier_test:{uuid.uuid4().hex[:8]}:"
for n in ("DATA", "LOCK", "SIZES", "TIMES", "REQUESTS"):
    setattr(cache, n, mark + n.lower() + (":" if n in ("DATA", "LOCK") else ""))
cache.NAMED = {"cem": "07:00"}
cache.FORCE_USERS = set()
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


def refused(db, c, how):
    try:
        kept.read(db, c, how, source())
    except cache.NotYet as why:
        return why
    return None


try:
    rows = [(decimal.Decimal("1.50"), dt.date(2026, 1, 2), dt.datetime(2026, 1, 2, 3, 4, 5, 6), None, "é", 1.5, True, b"\x00", dt.time(1, 2), 7, uuid.UUID(int=5))]
    back = cache.unpack(cache.pack(["a"], rows, 3, True, 9.5))
    ok("types come back as they went", [(type(x), x) for x in back[1][0]] == [(type(x), x) for x in rows[0]] and back[3:] == [True, 9.5], back)

    why = refused(cem, q(), How("c"))
    ok("a reader's miss on the CEM asks nothing and says when", why and not sent and why.status == 409 and "07:00" in why.message, why)
    ok("the same on Oracle", refused(ora, q(), How("c")) and not sent)
    ok("PostgreSQL is read at once", kept.read(pg, q(), How("c"), source("pg"))[1] == [("pg",)] and sent == ["pg"])
    ok("a connection named in the morning run is never read at once", not kept.is_live(base(1, "CEM", "postgresql")))
    how = How("admin", may=True)
    kept.read(cem, q(), how, source("one"))
    how2 = How("c")
    ok("once an administrator read it, readers have it", kept.read(cem, q(), how2, source("two"))[1][0][0] == "one" and sent == ["pg", "one"] and how2.at == how.at)
    ok("another value is another question", refused(cem, q(d="2026-01-01"), How("c")) and refused(cem, q("select 2"), How("c")))
    ok("1 and '1' are two questions", kept.key(cem, q(a=1)) != kept.key(cem, q(a="1")))
    ok("each person their own when the source knows who asks", kept.key(base(3, "x", "y", impersonate_user=True), q(), "a") != kept.key(base(3, "x", "y", impersonate_user=True), q(), "b"))

    time.sleep(0.02)
    click = time.time()
    kept.read(cem, q(), How("admin", click, may=True), source("two"))
    ok("a fresh reading replaces it", kept.read(cem, q(), How("c"), source())[1][0][0] == "two")
    n = len(sent)
    kept.read(cem, q(), How("admin", click, may=True), source("three"))
    ok("one click reads each question once", len(sent) == n)
    late = How("admin", time.time() + 1, may=True)
    ok("source down: the answer before is served, and said", kept.read(cem, q(), late, source(fail=True))[1][0][0] == "two" and late.late)
    try:
        kept.read(cem, q(), How(cache.ROBOT, time.time() + 1, robot=True), source(fail=True))
        ok("the run hears of the failure", False)
    except RuntimeError:
        ok("the run hears of the failure, and yesterday's answer stays", kept.read(cem, q(), How("c"), source())[1][0][0] == "two")

    n, got = len(sent), []
    crew = [threading.Thread(target=lambda: got.append(kept.read(pg, q("select slow"), How("c"), source("slow", 0.8))[1][0][0])) for _ in range(12)]
    [t.start() for t in crew]
    [t.join() for t in crew]
    ok("twelve people at once, one question", len(sent) == n + 1 and got == ["slow"] * 12, (len(sent) - n, got))
    ok("no lock left behind", not list(kept.store.scan_iter(cache.LOCK + "*")))

    left = kept.store.ttl(cache.DATA + kept.key(cem, q()))
    ok("kept until the next run and half a day", abs(left - (cache.next_run("cem") - time.time() + 43200)) < 5, left)
    at = lambda *a: dt.datetime(*a, tzinfo=cache.zone()).timestamp()  # noqa: E731
    ok("before seven, today; after, tomorrow", cache.next_run("cem", at(2026, 12, 28, 6, 59)) == at(2026, 12, 28, 7, 0) and cache.next_run("cem", at(2026, 12, 28, 7, 0)) == at(2026, 12, 29, 7, 0))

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
    ok("without Redis an administrator still reads", off.read(cem, q(), How("a", may=True), source("bare"))[1] == [("bare",)])
    try:
        off.read(cem, q(), How("c"), source())
        ok("without Redis a reader does not reach the CEM", False)
    except cache.NotYet:
        ok("without Redis a reader does not reach the CEM", True)

    # ── the run ──
    class Door:
        def __init__(self, answers=None):
            self.saw, self.now, self.most, self.answers, self.lock = [], 0, 0, answers or {}, threading.Lock()

        def ask(self, path, body, since):
            with self.lock:
                self.saw.append(body["view"])
                self.now += body["view"].startswith("cem")
                self.most = max(self.most, self.now)
            time.sleep(0.03)
            with self.lock:
                self.now -= body["view"].startswith("cem")
            return self.answers.get(body["view"], (200, None))
    refresh.CUTOFF = "12:00"
    refresh.say = lambda *_: None
    morning = at(2026, 12, 28, 7, 5)

    def fill(**more):
        kept.store.delete(cache.REQUESTS)
        for i in range(9):
            kept.note("run", {"view": f"cem{i}"}, "cem")
        for i in range(3):
            kept.note("run", {"view": f"ora{i}"}, "Oracle")
        rows = {k: json.loads(v) for k, v in kept.store.hgetall(cache.REQUESTS).items()}
        for k, e in rows.items():
            e.update(seen=morning - 3600, **more)
            kept.store.hset(cache.REQUESTS, k, json.dumps(e))
    fill()
    door = Door()
    did = refresh.run(kept.store, door, clock=lambda: morning)
    ok("the run asks each once, the CEM three at a time", did["ok"] == 12 and len(set(door.saw)) == len(door.saw) == 12 and door.most == 3, (did, door.most))
    fill(ok=int(morning) - 60)
    ok("what is already fresh is left alone", refresh.run(kept.store, Door(), clock=lambda: morning)["ok"] == 0)
    fill()
    door = Door({"cem1": (500, "down"), "ora1": (400, "gone")})
    did = refresh.run(kept.store, door, clock=lambda: morning)
    ok("a failure is tried three times, no more", door.saw.count("cem1") == 3 and did["failed"] == 3, did)
    again = Door({"cem1": (500, "down")})
    ok("and not again before tomorrow", refresh.run(kept.store, again, clock=lambda: morning + 600)["tired"] == 1 and "cem1" not in again.saw, again.saw)
    ok("a report that changed is forgotten", did["dropped"] == 1 and door.saw.count("ora1") == 1 and kept.store.hlen(cache.REQUESTS) == 11)
    fill()
    door = Door()
    ok("nothing starts after the cut-off", refresh.run(kept.store, door, clock=lambda: at(2026, 12, 28, 12, 1))["left"] == 12 and not door.saw)
    fill()
    for k, v in kept.store.hgetall(cache.REQUESTS).items():
        kept.store.hset(cache.REQUESTS, k, json.dumps(dict(json.loads(v), seen=morning - 8 * 86400)))
    ok("not opened for a week: not asked", not refresh.run(kept.store, door, clock=lambda: morning)["ok"] and not door.saw)
finally:
    for k in list(kept.store.scan_iter(mark + "*")):
        kept.store.delete(k)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
