"""Scheduled data refresh: a dashboard opens on data that is already in the cache, refreshed when YOU decide.

THE PROBLEM IT SOLVES (owner, 2026-10-15: « if I click on the dashboard it opens and shows the data, no waiting,
no loading … schedule the caching for each dashboard, and at the right time re-query the database and reload the
new data … easy to configure »). Superset fills its chart cache only when somebody asks: the first person to open
a dashboard after the cache expired — or after a restart, since the kit's Redis keeps nothing on disk — waits for
every query, the CEM's included. Superset's own « cache warm-up » replays a chart's SAVED query, which is not the
query a dashboard sends (its filters, its time range, the native filters' defaults): it warms entries nobody reads.

HOW. Two halves in one file:

  · record (inside Superset, `install(app)` from FLASK_APP_MUTATOR): every chart request a DASHBOARD sends and
    Superset ANSWERED (200) is written down in Redis exactly as it arrived — the body of /api/v1/chart/data, the
    form of the legacy /superset/explore_json — with the dashboard it came from. Same request, same cache key: that
    is what makes a replay fill the entry the page will read. A request for a CSV, the samples or the SQL is not
    recorded; neither is a chart edited in Explore, nor the refresher's own.

  · replay (the `devkit-refresh` container): signs in as its own account and, dashboard by dashboard, follows that
    dashboard's SCHEDULE — a tag set in Superset itself, on the dashboard (Edit properties → Tags):

        refresh:06:30     re-query at 06:30 every day (one tag per time: add refresh:13:00 for a second one;
                          06h30 is understood too); the times are in DEVKIT_TZ
        refresh:30m       re-query every 30 minutes (refresh:2h — every two hours)
        refresh:weekly    every Monday at 13:00 (DEVKIT_WEEKLY_AT; owner, 2026-12-12)
        refresh:monthly   the 1st of each month at 19:00 (DEVKIT_MONTHLY_AT; owner, 2026-12-12)
        refresh:mon@13:00 a day of the week (mon tue wed thu fri sat sun, or lun mar mer jeu ven sam dim;
                          mon,thu@07:00 for two), refresh:2@13:00 a day of the month (2,5@13:00 for two)
        refresh:off       never re-query this one on a schedule

    A dashboard without such a tag follows the kit's default, DEVKIT_REFRESH_EVERY_MIN / DEVKIT_REFRESH_AT in .env.

    WEEKLY AND MONTHLY (owner, 2026-12-12: « beside the daily 07:00, weekly each Monday at 13:00 and monthly each 1st
    at 19:00 »). A dashboard tagged refresh:weekly or refresh:monthly is re-queried on ITS days only, Oracle and the
    CEM included — not at 07:00 every day: that is what saves the sources. In between its results are kept (a month
    and DAILY_MARGIN for a monthly one), and:
      · a view never filled yet (a new filter value) is filled by the next 07:00 run, once (« catch-up »);
      · a result Redis lost (memory full, restart) is filled again in the morning window (07:00 to the 12:00
        cut-off: at once when it is still open, else the next morning), not a week or a month later;
      · every request recorded on it is re-queried at its run if it was opened within two of its periods (14 days,
        62 days): B3's « opened in the last 7 days » would have left a monthly dashboard on last month's data;
      · its requests are the last ones dropped when the list reaches DEVKIT_REFRESH_MAX.
    An interval (refresh:1h, refresh:30m) runs as such on the local sources (PostgreSQL, SQL Server). On Oracle and
    the CEM it becomes times of the day counted from midnight — refresh:6h → 00:00, 06:00, 12:00, 18:00 (owner,
    2026-12-15, dashboard 365) — when it is DEVKIT_DAILY_MIN_EVERY_MIN (360: six hours) or longer; a shorter one
    is ignored and the daily time applies (owner's rule, 2026-12-01). SharpSight ▸ Santé shows each
    dashboard's schedule in words, and a tag it could not read.

    BETWEEN TWO REFRESHES THE DATABASE IS NOT ASKED. A cached result would expire on its own after the cache
    timeout (the kit's hour, or a dataset's own — the product's datasets carry 900 s); the refresher instead
    stretches its life in Redis to the next scheduled refresh. The data a reader sees is the one the schedule
    fetched, and the cluster is queried at the times you chose and no others. Only an entry that is GONE (Redis
    full, or restarted) is fetched again at once, since the next reader would otherwise wait for it.

The list survives a restart: the refresher copies it to the kit's home volume after every pass and puts it back
in Redis when Redis comes up empty — the very moment the cache is empty too, and the refresh most worth doing.

    python devkit_refresh.py --status         each dashboard: its schedule, its charts, last and next refresh
    python devkit_refresh.py --now 12         re-query dashboard 12 now (--now all: every dashboard)

What it does NOT do:
  · warm a dashboard nobody has opened yet: what a page asks is learnt by watching it ask. Open a newly scheduled
    dashboard once — and each of its tabs, since a tab's charts are asked only when it is shown;
  · warm the cache of a user with a row-level-security rule: their cache key is their own, and the refresher (an
    admin, without rules) cannot fill it; such a user reads live, as before.

THE DAILY SOURCES (superset-srv, owner's rule of 2026-12-01). A chart on a connection whose backend is in
DEVKIT_DAILY_BACKENDS (« oracle ») follows DEVKIT_DAILY_REFRESH_AT (« 07:30 ») whatever its dashboard's tag says:
  · the refresher re-queries it once a day at that time, Oracle's charts before the others', one at a time
    (DEVKIT_REFRESH_PARALLEL=1), and keeps the result until the next run (and DAILY_MARGIN past it);
  · in between nothing re-queries it: not the refresher when an entry falls out of the cache (it waits for the
    next run), and not a reader's « Refresh dashboard » — for anyone but an Admin, `force` is taken off the request
    and the cached result is served. A view nobody had asked for yet (a new filter value) reads the source once,
    and is then kept until the next run like the others;
  · DEVKIT_DAILY_CONNECTIONS (« cem=07:00 », owner 2026-12-08) does the same for named connections at their own
    time, and their requests run ONE AT A TIME in a thread of their own, beside (not behind) the other sources —
    DEVKIT_CEM_PARALLEL such lines side by side (owner, 2026-12-15: 3); a refresh:HH:MM tag on a dashboard sets the
    time of its CEM charts too (owner, 2026-12-15: the health checks at 06:00);
  · an Admin forces a re-read with Superset's own « Refresh dashboard », or with the « Recharger depuis la source »
    button this kit adds to a dashboard's header (POST /devkit/refresh/<dashboard>): the refresher then re-queries
    that dashboard's recorded requests, one at a time, and the page follows its progress and reloads.
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
import time
from typing import NamedTuple

REQUESTS_KEY = "devkit_refresh:requests"     # hash: fingerprint -> the recorded request (JSON)
STATE_KEY = "devkit_refresh:state"           # hash: fingerprint -> its cache keys, when its data was read
LAST_KEYS_KEY = "devkit_refresh:last_keys"   # hash: _same_query -> the cache keys of its last kept result (_bridge)
DASHBOARDS_KEY = "devkit_refresh:dashboards" # hash: dashboard id -> what --status prints
NOW_KEY = "devkit_refresh:now"               # set: dashboard ids (or « all ») to re-query at the next look
DATA_PREFIX = "devkit_data_"                 # superset_config.py's DATA_CACHE_CONFIG prefix
REFRESH_HEADER = "X-Devkit-Refresh"          # the refresher's own requests are not recorded
REFRESH_USER = "devkit-refresh"
MAX_BODY = 512 * 1024                        # a recorded request larger than this is not kept
PROGRESS_KEY = "devkit_refresh:progress"     # hash: dashboard id -> a re-query asked from the page, and how far it is
HEARTBEAT_KEY = "devkit_refresh:heartbeat"   # when the refresher last finished a request or a pass: its health check
DAILY_BACKENDS = {b.strip().lower() for b in os.environ.get("DEVKIT_DAILY_BACKENDS", "oracle").split(",") if b.strip()}
DAILY_AT = os.environ.get("DEVKIT_DAILY_REFRESH_AT", "07:30").strip()
# Connections read once a day at their own time, ONE QUERY AT A TIME, kept until the next run (owner, 2026-12-08:
# the CEM at 07:00): « cem=07:00 », several separated by commas. Same rule as the daily backends otherwise (a
# reader's « Refresh dashboard » is served from the cache; an Admin may force).
DAILY_CONNECTIONS = {k.strip().lower(): v.strip() for k, v in
                     (p.split("=", 1) for p in os.environ.get("DEVKIT_DAILY_CONNECTIONS", "").split(",") if "=" in p)}
# The daily backends' run stops at this time of day (owner, 2026-12-08: 08:00): an Oracle request not re-queried
# by then keeps the day before's data and waits for the next night, instead of querying Oracle during working
# hours. A pass already running stops too (checked before each query). « asked now » (the page's button, --now) is
# not cut off; the connections of DEVKIT_DAILY_CONNECTIONS (the CEM, 07:00) are not either. Empty: no cut-off.
DAILY_CUTOFF = os.environ.get("DEVKIT_DAILY_CUTOFF", "").strip()
KEYS_EVERY = 3600                            # how often the stored cache keys are compared with Superset's (check_keys)
# OLD DATA STAYS UNTIL NEW DATA REPLACES IT (owner, 2026-12-10). A recorded chart's result lives at least this long, and
# keep_alive() renews it every KEEP_EVERY seconds on a thread of its own, beside the passes: a pass that crashes or runs
# for hours no longer lets the data run out (on 12-10 every pass failed from 07:06 and 235 charts lost their 9 Dec data
# at 19:00, nothing having renewed them). Superset writes a refresh that succeeds over the same entry and writes nothing
# when it fails, so readers see the old result until the new one is there. When a chart is re-queried does NOT depend
# on this lifetime (due() reads the time of the last read). A recording dropped (KEEP_DAYS) is no longer renewed.
KEEP_DATA_S = int(float(os.environ.get("DEVKIT_KEEP_DATA_DAYS", "7") or 7) * 86400)
KEEP_EVERY = 600
MOVED_AGAIN = 6 * 3600                       # a key that moves again this soon after its re-query waits this long
DAILY_MARGIN = 12 * 3600                   # a daily entry outlives its next run by this much, should that run be late
CEM_TIMEOUT_S = int(os.environ.get("DEVKIT_CEM_TIMEOUT", "900") or 0)   # the CEM line waits this long, then moves on
CEM_PARALLEL = max(1, int(os.environ.get("DEVKIT_CEM_PARALLEL", "1") or 1))  # CEM lines side by side (owner 12-15: 3)
# the shortest interval tag honoured on Oracle and the CEM (owner 12-15: refresh:6h on 365); shorter ones are ignored
DAILY_MIN_EVERY_MIN = max(60, int(os.environ.get("DEVKIT_DAILY_MIN_EVERY_MIN", "360") or 360))
DAILY_TRIES = 3                             # a daily request that fails is tried again this many times, ten minutes apart
# owner, 2026-12-16 « I don't want the refresh to run infinitely »: a scheduled request is asked at most this many times
# per run of its schedule, whatever comes back (failed, an old result, a key that keeps going); then the next run
MAX_TRIES_PER_RUN = max(1, int(os.environ.get("DEVKIT_MAX_TRIES_PER_RUN", "3") or 3))
COST_KEY = "devkit_refresh:cost"             # hash: dataset id -> seconds one of its queries takes (moving average)
COST_UNKNOWN = 300                           # a dataset never timed yet ranks in the middle of the night
EXPANDED_KEY = "devkit_refresh:expanded"     # when the filter values were last turned into chart requests
EXPANDED_DASH_KEY = "devkit_refresh:expanded_dash"  # hash: weekly/monthly dashboard -> when its values were last read
# the daily sources (Oracle) are expanded only on these dashboards: every value of every filter is ~111 h of Oracle
# queries a morning on .119 (2026-12-08), the run stops at 12:00. Elsewhere only yesterday's labels are moved to today's
EXPAND_DAILY_DASHBOARDS = {int(x) for x in os.environ.get("DEVKIT_EXPAND_DAILY_DASHBOARDS", "").split(",") if x.strip().isdigit()}
FILTER_MAX_VALUES = int(os.environ.get("DEVKIT_FILTER_MAX_VALUES", "50") or 50)  # a filter with more is not expanded


def refresh_password(secret_key: str) -> str:
    """The refresher's password, derived from the kit's secret: written nowhere, and the same in devkit-init (which
    sets it) and in the refresher (which signs in with it). Changing the admin's password does not touch it."""
    return hmac.new(secret_key.encode(), b"devkit-refresh-account", hashlib.sha256).hexdigest()


# ── record: inside Superset ──────────────────────────────────────────────────────────────────────────────────────

def _fingerprint(kind: str, payload: object) -> str:
    return hashlib.sha1(f"{kind}\n{json.dumps(payload, sort_keys=True)}".encode()).hexdigest()


def _no_session_noise(o: object) -> object:
    """The query without `native_filters_key`: a random key each browser session puts in url_params. Other
    url_params stay: a dataset whose SQL calls url_param() makes them part of Superset's cache key."""
    if isinstance(o, dict):
        return {k: _no_session_noise(v) for k, v in o.items() if k != "native_filters_key"}
    if isinstance(o, list):
        return [_no_session_noise(v) for v in o]
    return o


def _same_query(entry: dict) -> str:
    """Two recorded requests that send Oracle the same query: what Superset builds its cache key from (the
    datasource, `queries`, the result type and format), per dashboard. form_data (template, colours, chart id) and
    the session's native_filters_key do not change the answer. On 2026-12-08 1,551 recorded Oracle requests were
    561 queries: each copy cost a night-pass query of up to 20 minutes, and the copies filled the 2,000-entry list."""
    if entry.get("kind") != "data":
        return _fingerprint(entry.get("kind", "?"), [entry.get("dash"), entry.get("path"), entry.get("form")])
    b = entry.get("body") or {}
    return _fingerprint("data", [entry.get("dash"), entry.get("path"), b.get("datasource"),
                                 _no_session_noise(b.get("queries")), b.get("result_type"), b.get("result_format")])


def _dashboard_of(args: dict, form_data: object) -> int | None:
    """The dashboard a chart request came from: the page puts it in the address, and in the form data."""
    for value in (args.get("dashboard_id"), (form_data or {}).get("dashboardId") if isinstance(form_data, dict) else None):
        try:
            if value not in (None, ""):
                return int(value)
        except (TypeError, ValueError):
            pass
    return None


def _datasource_of(body: object, form_data: object) -> int | None:
    """The dataset a chart request reads: {"datasource": {"id": 12, "type": "table"}} or form data's « 12__table »."""
    for value in ((body or {}).get("datasource") if isinstance(body, dict) else None,
                  (form_data or {}).get("datasource") if isinstance(form_data, dict) else None):
        try:
            if isinstance(value, dict) and value.get("type", "table") == "table":
                return int(value["id"])
            if isinstance(value, str) and value.endswith("__table"):
                return int(value.split("__")[0])
        except (KeyError, TypeError, ValueError):
            pass
    return None


