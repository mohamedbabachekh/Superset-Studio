"""The morning run of the reports: asks again what readers asked, so they find it in the cache.

    python /app/pythonpath/atelier/refresh.py             what is due since the last run time, until the cut-off
    python /app/pythonpath/atelier/refresh.py --now       everything opened recently, whatever the hour
    python /app/pythonpath/atelier/refresh.py --status    what is written down, and how the last run went

It signs in as the kit's own account and sends the readers' requests to the Atelier: same checks, same statements, same
keys. The owner's rules: what was opened in the last seven days only; the CEM three questions at a time, the others one
at a time (PostgreSQL and SQL Server two); 900 s for one, then the line moves on; three tries per run; nothing started
after the cut-off (12:00), yesterday's answers stay. A query two tables share is sent once per run.

The dashboards' refresher has its own three lines to the CEM: start this AFTER its run, never beside it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import threading
import time

if __package__:
    from . import cache
else:                                               # run as a file: its folder is the package
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    from atelier import cache

RECENT, FORGET = 7 * 86400, 60 * 86400
TRIES = max(1, int(os.environ.get("DEVKIT_MAX_TRIES_PER_RUN", "3") or 3))
TIMEOUT = int(os.environ.get("DEVKIT_CEM_TIMEOUT", "900") or 900)
CEM_LINES = max(1, int(os.environ.get("DEVKIT_CEM_PARALLEL", "3") or 3))
CUTOFF = os.environ.get("DEVKIT_DAILY_CUTOFF", "12:00").strip()
BASE = os.environ.get("DEVKIT_REFRESH_URL", "http://127.0.0.1:8088")


def say(text: str) -> None:
    print(f"{dt.datetime.now(cache.zone()):%Y-%m-%d %H:%M:%S} {text}", flush=True)


def last_run(connection: str, now: float) -> float:
    return cache.next_run(connection, now) - 86400


def cutoff(now: float) -> float:
    """The end of today's window, or never."""
    if not CUTOFF or CUTOFF.lower() == "off":
        return float("inf")
    h, m = (int(x) for x in CUTOFF.split(":"))
    return dt.datetime.fromtimestamp(now, cache.zone()).replace(hour=h, minute=m, second=0, microsecond=0).timestamp()


class Door:
    """The Atelier, seen by the kit's own account."""

    def __init__(self, base: str = BASE):
        import requests
        from devkit_refresh import refresh_password
        self.base, self.http, self.lock = base.rstrip("/"), requests.Session(), threading.Lock()
        self.http.headers["X-Devkit-Refresh"] = "1"
        self.password = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
        self.token = ""
        self.enter()

    def enter(self) -> None:
        self.http.cookies.clear()
        page = self.http.get(f"{self.base}/login/", timeout=30).text
        m = re.search(r'csrf_token"[^>]*value="([^"]+)"', page)
        self.http.post(f"{self.base}/login/", timeout=30, allow_redirects=False,
                       data={"username": cache.ROBOT, "password": self.password, "csrf_token": m[1] if m else ""})
        r = self.http.get(f"{self.base}/api/v1/security/csrf_token/", timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"cannot sign in as {cache.ROBOT}: HTTP {r.status_code}")
        self.token = r.json()["result"]

    def ask(self, path: str, body: dict, since: float):
        """(HTTP status, what is wrong or None). 0: no answer in time."""
        import requests
        for turn in (1, 2):
            token = self.token
            try:
                r = self.http.post(f"{self.base}/sharpsight/atelier/api/{path}", json=dict(body, since=since), timeout=(10, TIMEOUT),
                                   headers={"X-CSRFToken": token, "Referer": self.base}, allow_redirects=False)
            except requests.RequestException as exc:
                return 0, type(exc).__name__
            if turn == 1 and (r.status_code in (302, 401) or (r.status_code == 400 and "csrf" in r.text[:400].lower())):
                with self.lock:                     # signed out during a long run
                    if token == self.token:
                        self.enter()
                continue
            break
        if r.status_code == 200:
            return 200, None
        try:
            return r.status_code, r.json().get("error") or r.json().get("message") or "refused"
        except ValueError:
            return r.status_code, "not an answer of the Atelier"


