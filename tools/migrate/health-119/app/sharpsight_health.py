"""SharpSight ▸ Santé de la plateforme: a page inside Superset (its top bar, its session) for the administrators of
superset-srv. Usage, data freshness, query times and timeouts, the server's load, and a « Rafraîchir » action per
dashboard (it queues the dashboard for the refresher through /devkit/refresh/<id>, which devkit_refresh.py serves).

Read from schema `health` (tools/migrate/health-119/health-views.sql + platform-views.sql), filled by health-sync.py.
The page calls the sync itself when the copy is older than 5 minutes, so it never shows stale numbers even without
the cron; the cron keeps the server's history continuous.

Installed by overrides/superset_config.py (FLASK_APP_MUTATOR chain); files mounted at /app/sharpsight-health.
"""
from __future__ import annotations

import datetime as dt
import decimal
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)
HERE = Path(os.environ.get("SHARPSIGHT_HEALTH_DIR", "/app/sharpsight-health"))
SYNC = os.environ.get("SHARPSIGHT_HEALTH_SYNC", "/app/superset_home/health-sync.py")
NAME, LABEL, HREF, CATEGORY = "Platform health", "Santé de la plateforme", "/sharpsight/sante/", "SharpSight"
SEC_NAME, SEC_LABEL, SEC_HREF = "Platform security", "Sécurité et connexions", "/sharpsight/sante/securite/"
ASSETS = {"health.js": "text/javascript", "health.css": "text/css"}
SYNC_PARTS = "('refresher', 'queries', 'opens', 'errors', 'server')"   # what health-sync.py writes each run