_DAILY_CACHE: dict[int, tuple[bool, float]] = {}


def is_daily(dataset_id: int | None) -> bool:
    """Whether this dataset's connection is one of the daily sources (Oracle). Kept five minutes."""
    if dataset_id is None or not (DAILY_BACKENDS or DAILY_CONNECTIONS):
        return False
    hit = _DAILY_CACHE.get(dataset_id)
    if hit and time.time() - hit[1] < 300:
        return hit[0]
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db

    ds = db.session.get(SqlaTable, dataset_id)
    daily = bool(ds and ds.database and ((ds.database.backend or "").lower() in DAILY_BACKENDS
                                         or (ds.database.database_name or "").lower() in DAILY_CONNECTIONS))
    _DAILY_CACHE[dataset_id] = (daily, time.time())
    return daily


_CONN_CACHE: dict[int, tuple[str, float]] = {}


def conn_name(dataset_id: int | None) -> str:
    """The lower-case name of this dataset's connection (« cem », « oracle new »…), '' when unknown. Kept five minutes."""
    if dataset_id is None:
        return ""
    hit = _CONN_CACHE.get(dataset_id)
    if hit and time.time() - hit[1] < 300:
        return hit[0]
    try:
        from superset.connectors.sqla.models import SqlaTable
        from superset.extensions import db
        ds = db.session.get(SqlaTable, dataset_id)
        name = ((ds.database.database_name if ds and ds.database else "") or "").lower()
    except Exception:  # noqa: BLE001 — the message falls back to the default time
        name = ""
    _CONN_CACHE[dataset_id] = (name, time.time())
    return name


_JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def fill_words(value: object, now: float | None = None) -> str | None:
    """When a view not yet in the cache will be filled, in French, from the refresher's « fill » of its dashboard
    (owner, 2026-12-12: the message said 07:00 even when a tag fills the view at another time):
    a timestamp → « aujourd'hui à 18:00 », « demain à 07:00 », « lundi 14/12 à 13:00 »;
    « soon » → « dans quelques minutes »; « off » → None (not filled by the schedule)."""
    if value == "soon":
        return "dans quelques minutes"
    if value == "off" or not isinstance(value, (int, float)):
        return None
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(os.environ.get("DEVKIT_TZ", "Africa/Casablanca"))
    when = dt.datetime.fromtimestamp(value, tz)
    today = dt.datetime.fromtimestamp(now if now is not None else time.time(), tz).date()
    hm = when.strftime("%H:%M")
    if when.date() == today:
        return f"aujourd'hui à {hm}"
    if when.date() == today + dt.timedelta(days=1):
        return f"demain à {hm}"
    return f"{_JOURS[when.weekday()]} {when:%d/%m} à {hm}"


# D1 (owner, 2026-12-10): a chart on one of these backends that is not in the cache is answered from its source at
# once (its queries take seconds) instead of « pas encore en cache » until 07:00; the result is then kept like the
# others (KEEP_DATA_S) and refreshed by the 07:00 run. Oracle and the CEM (« yacht », CEM live included) never.
LIVE_BACKENDS = {b.strip().lower() for b in os.environ.get("DEVKIT_LIVE_BACKENDS", "postgresql,mssql").split(",")
                 if b.strip()}
_LIVE_CACHE: dict[int, tuple[bool, float]] = {}


def is_live(dataset_id: int | None) -> bool:
    """Whether a reader's cache miss on this dataset may be read from its source at once (D1). Kept five minutes."""
    if dataset_id is None or not LIVE_BACKENDS:
        return False
    hit = _LIVE_CACHE.get(dataset_id)
    if hit and time.time() - hit[1] < 300:
        return hit[0]
    try:
        from superset.connectors.sqla.models import SqlaTable
        from superset.extensions import db

        ds = db.session.get(SqlaTable, dataset_id)
        live = bool(ds and ds.database and (ds.database.backend or "").lower() in LIVE_BACKENDS
                    and not is_daily(dataset_id))
    except Exception:  # noqa: BLE001 — in doubt, the cache-only rule: never a source query by mistake
        return False
    _LIVE_CACHE[dataset_id] = (live, time.time())
    return live


SEEN_PREFIX = "devkit_refresh:seen:"           # B3: one set per day (UTC, YYYYMMDD) of the queries (_same_query) asked
SEEN_DAYS = 30                                 # B3: the window in which a daily-source query's days are counted
REGULAR_DAYS = 3                               # B3: asked on this many days of SEEN_DAYS = re-queried every run
RECENT_DAYS = 7                                # B3: opened within this many days = re-queried at the next run


LOCK_PREFIX = "devkit_lock:"                   # B4: a cache key whose source query is running (refresher or admin)
LOCK_S = 1800                                  # a lock lapses after this, should its holder die
_UNLOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


def _day(ts: float | None = None) -> str:
    return time.strftime("%Y%m%d", time.gmtime(ts if ts is not None else time.time()))


def _is_admin() -> bool:
    from superset import security_manager

    try:
        return bool(security_manager.is_admin())
    except Exception:  # noqa: BLE001 — not signed in, or no user: not an admin
        return False


FORCE_USERS = {u.strip() for u in os.environ.get("DEVKIT_FORCE_USERS", "").split(",") if u.strip()}
# How many chart queries the accounts of DEVKIT_FORCE_USERS may run against their sources at the same time, every
# source, every Superset process together (owner, 2026-12-09: 8). On 12-09 admin opened a new 37-chart Oracle
# dashboard twice: 32 then 36 queries at once, each holding a Superset thread up to the 7,200 s timeout, and the
# pages queued behind them. 0 = no limit.
FORCE_PARALLEL = int(os.environ.get("DEVKIT_FORCE_PARALLEL", "0") or 0)
FORCE_WAIT = int(os.environ.get("DEVKIT_FORCE_WAIT", "45") or 45)   # seconds a chart waits for a place, then says so
FORCE_SLOTS_KEY = "devkit_refresh:force_slots"   # sorted set: one member per running query, score = when it lapses
# take a place if one is free; places of a crashed worker lapse at their score
_TAKE_SLOT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[2]) then
  redis.call('ZADD', KEYS[1], ARGV[3], ARGV[4])
  return 1
end
return 0
"""


def _may_force() -> bool:
    """Who may re-query a daily source (Oracle, the CEM) instead of reading its cache. DEVKIT_FORCE_USERS names them
    (owner, 2026-12-08: only « admin »: every person on .119 holds the Admin role, and their « Refresh dashboard »
    sent Oracle 69 forced queries that day). Unset: any Admin, as before."""
    if not FORCE_USERS:
        return _is_admin()
    try:
        from flask import g
        return _is_admin() and getattr(g.user, "username", None) in FORCE_USERS
    except Exception:  # noqa: BLE001
        return False


def install(app) -> None:  # noqa: ANN001
    """Record every answered dashboard chart request (see the module's docstring). Never fails the request.
    Also: take `force` off a non-admin's request on a daily source, and the Admin's « re-query now » endpoints."""
    import redis
    from flask import abort, jsonify, request
    from werkzeug.datastructures import ImmutableMultiDict

    store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"])

    def _keys_of(body: dict) -> list[str]:
        """The cache keys Superset gives this chart request, computed as get_df_payload does (validate() first)."""
        from superset.charts.schemas import ChartDataQueryContextSchema

        qc = ChartDataQueryContextSchema().load(dict(body, force=False))
        keys = []
        for q in qc.queries:
            q.validate()
            keys.append(qc.query_cache_key(q))
        return keys

    def _bridge(body: dict, keys: list[str], dash: int) -> bool:
        """Keep the old result when only the cache key moved (owner, 2026-12-10: « keep old until new refresh forced
        by admin or next refresh auto »). A dataset saved or edited changes every key of its charts (changed_on is
        part of it) although the chart's request is the same: its last result, kept under the old key, is copied
        under the new one (COPY never overwrites a fresher result) and served, with its own « cached … ago ». The
        next scheduled run or an admin's force replaces it. A chart whose request changed (edited chart, other
        filter) has no old result here: nothing is copied. The old keys are found by _same_query (LAST_KEYS_KEY,
        written by the refresher), so a reader's new browser session finds them too."""
        try:
            rec = {k: v for k, v in body.items() if k != "force"}
            raw = store.hget(LAST_KEYS_KEY, _same_query({"kind": "data", "dash": dash, "path": request.path, "body": rec}))
            old = json.loads(raw) if raw else None
            if not old or len(old) != len(keys) or old == keys:
                return False
            if not all(store.exists(DATA_PREFIX + o) for o in old):
                return False
            for o, k in zip(old, keys):
                if store.copy(DATA_PREFIX + o, DATA_PREFIX + k):
                    store.expire(DATA_PREFIX + k, KEEP_DATA_S)
            app.logger.info("devkit refresh: key moved, old result kept until the next refresh: %s", keys)
            return all(store.exists(DATA_PREFIX + k) for k in keys)
        except Exception as exc:  # noqa: BLE001 — without the copy, the rule that follows applies as before
            app.logger.warning("devkit refresh: old result not carried to the new key: %s", exc)
            return False

    def _note_seen(entry: dict) -> None:
        """B3: the day this query was asked (served or refused), counted by the refresher (regular())."""
        try:
            k = SEEN_PREFIX + _day()
            store.sadd(k, _same_query(entry))
            store.expire(k, (SEEN_DAYS + 2) * 86400)
        except Exception:  # noqa: BLE001 — counting is a convenience
            pass

    def _not_cached_message(dash: int, dataset_id: int | None, daily: bool) -> str:
        """The refusal's words, with WHEN this view will be filled: the refresher writes, per dashboard, the next
        fill of a new Oracle view, of a new view on each one-at-a-time connection (the CEM) and of the others."""
        when = None
        try:
            row = json.loads(store.hget(DASHBOARDS_KEY, str(dash)) or "{}")
            fill = row.get("fill") or {}
            conn = conn_name(dataset_id)
            if daily and conn in DAILY_CONNECTIONS:
                value = (fill.get("conn") or {}).get(conn)
            else:
                value = fill.get("daily") if daily else fill.get("other")
            if value == "off":
                return ("Données pas encore en cache : ce tableau de bord n'est pas rafraîchi automatiquement "
                        "(refresh:off). Demandez à un administrateur de le rafraîchir. Les tableaux de bord sont lus "
                        "uniquement depuis le cache.")
            when = fill_words(value)
        except Exception:  # noqa: BLE001 — the words fall back to the default time
            when = None
        when = when or f"au prochain rafraîchissement ({os.environ.get('DEVKIT_REFRESH_AT', '07:00')})"
        return (f"Données pas encore en cache : ce graphique sera rempli {when}. Les tableaux de bord sont lus "
                "uniquement depuis le cache.")

    @app.before_request
    def _cache_only():  # noqa: ANN202
        """Dashboards are read from the cache only (owner, 2026-12-08): for anyone but DEVKIT_FORCE_USERS, a
        dashboard's chart request never reaches a database. Its « force » is dropped, whatever the source; a result
        in Redis is served; one that is not there is refused with a message and recorded, so that the next 07:00
        run fills it. Explore (no dashboard), drill-to-detail, « view query » and CSV/Excel exports are not
        chart readings and go on as before. The refresher's own requests (REFRESH_HEADER) are not concerned."""
        try:
            if request.method != "POST" or request.headers.get(REFRESH_HEADER) or _may_force():
                return None
            path = request.path.rstrip("/")
            if path == "/api/v1/chart/data" and request.is_json:
                body = request.get_json(silent=True)
                if not isinstance(body, dict):
                    return None
                if body.get("force"):
                    body = dict(body, force=False)
                    request._cached_json = (body, body)  # what Superset's request.json now returns
                args = {k: v for k, v in request.args.items() if k != "force"}
                dash = _dashboard_of(args, body.get("form_data"))
                if dash is None or body.get("result_format", "json") != "json" or body.get("result_type", "full") != "full":
                    return None
                keys = _keys_of(body)
                if keys and all(store.exists(DATA_PREFIX + k) for k in keys):
                    return None                     # in the cache: Superset serves it without a query
                if keys and _bridge(body, keys, dash):
                    return None                     # same request, key moved: yesterday's result until the next run
                rec = {k: v for k, v in body.items() if k != "force"}
                _note_seen({"kind": "data", "dash": dash, "path": request.path, "body": rec})
                if keys and is_live(_datasource_of(rec, rec.get("form_data"))):
                    from flask import g
                    g.devkit_live_keys = keys       # D1: read from the source now; _record keeps the result (KEEP_DATA_S)
                    return None
                entry = {"kind": "data", "path": request.path, "args": args, "body": rec,
                         "daily": is_daily(_datasource_of(rec, rec.get("form_data"))), "seen": int(time.time()), "dash": dash}
                store.hset(REQUESTS_KEY, _fingerprint("data", [entry["path"], rec, None]), json.dumps(entry))
                msg = _not_cached_message(dash, _datasource_of(rec, rec.get("form_data")), entry["daily"])
                return jsonify({"message": msg, "errors": [{"message": msg, "error_type": "GENERIC_BACKEND_ERROR",
                                                            "level": "warning", "extra": {}}]}), 422
            if path.startswith("/superset/explore_json") and request.args.get("force") == "true":
                request.args = ImmutableMultiDict([(k, v) for k, v in request.args.items(multi=True) if k != "force"])
        except Exception as exc:  # noqa: BLE001 — never break a page: the request goes on, without force
            app.logger.warning("devkit refresh: cache-only rule not applied: %s", exc)
        return None

    @app.before_request
    def _force_limit():  # noqa: ANN202
        """At most FORCE_PARALLEL chart queries of DEVKIT_FORCE_USERS (admin) reach their sources at once, all Superset
        processes together. A chart already in the cache is not counted. Over the limit a chart waits for a place up to
        FORCE_WAIT seconds, then answers that it waits its turn: a reload must not stack up waiting threads."""
        from flask import g

        try:
            if not FORCE_PARALLEL or request.method != "POST" or request.headers.get(REFRESH_HEADER) or not FORCE_USERS \
                    or not _may_force():
                return None
            path = request.path.rstrip("/")
            if path == "/api/v1/chart/data" and request.is_json:
                body = request.get_json(silent=True)
                if not isinstance(body, dict) or body.get("result_format", "json") != "json" \
                        or body.get("result_type", "full") not in ("full", "results"):
                    return None
                if not body.get("force") and not request.args.get("force"):
                    keys = _keys_of(body)
                    if keys and all(store.exists(DATA_PREFIX + k) for k in keys):
                        return None                         # served from the cache: no query, no place taken
                    dash = _dashboard_of({k: v for k, v in request.args.items() if k != "force"}, body.get("form_data"))
                    if keys and dash is not None and _bridge(body, keys, dash):
                        return None                         # admins too see the old result until they force
                else:
                    keys = _keys_of(body)
                    if keys:
                        # B4: one source query per cache key — the refresher or another admin may be running it
                        token = f"admin:{os.getpid()}:{id(request)}:{time.time()}"
                        if store.set(LOCK_PREFIX + keys[0], token, nx=True, ex=LOCK_S):
                            g.devkit_lock = (keys[0], token)
                        else:
                            from superset.extensions import db
                            db.session.rollback()           # no metadata transaction held while waiting
                            end = time.time() + FORCE_WAIT
                            while store.exists(LOCK_PREFIX + keys[0]) and time.time() < end:
                                time.sleep(0.5)
                            if not store.exists(LOCK_PREFIX + keys[0]) \
                                    and all(store.exists(DATA_PREFIX + k) for k in keys):
                                body = dict(body, force=False)    # just refreshed by the other one: read it
                                request._cached_json = (body, body)
                                request.args = ImmutableMultiDict(
                                    [(k, v) for k, v in request.args.items(multi=True) if k != "force"])
                                return None
                            msg = ("Ce graphique est déjà en cours de rafraîchissement depuis la source. "
                                   "Rechargez-le dans une minute.")
                            return jsonify({"message": msg, "errors": [{"message": msg,
                                            "error_type": "GENERIC_BACKEND_ERROR", "level": "warning",
                                            "extra": {}}]}), 429
            elif not (path.startswith("/superset/explore_json") and "/data/" not in path
                      and not any(request.args.get(k) in ("true", "1") for k in ("csv", "query", "samples"))):
                return None
            member = f"{os.getpid()}:{id(request)}:{time.time()}"
            lapse = int(os.environ.get("DEVKIT_SQLLAB_TIMEOUT", "300") or 300) + 120
            deadline = time.time() + FORCE_WAIT
            first = True
            while True:
                now = time.time()
                if store.eval(_TAKE_SLOT, 1, FORCE_SLOTS_KEY, now, FORCE_PARALLEL, now + lapse, member):
                    g.devkit_force_slot = member
                    return None
                if first:
                    # a waiting chart must not hold a metadata connection: reading the dataset (cache keys, rights)
                    # opened a transaction, which would stay open the whole wait (30 of them seen on 12-09)
                    from superset.extensions import db
                    db.session.rollback()
                    first = False
                if now >= deadline:
                    break
                time.sleep(0.5)
            msg = (f"{FORCE_PARALLEL} requêtes sont déjà en cours sur les sources : ce graphique attend son tour. "
                   "Rechargez-le dans une minute.")
            return jsonify({"message": msg, "errors": [{"message": msg, "error_type": "GENERIC_BACKEND_ERROR",
                                                        "level": "warning", "extra": {}}]}), 429
        except Exception as exc:  # noqa: BLE001 — never break a page: without the limit, the request goes on
            app.logger.warning("devkit refresh: query limit not applied: %s", exc)
            return None

    @app.teardown_request
    def _force_release(_exc):  # noqa: ANN001, ANN202
        from flask import g

        held = g.pop("devkit_lock", None)
        if held:
            try:
                store.eval(_UNLOCK, 1, LOCK_PREFIX + held[0], held[1])
            except Exception:  # noqa: BLE001 — it lapses by itself (LOCK_S)
                pass
        member = g.pop("devkit_force_slot", None)
        if member:
            try:
                store.zrem(FORCE_SLOTS_KEY, member)
            except Exception:  # noqa: BLE001 — the place lapses by itself
                pass

    def _dashboard(ref: str):  # noqa: ANN202
        from superset.extensions import db
        from superset.models.dashboard import Dashboard

        q = db.session.query(Dashboard)
        d = q.filter(Dashboard.id == int(ref)).one_or_none() if ref.isdigit() else q.filter(Dashboard.slug == ref).one_or_none()
        if d is None:
            abort(404)
        return d

    def _recorded(dash_id: int) -> int:
        n = 0
        for v in store.hvals(REQUESTS_KEY):
            try:
                n += json.loads(v).get("dash") == dash_id
            except ValueError:
                pass
        return n

    def refresh_now(ref: str):  # noqa: ANN202
        if not _may_force():
            abort(403)
        d = _dashboard(ref)
        n = _recorded(d.id)
        if n:
            store.hset(PROGRESS_KEY, str(d.id), json.dumps({"state": "queued", "total": n, "done": 0, "failed": 0,
                                                             "asked": time.time()}))
            store.sadd(NOW_KEY, str(d.id))
        return jsonify({"dashboard": d.id, "title": d.dashboard_title, "charts": n})

    def refresh_status(ref: str):  # noqa: ANN202
        if not _is_admin():
            abort(403)
        d = _dashboard(ref)
        raw = store.hget(PROGRESS_KEY, str(d.id))
        return jsonify(json.loads(raw) if raw else {"state": "none"})

    # Superset's CSRF protection covers this POST: the page sends the token /api/v1/security/csrf_token/ gives
    app.add_url_rule("/devkit/refresh/<ref>", "devkit_refresh_now", refresh_now, methods=["POST"])
    app.add_url_rule("/devkit/refresh/<ref>/status", "devkit_refresh_status", refresh_status, methods=["GET"])

    def cache_keys():  # noqa: ANN202
        """The cache keys Superset would use NOW for recorded chart requests, computed without running them
        (owner, 2026-12-08). A key moves when its dataset is edited (« changed_on » is part of it) or for any other
        reason Superset has; the refresher then still keeps the OLD entry alive, and every opening queries the
        database (dashboards 429, 445, 378 that day). Body {"bodies": {fp: chart-data body}} → {fp: [keys] | null}."""
        if not _is_admin():
            abort(403)
        out = {}
        for fp, body in ((request.get_json(silent=True) or {}).get("bodies") or {}).items():
            try:
                out[fp] = _keys_of(body)   # validate() first, as get_df_payload does: it rewrites WHERE/HAVING
            except Exception:  # noqa: BLE001 — a request Superset no longer accepts: no answer for it
                out[fp] = None
        return jsonify(out)

    from superset.extensions import csrf

    # the refresher's own call (Admin session, no page): exempt from the page's CSRF token like /api/v1/chart/data
    app.add_url_rule("/devkit/refresh-keys", "devkit_refresh_keys", csrf.exempt(cache_keys), methods=["POST"])

    @app.after_request
    def _record(response):  # noqa: ANN001, ANN202
        try:
            if request.method != "POST" or response.status_code != 200 or request.headers.get(REFRESH_HEADER):
                return response
            path = request.path.rstrip("/")
            args = {k: v for k, v in request.args.items() if k != "force"}
            if path == "/api/v1/chart/data":
                raw = request.get_data(cache=True)
                if not raw or len(raw) > MAX_BODY:
                    return response
                body = json.loads(raw)
                if body.get("result_format", "json") != "json" or body.get("result_type", "full") != "full":
                    return response
                body.pop("force", None)
                dash = _dashboard_of(args, body.get("form_data"))
                entry = {"kind": "data", "path": request.path, "args": args, "body": body,
                         "daily": is_daily(_datasource_of(body, body.get("form_data")))}
            elif path.startswith("/superset/explore_json") and "/data/" not in path:
                if any(request.args.get(k) in ("true", "1") for k in ("csv", "query", "results", "samples")):
                    return response
                form = {k: v for k, v in request.form.items() if k != "force"}
                if sum(len(v) for v in form.values()) > MAX_BODY:
                    return response
                try:
                    fd = json.loads(form.get("form_data") or request.args.get("form_data") or "{}")
                except ValueError:
                    fd = {}
                dash = _dashboard_of(args, fd)
                entry = {"kind": "legacy", "path": request.path, "args": args, "form": form,
                         "daily": is_daily(_datasource_of(None, fd))}
            else:
                return response
            if dash is None:
                return response          # Explore, SQL Lab's charts: somebody is drawing, not reading
            fp = _fingerprint(entry["kind"], [entry["path"], entry.get("body"), entry.get("form")])
            entry.update(seen=int(time.time()), dash=dash)
            store.hset(REQUESTS_KEY, fp, json.dumps(entry))
            _note_seen(entry)
            from flask import g
            for k in g.pop("devkit_live_keys", None) or []:
                # D1: a local source's result read live is kept like the others until the 07:00 run replaces it
                # (a dataset's own cache timeout, 900 s on the product's datasets, would end it within the hour)
                if 0 <= store.ttl(DATA_PREFIX + k) < KEEP_DATA_S:
                    store.expire(DATA_PREFIX + k, KEEP_DATA_S)
        except Exception as exc:  # noqa: BLE001 — recording is a convenience; the page's answer is not at stake
            app.logger.warning("devkit refresh: request not recorded: %s", exc)
        return response