def run(store=None, door=None, now_only: bool = False, clock=time.time) -> dict:
    """One run. Returns what it did, for a caller such as the dashboards' refresher."""
    store = store or cache.Cache().store
    began, done = clock(), {"ok": 0, "failed": 0, "dropped": 0, "left": 0, "tired": 0}
    end = float("inf") if now_only else cutoff(began)
    lines: dict[str, list] = {}
    for fp, raw in store.hgetall(cache.REQUESTS).items():
        try:
            e = json.loads(raw)
        except ValueError:
            store.hdel(cache.REQUESTS, fp)
            continue
        if began - e.get("seen", 0) > FORGET:
            store.hdel(cache.REQUESTS, fp)
            continue
        start = began if now_only else last_run(e.get("connection", ""), began)
        if began - e.get("seen", 0) > RECENT or e.get("ok", 0) >= start:
            continue
        if e.get("run") != int(start):
            e.update(run=int(start), tries=0)
        if e["tries"] >= TRIES:
            done["tired"] += 1
            continue
        name = (e.get("connection") or "").lower()
        line = "live" if e.get("live") else "cem" if name.startswith("cem") else "daily"
        lines.setdefault(line, []).append((e["path"] == "run", -e.get("seen", 0), fp, e, start))
    if not lines:
        return done
    door = door or Door()
    guard = threading.Lock()

    def work(todo: list) -> None:
        while True:
            with guard:
                if not todo:
                    return
                _p, _s, fp, e, start = todo.pop(0)
                if clock() >= end:
                    done["left"] += 1
                    continue
            t = time.time()
            status, wrong = door.ask(e["path"], e["body"], start)
            last = wrong and status in (400, 403, 404, 422)       # the report or the view changed: asking again is no use
            with guard:
                if last:
                    store.hdel(cache.REQUESTS, fp)
                    done["dropped"] += 1
                else:
                    was = json.loads(store.hget(cache.REQUESTS, fp) or "{}") or e
                    was.update(run=e["run"], tries=e["tries"] + 1, wrong=wrong)
                    if not wrong:
                        was["ok"] = int(time.time())
                    store.hset(cache.REQUESTS, fp, json.dumps(was, ensure_ascii=False))
                    done["failed" if wrong else "ok"] += 1
                    if wrong and was["tries"] < TRIES:
                        e.update(tries=was["tries"])
                        todo.append((_p, _s, fp, e, start))       # at the end of the line, not at once
            if wrong:
                say(f"{e.get('connection')}: {e['path']} {e['body'].get('view', '')} — {status} {str(wrong)[:140]} ({time.time() - t:.0f} s)")

    crew = []
    for line, todo in lines.items():
        todo.sort(key=lambda x: x[:3])                            # the choices of the reports first, then the latest opened
        say(f"{line}: {len(todo)} request(s)")
        crew += [threading.Thread(target=work, args=(todo,), daemon=True)
                 for _ in range({"cem": CEM_LINES, "live": 2}.get(line, 1))]
    for t in crew:
        t.start()
    for t in crew:
        t.join()
    say(f"done in {clock() - began:.0f} s: {done}")
    return done


def status() -> None:
    c = cache.Cache()
    rows = [json.loads(v) for v in c.store.hgetall(cache.REQUESTS).values()]
    sizes = [int(v) for v in c.store.hvals(cache.SIZES)]
    print(f"{len(sizes)} answers, {sum(sizes) / cache.MB:.1f} MB of {cache.TOTAL_MAX // cache.MB}; {len(rows)} requests written down")
    by: dict = {}
    for e in rows:
        n = by.setdefault(e.get("connection") or "?", [0, 0, 0])
        n[0] += 1
        n[1] += bool(e.get("ok"))
        n[2] += bool(e.get("wrong"))
    for name, (n, ok, bad) in sorted(by.items()):
        print(f"  {name}: {n} request(s), {ok} refreshed at least once, {bad} failed last time, next run {cache.when(cache.next_run(name))}")


if __name__ == "__main__":
    if "--status" in sys.argv:
        status()
    else:
        run(now_only="--now" in sys.argv)