def _json(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    return v


def install(app) -> None:  # noqa: ANN001
    import jinja2
    from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_from_directory
    from flask_login import current_user
    from sqlalchemy import text
    from superset.extensions import appbuilder, db

    def is_admin() -> bool:
        return getattr(current_user, "is_authenticated", False) and any(r.name == "Admin" for r in current_user.roles)

    appbuilder.add_link(NAME, href=HREF, label=LABEL, category=CATEGORY, category_label=CATEGORY, cond=is_admin)
    appbuilder.add_link(SEC_NAME, href=SEC_HREF, label=SEC_LABEL, category=CATEGORY, category_label=CATEGORY, cond=is_admin)
    try:
        # Superset builds its AppBuilder with update_perms=False: without this permission (given to Admin by
        # add_permissions_menu) the menu leaves the entry out even when `cond` says yes
        with app.app_context():
            appbuilder.sm.add_permissions_menu(CATEGORY)
            appbuilder.sm.add_permissions_menu(NAME)
            appbuilder.sm.add_permissions_menu(SEC_NAME)
    except Exception:  # noqa: BLE001 — Superset must start; the entry is then reachable by its address only
        log.exception("sharpsight_health: menu permission not written")

    app.jinja_loader = jinja2.ChoiceLoader([app.jinja_loader, jinja2.FileSystemLoader(str(HERE / "templates"))])
    bp = Blueprint("sharpsight_health", __name__, url_prefix="/sharpsight/sante")

    # Postgres errors that say « try again », not « this is wrong »: deadlock, lock wait cut short, serialization.
    # health-sync.py takes no lock that can close a circle with a read (2026-12-12), but a read must never turn a
    # passing lock into a 500 for whoever opened the page: it waits a moment and reads again, three times at most.
    RETRY = {"40P01", "55P03", "40001"}

    def rows(sql: str, **params) -> list[dict]:
        import time as _time
        from sqlalchemy.exc import DBAPIError
        for attempt in range(3):
            try:
                res = db.session.execute(text(sql), params)
                out = [{k: _json(v) for k, v in r._mapping.items()} for r in res]
                db.session.rollback()          # read-only: end the transaction, keep no lock
                return out
            except DBAPIError as e:
                db.session.rollback()
                code = getattr(getattr(e, "orig", None), "pgcode", None)
                if code not in RETRY or attempt == 2:
                    raise
                log.warning("sharpsight_health: read %s (%s), reading again", code, sql.split()[0:6])
                _time.sleep(0.5 * (attempt + 1))
        return []

    def guard():
        if not getattr(current_user, "is_authenticated", False):
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not is_admin():
            return jsonify({"message": "Réservé au rôle Admin."}), 403
        return None

    def run_sync() -> None:
        import fcntl
        with open("/tmp/sharpsight-health-sync.lock", "w") as lock:   # shared by the gunicorn workers
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return                                                  # another worker is on it
            try:
                done = subprocess.run(["python", SYNC], timeout=120, check=False, capture_output=True, text=True)
                if done.returncode:
                    log.warning("sharpsight_health: sync said %s", done.stderr[-500:])
            except Exception:  # noqa: BLE001
                log.exception("sharpsight_health: sync failed")

    def fresh_copy() -> str:
        """When the copy is older than 5 minutes, start health-sync.py beside the request (it takes ~6 s): the
        page shows what it has at once and asks again a few seconds later."""
        # the parts health-sync.py writes, not the others the table also holds (backup at 03:00, Oracle landing at
        # 06:00, checks): with them the copy looked hours old all day and every visit started a new sync (2026-12-13)
        age = rows(f"select extract(epoch from now() - min(at)) as s from health.sync_state where part in {SYNC_PARTS}")[0]["s"]
        if age is not None and age < 300:
            return "fresh"
        import threading
        threading.Thread(target=run_sync, daemon=True, name="sharpsight-health-sync").start()
        return "started"

    @bp.route("/")
    def page():  # noqa: ANN202
        if not getattr(current_user, "is_authenticated", False):
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        from superset.views.base import get_spa_template_context
        ctx = {**get_spa_template_context("spa", None), "appbuilder": appbuilder}
        return render_template("sharpsight/health.html", **ctx, allowed=is_admin(), view="health",
                               user=current_user.username), (200 if is_admin() else 403)

    @bp.route("/securite/")
    def security_page():  # noqa: ANN202
        if not getattr(current_user, "is_authenticated", False):
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        from superset.views.base import get_spa_template_context
        ctx = {**get_spa_template_context("spa", None), "appbuilder": appbuilder}
        return render_template("sharpsight/health.html", **ctx, allowed=is_admin(), view="security",
                               user=current_user.username), (200 if is_admin() else 403)

    @bp.route("/assets/<name>")
    def assets(name: str):  # noqa: ANN202
        if name not in ASSETS:
            abort(404)
        return send_from_directory(HERE / "web", name, max_age=0, mimetype=ASSETS[name])

    @bp.route("/api/state")
    def state():  # noqa: ANN202
        g_ = guard()
        if g_ is not None:
            return g_
        sync = fresh_copy()
        out = {"sync": sync}
        out["kpi"] = rows("select * from health.platform_kpi")[0]
        out["server_now"] = (rows("select * from health.server_sample order by at desc limit 1") or [None])[0]
        out["server"] = rows("""
            select at, cpu_pct, load1, load15, cores, 100.0 * (mem_total - mem_avail) / mem_total as mem_pct,
                   100.0 * (disk_total - disk_avail) / disk_total as disk_pct, psi_cpu, psi_mem, psi_io,
                   superset_mem, redis_mem, pg_size, pg_conns, logs_size
              from health.server_sample where at > now() - interval '7 days' order by at""")
        # the last 48 hours, hour by hour: what people opened, what the sources were asked and how long it took
        out["hours"] = rows("""
            with h as (select generate_series(date_trunc('hour', health.now_local()) - interval '47 hours',
                                              date_trunc('hour', health.now_local()), interval '1 hour') as hour),
            q as (select date_trunc('hour', health.local(l.dttm)) as hour, health.channel(u.username) as channel,
                         count(*) as n, sum(l.duration_ms) / 1000.0 as secs,
                         count(*) filter (where l.duration_ms >= 300000) as t300
                    from logs l left join ab_user u on u.id = l.user_id
                   where l.action = 'ChartDataRestApi.data' and l.dttm > now() at time zone 'UTC' - interval '49 hours'
                   group by 1, 2),
            o as (select date_trunc('hour', dttm) as hour, count(*) as opens from health.dashboard_open
                   where dttm > health.now_local() - interval '49 hours' group by 1)
            select h.hour,
                   coalesce((select opens from o where o.hour = h.hour), 0) as opens,
                   coalesce((select sum(n) from q where q.hour = h.hour and q.channel <> 'Rafraîchissement automatique'), 0) as q_people,
                   coalesce((select sum(secs) from q where q.hour = h.hour and q.channel = 'Rafraîchissement automatique'), 0) / 60.0 as refresh_min,
                   coalesce((select sum(t300) from q where q.hour = h.hour), 0) as t300
              from h order by h.hour""")
        out["dashboards"] = rows("""
            select dashboard_id, dashboard, published, owners, connection, charts, opens_7d, opens_30d,
                   platform_opens_30d, users_30d, last_opened_at, last_opened_by, refresh_state, schedule,
                   last_refresh_at, next_refresh_at, refresh_cached, refresh_failing, refresh_error, queries_30d,
                   cache_pct, avg_s, p95_s, max_s, slow_30d, timeouts_30d, health_state, errors_7d, health_summary
              from health.platform_dashboard order by opens_30d desc, dashboard""")
        spark = rows("""
            select dashboard_id, (dttm::date - (health.now_local()::date - 29)) as i, count(*) as n
              from health.dashboard_open where dttm::date > health.now_local()::date - 30 group by 1, 2""")
        by = {}
        for s in spark:
            by.setdefault(s["dashboard_id"], [0] * 30)[int(s["i"])] = s["n"]
        for d in out["dashboards"]:
            d["opens_by_day"] = by.get(d["dashboard_id"], [0] * 30)
            d["slug"] = None
        slugs = {r["id"]: r["slug"] for r in rows("select id, slug from dashboards")}
        for d in out["dashboards"]:
            d["slug"] = slugs.get(d["dashboard_id"])
        out["slow"] = rows("""
            select state, state_rank, chart_id, chart, connection, dataset, n, avg_s, p95_s, max_s, n_60s, n_300s,
                   last_slow_day, advice,
                   (select string_agg(x.dashboard_id::text, ',') from dashboard_slices x where x.slice_id = s.chart_id) as dashboards
              from health.platform_slow_chart s where state_rank <= 2 order by state_rank, n_300s desc, max_s desc limit 300""")
        out["failing"] = rows("""
            select dashboard_id, dashboard, chart_id, connection, dataset, error_type, failed_at, fails, last_read_at, error
              from health.platform_refresh where state_rank = 1 order by failed_at desc""")
        out["connections"] = rows("select * from health.platform_connection order by charts desc")
        out["users"] = rows("""
            select user_name, full_name, channel, roles, active, last_login, opens_30d, dashboards_30d, last_opened_at,
                   errors_30d from health.platform_user order by opens_30d desc, last_login desc nulls last""")
        out["errors"] = rows("""
            select chart_id, chart, viz_type, dataset, connection, dashboards, errors_30d, last_error_at, last_error,
                   error_type, advice, state, state_rank
              from health.chart_status_m where state_rank in (1, 2) order by state_rank, last_error_at desc nulls last limit 300""")
        out["channels_30d"] = rows("""
            select channel, count(*) as n from health.platform_open where in_30d group by 1 order by 2 desc""")
        # manual re-reads (devkit_refresh's progress hash): running ones are followed by the page, finished ones
        # say when and how they ended — whoever clicked, from whichever browser
        out["progress"] = {}
        try:
            import json as _j
            import redis
            store = redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True)
            for k, v in store.hgetall("devkit_refresh:progress").items():
                try:
                    out["progress"][k] = _j.loads(v)
                except ValueError:
                    pass
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_health: refresh progress not read")
        # the offset of Moroccan time now, as Postgres knows it: the page formats every zoned time with it rather than
        # trusting the browser's own zone data. (On 2026-12-05 Chrome said UTC+0 and Postgres +1: Chrome was right,
        # Morocco is on GMT since 2026-09-20; Postgres reads the host's time zone data since 2026-12-12)
        out["tz_offset_min"] = rows("select round(extract(epoch from (now() at time zone 'Africa/Casablanca') - (now() at time zone 'UTC')) / 60) as m")[0]["m"]
        out["at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        # the platform's rules, services, sources, cache, night pass, backups, growth and server errors
        try:
            import platform_checks
            import security_audit
            with security_audit.engine().connect() as c:
                out.update(platform_checks.health_extras(app, c))
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_health: platform checks")
            out["checks_error"] = True
        return jsonify(out)

    # A mistyped address: a page under Superset's top bar with the ways back, instead of Superset's bare 404 image.
    # API calls (and anything asking for JSON) keep a JSON answer. A handler for the code 404 outranks Superset's own
    # HTTPException handler. If the page cannot be drawn (no session, template error), a plain HTML page says the same.
    @app.errorhandler(404)
    def not_found(err):  # noqa: ANN001,ANN202
        from markupsafe import escape
        typed = request.full_path.rstrip("?")
        wants_json = request.path.startswith("/api/") or (
            request.accept_mimetypes.best_match(["application/json", "text/html"]) == "application/json")
        if wants_json:
            return jsonify({"message": "Not found", "path": request.path}), 404
        try:
            from superset.views.base import get_spa_template_context
            ctx = {**get_spa_template_context("spa", None), "appbuilder": appbuilder}
            return render_template("sharpsight/not_found.html", **ctx, typed=typed), 404
        except Exception:  # noqa: BLE001
            log.debug("sharpsight 404 page: plain version", exc_info=True)
            return (f"""<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport"
                content="width=device-width,initial-scale=1"><title>Page introuvable</title><style>
                body{{margin:0;font-family:Inter,system-ui,sans-serif;background:#f6f7f9;color:#191919;display:grid;
                place-items:center;min-height:100vh;padding:16px;box-sizing:border-box}}
                .c{{background:#fff;border:1px solid #e6e8ec;border-radius:14px;padding:36px 40px;max-width:560px}}
                h1{{font-size:24px;margin:6px 0 10px}}p{{color:#5d6470}}code{{display:block;background:#f6f7f9;
                padding:8px 10px;border-radius:8px;word-break:break-all;margin:14px 0 22px}}
                a{{background:#2370cd;color:#fff;padding:9px 16px;border-radius:8px;text-decoration:none}}</style></head>
                <body><div class="c"><div style="font-size:13px;color:#5d6470">ERREUR 404</div>
                <h1>Cette page n’existe pas</h1><p>L’adresse est peut-être mal tapée, ou la page a été déplacée ou
                supprimée.</p><code>{escape(typed)}</code><a href="/superset/welcome/">Retour à l’accueil</a></div>
                </body></html>""", 404, {"Content-Type": "text/html; charset=utf-8"})

    # SharpSight ▸ Sécurité et connexions: the request journal and its routes on this blueprint (security_audit.py)
    try:
        import sys
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import security_audit
        security_audit.install(app, bp)
    except Exception:  # noqa: BLE001 — Superset must start even if the journal cannot
        log.exception("sharpsight_audit: not installed")

    app.register_blueprint(bp)
    app.logger.info("sharpsight_health: page at %s for the Admin role", HREF)
