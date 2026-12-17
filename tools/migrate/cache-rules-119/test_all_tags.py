"""Every refresh:* tag in Superset's tag picker on .119 (2026-12-12), on each kind of source, through 21 simulated days:
when the source is asked, how old the data gets, and whether the cached result outlives every next run.

    python -m pytest tools/migrate/cache-rules-119/test_all_tags.py          the proof (66 cases)
    python tools/migrate/cache-rules-119/test_all_tags.py                    the same, as a table

The loop applies the refresher's own decisions in the order pass_once() does (due, cut-off, catch-up cut-off, B3),
then stretch() and the keep-alive, every 5 minutes. A run writes what Superset would (a result living 900 s). The
expected run times are computed here independently, from the rules the owner set:
  · local sources (PostgreSQL, SQL Server): every tag as written; no tag = DEVKIT_REFRESH_AT 07:00;
  · Oracle: a time of day, weekly or monthly as written; an interval of six hours or more as times of the day from
    midnight (refresh:6h → 00:00, 06:00, 12:00, 18:00 — owner, 2026-12-15); a shorter interval or refresh:off is
    ignored (07:00) — 2026-12-01;
  · the CEM (DEVKIT_DAILY_CONNECTIONS cem=07:00): the same (since 2026-12-15, owner: the health checks at 06:00, their
    CEM charts included).
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import devkit_refresh as d  # noqa: E402
from test_schedules import ORACLE, LOCAL, refresher  # noqa: E402

TAGS = ["", "00:30", "05:00", "06:00", "06:30", "07:00", "07:30", "08:00", "09:00", "12:00", "12h", "13:00", "15m",
        "18:00", "1h", "2h", "30m", "3h", "6h", "mon@13:00", "monthly", "off", "weekly"]
CEM = dict(ORACLE, daily_conn="cem")
SOURCES = {"local": LOCAL, "oracle": ORACLE, "cem": CEM}
START = dt.datetime(2026, 12, 12, 13, 0).astimezone()           # a Saturday; 1 Jan 2027 is inside the window
DAYS, STEP = 21, 300
SUPERSET_TTL = 900


class Clock:
    now = START.timestamp()

    def time(self):
        return self.now

    def __getattr__(self, n):
        import time
        return getattr(time, n)


class ClockRedis:
    """The few Redis calls the decisions make, with expiry on the simulated clock."""
    def __init__(self, clock):
        self.c, self.exp, self.h = clock, {}, {}

    def ttl(self, k):
        left = self.exp.get(k, 0) - self.c.now
        return int(left) if left > 0 else -2

    def expire(self, k, s):
        if self.ttl(k) != -2:
            self.exp[k] = self.c.now + s

    def setex(self, k, s):
        self.exp[k] = self.c.now + s

    def hset(self, name, key=None, value=None, mapping=None):
        self.h.setdefault(name, {}).update(mapping or {key: value})

    def hget(self, name, key):
        return self.h.get(name, {}).get(key)

    def smembers(self, _):
        return set()


def expected_runs(tag: str, source: str, end: dt.datetime) -> list[dt.datetime]:
    """When the rules say the source is asked, computed without the refresher's code."""
    def every_day(h, m):
        out, day = [], START.date()
        while True:
            t = dt.datetime.combine(day, dt.time(h, m)).astimezone()
            if t > end:
                return out
            if t > START:
                out.append(t)
            day += dt.timedelta(days=1)
    if tag in ("weekly", "mon@13:00"):
        return [t for t in every_day(13, 0) if t.weekday() == 0]
    if tag == "monthly":
        return [t for t in every_day(19, 0) if t.day == 1]
    if ":" in tag:
        h, m = map(int, tag.split(":"))
        return every_day(h, m)
    if tag and tag[-1] in "mh" and tag != "off" and source == "local":
        n = int(tag[:-1]) * (3600 if tag.endswith("h") else 60)
        out, t = [], START + dt.timedelta(seconds=n)
        while t <= end:
            out.append(t)
            t += dt.timedelta(seconds=n)
        return out
    if tag.endswith("h") and source != "local" and int(tag[:-1]) * 60 >= d.DAILY_MIN_EVERY_MIN:
        # Oracle / the CEM: an interval of six hours or more (DEVKIT_DAILY_MIN_EVERY_MIN) as times of the day from midnight (owner, 2026-12-15)
        n = int(tag[:-1])
        return sorted(t for h in range(0, 24, n) for t in every_day(h, 0))
    if tag == "off" and source == "local":
        return []
    return every_day(7, 0)                                        # no tag, or what Oracle / the CEM ignore


