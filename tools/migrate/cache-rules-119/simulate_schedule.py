"""Time-lapse of the refresher on ONE dashboard: its real recorded requests, a schedule tag, simulated weeks.

Answers « if I tag this dashboard refresh:weekly (or monthly), when is the source queried, does its cache last until
the next run, and what does a reader see? » before the tag is set on the server.

SAFE BY CONSTRUCTION: no Superset, no source. The refresher's own code (devkit_refresh.py, this folder) runs with
its pass, schedules, cut-off, B3, B4, keep-alive and stretch, but
  · the clock is simulated (time.time / datetime.now), and Redis TTLs are aged by the same step;
  · ask() — the only place a source is reached — is replaced by a stub that counts the query and writes a placeholder
    result with the TTL Superset would give it (--superset-ttl, 900 s by default: the worst dataset seen on .119);
  · the Redis is a throwaway one, given by --redis; the script refuses any Redis that is not empty or its own.

Input: an export of the dashboard's recorded requests from the server (read-only):
    docker compose exec -T devkit-refresh python simulate_schedule.py --export 465 > dash465.json
Run (here: the local image, a throwaway Redis on its own network):
    docker network create ss-sim; docker run -d --name ss-sim-redis --network ss-sim redis:7-alpine
    docker run --rm --network ss-sim -e TZ=Africa/Casablanca -v <this folder>:/sim -v <export>:/data \
        --entrypoint python sharpsight-superset-devkit:1.0.0 /sim/simulate_schedule.py \
        --redis redis://ss-sim-redis:6379/0 --data /data/dash465.json --tag weekly --days 11 --evict "2026-12-16 10:00"
Or without Docker, with an in-memory Redis (pip install fakeredis lupa; slower: ~2.5 min for 11 days at 30 min):
    python simulate_schedule.py --redis fake --data dash465.json --tag monthly --days 22 --step-min 60

Read the result: source queries per day (and why), what a reader got, and « shortest life left beyond the next
run »: never negative means every kept result outlived its next run (the dashboard stayed cached until it).
First run, 2026-12-12, dashboard 465 (85 requests): no tag 936 queries in 11 days; weekly 255 (Mondays 13:00 and one
refill after a simulated Redis loss); monthly 170 in 22 days; shortest life left 12 h in both (the DAILY_MARGIN).
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import json
import os
import sys
import tempfile
import threading
import time as _time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
SIM = {"now": 0.0}
MARKER = "devkit_sim:marker"


class _Stop(BaseException):
    """Raised by the simulated sleep: the keep-alive loop runs one round per simulated step."""


class FakeTime(types.ModuleType):
    def __init__(self):
        super().__init__("time")

    def time(self):  # noqa: D102
        return SIM["now"]

    def sleep(self, s):  # noqa: D102
        # the keep-alive loop (main thread) runs one round per step; a worker waiting for a key another worker holds
        # (B4) really waits a moment, as on the server, and the stubbed query ends at once
        if threading.current_thread() is threading.main_thread():
            raise _Stop()
        _time.sleep(min(s, 0.05))

    def __getattr__(self, n):
        return getattr(_time, n)


class FakeDateTime(_dt.datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: D102
        return _dt.datetime.fromtimestamp(SIM["now"], tz)


def export(dash: int) -> None:
    """Inside the server's devkit-refresh container: the dashboard's requests, their state, their keys' TTLs."""
    import redis
    r = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
    req = {k: json.loads(v) for k, v in r.hgetall("devkit_refresh:requests").items()}
    req = {k: v for k, v in req.items() if v.get("dash") == dash}
    st = {k: json.loads(v) for k, v in zip(req, r.hmget("devkit_refresh:state", list(req)) if req else []) if v}
    ttl = {k: r.ttl("devkit_data_" + k) for s in st.values() for k in s.get("keys") or []}
    print(json.dumps({"dash": dash, "requests": req, "state": st, "ttl": ttl,
                      "cost": r.hgetall("devkit_refresh:cost"), "exported_at": _time.time()}))


