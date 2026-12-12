"""Fill the `health` tables that « Santé et usage de la plateforme » reads (platform-views.sql creates them).

  · refresh_dashboard / refresh_request: the refresher's state, copied from Redis (devkit_refresh keeps it nowhere else)
  · query_daily: chart queries from Superset's `logs`, summed per day / dashboard / chart / dataset / user —
    today and yesterday are recomputed each run; an empty table is back-filled from the oldest log
  · dashboard_open: dashboards opened (DashboardRestApi.get), copied incrementally by log id

Runs inside the Superset container (it has SUPERSET_META_URI and SUPERSET_REDIS_URL), every 10 minutes from the host:
  */10 * * * * docker exec sharpsight-superset-devkit-superset-devkit-1 python /app/superset_home/health-sync.py >> ~/health-sync.log 2>&1

NEVER LOCK THE PAGE OUT (2026-12-12). The Santé page reads these tables while this script writes them; until then
it emptied two of them with TRUNCATE and rebuilt the snapshots with a plain REFRESH, and both take an ACCESS
EXCLUSIVE lock held until commit. A page read that had one table and waited on the other closed a circle with this
script, Postgres cancelled the read, and the page said « le serveur a répondu 500 » (14 times from 9 to 12 Dec,
mostly at the first visit of the morning). The rules, held by test_no_lock_out.py:
  · empty a table with DELETE (ROW EXCLUSIVE), never TRUNCATE; no LOCK TABLE, no DDL here;
  · REFRESH MATERIALIZED VIEW CONCURRENTLY only (EXCLUSIVE, which lets readers through), each committed alone;
  · one sync at a time on the whole server (the cron and the page both start it): a Postgres advisory lock;
  · lock_timeout: a sync that has to wait for a lock gives up this round instead of queueing in front of readers.
"""
import datetime as dt
import json
import os
import sys
import time
from zoneinfo import ZoneInfo

import psycopg2
import psycopg2.extras
import redis

t0 = time.time()
MOROCCO = ZoneInfo("Africa/Casablanca")   # Moroccan days: the time zone data, not a fixed +1 h (GMT since 2026-09-20)
r = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
uri = os.environ["SUPERSET_META_URI"].replace("postgresql+psycopg2://", "postgresql://")
pg = psycopg2.connect(uri, application_name="health-sync")
pg.autocommit = False
cur = pg.cursor()
cur.execute("set lock_timeout = '10s'")
cur.execute("select pg_try_advisory_lock(hashtext('sharpsight-health-sync'))")   # held until this process ends
if not cur.fetchone()[0]:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} health-sync: another sync is running, nothing to do")
    sys.exit(0)
pg.commit()


def ts(v):
    return dt.datetime.fromtimestamp(v, dt.timezone.utc) if v else None


def mark(part, info):
    cur.execute("insert into health.sync_state values (%s, now(), %s) on conflict (part) do update set at = now(), info = excluded.info",
                (part, info))


# ── the refresher ──
dashes = r.hgetall("devkit_refresh:dashboards")
rows = []
for k, v in dashes.items():
    if not k.isdigit():
        continue
    d = json.loads(v)
    rows.append((int(k), d.get("title"), d.get("label") or d.get("schedule"), d.get("source"), d.get("charts"), d.get("cached"),
                 ts(d.get("data_from")), ts(d.get("next")), d.get("failed"), d.get("error")))
cur.execute("delete from health.refresh_dashboard")
psycopg2.extras.execute_values(cur, "insert into health.refresh_dashboard values %s", rows)

reqs = r.hgetall("devkit_refresh:requests")
state = r.hgetall("devkit_refresh:state")
rows = []
for fp, v in reqs.items():
    try:
        e = json.loads(v)
    except ValueError:
        continue
    if e.get("kind") == "data":
        body = e.get("body") or {}
        fd = body.get("form_data") or {}
        sid = fd.get("slice_id")
        dsid = (body.get("datasource") or {}).get("id")
    else:
        try:
            fd = json.loads((e.get("form") or {}).get("form_data") or (e.get("args") or {}).get("form_data") or "{}")
        except ValueError:
            fd = {}
        sid = fd.get("slice_id")
        dsid = str(fd.get("datasource", "")).split("__")[0] or None
    st = json.loads(state.get(fp) or "{}")
    try:
        sid = int(sid) if sid is not None else None
        dsid = int(dsid) if dsid is not None else None
    except (TypeError, ValueError):
        sid = dsid = None
    rows.append((fp, e.get("dash"), sid, dsid, bool(e.get("daily")), ts(e.get("seen")), ts(st.get("read_at")),
                 ts(st.get("failed_at")), st.get("fails") or 0, (st.get("error") or None) and str(st["error"])[:1000]))
cur.execute("delete from health.refresh_request")
psycopg2.extras.execute_values(cur, "insert into health.refresh_request values %s", rows)
mark("refresher", f"{len(dashes) - 1} dashboards, {len(rows)} requests")
pg.commit()

# ── chart queries per day (Moroccan days) ──
cur.execute("select count(*) from health.query_daily")
if cur.fetchone()[0] == 0:
    cur.execute("select min(dttm) from logs")
    first = cur.fetchone()[0] or dt.datetime.utcnow()                  # logs.dttm: UTC, without zone
    since = first.replace(tzinfo=dt.timezone.utc).astimezone(MOROCCO).date()
else:
    since = dt.datetime.now(MOROCCO).date() - dt.timedelta(days=1)
