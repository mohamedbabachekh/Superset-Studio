"""« Données pas encore en cache : ce graphique sera rempli … » says WHEN (owner, 2026-12-12: it said 07:00 even when a
tag fills the view at another time). The refresher publishes, per dashboard, when a view never filled yet will be
filled (Refresher.fill_time); Superset's refusal prints it (fill_words). These tests hold the prediction to the
refresher's own decisions: for every tag, source and start time, the predicted time IS the first pass that fills it.

    python -m pytest tools/migrate/cache-rules-119/test_fill_message.py
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import devkit_refresh as d  # noqa: E402
from test_all_tags import SOURCES, TAGS  # noqa: E402
from test_schedules import at, refresher  # noqa: E402

STARTS = [at(2026, 12, 12, 10), at(2026, 12, 14, 8), at(2026, 12, 14, 15), at(2026, 12, 31, 20)]
STEP = 300


def first_fill(r, e, start):
    """The first 5-minute step at which the scheduled pass would query this never-filled view (pass_once's order)."""
    now = start
    while now < start + 40 * 86400:
        sched = r.schedule_of(e)
        why = r.due("new", sched, now)
        if why == "daily run" and r.past_cutoff(e, sched, now):
            why = None
        if why == "catch-up" and e.get("daily") and r.past_cutoff(e, d.Schedule(0, r.daily.at, "daily"), now):
            why = None
        if why:
            return now
        now += STEP
    return None


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("source", list(SOURCES))
@pytest.mark.parametrize("tag", TAGS)
def test_predicted_fill_is_the_first_pass_that_fills(tag, source, start):
    sched_tag, bad = d.parse_schedule([tag], "tag") if tag else (None, [])
    assert not bad
    r = refresher({1: sched_tag} if tag else {})
    r.default = d.Schedule(0, ("07:00",), "default")
    r.daily_conn = {"cem": d.Schedule(0, ("07:00",), "daily")}
    e = dict(SOURCES[source], dash=1, seen=start)
    predicted = r.fill_time(1, bool(e.get("daily")), e.get("daily_conn"), start)
    actual = first_fill(r, e, start)
    if predicted == "off":
        assert actual is None
    elif predicted == "soon":
        assert actual is not None and actual - start <= STEP
    else:
        assert actual is not None
        # the pass sees a time at its next 5-minute step: the prediction is the scheduled time itself
        assert 0 <= actual - predicted < STEP, (dt.datetime.fromtimestamp(predicted), dt.datetime.fromtimestamp(actual))


def test_words(monkeypatch):
    # Morocco = UTC since 2026-09-20; a PC's own tzdata package may predate it (the server reads its current files)
    monkeypatch.setenv("DEVKIT_TZ", "UTC")
    now = at(2026, 12, 12, 10)
    assert d.fill_words(at(2026, 12, 12, 18), now) == "aujourd'hui à 18:00"
    assert d.fill_words(at(2026, 12, 13, 7), now) == "demain à 07:00"
    assert d.fill_words(at(2026, 12, 14, 13), now) == "lundi 14/12 à 13:00"
    assert d.fill_words(at(2027, 1, 1, 19), now) == "vendredi 01/01 à 19:00"
    assert d.fill_words("soon", now) == "dans quelques minutes"
    assert d.fill_words("off", now) is None
    assert d.fill_words(None, now) is None


def test_weekly_dashboard_new_oracle_view_on_monday_morning_waits_for_1300_not_tuesday(monkeypatch):
    monkeypatch.setenv("DEVKIT_TZ", "UTC")
    r = refresher({1: d.parse_schedule(["weekly"], "tag")[0]})
    assert d.fill_words(r.fill_time(1, True, None, at(2026, 12, 14, 8)), at(2026, 12, 14, 8)) == "aujourd'hui à 13:00"
    assert d.fill_words(r.fill_time(1, True, None, at(2026, 12, 12, 10)), at(2026, 12, 12, 10)) == "demain à 07:00"


def test_every_request_hook_takes_no_argument():
    """2026-12-12: a helper slipped between `@app.before_request` and the function it decorated, so Flask ran the
    helper on every request and Superset answered 500 to all. Every hook install() registers must take no argument."""
    import ast
    src = (Path(__file__).resolve().parent / "devkit_refresh.py").read_text(encoding="utf-8")
    hooks = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef):
            for dec in node.decorator_list:
                name = ast.unparse(dec)
                if name.startswith("app.before_request") or name.startswith("app.after_request"):
                    hooks.append((node.name, name, len(node.args.args)))
    assert hooks, "no request hook found"
    for fn, dec, nargs in hooks:
        want = 1 if dec.startswith("app.after_request") else 0
        assert nargs == want, f"{fn} under @{dec} takes {nargs} argument(s)"


# ── « En retard » on SharpSight ▸ Santé (2026-12-13) ──
def test_pending_only_while_the_run_still_owes_it():
    from test_schedules import ORACLE, _read
    r = refresher({})
    r.default = d.Schedule(0, ("07:00",), "default")
    e = dict(ORACLE, dash=1, seen=at(2026, 12, 13, 9))
    _read(r, "fp", at(2026, 12, 12, 7, 30))                         # yesterday's data
    assert r.pending_since("fp", e, at(2026, 12, 13, 9, 30)) == at(2026, 12, 13, 7)   # owed since 07:00 today
    _read(r, "fp", at(2026, 12, 13, 7, 20))                         # read this morning
    assert r.pending_since("fp", e, at(2026, 12, 13, 9, 30)) is None
    old = dict(e, seen=at(2026, 11, 1))                             # B3: not opened for 6 weeks: left on its data
    _read(r, "fp", at(2026, 12, 12, 7, 30))
    assert r.pending_since("fp", old, at(2026, 12, 13, 9, 30)) is None
    new = dict(e, seen=at(2026, 12, 13, 10))                        # recorded after 07:00: owed by tomorrow's run
    r.state.pop("fp")
    assert r.pending_since("fp", new, at(2026, 12, 13, 10, 5)) is None


def test_request_hooks_and_summary_call_compile():
    import ast
    src = (Path(__file__).resolve().parent / "devkit_refresh.py").read_text(encoding="utf-8")
    ast.parse(src)
    assert "self.summarise(entries, time.time())" in src
