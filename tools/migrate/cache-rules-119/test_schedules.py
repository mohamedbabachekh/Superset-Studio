"""Weekly and monthly refresh (owner, 2026-12-12): « beside the daily 07:00, weekly each Monday at 13:00 and monthly
each 1st at 19:00 ». The refresher's rules for them, without Redis, Superset or a network:

    python -m pytest tools/migrate/cache-rules-119/test_schedules.py

Times are local (the refresher runs in Africa/Casablanca); 2026-12-14 is a Monday.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import devkit_refresh as d  # noqa: E402


def at(y, mo, day, h=0, mi=0) -> float:
    return dt.datetime(y, mo, day, h, mi).astimezone().timestamp()


def local(ts: float) -> tuple:
    t = dt.datetime.fromtimestamp(ts).astimezone()
    return t.year, t.month, t.day, t.hour, t.minute


class FakeRedis:
    def __init__(self):
        self.h: dict[str, dict] = {}
        self.ttls: dict[str, int] = {}

    def ttl(self, k):
        return self.ttls.get(k, -2)

    def hset(self, name, key=None, value=None, mapping=None):
        self.h.setdefault(name, {}).update(mapping or {key: value})

    def hgetall(self, name):
        return dict(self.h.get(name, {}))

    def hdel(self, name, *keys):
        for k in keys:
            self.h.get(name, {}).pop(k, None)

    def hget(self, name, key):
        return self.h.get(name, {}).get(key)

    def smembers(self, _):
        return set()


WEEKLY, _ = d.parse_schedule(["weekly"], "tag")
MONTHLY, _ = d.parse_schedule(["monthly"], "tag")
HOURLY, _ = d.parse_schedule(["1h"], "tag")


def refresher(tags: dict[int, d.Schedule]) -> d.Refresher:
    r = object.__new__(d.Refresher)
    r.store = FakeRedis()
    r.state = {}
    r.daily = d.Schedule(0, ("07:00",), "daily")
    r.daily_conn = {}
    r.cutoff = (12, 0)
    r.default = d.Schedule(0, ("07:00",), "default")
    r.dashboards = {i: {"title": f"d{i}", "schedule": s, "bad": []} for i, s in tags.items()}
    r.keep_days = r.keep_days_tagged = 60
    r.max_entries = 5000
    r.saved = "unused"
    return r


ORACLE = {"dash": 1, "daily": True, "daily_v": 2, "kind": "data", "body": {}}
LOCAL = {"dash": 1, "daily": False, "daily_v": 2, "kind": "data", "body": {}}


# ── the tags and their times ──
def test_weekly_is_monday_1300_and_monthly_the_1st_1900():
    assert WEEKLY.at == ("mon@13:00",) and MONTHLY.at == ("d1@19:00",)
    assert d.fr_label(WEEKLY) == "Chaque lundi à 13:00"
    assert d.fr_label(MONTHLY) == "Le 1er du mois à 19:00"
    assert d.fr_label(HOURLY) == "Toutes les heures"


def test_next_weekly_run():
    assert local(d.next_refresh(WEEKLY, 0, at(2026, 12, 12, 10))) == (2026, 12, 14, 13, 0)    # Saturday → Monday
    assert local(d.next_refresh(WEEKLY, 0, at(2026, 12, 14, 12, 59))) == (2026, 12, 14, 13, 0)
    assert local(d.next_refresh(WEEKLY, 0, at(2026, 12, 14, 13, 1))) == (2026, 12, 21, 13, 0)


def test_next_monthly_run_across_month_and_year_ends():
    assert local(d.next_refresh(MONTHLY, 0, at(2026, 12, 12))) == (2027, 1, 1, 19, 0)
    assert local(d.next_refresh(MONTHLY, 0, at(2027, 1, 1, 18, 59))) == (2027, 1, 1, 19, 0)
    assert local(d.next_refresh(MONTHLY, 0, at(2027, 1, 31, 20))) == (2027, 2, 1, 19, 0)
    assert local(d.next_refresh(MONTHLY, 0, at(2027, 2, 1, 19, 1))) == (2027, 3, 1, 19, 0)    # February: 28 days


# ── which schedule a chart request follows ──
def test_oracle_on_a_weekly_dashboard_runs_on_its_day_not_every_morning():
    r = refresher({1: WEEKLY})
    assert r.schedule_of(ORACLE) == d.Schedule(0, ("mon@13:00",), "daily")
    assert r.schedule_of(LOCAL) == WEEKLY


def test_an_interval_is_ignored_on_oracle_and_honoured_on_local_sources():
    r = refresher({1: HOURLY})
    assert r.schedule_of(ORACLE) == r.daily            # owner's rule 2026-12-01: Oracle once a day
    assert r.schedule_of(LOCAL) == HOURLY


# ── when an Oracle request of a weekly dashboard is re-queried ──
def _read(r, fp, when, keys_alive=True):
    r.state[fp] = {"keys": ["k1"], "read_at": when}
    if keys_alive:
        r.store.ttls[d.DATA_PREFIX + "k1"] = 600000


def test_weekly_oracle_waits_for_monday_then_runs():
    r = refresher({1: WEEKLY})
    sched = r.schedule_of(ORACLE)
    _read(r, "fp", at(2026, 12, 14, 13, 5))
    assert r.due("fp", sched, at(2026, 12, 15, 7, 30)) is None           # Tuesday's 07:00 run leaves it
    assert r.due("fp", sched, at(2026, 12, 18, 7, 30)) is None
    assert r.due("fp", sched, at(2026, 12, 21, 13, 0) + 30) == "daily run"


def test_a_weekly_result_redis_lost_comes_back_the_next_morning_not_next_week():
    r = refresher({1: WEEKLY})
    sched = r.schedule_of(ORACLE)
    _read(r, "fp", at(2026, 12, 14, 13, 5), keys_alive=False)
    assert r.due("fp", sched, at(2026, 12, 14, 15)) is None              # the same afternoon: no Oracle query
    assert r.due("fp", sched, at(2026, 12, 15, 7, 1)) == "catch-up"      # Tuesday's 07:00 run fills it again


def test_a_view_never_filled_waits_for_the_next_morning():
    r = refresher({1: MONTHLY})
    sched = r.schedule_of(ORACLE)
    assert r.due("new", sched, at(2026, 12, 12, 15)) is None             # recorded at 15:00: nothing at once
    assert r.due("new", sched, at(2026, 12, 13, 7, 1)) == "catch-up"


def test_the_runs_are_not_cut_off_at_noon_on_their_own_day():
    r = refresher({1: WEEKLY, 2: MONTHLY})
    w, m = r.schedule_of(ORACLE), r.schedule_of(dict(ORACLE, dash=2))
    assert not r.past_cutoff(ORACLE, w, at(2026, 12, 14, 13, 30))
    assert not r.past_cutoff(ORACLE, w, at(2026, 12, 14, 23))
    assert r.past_cutoff(ORACLE, w, at(2026, 12, 15, 12, 1))              # ends at the next day's cut-off
    assert not r.past_cutoff(ORACLE, m, at(2027, 1, 1, 23))
    assert r.past_cutoff(ORACLE, m, at(2027, 1, 2, 12, 1))


# ── B3: what a monthly run re-queries ──
def test_monthly_run_requeries_what_was_opened_three_weeks_ago():
    r = refresher({1: MONTHLY})
    e = dict(ORACLE, seen=time.time() - 25 * 86400)
    _read(r, "fp", time.time() - 30 * 86400)
    assert r.wanted("fp", e, r.schedule_of(e))                          # two periods: 62 days
    assert not r.wanted("fp", e, r.daily)                                # a daily dashboard: 7 days, as before


# ── the list's limit ──
def test_weekly_and_monthly_requests_are_dropped_last():
    r = refresher({1: d.Schedule(0, ("07:00",), "default"), 2: MONTHLY})
    old = time.time() - 40 * 86400
    # four different queries (the same query recorded twice would be merged into one before the limit applies)
    reqs = {f"daily{i}": dict(ORACLE, dash=1, seen=time.time() - i, body={"queries": [{"n": i}]}) for i in range(3)}
    reqs["monthly"] = dict(ORACLE, dash=2, seen=old, body={"queries": [{"n": "m"}]})
    r.store.hset(d.REQUESTS_KEY, mapping={k: json.dumps(v) for k, v in reqs.items()})
    r.max_entries = 2
    kept = r.load()
    assert "monthly" in kept and len(kept) == 2


# ── the tag removed: back to the daily 07:00 (owner, 2026-12-12) ──
def test_removing_the_weekly_tag_brings_back_the_daily_0700_run():
    r = refresher({1: WEEKLY})
    _read(r, "fp", at(2026, 12, 14, 13, 5))                              # Monday's weekly run
    r.dashboards[1]["schedule"] = r.default                              # the tag is removed on Wednesday 15:00
    sched = r.schedule_of(ORACLE)
    assert sched == r.daily
    assert r.due("fp", sched, at(2026, 12, 16, 15)) == "daily run"
    assert r.past_cutoff(ORACLE, sched, at(2026, 12, 16, 15))           # after 12:00: it waits for the morning
    assert r.due("fp", sched, at(2026, 12, 17, 7, 1)) == "daily run"
    assert not r.past_cutoff(ORACLE, sched, at(2026, 12, 17, 7, 1))     # Thursday 07:00: re-queried
    _read(r, "fp", at(2026, 12, 17, 7, 5))
    assert r.due("fp", sched, at(2026, 12, 17, 15)) is None
    assert r.due("fp", sched, at(2026, 12, 18, 7, 1)) == "daily run"    # and every morning after


def test_removing_the_tag_in_the_morning_requeries_at_once():
    r = refresher({1: WEEKLY})
    _read(r, "fp", at(2026, 12, 14, 13, 5))
    r.dashboards[1]["schedule"] = r.default                              # removed Wednesday 09:00
    sched = r.schedule_of(ORACLE)
    assert r.due("fp", sched, at(2026, 12, 16, 9)) == "daily run"
    assert not r.past_cutoff(ORACLE, sched, at(2026, 12, 16, 9))