cur.execute("delete from health.query_daily where day >= %s", (since,))
cur.execute(r"""
insert into health.query_daily
select health.local(l.dttm)::date, l.dashboard_id, l.slice_id,
       nullif(substring(l.json from '"datasource": \{"id": (\d+)'), '')::int, l.user_id,
       count(*), count(*) filter (where l.json like '%%"is_cached": [true%%'),
       sum(l.duration_ms), max(l.duration_ms),
       percentile_disc(0.5) within group (order by l.duration_ms), percentile_disc(0.95) within group (order by l.duration_ms),
       count(*) filter (where l.duration_ms >= 10000), count(*) filter (where l.duration_ms >= 60000),
       count(*) filter (where l.duration_ms >= 300000)
  from logs l
 where l.action = 'ChartDataRestApi.data'
   and l.dttm >= ((%s::date)::timestamp at time zone 'Africa/Casablanca') at time zone 'UTC'
 group by 1, 2, 3, 4, 5""", (since,))
n_q = cur.rowcount
mark("queries", f"since {since}: {n_q} rows")
pg.commit()

# ── dashboards opened ──
cur.execute("select coalesce(max(log_id), 0) from health.dashboard_open")
last = cur.fetchone()[0]
cur.execute(r"""
insert into health.dashboard_open
select l.id, health.local(l.dttm),
       coalesce(l.dashboard_id, nullif(substring(l.json from '"dashboard_id": (\d+)'), '')::int), l.user_id
  from logs l
 where l.action = 'DashboardRestApi.get' and l.id > %s
on conflict do nothing""", (last,))
n_o = cur.rowcount
mark("opens", f"+{n_o}")
pg.commit()
# ── the error snapshots (platform-views.sql): the views behind them read 90 days of browser events ──
# CONCURRENTLY: the page keeps reading the previous snapshot while the new one is computed. It needs a unique index
# (platform-views.sql creates it; made here too, so a snapshot rebuilt without it is not refreshed the old way).
# Each snapshot is committed alone; one that fails keeps its previous content and the sync goes on.
refreshed = []
for mv, key in (("health.chart_status_m", "chart_id"), ("health.dashboard_status_m", "dashboard_id")):
    try:
        cur.execute("select 1 from pg_index where indrelid = %s::regclass and indisunique", (mv,))
        if cur.fetchone() is None:
            cur.execute(f"create unique index {mv.split('.')[1]}_key on {mv} ({key})")
        cur.execute(f"refresh materialized view concurrently {mv}")
        pg.commit()
        refreshed.append(mv.split(".")[1])
    except psycopg2.Error as e:
        pg.rollback()
        print(f"health-sync: {mv} kept as it was ({e.pgcode}: {str(e).strip()[:200]})", file=sys.stderr)
mark("errors", f"snapshots refreshed: {', '.join(refreshed) or 'none'}")
pg.commit()

# ── Postgres deadlocks: the counter, and when it last went up (platform_checks.py turns it red for 24 h) ──
cur.execute("select deadlocks from pg_stat_database where datname = current_database()")
n_dl = int(cur.fetchone()[0] or 0)
cur.execute("select info from health.sync_state where part = 'pg_deadlocks'")
prev = cur.fetchone()
prev_n, prev_at = (prev[0].split("|", 1) + [""])[:2] if prev and prev[0] else ("", "")
if prev_n and prev_n.isdigit() and n_dl > int(prev_n):
    prev_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")   # it went up since the last run
mark("pg_deadlocks", f"{n_dl}|{prev_at}")
pg.commit()

# ── the server: one sample per run (the container shares the host's kernel: /proc shows the whole machine) ──
def proc_cpu():
    f = open("/proc/stat").readline().split()[1:]
    v = [int(x) for x in f]
    idle = v[3] + v[4]
    return sum(v) - idle, sum(v)


def psi(kind):
    try:
        line = open(f"/proc/pressure/{kind}").readline()
        return float(line.split("avg60=")[1].split()[0])
    except (OSError, IndexError, ValueError):
        return None


def cg(name):
    try:
        v = open(f"/sys/fs/cgroup/{name}").read().strip()
        return None if v == "max" else int(v)
    except (OSError, ValueError):
        return None


busy, total = proc_cpu()
cur.execute("select cpu_busy, cpu_total from health.server_sample order by at desc limit 1")
prev = cur.fetchone()
cpu_pct = round(100.0 * (busy - prev[0]) / (total - prev[1]), 1) if prev and total > prev[1] else None
mem = {ln.split(":")[0]: int(ln.split()[1]) * 1024 for ln in open("/proc/meminfo")}
load = [float(x) for x in open("/proc/loadavg").read().split()[:3]]
sv = os.statvfs("/app/superset_home")
cur.execute("select pg_database_size(current_database()), (select count(*) from pg_stat_activity), "
            "pg_total_relation_size('logs')")
pg_size, pg_conns, logs_size = cur.fetchone()
cur.execute("insert into health.server_sample values (now(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (os.cpu_count(), load[0], load[1], load[2], cpu_pct, busy, total,
             mem.get("MemTotal"), mem.get("MemAvailable"), sv.f_blocks * sv.f_frsize, sv.f_bavail * sv.f_frsize,
             psi("cpu"), psi("memory"), psi("io"), cg("memory.current"), cg("memory.max"),
             int(r.info("memory")["used_memory"]), pg_size, pg_conns, logs_size))
cur.execute("delete from health.server_sample where at < now() - interval '90 days'")
mark("server", f"load {load[0]}, cpu {cpu_pct} %")
pg.commit()

print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} health-sync: {len(rows)} refresh requests, {n_q} query rows since {since}, "
      f"+{n_o} opens, {time.time() - t0:.1f} s")
