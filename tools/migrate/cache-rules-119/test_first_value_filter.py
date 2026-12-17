"""Owner, 2026-12-15: « Health Check – CEM Sources » showed « pas encore en cache » every morning, the 07:00 run having
refilled only the days someone had opened (04, 08, 09/12) while « Jour contrôlé » (default: first value, the latest
day) opened on 14/12. Also asked that day: the health checks at 06:00 (a refresh:06:00 tag, CEM charts included) and
the CEM queries three at a time. Without Redis, Superset or a network:

    python -m pytest tools/migrate/cache-rules-119/test_first_value_filter.py
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import devkit_refresh as d  # noqa: E402
from test_schedules import FakeRedis, refresher  # noqa: E402

FILTER = "NATIVE_FILTER-hc-cem-jour"
COL = "jour_controle"


class Store(FakeRedis):
    def set(self, k, v):
        self.h.setdefault("_kv", {})[k] = v

    def get(self, k):
        return self.h.get("_kv", {}).get(k)


def chart(slice_id: int, day: str | None, made=None) -> dict:
    clause = [{"col": COL, "op": "IN", "val": [day]}] if day else []
    e = {"kind": "data", "path": "/api/v1/chart/data", "daily": True, "daily_conn": "cem", "dash": 375, "seen": 1,
         "body": {"form_data": {"slice_id": slice_id, "extra_form_data": {"filters": [dict(c) for c in clause]}},
                  "queries": [{"filters": [dict(c) for c in clause], "metrics": [f"m{slice_id}"]}]}}
    if made:
        e["made"] = made
    return e


def options() -> dict:
    return {"kind": "data", "path": "/api/v1/chart/data", "daily": True, "daily_conn": "cem", "dash": 375, "seen": 1,
            "body": {"form_data": {"native_filter_id": FILTER, "groupby": [COL]}, "queries": [{"row_limit": 1000}]}}


def day_of(e: dict) -> str | None:
    f = [c for c in e["body"]["queries"][0].get("filters") or [] if c["col"] == COL]
    return f[-1]["val"][0] if f else None


def setup(values: list[str], tags=None):
    r = refresher(tags or {})
    r.store = Store()
    r.parallel = 2
    r.daily_conn = {"cem": d.Schedule(0, ("07:00",), "daily")}
    r.dashboard_filters = lambda dash: [{"id": FILTER, "col": COL, "first": True, "default": None,
                                         "scope": None, "all_but": set()}]
    r.filter_values = lambda e, force, fp: list(values)
    r.dataset_of = lambda e: 1
    return r


def entries_of(*es) -> dict:
    return {d._fingerprint("data", [e["path"], e["body"], None]): e for e in es}


# 60 days offered, latest first: more than DEVKIT_FILTER_MAX_VALUES (50), as on the CEM's « Jour contrôlé »
DAYS_14 = [f"2026-{m:02d}-{x:02d}" for m, x in [(12, i) for i in range(14, 0, -1)] + [(11, i) for i in range(30, 0, -1)]
           + [(10, i) for i in range(31, 15, -1)]]
DAYS_15 = ["2026-12-15"] + DAYS_14


def test_the_default_day_is_added_beside_the_recorded_days():
    r = setup(DAYS_14)
    entries = entries_of(options(), chart(10977, "2026-12-08"), chart(10977, "2026-12-09"), chart(10971, "2026-12-04"))
    r.expand_filters(entries, force=False)
    added = [e for e in entries.values() if e.get("made") == "default"]
    assert sorted((e["body"]["form_data"]["slice_id"], day_of(e)) for e in added) == [(10971, "2026-12-14"),
                                                                                      (10977, "2026-12-14")]
    # the page sends the value twice: both carry today's
    for e in added:
        assert e["body"]["form_data"]["extra_form_data"]["filters"][0]["val"] == ["2026-12-14"]
    # the recorded days stay (B3 decides whether they are re-queried); a default copy is always wanted
    assert sorted(day_of(e) for e in entries.values() if e.get("made") is None and day_of(e)) == [
        "2026-12-04", "2026-12-08", "2026-12-09"]
    assert all(r.wanted("x", e) for e in added)
    # new copies are due in the run that made them
    assert all(r.state[fp] == {"new_at": 0} for fp, e in entries.items() if e.get("made") == "default")


def test_next_day_the_copy_moves_on():
    r = setup(DAYS_14)
    entries = entries_of(options(), chart(10977, "2026-12-08"))
    r.expand_filters(entries, force=False)
    r.filter_values = lambda e, force, fp: list(DAYS_15)
    r.expand_filters(entries, force=False)
    assert sorted(day_of(e) for e in entries.values() if e.get("made") == "default") == ["2026-12-15"]
    assert sorted(day_of(e) for e in entries.values() if day_of(e)) == ["2026-12-08", "2026-12-15"]


def test_nothing_added_when_the_recorded_request_is_already_on_the_default_day():
    r = setup(DAYS_14)
    entries = entries_of(options(), chart(10977, "2026-12-14"))
    st = r.expand_filters(entries, force=False)
    assert st["added"] == 0 and not any(e.get("made") == "default" for e in entries.values())


def test_values_not_read_change_nothing():
    r = setup(DAYS_14)
    r.filter_values = lambda e, force, fp: None
    entries = entries_of(options(), chart(10977, "2026-12-08"), chart(10977, "2026-12-13", made="default"))
    n = len(entries)
    r.expand_filters(entries, force=False)
    assert len(entries) == n


def test_a_chart_the_filter_does_not_reach_is_left_alone():
    r = setup(DAYS_14)
    entries = entries_of(options(), chart(10999, None))
    st = r.expand_filters(entries, force=False)
    assert st["added"] == 0


# ── refresh:06:00 on a health check ──
SIX, _ = d.parse_schedule(["06:00"], "tag")


def test_a_time_tag_sets_the_cem_charts_time_and_reads_the_filters_at_that_time():
    r = setup(DAYS_14, {375: SIX})
    e = chart(10977, "2026-12-14")
    assert r.schedule_of(e).at == ("06:00",)
    assert r.own_time_dash(375)
    # without a tag: the CEM's own 07:00; an interval shorter than six hours is ignored on the CEM
    assert setup(DAYS_14).schedule_of(e).at == ("07:00",)
    assert setup(DAYS_14, {375: d.parse_schedule(["30m"], "tag")[0]}).schedule_of(e).at == ("07:00",)
    assert not setup(DAYS_14, {375: d.parse_schedule(["07:00"], "tag")[0]}).own_time_dash(375)
    assert not setup(DAYS_14, {375: d.parse_schedule(["weekly"], "tag")[0]}).own_time_dash(375)
    # the morning expansion leaves it to its own time
    st = r.expand_filters(entries_of(options(), chart(10977, "2026-12-08")), force=False)
    assert 375 not in st["dashboards"]
    st = r.expand_filters(entries_of(options(), chart(10977, "2026-12-08")), force=False, only={375})
    assert st["dashboards"][375]["added"] == 1


# ── refresh:6h on an Oracle health check (365, owner 2026-12-15: « every 6 hours ») ──
def test_six_hours_on_oracle_runs_at_four_times_and_reads_the_filters_each_time():
    tag = d.parse_schedule(["6h"], "tag")[0]
    r = setup(DAYS_14, {375: tag})
    r.daily = d.Schedule(0, ("07:00",), "daily")
    oracle = dict(chart(10977, "2026-12-14"), daily_conn=None)
    assert r.schedule_of(oracle) == d.Schedule(0, ("00:00", "06:00", "12:00", "18:00"), "daily")
    assert r.schedule_of(chart(10977, "2026-12-14")).at == ("00:00", "06:00", "12:00", "18:00")   # CEM too
    assert r.own_time_dash(375) and r.dash_times(375) == ("00:00", "06:00", "12:00", "18:00")
    assert d.fr_label(r.schedule_of(oracle)) == "Chaque jour à 00:00, 06:00, 12:00 et 18:00"
    # 12h → 00:00 and 12:00; shorter than six hours: ignored on Oracle (07:00), no own expansion
    assert setup(DAYS_14, {375: d.parse_schedule(["12h"], "tag")[0]}).dash_times(375) == ("00:00", "12:00")
    short = setup(DAYS_14, {375: d.parse_schedule(["2h"], "tag")[0]})
    short.daily = r.daily
    assert short.schedule_of(oracle).at == ("07:00",) and not short.own_time_dash(375)


# ── the CEM three at a time ──
def test_cem_runs_on_three_lines(monkeypatch):
    monkeypatch.setattr(d, "CEM_PARALLEL", 3)
    r = setup(DAYS_14)
    running, peak, lock = [0], [0], threading.Lock()

    def call(t):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.2)
        with lock:
            running[0] -= 1
        return "ok"

    handled = []
    todo = [(str(i), chart(1, None), "daily run", None) for i in range(7)]
    r.run_all(todo, call, lambda t, res: handled.append(t[0]))
    assert sorted(handled) == [str(i) for i in range(7)]
    assert peak[0] == 3                              # three at once, never more (a wall-clock bound was flaky)


def test_cem_one_line_by_default(monkeypatch):
    monkeypatch.setattr(d, "CEM_PARALLEL", 1)
    r = setup(DAYS_14)
    running, peak, lock = [0], [0], threading.Lock()

    def call(t):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return "ok"

    r.run_all([(str(i), chart(1, None), "daily run", None) for i in range(4)], call, lambda t, res: None)
    assert peak[0] == 1
