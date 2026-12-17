"""Owner, 2026-12-16: « fix those loops, add a timeout or something, I don't want the refresh to run infinitely ».
Six charts of 393, 408 and 426 were asked again at every pass: two recordings of one chart share a cache key, the
first ran the Oracle query (which stopped at Oracle's 15-minute limit: a failure, tried DAILY_TRIES times), the second
waited for it and read the OLD result as a success, so it never stopped. Without Redis, Superset or a network:

    python -m pytest tools/migrate/cache-rules-119/test_no_endless_retries.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import devkit_refresh as d  # noqa: E402
from test_schedules import FakeRedis, refresher  # noqa: E402

DAY = 86400


class Store(FakeRedis):
    def __init__(self):
        super().__init__()
        self.kv: dict = {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    def get(self, k):
        return self.kv.get(k)

    def exists(self, k):
        return int(k in self.kv or self.ttls.get(k, -2) != -2)

    def eval(self, *_):
        return 0

    def delete(self, k):
        self.h.pop(k, None)
        self.kv.pop(k, None)

    def pipeline(self):
        return self                     # summarise(): delete / hset / set, then execute

    def execute(self):
        return []


def entry(slice_id: int, daily: bool = True, dash: int = 393, extra: str = "") -> dict:
    return {"kind": "data", "path": "/api/v1/chart/data", "daily": daily, "dash": dash, "seen": time.time(),
            "body": {"form_data": {"slice_id": slice_id, "x": extra},
                     "queries": [{"metrics": [f"m{slice_id}"], "filters": []}]}}


def setup(state: dict | None = None):
    r = refresher({})
    r.store = Store()
    r.timeout = 0                       # the B4 wait ends at once in a test
    r.cutoff = None                     # the 12:00 cut-off is not under test: same result at any hour of the day
    r.parallel = 2
    r.dataset_of = lambda e: None
    r.state = state or {}
    return r


def fp_of(e: dict) -> str:
    return d._fingerprint("data", [e["path"], e["body"], None])


def test_a_copy_reading_an_old_result_counts_as_a_failed_try_and_stops():
    e = entry(11240)
    fp = fp_of(e)
    r = setup({fp: {"keys": ["k1"], "read_at": time.time() - 2 * DAY}})
    r.store.kv[d.LOCK_PREFIX + "k1"] = "another run"                # the twin holds the query
    r.ask = lambda entry, force: (["k1"], 2 * DAY)                    # it ended: the cache still holds the old result
    sched = r.schedule_of(e)
    for i in range(d.MAX_TRIES_PER_RUN):
        assert r.due(fp, sched, time.time()) == "daily run"
        _, outcome, _ = r.run_one(fp, e, "daily run", sched)
        assert outcome.startswith("failed: the same query ran elsewhere"), outcome
        assert r.state[fp]["fails"] == i + 1
        r.state[fp]["failed_at"] = time.time() - 700                  # past the ten-minute pause
    assert r.due(fp, sched, time.time()) is None                      # done for this run: no endless pass
    assert r.pending_since(fp, e, time.time()) is None                # and Santé no longer waits for it


def test_a_copy_reading_a_fresh_result_is_a_read():
    e = entry(11240)
    fp = fp_of(e)
    r = setup({fp: {"keys": ["k1"], "read_at": time.time() - 2 * DAY}})
    r.store.kv[d.LOCK_PREFIX + "k1"] = "another run"
    r.ask = lambda entry, force: (["k1"], 5.0)                        # the twin filled it seconds ago
    _, outcome, _ = r.run_one(fp, e, "daily run", r.schedule_of(e))
    assert outcome == "read (same query was running)"
    assert r.state[fp]["read_at"] > time.time() - 60


def test_any_scheduled_request_is_asked_at_most_three_times_per_run_whatever_comes_back():
    # a local chart whose result never lands in the cache (« gone from the cache » after every refresh)
    e = entry(500, daily=False, dash=12)
    fp = fp_of(e)
    r = setup({fp: {"keys": ["gone"], "read_at": time.time() - 60}})
    r.ask = lambda entry, force: (["gone"], 0.0)
    sched = r.schedule_of(e)
    n = 0
    while r.due(fp, sched, time.time()) and n < 50:
        r.run_one(fp, e, "gone from the cache", sched)
        n += 1
    assert n == d.MAX_TRIES_PER_RUN
    assert fp in r.capped
    # the next run asks it again
    tomorrow = r.run_window(sched, time.time()) + DAY + 3600
    assert r.due(fp, sched, tomorrow) == "gone from the cache"


def test_an_interval_counts_per_period_so_refresh_15m_is_not_cut():
    sched = d.parse_schedule(["15m"], "tag")[0]
    r = setup()
    st: dict = {}
    t0 = (int(time.time()) // 900) * 900
    for q in range(8):                                                # two hours, one run a quarter
        now = t0 + q * 900 + 10
        assert not r.tried_out(st, sched, now)
        r.count_try(st, sched, now)


def test_a_good_read_clears_the_last_error_text():
    e = entry(13721, dash=476)
    fp = fp_of(e)
    r = setup({fp: {"keys": ["k"], "read_at": 0, "error": "400 Client Error: BAD REQUEST", "fails": 0}})
    del r.state[fp]["read_at"]
    r.ask = lambda entry, force: (["k"], 0.0)
    r.run_one(fp, e, "first look", r.schedule_of(e))
    assert r.state[fp]["error"] is None


def test_re_query_now_is_not_counted():
    e = entry(11240)
    fp = fp_of(e)
    r = setup({fp: {"keys": ["k1"], "read_at": time.time() - 2 * DAY}})
    r.ask = lambda entry, force: (["k1"], 0.0)
    for _ in range(5):
        r.run_one(fp, e, "asked now", r.schedule_of(e))
    assert "tries" not in r.state[fp]


def test_a_twin_counts_its_share():
    a, b = entry(11520, extra="a"), entry(11520, extra="b")          # two recordings of one query (B4)
    fa, fb = fp_of(a), fp_of(b)
    assert fa != fb and d._same_query(dict(a, dash=None)) == d._same_query(dict(b, dash=None))
    r = setup({fa: {"keys": ["k"], "read_at": 0}, fb: {"keys": ["k"], "read_at": 0}})
    r.ask = lambda entry, force: (["k"], 0.0)
    sched = r.schedule_of(a)
    todo = [(fa, a, "daily run", sched), (fb, b, "daily run", sched)]
    r.run_unique(todo, lambda t: r.run_one(*t), lambda t, res: None)
    assert r.state[fa]["tries"] == 1 and r.state[fb]["tries"] == 1


# ── 2026-12-17: « re-query now » crashed on twins (« tuple index out of range ») and left « en cours » for ever ──
def test_re_query_now_with_twins_does_not_crash_and_counts_nothing():
    a, b = entry(13954, dash=480, extra="a"), entry(13954, dash=480, extra="b")
    fa, fb = fp_of(a), fp_of(b)
    r = setup({fa: {"keys": ["k"], "read_at": 0}, fb: {"keys": ["k"], "read_at": 0}})
    r.ask = lambda entry, force: (["k"], 0.0)
    done = []
    # the « re-query now » list: (fp, entry) pairs, as now_worker builds it
    r.run_unique([(fa, a), (fb, b)], lambda t: r.run_one(t[0], t[1], "asked now", r.schedule_of(t[1])),
                 lambda t, res: done.append(res[1]))
    assert sorted(done) == ["refreshed", "same query"]
    assert "tries" not in r.state[fa] and "tries" not in r.state[fb]


def test_only_a_request_that_would_run_again_is_called_capped():
    e = entry(11520, dash=408)
    fp = fp_of(e)
    r = setup({fp: {"keys": ["k"], "read_at": time.time()}})     # fresh: not due
    sched = r.schedule_of(e)
    st = r.state[fp]
    for _ in range(d.MAX_TRIES_PER_RUN):
        r.count_try(st, sched, time.time())
    assert r.due(fp, sched, time.time()) is None
    assert fp not in getattr(r, "capped", set())
    st["read_at"] = 0                                             # now it would be asked again: capped
    assert r.due(fp, sched, time.time()) is None and fp in r.capped


def test_progress_left_running_is_closed():
    r = setup()
    r.store.hset(d.PROGRESS_KEY, "375", json.dumps({"state": "running", "total": 41, "done": 40, "failed": 0}))
    r.store.hset(d.PROGRESS_KEY, "12", json.dumps({"state": "done", "total": 3, "done": 3, "failed": 0}))
    r.close_progress(None, "the refresher restarted while it ran")
    rows = {k: json.loads(v) for k, v in r.store.hgetall(d.PROGRESS_KEY).items()}
    assert rows["375"]["state"] == "done" and "restarted" in rows["375"]["stopped"]
    assert "stopped" not in rows["12"]


def test_an_answer_with_no_cache_key_counts_as_in_the_cache():
    # 243's « granularité »: a time-grain filter, answered by Superset without the database, no cache key
    e = entry(0, daily=False, dash=243)
    e["body"]["form_data"] = {"native_filter_id": "NATIVE_FILTER-granularite"}
    fp = fp_of(e)
    never = entry(1, daily=False, dash=243)
    r = setup({fp: {"keys": [], "read_at": time.time() - 3600}})
    r.dashboards = {243: {"title": "KPIs 5G NSA", "schedule": r.default, "bad": []}}
    r.daily_conn = {}
    r.summarise({fp: e, fp_of(never): never}, time.time())
    row = json.loads(r.store.hget(d.DASHBOARDS_KEY, "243"))
    assert (row["cached"], row["charts"]) == (1, 2)               # the grain list counts; a view never read does not
    assert not d.Refresher.nothing_to_cache({"keys": [], "read_at": 1, "failed_at": 2})