def main() -> int:  # noqa: C901
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", type=int)
    ap.add_argument("--redis", help="a throwaway Redis URL, or « fake » (fakeredis, in memory)")
    ap.add_argument("--data")
    ap.add_argument("--tag", default="", help="weekly, monthly, 07:30, 1h … ; empty: no tag (the default 07:00)")
    ap.add_argument("--start", help="local time « YYYY-MM-DD HH:MM »; default: the export's time")
    ap.add_argument("--days", type=float, default=11)
    ap.add_argument("--step-min", type=int, default=30)
    ap.add_argument("--evict", action="append", default=[], help="« YYYY-MM-DD HH:MM »: Redis loses the results")
    ap.add_argument("--tag-change", action="append", default=[],
                    help="« YYYY-MM-DD HH:MM=monthly »: the tag changes then; « …=» removes it (the default 07:00)")
    ap.add_argument("--readers", default="mon,tue,wed,thu,fri@09:30", help="when someone opens the dashboard")
    ap.add_argument("--superset-ttl", type=int, default=900)
    ap.add_argument("--verbose", action="store_true", help="print the refresher's log too")
    a = ap.parse_args()
    if a.export:
        export(a.export)
        return 0

    data = json.load(open(a.data, encoding="utf-8"))
    dash = int(data["dash"]) if "dash" in data else int(next(iter(data["requests"].values()))["dash"])
    # the server's settings (docker-compose.override.yml, devkit-refresh) before the module reads them
    os.environ.update({
        "SUPERSET_REDIS_URL": a.redis, "SUPERSET_SECRET_KEY": "simulation", "DEVKIT_SUPERSET_URL": "http://nowhere.invalid",
        "DEVKIT_DAILY_BACKENDS": "oracle", "DEVKIT_DAILY_REFRESH_AT": "07:00", "DEVKIT_DAILY_CONNECTIONS": "cem=07:00",
        "DEVKIT_DAILY_CUTOFF": "12:00", "DEVKIT_REFRESH_AT": "07:00", "DEVKIT_REFRESH_KEEP_DAYS": "60",
        "DEVKIT_REFRESH_KEEP_DAYS_SCHEDULED": "60", "DEVKIT_REFRESH_MAX": "5000", "DEVKIT_KEEP_DATA_DAYS": "7",
        "DEVKIT_WEEKLY_AT": os.environ.get("DEVKIT_WEEKLY_AT", "mon@13:00"),
        "DEVKIT_MONTHLY_AT": os.environ.get("DEVKIT_MONTHLY_AT", "1@19:00"),
        "DEVKIT_REFRESH_FILE": os.path.join(tempfile.mkdtemp(prefix="devkit-sim-"), "requests.json")})
    sys.path.insert(0, HERE)
    import redis
    if a.redis == "fake":
        # no Redis server at hand (Docker down): fakeredis, Lua included (lupa), shared by every client made here
        import fakeredis
        server = fakeredis.FakeServer()
        redis.Redis.from_url = classmethod(lambda cls, url, **kw: fakeredis.FakeRedis(server=server, **kw))

    import devkit_refresh as d
    d.time = FakeTime()
    notes: list[str] = []                     # the refresher's own log, without the 10-minute keep-alive line

    def _note(msg: str) -> None:
        if not msg.startswith(("keep-alive", "filter values")):
            notes.append(f"{_dt.datetime.fromtimestamp(SIM['now']).astimezone():%a %d %b %H:%M}  {msg}")
    d._log = _note
    d.dt = types.SimpleNamespace(**{k: getattr(_dt, k) for k in dir(_dt) if not k.startswith("_")})
    d.dt.datetime = FakeDateTime

    store = redis.Redis.from_url(a.redis, decode_responses=True)
    if store.dbsize() and not store.exists(MARKER):
        sys.exit(f"{a.redis} is not empty and not a simulation's: refused (give a throwaway Redis)")
    store.flushdb()
    store.set(MARKER, "1")

    when = lambda s: _dt.datetime.strptime(s, "%Y-%m-%d %H:%M").astimezone().timestamp()  # noqa: E731
    t_exp = data["exported_at"]
    SIM["now"] = when(a.start) if a.start else t_exp
    shift = SIM["now"] - t_exp                       # the export's times, moved to the simulation's start
    reqs = data["requests"]
    for e in reqs.values():
        e["seen"] = e.get("seen", t_exp) + shift
    state = data["state"]
    for s in state.values():
        for k in ("read_at", "new_at", "failed_at", "moved", "moved_done"):
            if s.get(k):
                s[k] += shift
    store.hset(d.REQUESTS_KEY, mapping={k: json.dumps(v) for k, v in reqs.items()})
    if state:
        store.hset(d.STATE_KEY, mapping={k: json.dumps(v) for k, v in state.items()})
    for k, t in data["ttl"].items():
        if t > 0:
            store.set(d.DATA_PREFIX + k, "placeholder", ex=t)
    if data.get("cost"):
        store.hset(d.COST_KEY, mapping=data["cost"])

    r = d.Refresher()
    sched_tag, bad = d.parse_schedule([a.tag], "tag") if a.tag else (r.default, [])
    if bad:
        sys.exit(f"tag not understood: refresh:{a.tag}")
    title = f"dashboard {dash}"

    current = {"sched": sched_tag}

    def read_schedules():
        r.dashboards = {dash: {"title": title, "schedule": current["sched"], "bad": []}}
        r.schedules_read = SIM["now"]

    # the same request gives Superset the same key: the keys a request already has, else one derived from its query
    known = {d._same_query(dict(reqs[fp], dash=None)): s["keys"] for fp, s in state.items() if s.get("keys") and fp in reqs}
    queries: list[tuple[float, str, int]] = []
    current_why = {}

    def ask(entry, force):
        sq = d._same_query(dict(entry, dash=None))
        keys = known.setdefault(sq, ["sim" + d._fingerprint("k", sq)[:24]])
        if force or not all(store.exists(d.DATA_PREFIX + k) for k in keys):
            queries.append((SIM["now"], current_why.get(sq, "?"), int(bool(entry.get("daily")))))
            for k in keys:
                store.set(d.DATA_PREFIX + k, "placeholder", ex=a.superset_ttl)
        return keys, 0.0

    real_run_one = r.run_one

    def run_one(fp, entry, why, sched):
        current_why[d._same_query(dict(entry, dash=None))] = why
        return real_run_one(fp, entry, why, sched)

    r.sign_in = lambda: None
    r.read_schedules = read_schedules
    r.mark_daily = lambda entries: None
    r.expand_due = lambda: None
    r.expand_filters = lambda *x, **k: {}
    r.check_keys = lambda entries: None
    r.ask = ask
    r.run_one = run_one

    reader_days, reader_at = a.readers.split("@")
    reader_dows = {d._DOW[x.strip()[:3]] for x in reader_days.split(",")}
    rh, rm = map(int, reader_at.split(":"))
    evicts = sorted(when(x) for x in a.evict)
    changes = sorted((when(x.split("=", 1)[0]), x.split("=", 1)[1].strip()) for x in a.tag_change)
    step = a.step_min * 60
    end = SIM["now"] + a.days * 86400
    day = lambda t: _dt.datetime.fromtimestamp(t).astimezone().strftime("%a %d %b")  # noqa: E731
    per_day = collections.OrderedDict()
    worst_margin, worst_at = None, None
    refusals: list[tuple[float, int, int]] = []

    def aging(sec):
        for k in store.scan_iter(d.DATA_PREFIX + "*"):
            left = store.pttl(k)
            if left > 0:
                if left - sec * 1000 <= 0:
                    store.delete(k)
                else:
                    store.pexpire(k, left - sec * 1000)

    while SIM["now"] < end:
        t = SIM["now"]
        if day(t) not in per_day:
            print(f"  … {day(t)}", file=sys.stderr, flush=True)
        row = per_day.setdefault(day(t), {"queries": collections.Counter(), "readers": "", "missing_max": 0})
        for ev in [x for x in evicts if x <= t]:
            n = sum(store.delete(k) for k in list(store.scan_iter(d.DATA_PREFIX + "*")))
            row["readers"] += f" [Redis lost {n} results]"
            evicts.remove(ev)
        for ch in [c for c in changes if c[0] <= t]:
            new, bad = d.parse_schedule([ch[1]], "tag") if ch[1] else (r.default, [])
            current["sched"] = new
            r.schedules_read = 0                     # the refresher reads the tags again at its next pass (≤ 2 min)
            row["readers"] += f" [tag now refresh:{ch[1] or '(removed)'} → {d.fr_label(new)}]"
            changes.remove(ch)
        before = len(queries)
        r.pass_once()
        try:
            r.keep_alive()
        except _Stop:
            pass
        for _, why, _daily in queries[before:]:
            row["queries"][why] += 1
        # what a reader would get, and whether every kept result outlives its next run
        entries = r.load()
        missing = [fp for fp in entries if not (r.state.get(fp) or {}).get("keys")
                   or r.ttl_left(r.state[fp]["keys"]) == -2]
        row["missing_max"] = max(row["missing_max"], len(missing))
        lt = _dt.datetime.fromtimestamp(t).astimezone()
        if lt.weekday() in reader_dows and (lt.hour, lt.minute) <= (rh, rm) < (lt.hour, lt.minute + a.step_min):
            for fp, e in entries.items():           # the gate records what the reader asked: « seen » now
                e["seen"] = t
                store.hset(d.REQUESTS_KEY, fp, json.dumps(e))
            refusals.append((t, len(missing), len(entries)))
            row["readers"] += f" reader {lt:%H:%M}: {len(entries) - len(missing)}/{len(entries)} cached"
        for fp, e in entries.items():
            st = r.state.get(fp) or {}
            if not st.get("keys") or fp in missing:
                continue
            nxt = d.next_refresh(r.schedule_of(e), st.get("read_at", t), t)
            margin = r.ttl_left(st["keys"]) - (nxt - t) if nxt else None
            if margin is not None and (worst_margin is None or margin < worst_margin):
                worst_margin, worst_at = margin, t
        SIM["now"] = t + step
        aging(step)

    label = d.fr_label(sched_tag) if a.tag else "no tag: " + d.fr_label(r.default)
    print(f"\n=== dashboard {dash}, refresh:{a.tag or '(none)'} — {label}; {len(reqs)} recorded requests, "
          f"Superset TTL {a.superset_ttl} s, step {a.step_min} min ===")
    total = 0
    for k, row in per_day.items():
        n = sum(row["queries"].values())
        total += n
        why = ", ".join(f"{w} {c}" for w, c in row["queries"].most_common())
        print(f"{k}  {'█' * min(40, (n + 4) // 5):<40} {n:>4} source queries  {why}")
        if row["readers"].strip():
            print(f"{'':10} {row['readers'].strip()}")
    print(f"total source queries: {total}")
    if a.verbose:
        print("refresher log:")
        for n in notes:
            print(n)
    if worst_margin is not None:
        print(f"shortest life left beyond the next run, over the whole period: {worst_margin / 3600:.1f} h "
              f"(at {_dt.datetime.fromtimestamp(worst_at).astimezone():%a %d %b %H:%M}); never negative = "
              "every kept result outlived its next run")
    store.delete(MARKER)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
