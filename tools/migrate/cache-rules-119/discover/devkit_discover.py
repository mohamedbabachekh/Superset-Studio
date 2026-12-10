"""Open, once, every dashboard that has a chart nobody has opened yet, so that the 07:00 run refills it too.

Why a browser: a dashboard chart's request is built by Superset's JavaScript (each chart type's buildQuery) from
the chart's form data and the dashboard's filters. Superset keeps a ready-made request (« query_context ») only for
charts saved from Explore — on .119, 3 of 400 (the others were imported). Opening the page is the only way to get
the request a reader's browser will send, with the same cache key.

Why it costs no database read: the browser signs in as « devkit-refresh », which is not in DEVKIT_FORCE_USERS, so
the cache-only rule (devkit_refresh.install) answers every uncached chart with 422 and RECORDS it. The refresher
then gives it state « new » before the 07:00 slot, and the 07:00 run fills it with the others. Legacy charts
(deck.gl maps, explore_json) are not covered by that rule: they read their source when opened, as for anyone.

Run before the 07:00 run (cron on .119, 04:30 UTC = 05:30 Casablanca: a first visit of 35 dashboards takes ~1 h, and
a request recorded after 07:00 waits for the next day):
    docker compose run --rm devkit-discover            # dashboards with a chart never recorded
    docker compose run --rm devkit-discover --dry      # list them, open nothing
    docker compose run --rm devkit-discover 452 13     # these dashboards, whatever is recorded
    docker compose run --rm devkit-discover --new      # only dashboards created in the last 24 h (cron every 15 min
                                                       # in the day): recorded, then filled AT ONCE by the refresher
A dashboard is opened again only when the charts it lacks change (a chart added, one removed) or it is edited:
one whose chart always fails would otherwise be opened every morning for nothing.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time

import redis
import requests

sys.path.insert(0, "/app/pythonpath")
from devkit_refresh import NOW_KEY, REFRESH_USER, REQUESTS_KEY, refresh_password  # noqa: E402

BASE = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-refresh-api:8088").rstrip("/")
DISCOVERED_KEY = "devkit_refresh:discovered"   # hash: dashboard id -> {at, missing, changed_on, recorded}
KNOWN_KEY = "devkit_refresh:known_dashboards"  # hash: dashboard id -> when it was first seen here (0 = before 12-09)
NEW_FOR = 24 * 3600                            # a dashboard is « new » this long: charts added while it is built count
WAIT_S = int(os.environ.get("DEVKIT_DISCOVER_WAIT", "40"))         # quiet time after the last chart request
PAGE_MAX_S = int(os.environ.get("DEVKIT_DISCOVER_PAGE_MAX", "240"))


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def sign_in(s: requests.Session, password: str) -> None:
    page = s.get(f"{BASE}/login/", timeout=30)
    m = re.search(r'id="csrf_token"[^>]*value="([^"]+)"', page.text) or \
        re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.text)
    s.post(f"{BASE}/login/", timeout=30, allow_redirects=False,
           data={"username": REFRESH_USER, "password": password, "csrf_token": m.group(1) if m else ""})
    if s.get(f"{BASE}/api/v1/me/", timeout=30).status_code != 200:
        raise SystemExit(f"cannot sign in as {REFRESH_USER}")


def dashboards(s: requests.Session) -> dict[int, dict]:
    out, page = {}, 0
    while True:
        q = f"(columns:!(id,dashboard_title,changed_on_utc),page:{page},page_size:100)"
        r = s.get(f"{BASE}/api/v1/dashboard/", params={"q": q}, timeout=60)
        r.raise_for_status()
        rows = r.json().get("result", [])
        for d in rows:
            out[d["id"]] = {"title": d["dashboard_title"], "changed_on": d.get("changed_on_utc")}
        if len(rows) < 100:
            return out
        page += 1


def charts_of(s: requests.Session, dash: int) -> set[int]:
    r = s.get(f"{BASE}/api/v1/dashboard/{dash}/charts", timeout=60)
    if not r.ok:
        return set()
    return {c["id"] for c in r.json().get("result", []) if c.get("id")}


def recorded(store: redis.Redis) -> dict[int, set[int]]:
    """Per dashboard, the charts that have a recorded request (filters' own requests aside)."""
    out: dict[int, set[int]] = {}
    for v in store.hvals(REQUESTS_KEY):
        try:
            e = json.loads(v)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("dash") is None:
            continue
        fd = (e.get("body") or {}).get("form_data") or {}
        if e.get("kind") == "legacy":
            try:
                fd = json.loads((e.get("form") or {}).get("form_data") or "{}")
            except ValueError:
                fd = {}
        sid = fd.get("slice_id")
        if sid:
            out.setdefault(int(e["dash"]), set()).add(int(sid))
    return out


def open_dashboards(todo: list[int], password: str) -> dict[int, dict]:
    from playwright.sync_api import sync_playwright

    seen: dict[int, dict] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1600, "height": 4000}, locale="fr-FR")
        page = ctx.new_page()
        page.goto(f"{BASE}/login/", timeout=60000)
        page.fill("#username", REFRESH_USER)
        page.fill("#password", password)
        page.click("[data-test=login-button]")
        page.wait_for_load_state("networkidle", timeout=60000)
        for dash in todo:
            stat = {"requests": 0, "refused": 0, "answered": 0, "tabs": 0}
            last = [time.time()]

            def on_response(r, stat=stat, last=last):  # noqa: ANN001
                if "/api/v1/chart/data" in r.url or "/superset/explore_json" in r.url:
                    stat["requests"] += 1
                    stat["refused" if r.status == 422 else "answered"] += 1
                    last[0] = time.time()

            page.on("response", on_response)
            t0 = time.time()
            try:
                page.goto(f"{BASE}/superset/dashboard/{dash}/", timeout=120000)
                page.wait_for_timeout(5000)

                def settle() -> None:
                    # scroll through the page (charts below the fold load when seen), then wait for quiet
                    for y in range(0, 40000, 2000):
                        page.mouse.wheel(0, 2000)
                        page.wait_for_timeout(150)
                    while time.time() - last[0] < min(WAIT_S, 15) and time.time() - t0 < PAGE_MAX_S:
                        page.wait_for_timeout(1000)

                settle()
                # every tab, nested tabs included: a chart on a hidden tab is not requested until shown
                done: set[str] = set()
                for _ in range(60):
                    tabs = page.locator("[role=tab]")
                    fresh = None
                    for i in range(tabs.count()):
                        t = tabs.nth(i)
                        try:
                            key = (t.get_attribute("data-node-key") or t.get_attribute("id") or "") + "|" + t.inner_text()[:60]
                        except Exception:  # noqa: BLE001
                            continue
                        if key not in done and t.is_visible():
                            fresh = (key, t)
                            break
                    if fresh is None or time.time() - t0 > PAGE_MAX_S:
                        break
                    done.add(fresh[0])
                    try:
                        fresh[1].click(timeout=5000)
                        stat["tabs"] += 1
                        last[0] = time.time()
                        settle()
                    except Exception:  # noqa: BLE001 — a tab that cannot be clicked: the others still are
                        pass
            except Exception as exc:  # noqa: BLE001
                stat["error"] = str(exc)[:160]
            page.remove_listener("response", on_response)
            stat["seconds"] = round(time.time() - t0)
            seen[dash] = stat
            log(f"dashboard {dash}: {stat}")
        browser.close()
    return seen


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry" in sys.argv
    new_only = "--new" in sys.argv
    store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
    password = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
    s = requests.Session()
    sign_in(s, password)
    dash_info = dashboards(s)
    # when each dashboard was first seen here. The very first run only takes note of those that exist (they are filled
    # at 07:00 like the rest); a dashboard that appears after it is NEW for NEW_FOR seconds
    known = {int(k): float(v) for k, v in store.hgetall(KNOWN_KEY).items()}
    now = time.time()
    if not known:
        store.hset(KNOWN_KEY, mapping={str(d): 0 for d in dash_info})
        known = {d: 0.0 for d in dash_info}
        log(f"first run: {len(known)} existing dashboard(s) noted; a dashboard created from now on is filled at once")
    fresh = [d for d in dash_info if d not in known]
    if fresh:
        store.hset(KNOWN_KEY, mapping={str(d): now for d in fresh})
        known.update({d: now for d in fresh})
    for gone in set(known) - set(dash_info):
        store.hdel(KNOWN_KEY, str(gone))
    is_new = {d for d in dash_info if known.get(d, 0) > now - NEW_FOR}
    rec = recorded(store)
    todo, why = [], {}
    for dash in sorted(dash_info):
        if args and str(dash) not in args:
            continue
        if new_only and dash not in is_new:
            continue
        charts = charts_of(s, dash)
        missing = sorted(charts - rec.get(dash, set()))
        if not args and not missing:
            continue
        before = json.loads(store.hget(DISCOVERED_KEY, str(dash)) or "{}")
        if not args and before.get("missing") == missing and before.get("changed_on") == dash_info[dash]["changed_on"]:
            continue                 # opened already with these charts missing and the dashboard unchanged since
        todo.append(dash)
        why[dash] = {"missing": missing, "charts": len(charts)}
    log(f"{len(todo)} dashboard(s) to open: "
        + ", ".join(f"{d} ({len(why[d]['missing'])}/{why[d]['charts']} charts never recorded)" for d in todo))
    if dry:
        return
    seen = open_dashboards(todo, password) if todo else {}
    rec = recorded(store)
    for dash in todo:
        left = sorted(set(why[dash]["missing"]) - rec.get(dash, set()))
        store.hset(DISCOVERED_KEY, str(dash), json.dumps({
            "at": int(time.time()), "missing": left if left else [], "changed_on": dash_info[dash]["changed_on"],
            "recorded": len(why[dash]["missing"]) - len(left), **seen.get(dash, {})}))
        log(f"dashboard {dash} « {dash_info[dash]['title']} »: {len(why[dash]['missing']) - len(left)} of "
            f"{len(why[dash]['missing'])} missing chart(s) now recorded"
            + (f"; still none for {left[:12]}" if left else ""))
    # a NEW dashboard is filled at once (owner, 2026-12-09: « refresh on the time »), Oracle included, by the
    # refresher's « re-query now » (superset-refresh-api, DEVKIT_REFRESH_PARALLEL at a time); the others at 07:00
    # queued again whenever it has more recorded charts than when last queued (readers refused in between, charts
    # added while it is being built)
    rec = recorded(store)
    now_ids = []
    for d in sorted(is_new | (set(todo) if "--now" in sys.argv else set())):
        if d not in dash_info:
            continue
        n = len(rec.get(d, set()))
        entry = json.loads(store.hget(DISCOVERED_KEY, str(d)) or "{}")
        if n and n > entry.get("queued_n", 0):
            now_ids.append(d)
            entry.update(queued_n=n, queued_at=int(time.time()))
            store.hset(DISCOVERED_KEY, str(d), json.dumps(entry))
    if now_ids and not dry:
        store.sadd(NOW_KEY, *(f"new:{d}" for d in now_ids))
        log(f"filled now by the refresher: dashboard(s) {', '.join(map(str, now_ids))}")


if __name__ == "__main__":
    main()