def run(tag: str, source: str, monkeypatch=None) -> dict:
    clock = Clock()
    clock.now = START.timestamp()
    sched_tag, bad = d.parse_schedule([tag], "tag") if tag else (None, [])
    assert not bad, f"refresh:{tag} not understood"
    r = refresher({1: sched_tag} if tag else {})
    r.default = d.Schedule(0, ("07:00",), "default")
    r.daily_conn = {"cem": d.Schedule(0, ("07:00",), "daily")}
    r.store = ClockRedis(clock)
    saved_time = d.time
    d.time = clock
    try:
        e = dict(SOURCES[source], seen=clock.now)
        fp = "fp"
        r.state[fp] = {"keys": ["k"], "read_at": clock.now}
        r.store.setex(d.DATA_PREFIX + "k", d.KEEP_DATA_S)
        end = START + dt.timedelta(days=DAYS)
        runs, worst_margin, oldest, gone = [], None, 0.0, 0
        while clock.now <= end.timestamp():
            now = clock.now
            e["seen"] = now                                       # opened every day: B3 has nothing to hold back
            sched = r.schedule_of(e)
            why = r.due(fp, sched, now)
            if why == "daily run" and r.past_cutoff(e, sched, now):
                why = None
            if why == "catch-up" and e.get("daily") and r.past_cutoff(e, d.Schedule(0, r.daily.at, "daily"), now):
                why = None
            if why == "daily run" and e.get("daily") and not r.wanted(fp, e, sched):
                why = None
            if why:
                runs.append(dt.datetime.fromtimestamp(now).astimezone())
                r.state[fp].update(read_at=now, keys=["k"], failed_at=None, fails=0)
                r.store.setex(d.DATA_PREFIX + "k", SUPERSET_TTL)  # what Superset writes; stretch() lengthens it
            r.stretch(fp, sched, now)
            left = r.store.ttl(d.DATA_PREFIX + "k")
            if 0 <= left < d.KEEP_DATA_S - d.KEEP_EVERY:          # the keep-alive thread (every 10 min on the server)
                r.store.expire(d.DATA_PREFIX + "k", d.KEEP_DATA_S)
                left = r.store.ttl(d.DATA_PREFIX + "k")
            gone += left == -2
            nxt = d.next_refresh(sched, r.state[fp]["read_at"], now) if not sched.off else None
            if nxt is not None:
                m = left - (nxt - now)
                worst_margin = m if worst_margin is None else min(worst_margin, m)
            oldest = max(oldest, now - r.state[fp]["read_at"])
            clock.now += STEP
        return {"runs": runs, "expected": expected_runs(tag, source, end), "worst_margin": worst_margin,
                "oldest": oldest, "gone": gone, "schedule": d.fr_label(sched)}
    finally:
        d.time = saved_time


@pytest.mark.parametrize("source", list(SOURCES))
@pytest.mark.parametrize("tag", TAGS)
def test_tag(tag, source):
    out = run(tag, source)
    assert out["runs"] == out["expected"], (f"refresh:{tag or '(none)'} on {source}: ran at "
                                            f"{[t.strftime('%a %d %H:%M') for t in out['runs'][:6]]}…")
    assert out["gone"] == 0, "the cached result disappeared: a reader would have been refused"
    if out["worst_margin"] is not None:
        assert out["worst_margin"] >= 0, "a cached result expired before its next run"


if __name__ == "__main__":
    print(f"{'tag':<18}{'source':<8}{'runs/21 d':>10}  {'first runs':<44}{'data age max':>13}{'cache beyond next run':>23}  ok")
    for tag in TAGS:
        for source in SOURCES:
            o = run(tag, source)
            first = ", ".join(t.strftime("%a %d %H:%M") for t in o["runs"][:3])
            age = f"{o['oldest'] / 86400:.1f} d" if o["oldest"] >= 86400 else f"{o['oldest'] / 3600:.1f} h"
            margin = "—" if o["worst_margin"] is None else f"≥ {o['worst_margin'] / 3600:.0f} h"
            ok = o["runs"] == o["expected"] and o["gone"] == 0 and (o["worst_margin"] is None or o["worst_margin"] >= 0)
            print(f"{'refresh:' + (tag or '(none)'):<18}{source:<8}{len(o['runs']):>10}  {first:<44}{age:>13}{margin:>23}  "
                  f"{'yes' if ok else 'NO'}")