# ── schedules ────────────────────────────────────────────────────────────────────────────────────────────────────

class Schedule(NamedTuple):
    every: int                 # seconds between two refreshes, 0 for none
    at: tuple[str, ...]        # times of day, HH:MM
    source: str                # « tag » or « default »

    @property
    def off(self) -> bool:
        return not self.every and not self.at

    def text(self) -> str:
        if self.at:
            return "at " + ", ".join(t.replace("@", " ") for t in self.at)
        if self.every:
            return f"every {self.every // 3600} h" if self.every % 3600 == 0 else f"every {self.every // 60} min"
        return "off"


_TIME = re.compile(r"([01]?\d|2[0-3])\s*[:hH]\s*([0-5]\d)")
_DOW = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
        "lun": 0, "mar": 1, "mer": 2, "jeu": 3, "ven": 4, "sam": 5, "dim": 6}
_DOW_NAME = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKLY_AT = os.environ.get("DEVKIT_WEEKLY_AT", "mon@13:00").strip()     # owner, 2026-12-12 (was mon,tue@13:00)
MONTHLY_AT = os.environ.get("DEVKIT_MONTHLY_AT", "1@19:00").strip()     # owner, 2026-12-12 (was 2,5@13:00)
_DOW_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def _days_at(v: str) -> list[str] | None:
    """« mon,tue@13:00 » → ["mon@13:00", "tue@13:00"]; « 2,5@13:00 » → ["d2@13:00", "d5@13:00"]; None if not one."""
    if "@" not in v:
        return None
    days, t = v.split("@", 1)
    m = _TIME.fullmatch(t.strip())
    if not m:
        return None
    hm = f"{int(m.group(1)):02d}:{m.group(2)}"
    out = []
    for d in (x.strip() for x in days.split(",") if x.strip()):
        if d[:3] in _DOW and d.isalpha():
            out.append(f"{_DOW_NAME[_DOW[d[:3]]]}@{hm}")
        elif d.isdigit() and 1 <= int(d) <= 31:
            out.append(f"d{int(d)}@{hm}")
        else:
            return None
    return out or None


def _at_parts(t: str) -> tuple[str | None, int, int]:
    """« 13:00 » → (None, 13, 0); « mon@13:00 » → ("mon", 13, 0); « d2@13:00 » → ("d2", 13, 0)."""
    day, _, hm = t.rpartition("@")
    h, m = map(int, hm.split(":"))
    return (day or None), h, m


def _day_ok(day: str | None, d: dt.date) -> bool:
    if day is None:
        return True
    if day.startswith("d"):
        return d.day == int(day[1:])
    return d.weekday() == _DOW_NAME.index(day)


def periodic(sched: Schedule) -> bool:
    """Weekly or monthly: a schedule whose times fall on given days only."""
    return any("@" in t for t in sched.at)


def interval_times(sched: Schedule) -> tuple[str, ...]:
    """An interval tag read on a daily source (Oracle, the CEM) as times of the day counted from midnight (owner,
    2026-12-15: « every 6 hours » on 365): refresh:6h → 00:00, 06:00, 12:00, 18:00. The source is then asked at
    those times like at a refresh:HH:MM tag's (B3, the cut-off, the cache kept to the next time). An interval
    shorter than DEVKIT_DAILY_MIN_EVERY_MIN gives none: it is not honoured there, the daily time applies."""
    if sched.source != "tag" or sched.at or not sched.every or sched.every < DAILY_MIN_EVERY_MIN * 60:
        return ()
    return tuple(f"{m // 60:02d}:{m % 60:02d}" for m in range(0, 1440, sched.every // 60))


def period_days(sched: Schedule) -> int:
    """The longest gap a periodic schedule leaves between two runs, in days: 31 with a day of the month, else 7."""
    return 31 if any(t.split("@", 1)[0].startswith("d") for t in sched.at if "@" in t) else 7


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " et " + xs[-1]


def fr_label(sched: Schedule) -> str:
    """The schedule in words, for SharpSight ▸ Santé: « Chaque jour à 07:00 », « Chaque lundi à 13:00 »,
    « Le 1er du mois à 19:00 », « Toutes les heures », « Jamais (refresh:off) »."""
    if sched.off:
        return "Jamais (refresh:off)"
    if not sched.at:
        if sched.every % 3600 == 0:
            return "Toutes les heures" if sched.every == 3600 else f"Toutes les {sched.every // 3600} h"
        return f"Toutes les {sched.every // 60} min"
    daily, weekly, monthly = [], {}, {}
    for t in sched.at:
        day, h, m = _at_parts(t)
        hm = f"{h:02d}:{m:02d}"
        if day is None:
            daily.append(hm)
        elif day.startswith("d"):
            monthly.setdefault(hm, []).append(int(day[1:]))
        else:
            weekly.setdefault(hm, []).append(_DOW_NAME.index(day))
    parts = []
    if daily:
        parts.append(f"chaque jour à {_and(sorted(daily))}")
    for hm, days in sorted(weekly.items()):
        parts.append(f"chaque {_and([_DOW_FR[d] for d in sorted(days)])} à {hm}")
    for hm, days in sorted(monthly.items()):
        parts.append(f"le {_and(['1er' if d == 1 else str(d) for d in sorted(days)])} du mois à {hm}")
    out = " ; ".join(parts)
    return out[0].upper() + out[1:]
_EVERY = re.compile(r"(\d+)\s*(m|min|mn|minutes?|h|hours?|heures?)")


def parse_schedule(values: list[str], source: str) -> tuple[Schedule, list[str]]:
    """« 06:30 », « 06h30 », « 30m », « 2h », « off » → a schedule, and the values it could not read."""
    every, at, bad = 0, set(), []
    for v in values:
        v = v.strip().lower()
        if not v:
            continue
        if v in ("off", "none", "non", "0"):
            return Schedule(0, (), source), bad
        if v in ("weekly", "hebdo", "hebdomadaire"):
            v = WEEKLY_AT
        elif v in ("monthly", "mensuel"):
            v = MONTHLY_AT
        if (days := _days_at(v)) is not None:
            at.update(days)
        elif m := _TIME.fullmatch(v):
            at.add(f"{int(m.group(1)):02d}:{m.group(2)}")
        elif m := _EVERY.fullmatch(v):
            n = int(m.group(1)) * (3600 if m.group(2).startswith("h") else 60)
            every = min(every, n) if every else n
        else:
            bad.append(v)
    return Schedule(every if not at else 0, tuple(sorted(at)), source), bad


def default_schedule() -> Schedule:
    at = [t for t in os.environ.get("DEVKIT_REFRESH_AT", "").split(",") if t.strip()]
    if at:
        sched, bad = parse_schedule(at, "default")
        if bad:
            sys.exit(f"DEVKIT_REFRESH_AT: not a time of day (HH:MM): {', '.join(bad)}")
        return sched
    return Schedule(_env_int("DEVKIT_REFRESH_EVERY_MIN", 60) * 60, (), "default")


def _slot(at: tuple[str, ...], now: dt.datetime, forward: bool) -> dt.datetime | None:
    """The last scheduled time already passed (forward=False), or the next one to come (forward=True)."""
    if not at:
        return None
    parts = [_at_parts(t) for t in at]
    step = 1 if forward else -1
    # a weekly or monthly time may be up to a month away: look day by day (63 days covers any month's 2nd and 5th)
    for i in range(0, 63):
        day = now.date() + dt.timedelta(days=step * i)
        best = None
        for d, h, m in parts:
            if not _day_ok(d, day):
                continue
            when = dt.datetime.combine(day, dt.time(h, m)).astimezone()
            if (when > now if forward else when <= now) and (best is None or (when < best if forward else when > best)):
                best = when
        if best is not None:
            return best
    return None


def next_refresh(sched: Schedule, read_at: float, now: float) -> float | None:
    if sched.at:
        return _slot(sched.at, dt.datetime.fromtimestamp(now).astimezone(), forward=True).timestamp()
    if sched.every:
        return max(read_at + sched.every, now)
    return None


# ── replay: the devkit-refresh container ─────────────────────────────────────────────────────────────────────────

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _log(msg: str) -> None:
    print(f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)


def _when(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d/%m %H:%M") if ts else "—"


class Refresher:
    TICK = 60          # seconds between two passes
    SCHEDULES_EVERY = 120  # seconds between two readings of the dashboards' tags
    MARGIN = 900       # a stretched entry lives this long past its next refresh, in case that refresh is late

    def __init__(self) -> None:
        import redis
        import requests

        self.base = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-devkit:8088").rstrip("/")
        self.store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
        self.password = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
        self.default = default_schedule()
        daily, bad = parse_schedule([DAILY_AT], "daily") if DAILY_AT and DAILY_AT.lower() != "off" else (None, [])
        if bad or (daily and not daily.at):
            sys.exit(f"DEVKIT_DAILY_REFRESH_AT: not a time of day (HH:MM): {DAILY_AT}")
        self.daily = daily
        self.daily_conn: dict[str, Schedule] = {}
        for name, at in DAILY_CONNECTIONS.items():
            sched, bad = parse_schedule([at], "daily")
            if bad or not sched.at:
                sys.exit(f"DEVKIT_DAILY_CONNECTIONS: {name}={at} is not a time of day (HH:MM)")
            self.daily_conn[name] = sched
        self.cutoff: tuple[int, int] | None = None
        if DAILY_CUTOFF and DAILY_CUTOFF.lower() != "off":
            try:
                h, m = (int(x) for x in DAILY_CUTOFF.split(":"))
                assert 0 <= h < 24 and 0 <= m < 60
            except (ValueError, AssertionError):
                sys.exit(f"DEVKIT_DAILY_CUTOFF: not a time of day (HH:MM): {DAILY_CUTOFF}")
            self.cutoff = (h, m)
        self.keep_days = _env_int("DEVKIT_REFRESH_KEEP_DAYS", 7)
        self.keep_days_tagged = _env_int("DEVKIT_REFRESH_KEEP_DAYS_SCHEDULED", 30)
        self.parallel = max(1, _env_int("DEVKIT_REFRESH_PARALLEL", 2))
        self.max_entries = _env_int("DEVKIT_REFRESH_MAX", 2000)
        self.keys_checked = 0.0
        # How long one request is waited for. Superset does NOT stop a chart query when its caller hangs up: a
        # refresher that gave up at 330 s left the query running in a Superset thread and sent the next one, and on
        # 2026-12-08 59 Oracle queries piled up that way, filled 6 workers and held every page behind them. Waiting
        # until the query ends keeps the refresher at DEVKIT_REFRESH_PARALLEL threads at most (3,600 s on .119).
        self.timeout = _env_int("DEVKIT_REFRESH_TIMEOUT", _env_int("DEVKIT_SQLLAB_TIMEOUT", 300) + 30)
        self.saved = os.environ.get("DEVKIT_REFRESH_FILE", "/app/superset_home/devkit-refresh/requests.json")
        self.session = requests.Session()
        self.session.headers[REFRESH_HEADER] = "1"
        # per recorded request: its cache keys, when its data was read, when it last failed (kept in Redis too, so
        # a restart of this container does not ask the database again for what is already in the cache)
        self.state: dict[str, dict] = {}
        for fp, v in self.store.hgetall(STATE_KEY).items():
            try:
                self.state[fp] = json.loads(v)
            except ValueError:
                pass
        self.dashboards: dict[int, dict] = {}   # id -> {title, schedule}
        self.schedules_read = 0.0

    # ── signing in ──
    def sign_in(self) -> None:
        s = self.session
        s.cookies.clear()
        page = s.get(f"{self.base}/login/", timeout=30)
        m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.text) or \
            re.search(r'id="csrf_token"[^>]*value="([^"]+)"', page.text)
        r = s.post(f"{self.base}/login/", timeout=30, allow_redirects=False,
                   data={"username": REFRESH_USER, "password": self.password, "csrf_token": m.group(1) if m else ""})
        me = s.get(f"{self.base}/api/v1/me/", timeout=30)
        if me.status_code != 200:
            raise RuntimeError(f"cannot sign in as {REFRESH_USER} (login {r.status_code}, /me {me.status_code}) — "
                               "devkit-init creates the account: did it run with this DEVKIT_SECRET_KEY?")

    # ── the dashboards and their tags ──
    def read_schedules(self) -> None:
        found, page = {}, 0
        while True:
            q = f"(columns:!(id,dashboard_title,tags.name),page:{page},page_size:100)"
            r = self.session.get(f"{self.base}/api/v1/dashboard/", params={"q": q}, timeout=60)
            if r.status_code in (401, 403):
                raise PermissionError("signed out")
            r.raise_for_status()
            rows = r.json().get("result", [])
            for d in rows:
                values = [t["name"].split(":", 1)[1] for t in d.get("tags") or []
                          if t.get("name", "").lower().replace(" ", "").startswith("refresh:")]
                if values:
                    sched, bad = parse_schedule(values, "tag")
                    if bad:
                        _log(f"dashboard {d['id']} « {d['dashboard_title']} »: tag(s) not understood, ignored: "
                             + ", ".join(f"refresh:{b}" for b in bad) + " — write refresh:06:30, refresh:30m or refresh:off")
                    if not sched.every and not sched.at and bad:
                        sched = self.default
                else:
                    sched, bad = self.default, []
                found[d["id"]] = {"title": d["dashboard_title"], "schedule": sched,
                                  "bad": [f"refresh:{b}" for b in bad]}
            if len(rows) < 100:
                break
            page += 1
        changed = [i for i in found if i in self.dashboards and found[i]["schedule"] != self.dashboards[i]["schedule"]]
        for i in changed:
            _log(f"dashboard {i} « {found[i]['title']} »: schedule now {found[i]['schedule'].text()}")
        self.dashboards = found
        self.schedules_read = time.time()

    def schedule_of(self, entry: dict) -> Schedule:
        d = self.dashboards.get(entry.get("dash"))
        own = self.daily_conn.get(entry.get("daily_conn") or "") if entry.get("daily") else None
        tag = d["schedule"] if d else None
        if entry.get("daily") and tag is not None and tag.source == "tag" and periodic(tag):
            # weekly or monthly (owner, 2026-12-08): on its days, the CEM's and Oracle's charts included
            return Schedule(0, tag.at, "daily")
        # the dashboard's own times for its daily sources: a refresh:HH:MM tag, or an interval of at least
        # DEVKIT_DAILY_MIN_EVERY_MIN turned into times of the day (owner, 2026-12-15: refresh:6h on 365)
        tag_at = self.dash_times(entry.get("dash")) if tag is not None and not periodic(tag) else ()
        if own:
            # a connection with its own daily time (the CEM at 07:00): that time, unless the dashboard sets its own
            # with a tag (owner, 2026-12-15: the health checks at 06:00, their CEM charts included)
            if tag_at:
                return Schedule(0, tag_at, "daily")
            return own
        if entry.get("daily") and self.daily:
            # A daily source (Oracle) is asked at fixed times: a dashboard may choose them with a refresh:HH:MM tag
            # (set in its properties, Tags) or an interval of six hours or more; a shorter one (refresh:2h) or
            # refresh:off is not honoured there — the global time applies (owner's rule, 2026-12-01; 2026-12-15).
            if tag_at:
                return Schedule(0, tag_at, "daily")
            return self.daily
        return d["schedule"] if d else self.default

    # ── the list ──
    def load(self) -> dict[str, dict]:
        raw = self.store.hgetall(REQUESTS_KEY)
        if not raw and os.path.exists(self.saved):
            with open(self.saved, encoding="utf-8") as f:
                kept = json.load(f)
            if kept:
                self.store.hset(REQUESTS_KEY, mapping={k: json.dumps(v) for k, v in kept.items()})
                _log(f"the cache was empty: {len(kept)} recorded request(s) put back from {self.saved}")
                raw = self.store.hgetall(REQUESTS_KEY)
        entries = {}
        for fp, v in raw.items():
            try:
                e = json.loads(v)
            except ValueError:
                e = None
            if not isinstance(e, dict) or e.get("dash") is None:
                self.store.hdel(REQUESTS_KEY, fp)   # unreadable, or recorded before requests named their dashboard
                continue
            entries[fp] = e
        self.merge_copies(entries)
        self.mark_daily(entries)
        # forget what nobody opened for a while (longer for a dashboard somebody scheduled), what belongs to a
        # dashboard that no longer exists, and the oldest beyond MAX
        now = time.time()
        old = []
        for fp, e in entries.items():
            sched = self.schedule_of(e)
            days = self.keep_days_tagged if sched.source == "tag" else self.keep_days
            if e.get("seen", 0) < now - days * 86400 or (self.dashboards and e["dash"] not in self.dashboards):
                old.append(fp)
        # beyond MAX the least recently opened go first, but a weekly or monthly dashboard's requests last: they are
        # opened once a week or a month by design, and dropping them would leave that dashboard empty until reopened
        ranked = sorted((fp for fp in entries if fp not in old),
                        key=lambda fp: (not periodic(self.schedule_of(entries[fp])), -entries[fp].get("seen", 0)))
        old += ranked[self.max_entries:]
        if old:
            self.store.hdel(REQUESTS_KEY, *old)
            self.store.hdel(STATE_KEY, *old)
            for fp in old:
                entries.pop(fp, None)
                self.state.pop(fp, None)
        return entries

    def merge_copies(self, entries: dict[str, dict]) -> None:
        """Keep one recorded request per query (_same_query): the one whose cache keys are known (read most
        recently), with the latest `seen` of the group so that it lives as long as its most recent copy. Superset
        keeps recording a new copy at each browser session; this runs before every pass."""
        groups: dict[str, list[str]] = {}
        for fp, e in entries.items():
            groups.setdefault(_same_query(e), []).append(fp)
        drop = []
        for fps in groups.values():
            if len(fps) < 2:
                continue
            fps.sort(key=lambda fp: (bool((self.state.get(fp) or {}).get("keys")),
                                     (self.state.get(fp) or {}).get("read_at") or 0,
                                     entries[fp].get("seen", 0)), reverse=True)
            keep, rest = fps[0], fps[1:]
            seen = max(entries[fp].get("seen", 0) for fp in fps)
            if entries[keep].get("seen", 0) < seen:
                entries[keep]["seen"] = seen
                self.store.hset(REQUESTS_KEY, keep, json.dumps(entries[keep]))
            drop += rest
        if drop:
            self.store.hdel(REQUESTS_KEY, *drop)
            self.store.hdel(STATE_KEY, *drop)
            for fp in drop:
                entries.pop(fp, None)
                self.state.pop(fp, None)
            _log(f"{len(drop)} recorded request(s) merged into the one asking the same query")

    def mark_daily(self, entries: dict[str, dict]) -> None:
        """A request recorded before the daily rule (or on another machine) does not say whether its source is a
        daily one: ask Superset which connection its dataset uses, once per dataset, and write the answer back."""
        if not (DAILY_BACKENDS or DAILY_CONNECTIONS):
            return
        backends: dict[int, tuple[str, str]] = getattr(self, "_backends", {})
        self._backends = backends
        for fp, e in entries.items():
            if e.get("daily_v") == 2:
                continue                  # v2 (2026-12-08) also knows the connection: earlier ones are asked again
            fd = None
            if e["kind"] == "legacy":
                try:
                    fd = json.loads((e.get("form") or {}).get("form_data") or "{}")
                except ValueError:
                    fd = {}
            ds = _datasource_of(e.get("body"), fd if fd is not None else (e.get("body") or {}).get("form_data"))
            if ds is None:
                continue
            if ds not in backends:
                r = self.session.get(f"{self.base}/api/v1/dataset/{ds}",
                                     params={"q": "(columns:!(database.backend,database.database_name))"}, timeout=30)
                if r.status_code in (401, 403):
                    raise PermissionError("signed out")
                if not r.ok:
                    continue                      # a dataset gone or unreadable: asked again at the next pass
                db_ = (r.json().get("result") or {}).get("database") or {}
                backends[ds] = ((db_.get("backend") or "").lower(), (db_.get("database_name") or "").lower())
            backend, conn = backends[ds]
            e["daily_conn"] = conn if conn in DAILY_CONNECTIONS else None
            e["daily"] = backend in DAILY_BACKENDS or e["daily_conn"] is not None
            e["daily_v"] = 2
            self.store.hset(REQUESTS_KEY, fp, json.dumps(e))

    def save(self, entries: dict[str, dict]) -> None:
        os.makedirs(os.path.dirname(self.saved), exist_ok=True)
        tmp = f"{self.saved}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries, f)
        os.replace(tmp, self.saved)

    # ── one request ──
    def ask(self, entry: dict, force: bool) -> tuple[list[str], float]:
        """Send the recorded request; return its cache keys and the age of the data it answered with (seconds)."""
        url = f"{self.base}{entry['path']}"
        params = dict(entry.get("args") or {})
        if entry["kind"] == "data":
            r = self.session.post(url, params=params, json=dict(entry["body"], force=force), timeout=self.timeout)
        else:
            if force:
                params["force"] = "true"
            r = self.session.post(url, params=params, data=entry["form"], timeout=self.timeout)
        if r.status_code in (401, 403) and "login" in r.url:
            raise PermissionError("signed out")
        r.raise_for_status()
        out = r.json()
        results = out.get("result") if entry["kind"] == "data" else [out]
        keys, ages = [], []
        for res in results or []:
            if res.get("error"):
                raise RuntimeError(str(res["error"])[:200])
            if res.get("cache_key"):
                keys.append(res["cache_key"])
            if res.get("cached_dttm"):
                try:
                    when = dt.datetime.fromisoformat(str(res["cached_dttm"]).replace("Z", "+00:00"))
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=dt.timezone.utc)
                    ages.append((dt.datetime.now(dt.timezone.utc) - when).total_seconds())
                except ValueError:
                    pass
        return keys, (max(ages) if ages else 0.0)

    def ttl_left(self, keys: list[str]) -> int:
        """Seconds the shortest-lived of these cache entries has left; -2 when one is gone, -1 when it never ends."""
        lefts = [self.store.ttl(DATA_PREFIX + k) for k in keys]
        if not lefts or any(t == -2 for t in lefts):
            return -2
        finite = [t for t in lefts if t >= 0]
        return min(finite) if finite else -1

    def stretch(self, fp: str, sched: Schedule, now: float) -> None:
        """Keep the entry in the cache until its next refresh (and MARGIN beyond): no query in between."""
        st = self.state.get(fp) or {}
        nxt = next_refresh(sched, st.get("read_at", now), now)
        if nxt is None:
            return
        # a refresh at a time of day (07:00 for all, owner 2026-12-08) keeps DAILY_MARGIN: dashboards are read from
        # the cache only, so an entry must outlive a run that reaches it hours late
        want = max(int(nxt - now + (DAILY_MARGIN if sched.at else self.MARGIN)), KEEP_DATA_S)
        for k in st.get("keys", []):
            left = self.store.ttl(DATA_PREFIX + k)
            if 0 <= left < want - 3600:                   # more than an hour short (not every key at every pass)
                self.store.expire(DATA_PREFIX + k, want)

    # ── when is an entry due ──
    def due(self, fp: str, sched: Schedule, now: float) -> str | None:
        why = self._due(fp, sched, now)
        if why and self.tried_out(self.state.get(fp) or {}, sched, now):
            # asked MAX_TRIES_PER_RUN times in this run already, whatever came back: the next run (2026-12-16: six
            # charts of 393, 408 and 426 were asked again at every pass, their copy reading an old result each time).
            # Only one that would be asked again is counted (2026-12-17: the log called 148 fresh charts « capped »)
            self.__dict__.setdefault("capped", set()).add(fp)   # for the pass's log line
            return None
        return why

    def _due(self, fp: str, sched: Schedule, now: float) -> str | None:
        if sched.off:
            return None                                   # refresh:off — the refresher leaves it entirely alone
        st = self.state.get(fp)
        if st is None:
            if not sched.at:
                return "first look"
            # cache-only dashboards (owner, 2026-12-08): a request recorded during the day (a reader refused for want
            # of a cached result) is filled by the next run at its time, not queried at once
            self.state[fp] = st = {"new_at": now}
            self.store.hset(STATE_KEY, fp, json.dumps(st))
        if st.get("failed_at") and now - st["failed_at"] < 600:
            return None                                   # failed less than ten minutes ago: leave it a while
        if periodic(sched) and self.daily and not st.get("read_at"):
            # a view never filled on a weekly or monthly dashboard (owner, 2026-12-08): the next morning run fills it
            # once, instead of the reader waiting a week or a month; then it follows its dashboard's days
            last_d = _slot(self.daily.at, dt.datetime.fromtimestamp(now).astimezone(), forward=False)
            if last_d and st.get("new_at", 0) < last_d.timestamp() and st.get("fails", 0) < DAILY_TRIES:
                return "catch-up"
        if (periodic(sched) and sched.source == "daily" and self.daily and st.get("read_at") and st.get("keys")
                and self.ttl_left(st["keys"]) == -2):
            # a weekly or monthly result Redis lost (memory full, restart without its copy, owner 2026-12-12): filled
            # again in the morning window (at once before the cut-off, else the next morning), not on its own day
            last_d = _slot(self.daily.at, dt.datetime.fromtimestamp(now).astimezone(), forward=False)
            tried = st.get("fails", 0) >= DAILY_TRIES and (st.get("failed_at") or 0) >= (last_d.timestamp() if last_d else 0)
            if last_d and st["read_at"] < last_d.timestamp() and not tried:
                return "catch-up"
        if st.get("moved") and now - st.get("moved_done", 0) > MOVED_AGAIN:
            # Superset's key is no longer the one kept (check_keys): every opening would query the database
            # until the next run. One query now instead, whatever the time (not cut off: it saves the readers')
            return "key moved"
        if sched.source == "daily":
            # the source is asked at its time and no other: an entry gone from the cache waits for the next run
            last = _slot(sched.at, dt.datetime.fromtimestamp(now).astimezone(), forward=False)
            if not last or st.get("read_at", st.get("new_at", 0)) >= last.timestamp():
                return None
            # failed_at may be stored as null (an adopted result clears it): `or 0`, not a .get default. On
            # 2026-12-10 three such entries (dashboard 456) made every pass fail from 07:06 and the 07:00 run was lost
            if st.get("fails", 0) >= DAILY_TRIES and (st.get("failed_at") or 0) >= last.timestamp():
                return None                               # tried enough since this run's time: tomorrow
            return "daily run"
        if st.get("keys") and self.ttl_left(st["keys"]) == -2:
            return "gone from the cache"
        read_at = st.get("read_at", st.get("new_at", 0))
        if sched.at:
            last = _slot(sched.at, dt.datetime.fromtimestamp(now).astimezone(), forward=False)
            return "scheduled time" if last and read_at < last.timestamp() else None
        if sched.every and now - read_at >= sched.every:
            return "schedule"
        return None

    def run_window(self, sched: Schedule, now: float) -> float:
        """When the run a scheduled request belongs to began: the last time of its schedule (the newer of its own and
        the morning run's for a weekly/monthly one, whose never-filled views the morning fills), or the start of the
        current period of an interval (refresh:15m: each quarter hour). MAX_TRIES_PER_RUN counts the tries since."""
        t = dt.datetime.fromtimestamp(now).astimezone()
        starts = [s.timestamp() for s in (_slot(sched.at, t, forward=False),
                                          _slot(self.daily.at, t, forward=False) if periodic(sched) and self.daily
                                          else None) if s]
        if starts:
            return max(starts)
        step = sched.every or 3600
        return float(int(now // step) * step)

    def tried_out(self, st: dict, sched: Schedule, now: float) -> bool:
        return st.get("tries_win") == self.run_window(sched, now) and st.get("tries", 0) >= MAX_TRIES_PER_RUN

    def count_try(self, st: dict, sched: Schedule, now: float) -> None:
        win = self.run_window(sched, now)
        if st.get("tries_win") != win:
            st["tries_win"], st["tries"] = win, 0
        st["tries"] = st.get("tries", 0) + 1

    # ── what a query costs: the night's order ──
    @staticmethod
    def dataset_of(entry: dict) -> int | None:
        fd: object = (entry.get("body") or {}).get("form_data")
        if entry.get("kind") == "legacy":
            try:
                fd = json.loads((entry.get("form") or {}).get("form_data") or "{}")
            except ValueError:
                fd = {}
        return _datasource_of(entry.get("body"), fd)

    def note_cost(self, entry: dict, took: float) -> None:
        ds = self.dataset_of(entry)
        if ds is None:
            return
        try:
            old = float(self.store.hget(COST_KEY, str(ds)) or 0)
            self.store.hset(COST_KEY, str(ds), round(old * 0.7 + took * 0.3 if old else took, 1))
        except Exception:  # noqa: BLE001 — the order of the night is a convenience
            pass

    def order(self, todo: list) -> None:
        """The daily sources first; among them the cheapest queries first (owner, 2026-12-08): every quick
        dashboard is ready early, and the few heavy ones (dataset 3725's 7-minute view) close the night instead of
        holding the rest back past 08:00. Other sources: one dashboard after another, as before."""
        try:
            cost = {k.decode() if isinstance(k, bytes) else k: float(v) for k, v in self.store.hgetall(COST_KEY).items()}
        except Exception:  # noqa: BLE001
            cost = {}

        def key(t: tuple) -> tuple:
            # every source at 07:00 since 2026-12-08: the cheapest queries first, whatever their source, so the
            # quick dashboards are ready within minutes and the heavy Oracle views close the run
            e = t[1]
            # what readers opened first, then the other filter values (expand_filters)
            return (e.get("made") == "filter", cost.get(str(self.dataset_of(e)), COST_UNKNOWN), e["dash"])
        todo.sort(key=key)

    def check_keys(self, entries: dict[str, dict]) -> None:
        """Every KEYS_EVERY: ask Superset (/devkit/refresh-keys, nothing run) which cache keys the recorded requests
        have NOW. A request whose key moved is either adopted (somebody already filled the new key) or marked
        « moved » for due(). Added 2026-12-08: dashboards 429, 445 and 378 queried Oracle at every opening for
        hours while the refresher kept their old keys alive."""
        if time.time() - self.keys_checked < KEYS_EVERY:
            return
        self.keys_checked = time.time()
        bodies = {fp: e["body"] for fp, e in entries.items()
                  if e.get("kind") == "data" and (self.state.get(fp) or {}).get("keys")}
        fps, moved, adopted, carried = list(bodies), 0, 0, 0
        for i in range(0, len(fps), 50):
            try:
                r = self.session.post(f"{self.base}/devkit/refresh-keys",
                                      json={"bodies": {fp: bodies[fp] for fp in fps[i:i + 50]}}, timeout=300)
                if r.status_code in (401, 403) and "login" in r.url:
                    raise PermissionError("signed out")
                r.raise_for_status()
                now_keys = r.json()
            except PermissionError:
                raise
            except Exception as exc:  # noqa: BLE001 — the check is a safeguard; the pass goes on without it
                _log(f"cache keys not checked ({exc}); next try in {KEYS_EVERY // 60} min")
                return
            for fp, keys in now_keys.items():
                st = self.state.setdefault(fp, {})
                if not keys or set(keys) == set(st.get("keys") or []):
                    continue
                if all(self.store.exists(DATA_PREFIX + k) for k in keys):
                    st["keys"] = keys                    # already filled under the new key: keep that one alive
                    adopted += 1
                elif self.carry(st.get("keys") or [], keys):
                    # owner, 2026-12-10: the old result is copied under the new key and stays until the next scheduled
                    # run (read_at is kept, so that run replaces it) or an admin's force; no query now
                    st["keys"] = keys
                    carried += 1
                else:                                    # nothing old to keep: one query now, as before
                    st["moved"] = time.time()
                    moved += 1
                self.store.hset(STATE_KEY, fp, json.dumps(st))
        # where Superset's gate (_bridge) finds a chart's last result when its key moves: rebuilt every hour
        index = {_same_query(e): json.dumps(self.state[fp]["keys"]) for fp, e in entries.items()
                 if e.get("kind") == "data" and (self.state.get(fp) or {}).get("keys")}
        pipe = self.store.pipeline()
        pipe.delete(LAST_KEYS_KEY)
        if index:
            pipe.hset(LAST_KEYS_KEY, mapping=index)
        pipe.execute()
        if moved or adopted or carried:
            _log(f"cache keys checked: {carried} moved with their old result kept until the next run, {moved} moved "
                 f"with nothing to keep (re-queried once), {adopted} already filled under their new key")

    def run_unique(self, todo: list, call, handle) -> None:  # noqa: ANN001
        """B4 (owner, 2026-12-10): one source query per cache key. Superset's key ignores the dashboard, so a chart
        shown on two dashboards (or two recordings of one query) was forced twice; now the first of each group is
        run and the others take its outcome and its keys."""
        groups: dict[tuple, list] = {}
        for t in todo:
            # what Superset's cache key is made of, without the dashboard (the key does not include it)
            groups.setdefault(_same_query(dict(t[1], dash=None)), []).append(t)
        twins = {g[0][0]: g[1:] for g in groups.values() if len(g) > 1}
        if twins:
            _log(f"{sum(map(len, twins.values()))} request(s) share the query of another one: run once (B4)")

        def handle_group(item: tuple, result: tuple) -> None:
            handle(item, result)
            fp, outcome, took = result
            src = self.state.get(fp) or {}
            for t in twins.get(item[0], []):
                st = self.state.setdefault(t[0], {})
                # MAX_TRIES_PER_RUN counts a twin's share of a scheduled pass. The « re-query now » list holds (fp, entry)
                # pairs, not (fp, entry, why, schedule): reading t[2] there crashed every re-query with a twin
                # (2026-12-17, « tuple index out of range », progress left « running »); those are never counted
                if len(t) >= 4 and t[2] not in ("asked now", "first look") and outcome != "left for tonight":
                    self.count_try(st, t[3], time.time())
                if outcome.startswith("failed"):
                    st.update(failed_at=src.get("failed_at"), error=src.get("error"), fails=st.get("fails", 0) + 1)
                    out = outcome
                elif src.get("keys") and outcome != "left for tonight":
                    st.update(keys=src["keys"], read_at=src.get("read_at"), failed_at=None, error=None, fails=0)
                    if st.pop("moved", None):
                        st["moved_done"] = time.time()
                    out = "same query"
                else:
                    out = outcome
                self.store.hset(STATE_KEY, t[0], json.dumps(st))
                handle(t, (t[0], out, 0.0))

        self.run_all([g[0] for g in groups.values()], call, handle_group)

    def lock(self, keys: list[str]) -> str | None:
        """B4: hold a cache key while its source query runs (shared with Superset's admin path, _force_limit). None
        when somebody else already runs it."""
        if not keys:
            return ""
        token = f"refresher:{os.getpid()}:{time.time()}"
        return token if self.store.set(LOCK_PREFIX + keys[0], token, nx=True, ex=LOCK_S) else None

    def unlock(self, keys: list[str], token: str | None) -> None:
        if keys and token:
            try:
                self.store.eval(_UNLOCK, 1, LOCK_PREFIX + keys[0], token)
            except Exception:  # noqa: BLE001 — it lapses by itself (LOCK_S)
                pass

    def days_seen(self) -> dict[str, int]:
        """B3: on how many of the last SEEN_DAYS days each query (_same_query) was asked; read once an hour."""
        if time.time() - getattr(self, "days_read", 0) < 3600 and hasattr(self, "days"):
            return self.days
        counts: dict[str, int] = {}
        for i in range(SEEN_DAYS):
            for sq in self.store.smembers(SEEN_PREFIX + _day(time.time() - i * 86400)):
                counts[sq] = counts.get(sq, 0) + 1
        self.days, self.days_read = counts, time.time()
        return counts

    def wanted(self, fp: str, e: dict, sched: Schedule | None = None) -> bool:
        """B3 (owner, 2026-12-10: « reduce and master the queries on Oracle and CEM »): a daily source's request is
        re-queried at its run when it is a filter value the refresher expands, was opened in the last RECENT_DAYS
        days, or was asked on REGULAR_DAYS days of the last SEEN_DAYS (a dashboard read once a week or so). A one-off
        (a cross-filter click, a rare combination) is re-queried for RECENT_DAYS mornings, then waits to be asked
        again instead of costing Oracle every day; its last result stays in the cache meanwhile."""
        if e.get("made") in ("filter", "default"):    # « default »: the view a first-value filter opens on today
            return True
        st = self.state.get(fp) or {}
        if not st.get("read_at") or st.get("keys") and self.ttl_left(st["keys"]) == -2:
            return True                                  # never filled, or gone from the cache: fill it once
        # a weekly or monthly dashboard is opened once a week or a month by design: « recent » is two of its periods
        # (14 or 62 days), else its monthly run would skip what was opened 3 weeks ago (owner, 2026-12-12)
        recent = max(RECENT_DAYS, 2 * period_days(sched)) if sched is not None and periodic(sched) else RECENT_DAYS
        if e.get("seen", 0) >= time.time() - recent * 86400:
            # opened in the last RECENT_DAYS days. « asked since its last refresh » alone (first version, 12-10 20:38)
            # would have left dashboards 365, 53, 393, 410 on yesterday's data on 12-11 (nobody opened them that
            # evening) and every Monday after a quiet weekend: the simulation of that night showed it before 07:00
            return True
        return self.days_seen().get(_same_query(e), 0) >= REGULAR_DAYS

    def carry(self, old: list[str], new: list[str]) -> bool:
        """Copy the result kept under the old keys to the new ones (COPY never overwrites one already there)."""
        if not old or len(old) != len(new) or not all(self.store.exists(DATA_PREFIX + o) for o in old):
            return False
        for o, k in zip(old, new):
            if self.store.copy(DATA_PREFIX + o, DATA_PREFIX + k):
                self.store.expire(DATA_PREFIX + k, KEEP_DATA_S)
        return all(self.store.exists(DATA_PREFIX + k) for k in new)

    # ── every filter value (owner, 2026-12-08: « the cache holds every chart for every filter value ») ──
    def filter_values(self, entry: dict, force: bool, fp: str | None = None) -> list | None:
        """The values a dashboard's select filter offers today: its own recorded request, sent again (force at the
        morning run, so « J-1 (08/12/2026) » replaces yesterday's labels). None when it cannot be read or the list
        is cut by its row limit (then nothing of it can be called stale)."""
        body = dict(entry["body"], force=force)
        r = self.session.post(f"{self.base}{entry['path']}", params=dict(entry.get("args") or {}), json=body,
                              timeout=self.timeout)
        if r.status_code in (401, 403) and "login" in r.url:
            raise PermissionError("signed out")
        if not r.ok:
            return None
        res = (r.json().get("result") or [{}])[0]
        if force and fp and res.get("cache_key") and not res.get("error"):
            # B4: this value list was just read from its source: the replay of the same run skips it
            st = self.state.setdefault(fp, {})
            st.update(keys=[res["cache_key"]], read_at=time.time(), failed_at=None, error=None, fails=0)
            self.store.hset(STATE_KEY, fp, json.dumps(st))
        col = ((body.get("form_data") or {}).get("groupby") or [None])[0]
        rows = res.get("data") or []
        limit = ((body.get("queries") or [{}])[0]).get("row_limit") or 1000
        if res.get("error") or not col or len(rows) >= limit:
            return None
        return [row.get(col) for row in rows]

    def dashboard_filters(self, dash: int) -> list[dict]:
        r = self.session.get(f"{self.base}/api/v1/dashboard/{dash}", timeout=60)
        if r.status_code in (401, 403) and "login" in r.url:
            raise PermissionError("signed out")
        if not r.ok:
            return []
        try:
            md = json.loads((r.json().get("result") or {}).get("json_metadata") or "{}")
        except ValueError:
            return []
        out = []
        for f in md.get("native_filter_configuration") or []:
            cv = f.get("controlValues") or {}
            col = ((f.get("targets") or [{}])[0].get("column") or {}).get("name")
            if f.get("filterType") != "filter_select" or not col or cv.get("inverseSelection"):
                continue
            sc = f.get("scope") or {}
            out.append({"id": f.get("id"), "col": col, "first": bool(cv.get("defaultToFirstItem")),
                        "default": ((f.get("defaultDataMask") or {}).get("filterState") or {}).get("value"),
                        # the charts it reaches: chartsInScope when Superset wrote it; else the whole dashboard but
                        # the excluded (a scope on one tab without that list cannot be read here: none)
                        "scope": set(f["chartsInScope"]) if f.get("chartsInScope") else None,
                        "all_but": set(sc.get("excluded") or []) if sc.get("rootPath") == ["ROOT_ID"] else None})
        return out

    def periodic_dash(self, dash: int) -> bool:
        d = self.dashboards.get(dash)
        return bool(d and periodic(d["schedule"]))

    def own_time_dash(self, dash: int) -> bool:
        """A dashboard whose refresh:HH:MM tag runs it at other times than the morning run (the health checks at
        06:00, owner 2026-12-15): its filters' values are read at ITS time, like a weekly one's, so that its run
        already has today's values (« Jour contrôlé » on yesterday) instead of waiting for the 07:00 run's."""
        d = self.dashboards.get(dash)
        s = d["schedule"] if d else None
        at = self.dash_times(dash) if s and not periodic(s) else ()
        return bool(at and (not self.daily or tuple(at) != tuple(self.daily.at)))

    def dash_times(self, dash: int | None) -> tuple[str, ...]:
        """The times of the day a dashboard's tag gives its daily sources: its refresh:HH:MM (or weekly/monthly)
        times, else its interval as times from midnight (interval_times), else none."""
        d = self.dashboards.get(dash)
        s = d["schedule"] if d else None
        if s is None or s.source != "tag":
            return ()
        return s.at or interval_times(s)

    def expand_filters(self, entries: dict[str, dict], force: bool, dry: bool = False,
                       only: set[int] | None = None) -> dict:
        """Each recorded dashboard's charts, for every value of each of its select filters, the others left at their
        default: one filter changed at a time (every combination of six filters would be millions of queries).
        The values are the filter's own of today, so dated labels (« J-2 (06/12/2026) ») follow the calendar; a
        recorded request on a value the filter no longer offers is put back on the filter's default, or dropped.
        Charts never opened (no recorded request) are not invented: their request is built by the browser."""
        stats: dict = {"dashboards": {}, "added": 0, "dropped": 0}
        by_dash: dict[int, list[str]] = {}
        for fp, e in entries.items():
            if e.get("kind") != "data":
                continue
            # a weekly or monthly dashboard reads its filters' values on its own days (only=), not every morning
            # so does a dashboard with a time of its own (own_time_dash)
            if (e["dash"] in only) if only is not None else not (self.periodic_dash(e["dash"])
                                                                   or self.own_time_dash(e["dash"])):
                by_dash.setdefault(e["dash"], []).append(fp)
        add: dict[str, dict] = {}
        drop: list[str] = []
        try:
            cost = {str(k): float(v) for k, v in self.store.hgetall(COST_KEY).items()}
        except Exception:  # noqa: BLE001
            cost = {}
        # B6 (owner, 2026-12-10): every filter's values are read first, several at a time (they were read one after
        # another before the morning's work list was built, and wrote no heartbeat meanwhile)
        fdefs_of: dict[int, dict] = {}
        need: dict[tuple, list[str]] = {}
        for dash, fps in sorted(by_dash.items()):
            fdefs_of[dash] = fdefs = {f["id"]: f for f in self.dashboard_filters(dash)}
            for fp in fps:
                nid = (entries[fp]["body"].get("form_data") or {}).get("native_filter_id")
                if nid in fdefs:
                    need.setdefault((dash, nid), []).append(fp)

        def read_values(item: tuple) -> tuple:
            vals = None
            for fp in item[1]:                    # the next recorded request of the same filter if one fails
                try:
                    vals = self.filter_values(entries[fp], force, fp)
                except PermissionError:
                    raise
                except Exception:  # noqa: BLE001 — that filter is not expanded this time
                    vals = None
                if vals is not None:
                    break
            return item[0], vals

        with concurrent.futures.ThreadPoolExecutor(max(1, min(self.parallel, 8))) as pool:
            for (dash, nid), vals in pool.map(read_values, need.items()):
                self.store.set(HEARTBEAT_KEY, int(time.time()))
                if vals is not None:
                    fdefs_of[dash][nid]["values"] = vals
        for dash, fps in sorted(by_dash.items()):
            fdefs = fdefs_of[dash]
            if not fdefs:
                continue
            charts = []
            for fp in fps:
                fd = (entries[fp]["body"].get("form_data") or {})
                nid = fd.get("native_filter_id")
                if not nid and fd.get("slice_id"):
                    charts.append(fp)
            filters = [f for f in fdefs.values() if f.get("values") and len(f["values"]) <= FILTER_MAX_VALUES]
            for f in fdefs.values():
                f["dflt"] = ([f["values"][0]] if f.get("values") else "?") if f["first"] else (f["default"] or None)

            def clause_of(q: dict, f: dict) -> dict | None:
                hits = [c for c in q.get("filters") or [] if c.get("col") == f["col"] and c.get("op") == "IN"]
                return hits[-1] if hits else None

            def state(body: dict, f: dict) -> list | None:
                c = clause_of((body.get("queries") or [{}])[0], f)
                return list(c["val"]) if c and isinstance(c.get("val"), list) else None

            def put(body: dict, f: dict, val: list | None) -> dict:
                b = json.loads(json.dumps(body))
                efd = (b.get("form_data") or {}).get("extra_form_data")
                # the page sends the value twice: in each query, and in form_data's extra_form_data (kept identical
                # so a generated request is the very one a browser sends)
                for q in (b.get("queries") or []) + ([efd] if isinstance(efd, dict) else []):
                    c = clause_of(q, f)
                    if val is None:
                        if c is not None:
                            q["filters"].remove(c)
                    elif c is not None:
                        c["val"] = list(val)
                    else:
                        q.setdefault("filters", []).append({"col": f["col"], "op": "IN", "val": list(val)})
                return b

            # a filter that opens on its first value (« Jour contrôlé »: the latest day) moves every day, while a
            # recorded request keeps the day it was recorded on: the CEM Sources page opened on 14/12 when the run
            # only had 04, 08 and 09/12 (owner, 2026-12-15). Its default view is added on today's first value — any
            # number of values, only the first is used — and yesterday's added copy is dropped (its result stays
            # in the cache KEEP_DATA_S).
            firsts = [f for f in fdefs.values() if f["first"] and f.get("values")]
            defaults: list[dict] = []
            want: dict[str, dict] = {}
            stale: set[str] = set()
            n_dash = 0
            for fp in charts:
                e = entries[fp]
                body = e["body"]
                if e.get("made") == "default" and any(state(body, f) not in (None, f["dflt"]) for f in firsts):
                    stale.add(fp)
                    continue
                # a value the filter no longer offers (yesterday's label): back to the default, or the clause goes
                for f in filters:
                    s = state(body, f)
                    if s is not None and not set(map(str, s)) <= set(map(str, f["values"])):
                        body = put(body, f, f["dflt"])
                        stale.add(fp)
                sid = (body.get("form_data") or {}).get("slice_id")
                bodies = [body]
                expand = not e.get("daily") or dash in EXPAND_DAILY_DASHBOARDS
                for f in (filters if expand else []):
                    # one filter changed at a time: only from a request whose OTHER filters are at their default
                    # (every filter of the dashboard, the ones not expanded too: a reader's « site X » is no template)
                    if any(state(body, g) not in (None, g["dflt"]) for g in fdefs.values() if g is not f):
                        continue
                    if state(body, f) is None:
                        reach = sid in f["scope"] if f["scope"] is not None else (
                            f["all_but"] is not None and sid not in f["all_but"])
                        if not reach:
                            continue      # the filter does not reach this chart
                    bodies += [put(body, f, [v]) for v in f["values"]]
                # the page's default view: every first-value filter on today's first value, the others at default
                if firsts and all(state(body, g) in (None, g["dflt"]) for g in fdefs.values() if not g["first"]):
                    b = body
                    for f in firsts:
                        if state(b, f) not in (None, f["dflt"]):
                            b = put(b, f, f["dflt"])
                    if b is not body:
                        bodies.append(b)
                        defaults.append(b)
                for b in bodies:
                    # one per query Oracle is sent (_same_query): copies differing only in page details are one
                    sq = _same_query(dict(e, body=b))
                    if sq not in want:
                        made = ("default" if any(b is x for x in defaults)
                                else "filter" if b is not body else e.get("made"))
                        want[sq] = dict(e, body=b, seen=int(time.time()), made=made)
            have = {_same_query(entries[fp]) for fp in charts if fp not in stale}
            drop += list(stale)
            for sq, e in want.items():
                if sq not in have:
                    add[_fingerprint("data", [e["path"], e["body"], None])] = e
                    n_dash += 1
            stats["dashboards"][dash] = {"recorded": len(charts), "after": len(want), "added": n_dash,
                                         "daily": sum(bool(e.get("daily")) for e in want.values()),
                                         "est_s": round(sum(cost.get(str(self.dataset_of(e)), COST_UNKNOWN)
                                                            for e in want.values() if e.get("daily"))),
                                         "filters": {f["col"]: len(f["values"]) for f in filters},
                                         "skipped": {f["col"]: len(f.get("values") or []) or "unread"
                                                     for f in fdefs.values() if f not in filters}}
        stats["added"], stats["dropped"] = len(add), len(drop)
        if dry:
            return stats
        if drop:
            self.store.hdel(REQUESTS_KEY, *drop)
            self.store.hdel(STATE_KEY, *drop)
            for fp in drop:
                entries.pop(fp, None)
                self.state.pop(fp, None)
        if add:
            self.store.hset(REQUESTS_KEY, mapping={k: json.dumps(e) for k, e in add.items()})
            for k in add:
                # due in the run that made it (not « new during the day, tomorrow »): new_at before any slot
                self.state.setdefault(k, {"new_at": 0})
                self.store.hset(STATE_KEY, k, json.dumps(self.state[k]))
            entries.update(add)
        if only is None:
            self.store.set(EXPANDED_KEY, int(time.time()))
        else:
            for d in only:
                self.store.hset(EXPANDED_DASH_KEY, str(d), int(time.time()))
        _log(f"filter values{' (dashboard ' + ', '.join(map(str, sorted(only))) + ')' if only else ''}: {len(add)} chart request(s) added, {len(drop)} on a value no longer offered dropped, "
             f"{sum(d['after'] for d in stats['dashboards'].values())} in all on the dashboards with filters")
        return stats

    def expand_due(self) -> bool | None:
        """None: not now. False: now, reading the cached filter values (first pass after a start). True: now, at the
        morning run, re-querying them (today's labels)."""
        if not self.daily:
            return None
        last_run = _slot(self.daily.at, dt.datetime.now().astimezone(), forward=False)
        done = float(self.store.get(EXPANDED_KEY) or 0)
        if last_run and done < last_run.timestamp():
            # within the run's first hour: the filters' values are re-queried (today's labels); later (a restart in
            # the evening) the cached ones are read: Oracle is not asked outside its run
            return time.time() - last_run.timestamp() < 3600
        if not getattr(self, "expanded_once", False):
            return False
        return None

    def one_at_a_time(self, entry: dict) -> bool:
        return bool(entry.get("daily") and entry.get("daily_conn") in self.daily_conn)

    def past_cutoff(self, entry: dict, sched: Schedule, now: float) -> bool:
        """The daily run this entry belongs to is over (DEVKIT_DAILY_CUTOFF): it waits for the next one."""
        if not self.cutoff or sched.source != "daily" or not sched.at or self.one_at_a_time(entry):
            return False
        t = dt.datetime.fromtimestamp(now).astimezone()
        last = _slot(sched.at, t, forward=False)
        if not last:
            return False
        cut = last.replace(hour=self.cutoff[0], minute=self.cutoff[1], second=0, microsecond=0)
        if cut <= last:
            cut += dt.timedelta(days=1)            # a run at 10:00 with a cut-off at 08:00 ends the next morning
        return t >= cut

    def run_all(self, todo: list, call, handle) -> None:  # noqa: ANN001
        """call(item) for every item, handle(item, result) here as each one ends. The requests of a connection read
        one at a time (DEVKIT_DAILY_CONNECTIONS: the CEM) go one after another on CEM_PARALLEL lines; the others
        share DEVKIT_REFRESH_PARALLEL threads, in the order given. Neither waits for the other."""
        import queue
        import threading

        serial = [t for t in todo if self.one_at_a_time(t[1])]
        rest = [t for t in todo if not self.one_at_a_time(t[1])]
        done: queue.Queue = queue.Queue()

        def safe(t):  # noqa: ANN001, ANN202
            try:
                return call(t)
            except Exception as exc:  # noqa: BLE001 — handed back, raised below once all are counted
                return exc

        lane_q: queue.Queue = queue.Queue()
        for t in serial:
            lane_q.put(t)

        def chain() -> None:
            # 2026-12-13 (owner: « CEM : 15 min, et passe »): the CEM's driver ignores every way to stop a query
            # (cancel, setQueryTimeout, closing the connection: tested), so after CEM_TIMEOUT_S the line no longer
            # waits: the slow query goes on in the background (its result is handled and cached when it ends) and the
            # next CEM query starts. Never more than two at once on a line: a second slow one waits for the first.
            # 2026-12-15 (owner: « CEM queries 3 by 3 »): CEM_PARALLEL lines take the next query from one list.
            slow = None
            while True:
                try:
                    t = lane_q.get_nowait()
                except queue.Empty:
                    break
                worker = threading.Thread(target=lambda t=t: done.put((t, safe(t))), daemon=True)
                worker.start()
                worker.join(CEM_TIMEOUT_S or None)
                if worker.is_alive():
                    if slow is not None and slow.is_alive():
                        _log("CEM: a second query passes 15 min while another still runs: waiting for the first")
                        slow.join()
                    _log(f"CEM: query of dashboard {t[1].get('dash')} still running after {CEM_TIMEOUT_S // 60} min: "
                         "it finishes in the background, the next CEM query starts")
                    slow = worker
            if slow is not None:
                slow.join()

        lanes = [threading.Thread(target=chain, daemon=True) for _ in range(max(1, min(CEM_PARALLEL, len(serial))))]
        for th in lanes:
            th.start()
        signed_out = None
        with concurrent.futures.ThreadPoolExecutor(self.parallel) as pool:
            for t in rest:
                pool.submit(lambda t=t: done.put((t, safe(t))))
            for _ in range(len(todo)):
                t, res = done.get()
                if isinstance(res, Exception):
                    signed_out = res
                    continue
                handle(t, res)
        for th in lanes:
            th.join()
        if signed_out is not None:
            raise signed_out

    def run_one(self, fp: str, entry: dict, why: str, sched: Schedule) -> tuple[str, str, float]:
        t0 = time.time()
        if why == "daily run" and self.past_cutoff(entry, sched, t0):
            return fp, "left for tonight", 0.0        # the pass reached the cut-off before this one: not now
        if why == "catch-up" and entry.get("daily") and self.past_cutoff(entry, Schedule(0, self.daily.at, "daily"), t0):
            return fp, "left for tonight", 0.0
        st = self.state.setdefault(fp, {})
        if why not in ("asked now", "first look"):
            # MAX_TRIES_PER_RUN: a person's « re-query now » and a first look (a read, nothing forced) are not counted
            self.count_try(st, sched, t0)
        try:
            if why == "first look":
                # usually a reader has just filled it: look without forcing, refresh only if it is out of date
                keys, age = self.ask(entry, force=False)
                # error=None: a good read clears the last error's text (2026-12-16: 476's charts, all cached, still
                # showed « 400 BAD REQUEST » from the morning)
                st.update(keys=keys, read_at=time.time() - age, failed_at=None, error=None, fails=0)
                if not self.due(fp, sched, time.time()):
                    return fp, "read", time.time() - t0
            t1 = time.time()
            token = self.lock(st.get("keys") or [])
            if token is None:
                # B4: the same query is already running (an admin's Refresh dashboard, or another thread): wait for
                # it to end and read its result instead of sending the source a second copy
                while self.store.exists(LOCK_PREFIX + st["keys"][0]) and time.time() - t1 < self.timeout:
                    time.sleep(5)
                keys, age = self.ask(entry, force=False)
                if age > time.time() - t1 + 60:
                    # the other run ended without a new result (Oracle's 15-minute limit, 2026-12-16): what is read is
                    # the old one. A failure of this try, not a read: otherwise this copy, never failing, was due again
                    # at every pass while its twin stopped after DAILY_TRIES
                    raise RuntimeError("the same query ran elsewhere and ended without a new result "
                                       f"(cached result {age / 3600:.1f} h old)")
                st.update(keys=keys, read_at=time.time() - age, failed_at=None, error=None, fails=0)
                return fp, "read (same query was running)", time.time() - t0
            try:
                keys, _ = self.ask(entry, force=True)
            finally:
                self.unlock(st.get("keys") or [], token)
            st.update(keys=keys, read_at=time.time(), failed_at=None, error=None, fails=0)
            if st.pop("moved", None):
                st["moved_done"] = time.time()
            self.note_cost(entry, time.time() - t1)
            return fp, "refreshed", time.time() - t0
        except PermissionError:
            raise
        except Exception as exc:  # noqa: BLE001
            st.update(failed_at=time.time(), error=str(exc)[:160], fails=st.get("fails", 0) + 1)
            return fp, f"failed: {str(exc)[:160]}", time.time() - t0
        finally:
            self.store.hset(STATE_KEY, fp, json.dumps(st))
            if entry.get("kind") == "data" and st.get("keys"):
                self.store.hset(LAST_KEYS_KEY, _same_query(entry), json.dumps(st["keys"]))
            self.store.set(HEARTBEAT_KEY, int(time.time()))

    def pass_once(self) -> None:
        if time.time() - self.schedules_read > self.SCHEDULES_EVERY:
            self.read_schedules()
        entries = self.load()
        how = self.expand_due()
        if how is not None:
            try:
                self.expand_filters(entries, force=how)
            except PermissionError:
                raise
            except Exception as exc:  # noqa: BLE001 — the recorded requests still run without it
                _log(f"filter values not expanded ({exc})")
            self.expanded_once = True
        # weekly and monthly dashboards, and those with a time of their own: their filters' values at their own time
        # (re-queried within its first hour)
        now_dt = dt.datetime.now().astimezone()
        for dash in sorted({e["dash"] for e in entries.values()}):
            if not (self.periodic_dash(dash) or self.own_time_dash(dash)):
                continue
            last = _slot(self.dash_times(dash), now_dt, forward=False)
            done = float(self.store.hget(EXPANDED_DASH_KEY, str(dash)) or 0)
            if (last and done < last.timestamp()) or not done:
                try:
                    self.expand_filters(entries, force=bool(last and time.time() - last.timestamp() < 3600),
                                        only={dash})
                except PermissionError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    _log(f"filter values of dashboard {dash} not expanded ({exc})")
        self.store.set(HEARTBEAT_KEY, int(time.time()))
        now = time.time()
        # « re-query now » (the page's button, --now) is the now_worker's: it must not wait for this pass, which
        # may take hours on the daily sources' night
        asked: set[str] = set()
        todo = []
        cut = on_demand = 0
        for fp, e in entries.items():
            sched = self.schedule_of(e)
            now_asked = "all" in asked or str(e["dash"]) in asked or ("oracle" in asked and e.get("daily"))
            why = "asked now" if now_asked else self.due(fp, sched, now)
            if why == "daily run" and self.past_cutoff(e, sched, now):
                cut += 1
                continue
            if why == "catch-up" and e.get("daily") and self.past_cutoff(e, Schedule(0, self.daily.at, "daily"), now):
                cut += 1
                continue
            if why == "daily run" and e.get("daily") and not self.wanted(fp, e, sched):
                on_demand += 1
                continue
            if why:
                todo.append((fp, e, why, sched))
        if on_demand and (time.time() - getattr(self, "on_demand_logged", 0)) > 3600:
            self.on_demand_logged = time.time()
            _log(f"{on_demand} Oracle/CEM request(s) not re-queried this run: not opened for {RECENT_DAYS} days and "
                 f"asked on fewer than {REGULAR_DAYS} days of the last {SEEN_DAYS} (B3); their last result is kept")
        capped = self.__dict__.pop("capped", set()) & set(entries)
        if capped and (time.time() - getattr(self, "capped_logged", 0)) > 3600:
            self.capped_logged = time.time()
            dashes = sorted({entries[fp]["dash"] for fp in capped})
            _log(f"{len(capped)} request(s) already asked {MAX_TRIES_PER_RUN} times in this run without a fresh result "
                 f"(dashboard(s) {', '.join(map(str, dashes[:12]))}{' …' if len(dashes) > 12 else ''}): left for the "
                 "next run, their last result is kept")
        if cut and (time.time() - getattr(self, "cut_logged", 0)) > 3600:
            self.cut_logged = time.time()
            _log(f"{cut} daily request(s) not re-queried before the cut-off ({DAILY_CUTOFF}): yesterday's data kept, "
                 f"next run at {DAILY_AT}")
        # the daily sources first (their run has a time to keep), cheapest first; the others dashboard by dashboard
        self.order(todo)
        # a re-query asked from a dashboard's page: its progress, which the page reads
        progress = {}
        for _, e, why, _ in todo:
            if why == "asked now" and str(e["dash"]) in asked:
                p = progress.setdefault(e["dash"], {"state": "running", "total": 0, "done": 0, "failed": 0,
                                                    "started": time.time()})
                p["total"] += 1
        for d, p in progress.items():
            self.store.hset(PROGRESS_KEY, str(d), json.dumps(p))
        if todo:
            done, failed, slow, left = 0, [], 0.0, 0

            def handle(item: tuple, result: tuple) -> None:
                nonlocal done, slow, left
                _, e, _, sched = item
                fp, outcome, took = result
                slow = max(slow, took)
                left += outcome == "left for tonight"
                # keep it until its next run NOW, not at the end of the pass: a long pass (the first one after
                # a restore, a night of 1800 Oracle charts) would otherwise let the first ones expire meanwhile
                self.stretch(fp, sched, time.time())
                if outcome.startswith("failed"):
                    failed.append(outcome)
                elif outcome == "refreshed":
                    done += 1
                if (p := progress.get(e["dash"])) is not None:
                    p["failed" if outcome.startswith("failed") else "done"] += 1
                    if p["done"] + p["failed"] >= p["total"]:
                        p.update(state="done", finished=time.time())
                    self.store.hset(PROGRESS_KEY, str(e["dash"]), json.dumps(p))
                # Santé reads the summary: refreshed during a long run too, not only at its end (a morning run
                # waits for the CEM's one-at-a-time queries until noon; 2026-12-13 every dashboard looked late)
                if time.time() - getattr(self, "summarised_at", 0) > 120:
                    try:
                        self.summarise(entries, time.time())
                    except Exception as exc:  # noqa: BLE001 — the run goes on; the summary is written at its end
                        _log(f"summary during the run failed: {exc}")

            if self.daily and any(why == "daily run" and not periodic(s) for _, _, why, s in todo):
                last = _slot(self.daily.at, dt.datetime.now().astimezone(), forward=False)
                if last and getattr(self, "start_logged", 0) < last.timestamp():
                    self.start_logged = time.time()
                    _log(f"daily run of {self.daily.at[0]}: first query {(time.time() - last.timestamp()) / 60:.1f} min "
                         "after its time (B6)")
            self.run_unique(todo, lambda a: self.run_one(*a), handle)
            dashes = sorted({e["dash"] for _, e, _, _ in todo})
            reasons = sorted({why for _, _, why, _ in todo})
            _log(f"{len(todo)} chart request(s) of dashboard(s) {', '.join(map(str, dashes))} ({', '.join(reasons)}): "
                 f"{done} re-queried, {len(todo) - done - len(failed) - left} already in the cache, {len(failed)} failed"
                 + (f", {left} left for the next run (cut-off {DAILY_CUTOFF})" if left else "")
                 + f"; slowest {slow:.1f} s")
            for f in failed[:5]:
                _log(f"  {f}")
        now = time.time()
        for fp, e in entries.items():
            self.stretch(fp, self.schedule_of(e), now)
        self.summarise(entries, now)
        self.save(entries)
        # B6: the hourly key check after the pass, not before: at 07:00 it held the first query back
        self.check_keys(entries)

    def fill_time(self, dash: int, daily: bool, conn: str | None, now: float) -> object:
        """When a request NEVER filled yet, on this dashboard and this kind of source, will be filled by the
        scheduled pass (what Superset's refusal message says): a timestamp, « soon » (an interval: the next pass,
        within a minute) or « off ». Mirrors due(): a new daily-source view on a weekly/monthly dashboard is filled
        by the next morning run (catch-up), otherwise at the next time of its schedule."""
        sched = self.schedule_of({"dash": dash, "daily": daily, "daily_conn": conn})
        if sched.off:
            return "off"
        t = dt.datetime.fromtimestamp(now).astimezone()
        if periodic(sched) and self.daily:      # due()'s catch-up applies to every source of such a dashboard
            # whichever comes first: the next morning run (catch-up) or the dashboard's own day (its daily run)
            options = [s for s in (_slot(self.daily.at, t, forward=True), _slot(sched.at, t, forward=True)) if s]
            nxt = min(options) if options else None
        elif sched.at:
            nxt = _slot(sched.at, t, forward=True)
        else:
            return "soon"
        return nxt.timestamp() if nxt else None

    def pending_since(self, fp: str, e: dict, now: float) -> float | None:
        """When this request's current run began, if the run still owes it a read (else None): its schedule's last
        time has passed, it was recorded before that time and not read since, it has not failed for good, and B3
        does not leave it on its last result. SharpSight ▸ Santé calls a dashboard « En retard » one hour after
        that time (2026-12-13: during a long morning run every dashboard showed late, done or not)."""
        sched = self.schedule_of(e)
        if sched.off or not sched.at:
            return None
        last = _slot(sched.at, dt.datetime.fromtimestamp(now).astimezone(), forward=False)
        if not last:
            return None
        st = self.state.get(fp) or {}
        ref = st.get("read_at") or st.get("new_at") or e.get("seen") or 0
        if ref >= last.timestamp():
            return None
        if st.get("fails", 0) >= DAILY_TRIES and (st.get("failed_at") or 0) >= last.timestamp():
            return None
        if self.tried_out(st, sched, now):
            return None                                   # asked MAX_TRIES_PER_RUN times this run: the next one
        if e.get("daily") and st.get("read_at") and not self.wanted(fp, e, sched):
            return None
        return last.timestamp()

    def kept_on_purpose(self, fp: str, e: dict, now: float) -> bool:
        """A daily-source view B3 leaves on its last result: read before its schedule's last time, and not wanted
        (not opened for RECENT_DAYS days, asked on fewer than REGULAR_DAYS of SEEN_DAYS)."""
        if not e.get("daily"):
            return False
        sched = self.schedule_of(e)
        if not sched.at:
            return False
        last = _slot(sched.at, dt.datetime.fromtimestamp(now).astimezone(), forward=False)
        st = self.state.get(fp) or {}
        return bool(last and (st.get("read_at") or 0) < last.timestamp() and not self.wanted(fp, e, sched))

    @staticmethod
    def nothing_to_cache(st: dict) -> bool:
        """Read without error, and Superset gave it no cache key: an answer it makes without the database (a time-grain
        filter's list of grains, 243's « granularité », 2026-12-17). Ready at any time: counted as in the cache."""
        return bool(st.get("read_at") and not st.get("keys") and not st.get("failed_at"))

    def summarise(self, entries: dict[str, dict], now: float) -> None:
        self.summarised_at = time.time()
        per: dict[int, dict] = {}
        for fp, e in entries.items():
            st = self.state.get(fp, {})
            d = per.setdefault(e["dash"], {"charts": 0, "cached": 0, "oldest": None, "failed": 0, "error": None})
            owed = self.pending_since(fp, e, now)
            if owed is not None:
                d["owed"] = min(d.get("owed") or owed, owed)
            if e.get("daily") and (self.daily or self.one_at_a_time(e)) and not d.get("daily"):
                d["daily"], d["sched"] = True, self.schedule_of(e)
            d["charts"] += 1
            if self.ttl_left(st.get("keys", [])) != -2 or self.nothing_to_cache(st):
                d["cached"] += 1
            if st.get("read_at"):
                if owed is None and self.kept_on_purpose(fp, e, now):
                    # a rare view B3 left on its last result (2026-12-13): it no longer sets the dashboard's date,
                    # it is counted and named beside it
                    d["rare"] = d.get("rare", 0) + 1
                    d["rare_from"] = min(d.get("rare_from") or st["read_at"], st["read_at"])
                else:
                    d["oldest"] = min(d["oldest"] or st["read_at"], st["read_at"])
            if st.get("failed_at"):
                d["failed"] += 1
                d["error"] = st.get("error")
        rows = {}
        for i, info in self.dashboards.items():
            sched = per[i]["sched"] if per.get(i, {}).get("daily") else info["schedule"]
            d = per.get(i, {"charts": 0, "cached": 0, "oldest": None, "failed": 0, "error": None})
            # still owed by the current run: « next » stays that run's time (late one hour after it); else the next run
            nxt = d.get("owed") or (next_refresh(sched, d["oldest"] or now, now) if d["charts"] else None)
            label = fr_label(sched) + {"daily": " (Oracle/CEM)", "tag": " (étiquette)"}.get(sched.source, "")
            if info.get("bad"):
                label += " — étiquette ignorée : " + ", ".join(info["bad"])
            if d.get("rare"):
                label += (f" · {d['rare']} vue(s) rare(s) gardée(s) du "
                          f"{dt.datetime.fromtimestamp(d['rare_from']).astimezone():%d/%m} (non ouvertes depuis 7 jours)")
            if d["oldest"] is None and d.get("rare_from"):
                d["oldest"] = d["rare_from"]          # only rare views: their date, rather than none
            rows[str(i)] = json.dumps({"title": info["title"], "schedule": sched.text(), "label": label,
                                       "source": sched.source,
                                       "charts": d["charts"], "cached": d["cached"], "data_from": d["oldest"],
                                       "next": nxt, "failed": d["failed"], "error": d["error"],
                                       "fill": {"daily": self.fill_time(i, True, None, now),
                                                "conn": {c: self.fill_time(i, True, c, now) for c in self.daily_conn},
                                                "other": self.fill_time(i, False, None, now)}})
        pipe = self.store.pipeline()
        pipe.delete(DASHBOARDS_KEY)
        if rows:
            pipe.hset(DASHBOARDS_KEY, mapping=rows)
        pipe.hset(DASHBOARDS_KEY, "_at", json.dumps({"at": now, "default": self.default.text()}))
        pipe.set(HEARTBEAT_KEY, int(time.time()))
        pipe.execute()

    def now_worker(self) -> None:
        """A re-query asked from a dashboard's page or with --now, done AT ONCE, beside the scheduled pass: that pass
        may be hours long (a night of Oracle charts), and a person who clicked is waiting for this one."""
        self.close_progress(None, "the refresher restarted while it ran")
        while True:
            progress: dict[int, dict] = {}
            try:
                asked = set(self.store.smembers(NOW_KEY))
                if not asked:
                    time.sleep(3)
                    continue
                self.store.srem(NOW_KEY, *asked)
                _log(f"asked to re-query now: {', '.join(sorted(asked))}")
                # « new:<id> » (devkit_discover.py, a dashboard created today): filled, not re-queried — a chart
                # already in the cache (admin opened it meanwhile) is read in a second instead of a 12-minute query
                fill = {a.split(":", 1)[1] for a in asked if a.startswith("new:")}
                asked = (asked - {f"new:{d}" for d in fill}) | fill
                todo = []
                for fp, v in self.store.hgetall(REQUESTS_KEY).items():
                    try:
                        e = json.loads(v)
                    except ValueError:
                        continue
                    # « ds:<id> »: only the requests reading that dataset (oracle_landing.py after a load: the
                    # dashboard's other datasets, still on Oracle, wait for their own night)
                    if isinstance(e, dict) and e.get("dash") is not None and (
                            "all" in asked or str(e["dash"]) in asked or ("oracle" in asked and e.get("daily"))
                            or f"ds:{self.dataset_of(e)}" in asked):
                        todo.append((fp, e))
                todo.sort(key=lambda t: (not t[1].get("daily"), t[1]["dash"]))
                for _, e in todo:
                    if str(e["dash"]) in asked:
                        p = progress.setdefault(e["dash"], {"state": "running", "total": 0, "done": 0, "failed": 0,
                                                            "started": time.time()})
                        p["total"] += 1
                for d in asked:
                    if d.isdigit() and int(d) not in progress:     # nothing recorded for it: say so, do not hang
                        self.store.hset(PROGRESS_KEY, d, json.dumps({"state": "done", "total": 0, "done": 0,
                                                                     "failed": 0, "finished": time.time()}))
                for d, p in progress.items():
                    self.store.hset(PROGRESS_KEY, str(d), json.dumps(p))
                done, failed = 0, 0

                def handle_now(item: tuple, result: tuple) -> None:
                    nonlocal done, failed
                    _, e = item
                    fp, outcome, _ = result
                    self.stretch(fp, self.schedule_of(e), time.time())
                    bad = outcome.startswith("failed")
                    failed += bad
                    done += not bad
                    if (p := progress.get(e["dash"])) is not None:
                        p["failed" if bad else "done"] += 1
                        if p["done"] + p["failed"] >= p["total"]:
                            p.update(state="done", finished=time.time())
                        self.store.hset(PROGRESS_KEY, str(e["dash"]), json.dumps(p))

                self.run_unique(todo, lambda t: self.run_one(
                    t[0], t[1], "first look" if str(t[1]["dash"]) in fill else "asked now", self.schedule_of(t[1])),
                    handle_now)
                _log(f"re-queried now ({', '.join(sorted(asked))}): {done} done, {failed} failed")
            except PermissionError:
                time.sleep(10)                                 # the main loop signs in again
            except Exception as exc:  # noqa: BLE001
                _log(f"re-query now failed: {exc}")
                # the page must not show « en cours » for ever (2026-12-17: three dashboards did, one since 15/12)
                self.close_progress(progress, f"stopped: {str(exc)[:120]}")
                time.sleep(10)

    def close_progress(self, progress: dict | None, why: str) -> None:
        """Mark as ended the « re-query now » progress rows still « running »: those of this run (progress), or
        with None every one left by an earlier process (none can still run once the refresher has restarted)."""
        try:
            rows = ({str(d): p for d, p in progress.items()} if progress is not None else
                    {k: json.loads(v) for k, v in self.store.hgetall(PROGRESS_KEY).items()})
            closed = []
            for d, p in rows.items():
                if p.get("state") == "running":
                    p.update(state="done", finished=time.time(), stopped=why)
                    self.store.hset(PROGRESS_KEY, d, json.dumps(p))
                    closed.append(d)
            if closed:
                _log(f"re-query now: progress of dashboard(s) {', '.join(sorted(closed))} closed ({why})")
        except Exception as exc:  # noqa: BLE001 — a convenience for the page
            _log(f"re-query now: progress not closed ({exc})")

    def keep_alive(self) -> None:
        """Every KEEP_EVERY seconds, put every recorded chart's cached result back to KEEP_DATA_S (never shorter).
        Reads Redis only, never Superset nor a source; writes no heartbeat, so a refresher whose passes fail still
        shows unhealthy. On its own thread: it goes on whatever the passes do."""
        last_log = 0.0
        while True:
            try:
                recorded = set(self.store.hkeys(REQUESTS_KEY))
                keys = []
                for fp, raw in self.store.hscan_iter(STATE_KEY):
                    if fp in recorded:
                        try:
                            keys += json.loads(raw).get("keys") or []
                        except ValueError:
                            pass
                renewed = 0
                for i in range(0, len(keys), 500):
                    chunk = [DATA_PREFIX + k for k in keys[i:i + 500]]
                    p = self.store.pipeline(transaction=False)
                    for k in chunk:
                        p.ttl(k)
                    ttls = p.execute()
                    p = self.store.pipeline(transaction=False)
                    for k, t in zip(chunk, ttls):
                        if 0 <= t < KEEP_DATA_S - KEEP_EVERY:      # -2 gone (nothing to keep), -1 never expires
                            p.expire(k, KEEP_DATA_S)
                            renewed += 1
                    p.execute()
                if time.time() - last_log > 3600:
                    _log(f"keep-alive: {len(keys)} cached result(s) of recorded charts kept for "
                         f"{KEEP_DATA_S // 86400} days ({renewed} renewed now)")
                    last_log = time.time()
            except Exception as exc:  # noqa: BLE001 — try again at the next round
                _log(f"keep-alive failed: {exc}")
            time.sleep(KEEP_EVERY)

    def run(self) -> None:
        _log(f"devkit refresh: a dashboard follows its tag (refresh:06:30, refresh:30m, refresh:off), otherwise the "
             f"default — {self.default.text()}; between two refreshes the cache is kept and the database is not "
             f"asked; {self.parallel} queries at a time"
             + "".join(f"; connection « {n} » at {s.at[0]}, "
                       + ("one query at a time" if CEM_PARALLEL == 1 else f"{CEM_PARALLEL} queries at a time") for n, s in self.daily_conn.items())
             + (f"; the daily run stops at {DAILY_CUTOFF}" if self.cutoff else ""))
        while True:
            try:
                self.sign_in()
                break
            except Exception as exc:  # noqa: BLE001 — Superset may still be starting
                _log(f"waiting for Superset: {exc}")
                time.sleep(30)
        import threading

        threading.Thread(target=self.now_worker, name="now", daemon=True).start()
        threading.Thread(target=self.keep_alive, name="keep-alive", daemon=True).start()
        while True:
            try:
                self.pass_once()
            except PermissionError:
                self.sign_in()
                continue
            except Exception as exc:  # noqa: BLE001
                _log(f"pass failed: {exc}")
            time.sleep(self.TICK)


# ── the two commands a person types ──────────────────────────────────────────────────────────────────────────────

def status() -> None:
    import redis

    store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
    raw = store.hgetall(DASHBOARDS_KEY)
    meta = json.loads(raw.pop("_at", "{}") or "{}")
    if not raw:
        print("no status yet — the refresher writes it after its first pass (a minute after it starts)")
        return
    print(f"default schedule (.env): {meta.get('default', '?')}    status of {_when(meta.get('at'))}")
    print(f"{'id':>4}  {'dashboard':<40} {'schedule':<22} {'charts':>6} {'cached':>6}  {'data from':<11} {'next':<11} problems")
    for i, v in sorted(raw.items(), key=lambda kv: int(kv[0])):
        d = json.loads(v)
        sched = d["schedule"] + {"tag": " (tag)", "daily": " (daily)"}.get(d["source"], "")
        charts = d["charts"] or "—"
        problems = f"{d['failed']} failed: {d['error']}" if d["failed"] else ("open it once" if not d["charts"] else "")
        print(f"{i:>4}  {d['title'][:40]:<40} {sched:<22} {charts!s:>6} {d['cached']:>6}  {_when(d['data_from']):<11} "
              f"{_when(d['next']):<11} {problems}")


def ask_now(which: str) -> None:
    import redis

    store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
    if which not in ("all", "oracle") and not which.isdigit() and not re.fullmatch(r"ds:\d+", which):
        sys.exit("--now takes a dashboard id (see --status), ds:<dataset id> (that dataset's charts only), "
                 "« oracle » (every daily-source chart) or « all »")
    store.sadd(NOW_KEY, which)
    print(f"asked: {which} is re-queried within a few seconds — "
          "docker compose -p sharpsight-superset-devkit logs -f devkit-refresh shows it")


if __name__ == "__main__":
    if "--status" in sys.argv:
        status()
    elif "--expand-dry" in sys.argv:
        ref = Refresher()
        ref.sign_in()
        ref.read_schedules()
        st = ref.expand_filters(ref.load(), force=False, dry=True)
        for d, v in st["dashboards"].items():
            print(d, json.dumps(v, ensure_ascii=False))
        print("added", st["added"], "dropped", st["dropped"])
    elif "--now" in sys.argv:
        i = sys.argv.index("--now")
        ask_now(sys.argv[i + 1] if len(sys.argv) > i + 1 else "all")
    else:
        Refresher().run()
