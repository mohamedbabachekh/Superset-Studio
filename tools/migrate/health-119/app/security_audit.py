"""SharpSight ▸ Sécurité et connexions: who signs in to Superset, from where, with which browser, and what they do.

Superset itself keeps no address, no browser and no sign-in event (its `logs` table has the account and the action;
ab_user keeps only the last login and a failure counter), and its sessions are signed cookies the server never lists.
So this module journals every request itself, from inside Superset:

  · before each request: a session number (`_ss_sid`) is put in the signed session cookie of a signed-in account the
    first time it is seen, and a session an administrator closed is signed out at once;
  · after each request: one line (account, session, address, browser, method, path, status, duration, what kind of
    act it was) goes to a queue that a thread of each worker writes to schema `health` every two seconds. A request
    never waits on the database, and a failure here never fails the request.

The address is the browser's: nginx (devkit-proxy) sets X-Forwarded-For and Superset's ProxyFix reads it. Behind
the SharpSight platform it is the gateway's address, and the account is the platform's reader account.

Tables (created here when missing): health.audit_event (the journal, kept SHARPSIGHT_AUDIT_DAYS days, 180 by
default), health.audit_session (one row per session), health.audit_network (the known networks), health.audit_ack
(alerts an administrator marked as seen). Read and acted on by the page /sharpsight/sante/securite/ (Admin only).
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import queue
import re
import threading
import time
import uuid

log = logging.getLogger(__name__)

DAYS = int(os.environ.get("SHARPSIGHT_AUDIT_DAYS", "180"))
LEARN_H = 24            # a new address is not an alert during the journal's first day: every address is new then
SKIP = re.compile(r"^/(static/|sharpsight/sante/assets/|health/?$|healthcheck|ping$|favicon|superset/log/|"
                  r"api/v1/me/?$|api/v1/me/roles/?$|api/v1/security/csrf_token|language_pack|lang/)")
READER_ROLE = "sharpsight_reader"

BLOCKED_HTML = """<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport"
content="width=device-width,initial-scale=1"><title>Accès bloqué</title></head><body style="margin:0;font-family:Inter,
system-ui,sans-serif;background:#f6f7f9;color:#191919;display:grid;place-items:center;min-height:100vh;padding:16px;
box-sizing:border-box"><div style="background:#fff;border:1px solid #e6e8ec;border-left:4px solid #dc3c3d;
border-radius:14px;padding:32px 36px;max-width:520px"><div style="font-size:13px;color:#5d6470">ERREUR 403</div>
<h1 style="font-size:22px;margin:6px 0 10px">Accès bloqué</h1><p style="color:#5d6470;line-height:1.5">{msg}</p></div>
</body></html>"""

DDL = """
create schema if not exists health;
create table if not exists health.audit_event (
  id bigserial primary key, at timestamptz not null default now(), sid text, user_id int, username text,
  kind text not null, method text, path text, status int, ms int, ip inet, ua text, detail jsonb);
create index if not exists audit_event_at on health.audit_event (at);
create index if not exists audit_event_user_at on health.audit_event (username, at);
create index if not exists audit_event_ip_at on health.audit_event (ip, at);
create index if not exists audit_event_sid on health.audit_event (sid, at);
create index if not exists audit_event_rare on health.audit_event (kind, at) where kind not in ('read', 'data', 'page');
create table if not exists health.audit_session (
  sid text primary key, user_id int, username text, ip inet, ua text, ips inet[] not null default '{}',
  started_at timestamptz, by_login boolean not null default false, last_seen timestamptz,
  requests int not null default 0, ended_at timestamptz, end_reason text, closed_by text);
create index if not exists audit_session_last on health.audit_session (last_seen);
create table if not exists health.audit_network (
  cidr cidr primary key, label text not null, added_by text, added_at timestamptz not null default now());
create table if not exists health.audit_ack (
  alert_key text primary key, acked_by text, acked_at timestamptz not null default now());
insert into health.audit_network (cidr, label, added_by)
  select * from (values ('10.99.177.0/24'::cidr, 'Serveurs de la plateforme', 'installation'),
                        ('172.16.0.0/12'::cidr, 'Réseau Docker du serveur (rafraîchissement, services)', 'installation'),
                        ('127.0.0.0/8'::cidr, 'Le serveur lui-même', 'installation')) v
   where not exists (select 1 from health.audit_network);
"""

_engine = None
_engine_pid = None
_q: "queue.SimpleQueue[dict]" = queue.SimpleQueue()
_thread = None
_thread_pid = None
_lock = threading.Lock()
_closed: set[str] = set()
_closed_at = 0.0


def engine():
    """One small pool per worker process (a forked child must not reuse its parent's connections)."""
    global _engine, _engine_pid
    if _engine is None or _engine_pid != os.getpid():
        from flask import current_app
        from sqlalchemy import create_engine
        uri = os.environ.get("SHARPSIGHT_AUDIT_DB") or current_app.config["SQLALCHEMY_DATABASE_URI"]
        _engine = create_engine(uri, pool_size=2, max_overflow=2, pool_pre_ping=True, pool_recycle=1800)
        _engine_pid = os.getpid()
    return _engine


def ensure_schema(app) -> None:
    from sqlalchemy import text
    with app.app_context():
        with engine().begin() as c:
            c.execute(text("select pg_advisory_xact_lock(724011)"))   # several workers start at once
            c.execute(text(DDL))
            import platform_checks
            platform_checks.ensure_schema(c)


# ── the writer ──
def _start_writer(app) -> None:
    global _thread, _thread_pid
    with _lock:
        if _thread is not None and _thread_pid == os.getpid() and _thread.is_alive():
            return
        _thread = threading.Thread(target=_run, args=(app,), daemon=True, name="sharpsight-audit-writer")
        _thread_pid = os.getpid()
        _thread.start()


def _run(app) -> None:
    last_purge = 0.0
    last_checks = 0.0
    while True:
        batch = []
        try:
            batch.append(_q.get(timeout=2.0))
            while len(batch) < 500:
                batch.append(_q.get_nowait())
        except queue.Empty:
            pass
        try:
            with app.app_context():
                if batch:
                    _write(batch)
                if time.time() - last_purge > 3600:
                    last_purge = time.time()
                    _purge()
            if time.time() - last_checks > 60:          # platform_checks keeps its own 10-minute pace in the database
                last_checks = time.time()
                with app.app_context():
                    import platform_checks
                    platform_checks.periodic(app, engine())
        except Exception:  # noqa: BLE001 — the journal must never stop the worker; the lines are lost, said once
            log.exception("sharpsight_audit: %s journal line(s) not written", len(batch))
            time.sleep(5)


def _write(batch: list[dict]) -> None:
    from sqlalchemy import text
    sessions: dict[str, dict] = {}
    for e in batch:
        sid = e.get("sid")
        if not sid:
            continue
        s = sessions.setdefault(sid, {"sid": sid, "user_id": e["user_id"], "username": e["username"], "ips": [],
                                      "first": e["at"], "last": e["at"], "n": 0, "login": False, "end": None,
                                      "reason": None, "ip": e["ip"], "ua": e["ua"]})
        s["n"] += 1
        s["last"] = max(s["last"], e["at"])
        s["first"] = min(s["first"], e["at"])
        if e["ip"] and e["ip"] not in s["ips"]:
            s["ips"].append(e["ip"])
        s["ip"], s["ua"] = e["ip"] or s["ip"], e["ua"] or s["ua"]
        if e["user_id"]:
            s["user_id"], s["username"] = e["user_id"], e["username"]
        if e["kind"] == "login":
            s["login"] = True
        if e["kind"] in ("logout", "session_closed"):
            why = (e.get("detail") or {}).get("raison")
            s["end"], s["reason"] = e["at"], ("déconnexion" if e["kind"] == "logout" else (why or "fermée par un administrateur"))
    with engine().begin() as c:
        c.execute(text("""
            insert into health.audit_event (at, sid, user_id, username, kind, method, path, status, ms, ip, ua, detail)
            values (to_timestamp(:at), :sid, :user_id, :username, :kind, :method, :path, :status, :ms,
                    cast(:ip as inet), :ua, cast(:detail as jsonb))"""),
            [{**e, "detail": json.dumps(e["detail"], ensure_ascii=False) if e.get("detail") else None} for e in batch])
        for s in sessions.values():
            c.execute(text("""
                insert into health.audit_session as s (sid, user_id, username, ip, ua, ips, started_at, by_login,
                                                       last_seen, requests, ended_at, end_reason)
                values (:sid, :user_id, :username, cast(:ip as inet), :ua, cast(:ips as inet[]), to_timestamp(:first),
                        :login, to_timestamp(:last), :n, to_timestamp(:end), :reason)
                on conflict (sid) do update set
                  user_id = coalesce(excluded.user_id, s.user_id), username = coalesce(excluded.username, s.username),
                  ip = coalesce(excluded.ip, s.ip), ua = coalesce(excluded.ua, s.ua),
                  ips = (select coalesce(array_agg(distinct x), '{}') from unnest(s.ips || excluded.ips) x),
                  last_seen = greatest(s.last_seen, excluded.last_seen), requests = s.requests + excluded.requests,
                  by_login = s.by_login or excluded.by_login,
                  ended_at = coalesce(s.ended_at, excluded.ended_at), end_reason = coalesce(s.end_reason, excluded.end_reason)"""),
                {**s, "ips": "{" + ",".join(s["ips"]) + "}", "end": s["end"]})


def _purge() -> None:
    from sqlalchemy import text
    with engine().begin() as c:
        if c.execute(text("select pg_try_advisory_xact_lock(724012)")).scalar():
            c.execute(text("set local sharpsight.purge = 'on'"))
            c.execute(text("delete from health.audit_event where at < now() - make_interval(days => :d)"), {"d": DAYS})
            c.execute(text("delete from health.audit_session where last_seen < now() - make_interval(days => :d)"), {"d": DAYS})


_blocks: set[str] = set()
_blocks_at = 0.0
# Idle sign-out = the login's own life (owner, 2026-12-12: « 7 days »; DEVKIT_SESSION_DAYS in superset_config.py).
# It was 12 h: every morning it closed the session the 7-day cookie kept, and people signed in again each day.
IDLE_S = float(os.environ.get("SHARPSIGHT_IDLE_HOURS", str(24 * float(os.environ.get("DEVKIT_SESSION_DAYS", "7"))))) * 3600
EXEMPT_ACCOUNTS = set(os.environ.get("SHARPSIGHT_SERVICE_ACCOUNTS",
                                     "devkit-refresh,cloud-export,sharpsight-reader,sharpsight-prod-reader").split(","))


def blocks() -> set[str]:
    """The blocked addresses and accounts (« ip:… », « user:… »), read again every 10 s by each worker."""
    global _blocks, _blocks_at
    if time.time() - _blocks_at > 10:
        from sqlalchemy import text
        try:
            with engine().connect() as c:
                _blocks = {r[0] for r in c.execute(text(
                    "select target from health.audit_block where until is null or until > now()"))}
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_audit: blocks not read")
        _blocks_at = time.time()
    return _blocks


def closed_sessions() -> set[str]:
    """The sessions an administrator closed, read again every 10 s by each worker."""
    global _closed, _closed_at
    if time.time() - _closed_at > 10:
        from sqlalchemy import text
        try:
            with engine().connect() as c:
                _closed = {r[0] for r in c.execute(text(
                    "select sid from health.audit_session where closed_by is not null and ended_at > now() - interval '32 days'"))}
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_audit: closed sessions not read")
        _closed_at = time.time()
    return _closed


# ── what a request was ──
def _kind(method: str, path: str, status: int) -> str:
    if status in (401, 403):
        return "denied"
    if status >= 500:
        return "error"
    if path.startswith(("/api/v1/chart/data", "/superset/explore_json")):
        return "data"
    if "/sqllab/execute" in path or path.startswith("/superset/sql_json"):
        return "sql"
    if "/export" in path or "/csv/" in path or path.startswith("/superset/csv"):
        return "export"
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        return "write"
    if path.startswith("/api/"):
        return "read"
    return "page"


def _detail(kind: str, request) -> dict | None:  # noqa: ANN001
    d: dict = {}
    try:
        if kind == "data":
            fd = request.args.get("form_data")
            if fd:
                d["slice_id"] = json.loads(fd).get("slice_id")
            if request.args.get("dashboard_id"):
                d["dashboard_id"] = request.args.get("dashboard_id")
            body = request.get_json(silent=True) or {}
            fmt = body.get("result_format")
            if fmt and fmt != "json":
                d["format"] = fmt
            if body.get("datasource"):
                d["dataset"] = body["datasource"].get("id")
        elif kind == "sql":
            body = request.get_json(silent=True) or {}
            d["database_id"] = body.get("database_id")
            d["sql"] = (body.get("sql") or "")[:4000]
        if request.query_string and kind in ("page", "read", "export"):
            d["query"] = request.query_string.decode(errors="replace")[:500]
    except Exception:  # noqa: BLE001
        pass
    return d or None


def install(app, bp) -> None:  # noqa: ANN001
    from flask import g, jsonify, redirect, request, session
    from flask_login import current_user, logout_user

    try:
        ensure_schema(app)
    except Exception:  # noqa: BLE001
        log.exception("sharpsight_audit: tables not created; the journal is off")
        return

    def bearer() -> bool:
        return request.headers.get("Authorization", "").lower().startswith("bearer ")

    @app.before_request
    def _audit_before():  # noqa: ANN202
        g._ss_t0 = time.monotonic()
        g._ss_user = None
        try:
            if SKIP.match(request.path):
                return None
            b = blocks()
            if b:
                tried = (request.form.get("username") or "") if request.method == "POST" and request.path.startswith("/login") else ""
                who = current_user.username if getattr(current_user, "is_authenticated", False) else tried
                if ("ip:" + (request.remote_addr or "")) in b or (who and ("user:" + who) in b):
                    if getattr(current_user, "is_authenticated", False):
                        g._ss_user = (current_user.id, current_user.username)
                    _enqueue(app, request, "blocked", 403, session.get("_ss_sid"), {"username": who} if who else None)
                    msg = "Accès bloqué par un administrateur de la plateforme. Contactez-le si c’est une erreur."
                    if request.path.startswith("/api/"):
                        return jsonify({"message": msg}), 403
                    return (BLOCKED_HTML.replace("{msg}", msg), 403, {"Content-Type": "text/html; charset=utf-8"})
            if not getattr(current_user, "is_authenticated", False):
                return None
            g._ss_user = (current_user.id, current_user.username)
            if bearer():
                return None
            sid = session.get("_ss_sid")
            if not sid:
                session["_ss_sid"] = sid = uuid.uuid4().hex
            g._ss_sid = sid
            # idle sign-out for named accounts (the service and SharpSight reader accounts are exempt)
            if IDLE_S and current_user.username not in EXEMPT_ACCOUNTS:
                seen = session.get("_ss_seen")
                now_s = int(time.time())
                if seen and now_s - int(seen) > IDLE_S:
                    _enqueue(app, request, "session_closed", 401, sid, {"raison": f"inactive depuis plus de {IDLE_S / 3600:g} h"})
                    logout_user()
                    session.clear()
                    if request.path.startswith("/api/"):
                        return jsonify({"message": "Session expirée après une longue inactivité : reconnectez-vous."}), 401
                    return redirect("/login/?next=" + request.full_path.rstrip("?"))
                if not seen or now_s - int(seen) > 60:
                    session["_ss_seen"] = now_s
            if sid in closed_sessions():
                _enqueue(app, request, "session_closed", 401, sid)
                logout_user()
                session.clear()
                if request.path.startswith("/api/"):
                    return jsonify({"message": "Votre session a été fermée par un administrateur."}), 401
                return redirect("/login/")
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_audit: before_request")
        return None

    @app.after_request
    def _audit_after(resp):  # noqa: ANN001,ANN202
        try:
            path = request.path
            if SKIP.match(path):
                return resp
            method, status = request.method, resp.status_code
            is_login = path.rstrip("/") in ("/login", "/api/v1/security/login") and method == "POST"
            if is_login:
                ok = getattr(current_user, "is_authenticated", False) if path.startswith("/login") else status == 200
                if ok and path.startswith("/login"):
                    session["_ss_sid"] = sid = uuid.uuid4().hex        # a new session number at every sign-in
                    session["_ss_seen"] = int(time.time())
                    g._ss_user = (current_user.id, current_user.username)
                else:
                    sid = None
                name = (request.form.get("username") or (request.get_json(silent=True) or {}).get("username") or "")[:120]
                _enqueue(app, request, "login" if ok else "login_failed", status, sid,
                         None if ok else {"username": name}, username=None if ok else name)
            elif path.rstrip("/") == "/logout":
                if g.get("_ss_user"):
                    _enqueue(app, request, "logout", status, g.get("_ss_sid"))
            elif g.get("_ss_user"):
                _enqueue(app, request, _kind(method, path, status), status, g.get("_ss_sid"))
            elif status in (401, 403) and path.startswith("/api/"):
                _enqueue(app, request, "denied", status, None)
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_audit: after_request")
        return resp

    _routes(app, bp)
    app.logger.info("sharpsight_audit: journal on, kept %s days", DAYS)


def _enqueue(app, request, kind, status, sid, detail=None, username=None) -> None:  # noqa: ANN001
    from flask import g
    user = g.get("_ss_user")
    _q.put({
        "at": time.time(), "sid": sid, "user_id": user[0] if user else None,
        "username": user[1] if user else (username or None), "kind": kind, "method": request.method,
        "path": request.path[:500], "status": status,
        "ms": int((time.monotonic() - g.get("_ss_t0", time.monotonic())) * 1000),
        "ip": request.remote_addr, "ua": (request.user_agent.string or "")[:400] or None,
        "detail": detail if detail is not None else _detail(kind, request),
    })
    _start_writer(app)


# ── reading it: browsers, alerts ──
def browser(ua: str | None) -> str:
    if not ua:
        return "—"
    low = ua.lower()
    for word, name in (("python-requests", "Script Python"), ("curl/", "curl"), ("wget", "wget"),
                       ("httpclient", "Client .NET"), ("go-http", "Client Go"), ("okhttp", "Client Java")):
        if word in low:
            return name
    name = "Navigateur"
    for rx, n in ((r"Edg/(\d+)", "Edge"), (r"OPR/(\d+)", "Opera"), (r"Firefox/(\d+)", "Firefox"),
                  (r"Chrome/(\d+)", "Chrome"), (r"Version/(\d+).*Safari", "Safari")):
        m = re.search(rx, ua)
        if m:
            name = f"{n} {m.group(1)}"
            break
    for word, os_ in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                      ("Mac OS", "macOS"), ("Linux", "Linux")):
        if word in ua:
            return f"{name} · {os_}"
    return name


def _network(ip: str | None, nets: list[dict]) -> str | None:
    if not ip:
        return None
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    best = None
    for n in nets:
        net = ipaddress.ip_network(n["cidr"], strict=False)
        if a in net and (best is None or net.prefixlen > best[0]):
            best = (net.prefixlen, n["label"])
    return best[1] if best else None


def _slash24(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
        return str(ipaddress.ip_network(f"{ip}/{24 if a.version == 4 else 64}", strict=False))
    except ValueError:
        return ip


def _routes(app, bp) -> None:  # noqa: ANN001,C901
    from flask import jsonify, request
    from flask_login import current_user
    from sqlalchemy import text

    def admin() -> bool:
        return getattr(current_user, "is_authenticated", False) and any(r.name == "Admin" for r in current_user.roles)

    def rows(sql: str, **p) -> list[dict]:
        import datetime as dt
        import decimal
        with engine().connect() as c:
            out = []
            for r in c.execute(text(sql), p):
                d = {}
                for k, v in r._mapping.items():
                    if isinstance(v, decimal.Decimal):
                        v = float(v)
                    elif isinstance(v, (dt.datetime, dt.date)):
                        v = v.isoformat()
                    elif isinstance(v, list):
                        v = [str(x) for x in v]
                    elif v is not None and not isinstance(v, (int, float, str, bool, dict)):
                        v = str(v)
                    d[k] = v
                out.append(d)
            return out

    def refuse():
        return jsonify({"message": "Réservé au rôle Admin."}), 403

    @bp.route("/api/security")
    def security_state():  # noqa: ANN202,C901
        if not admin():
            return refuse()
        out: dict = {"days": DAYS}
        nets = rows("select host(cidr) || '/' || masklen(cidr) as cidr, label, added_by, added_at from health.audit_network order by cidr")
        out["networks"] = nets
        start = rows("select min(at) as at from health.audit_event")[0]["at"]
        out["journal_start"] = start
        learn_until = rows("select min(at) + make_interval(hours => :h) as t from health.audit_event", h=LEARN_H)[0]["t"]
        out["learn_until"] = learn_until
        out["kpi"] = rows("""
            select (select count(*) from health.audit_session where ended_at is null and last_seen > now() - interval '15 minutes') as active_now,
                   (select count(*) from health.audit_session where ended_at is null and last_seen > now() - interval '31 days') as open_sessions,
                   (select count(distinct username) from health.audit_event where kind = 'login' and at > date_trunc('day', now() at time zone 'Africa/Casablanca') at time zone 'Africa/Casablanca') as users_today,
                   (select count(*) from health.audit_event where kind = 'login_failed' and at > now() - interval '24 hours') as failed_24h,
                   (select count(distinct ip) from health.audit_event where at > now() - interval '7 days' and username is not null) as ips_7d,
                   (select count(*) from health.audit_event where at > now() - interval '24 hours') as events_24h,
                   (select count(*) from ab_user where active) as users_active,
                   (select count(distinct u.id) from ab_user u join ab_user_role ur on ur.user_id = u.id join ab_role r on r.id = ur.role_id
                     where r.name = 'Admin' and u.active) as admins""")[0]
        sessions = rows("""
            select s.sid, s.username, host(s.ip) as ip, s.ua, array(select host(x) from unnest(s.ips) x) as ips, s.started_at,
                   s.by_login, s.last_seen, s.requests, s.ended_at, s.end_reason, s.closed_by,
                   (select string_agg(r.name, ', ') from ab_user u join ab_user_role ur on ur.user_id = u.id
                      join ab_role r on r.id = ur.role_id where u.username = s.username) as roles
              from health.audit_session s
             where (s.ended_at is null and s.last_seen > now() - interval '31 days') or s.last_seen > now() - interval '24 hours'
             order by s.last_seen desc limit 600""")
        for s in sessions:
            s["browser"] = browser(s.get("ua"))
            s["network"] = _network(s.get("ip"), nets)
        out["sessions"] = sessions
        users = rows("""
            with ev as (select username, count(*) filter (where kind = 'login') as logins_30d,
                               count(*) filter (where kind = 'login_failed') as failed_30d,
                               count(*) filter (where kind = 'denied') as denied_30d,
                               count(*) filter (where kind in ('write', 'sql', 'export')) as acts_30d,
                               count(*) as events_30d, count(distinct ip) as ips_30d, max(at) as last_seen
                          from health.audit_event where at > now() - interval '30 days' and username is not null group by 1),
                 last as (select distinct on (username) username, host(ip) as last_ip, ua as last_ua
                            from health.audit_event where username is not null and ip is not null
                           order by username, at desc)
            select u.id, u.username, trim(coalesce(u.first_name, '') || ' ' || coalesce(u.last_name, '')) as full_name,
                   u.email, u.active, health.local(u.created_on) as created_on, health.local(u.last_login) as last_login,
                   u.login_count, u.fail_login_count,
                   (select string_agg(r.name, ', ' order by r.name) from ab_user_role ur join ab_role r on r.id = ur.role_id
                     where ur.user_id = u.id) as roles,
                   health.channel(u.username) as channel,
                   coalesce(ev.logins_30d, 0) as logins_30d, coalesce(ev.failed_30d, 0) as failed_30d,
                   coalesce(ev.denied_30d, 0) as denied_30d, coalesce(ev.acts_30d, 0) as acts_30d,
                   coalesce(ev.events_30d, 0) as events_30d, coalesce(ev.ips_30d, 0) as ips_30d, ev.last_seen,
                   last.last_ip, last.last_ua,
                   (select count(*) from health.audit_session s where s.username = u.username and s.ended_at is null
                      and s.last_seen > now() - interval '31 days') as open_sessions,
                   (select count(*) from health.audit_session s where s.username = u.username and s.ended_at is null
                      and s.last_seen > now() - interval '15 minutes') as active_sessions
              from ab_user u left join ev on ev.username = u.username left join last on last.username = u.username
             order by ev.last_seen desc nulls last, u.last_login desc nulls last""")
        for u in users:
            u["browser"] = browser(u.pop("last_ua", None))
            u["network"] = _network(u.get("last_ip"), nets)
        out["users"] = users
        ips = rows("""
            select host(ip) as ip, count(*) as events, count(distinct username) as users,
                   string_agg(distinct username, ', ') as usernames,
                   count(*) filter (where kind = 'login') as logins, count(*) filter (where kind = 'login_failed') as failed,
                   count(*) filter (where kind = 'denied') as denied, min(at) as first_seen, max(at) as last_seen,
                   (array_agg(ua order by at desc))[1] as ua
              from health.audit_event where at > now() - interval '30 days' and ip is not null
             group by ip order by max(at) desc limit 500""")
        for r in ips:
            r["browser"] = browser(r.pop("ua", None))
            r["network"] = _network(r["ip"], nets)
            r["suggest"] = _slash24(r["ip"])
        out["ips"] = ips
        out["by_kind_24h"] = rows("select kind, count(*) as n from health.audit_event where at > now() - interval '24 hours' group by 1 order by 2 desc")
        out["alerts"] = _alerts(rows, nets, users, learn_until)
        out["acked"] = {r["alert_key"]: r for r in rows("select alert_key, acked_by, acked_at from health.audit_ack")}
        out["tz_offset_min"] = rows("select round(extract(epoch from (now() at time zone 'Africa/Casablanca') - (now() at time zone 'UTC')) / 60) as m")[0]["m"]
        out["at"] = rows("select now() as t")[0]["t"]
        out["me"] = current_user.username
        out["my_ip"] = request.remote_addr
        try:
            import platform_checks
            with engine().connect() as c:
                out.update(platform_checks.security_extras(app, c))
        except Exception:  # noqa: BLE001
            log.exception("sharpsight_audit: security extras")
            out["extras_error"] = True
        return jsonify(out)

    @bp.route("/api/security/journal")
    def security_journal():  # noqa: ANN202
        if not admin():
            return refuse()
        a = request.args
        where, p = ["true"], {"lim": min(int(a.get("limit", 300)), 2000)}
        if a.get("user"):
            where.append("username = :user"); p["user"] = a["user"]
        if a.get("ip"):
            where.append("ip = cast(:ip as inet)"); p["ip"] = a["ip"]
        if a.get("sid"):
            where.append("sid = :sid"); p["sid"] = a["sid"]
        if a.get("kind") == "acts":
            where.append("kind not in ('read', 'data', 'page')")
        elif a.get("kind"):
            where.append("kind = :kind"); p["kind"] = a["kind"]
        if a.get("q"):
            where.append("(path ilike :q or detail::text ilike :q)"); p["q"] = f"%{a['q']}%"
        if a.get("before"):
            where.append("id < :before"); p["before"] = int(a["before"])
        ev = rows(f"""select id, at, sid, username, kind, method, path, status, ms, host(ip) as ip, ua, detail
                        from health.audit_event where {' and '.join(where)} order by id desc limit :lim""", **p)
        nets = rows("select host(cidr) || '/' || masklen(cidr) as cidr, label from health.audit_network")
        for e in ev:
            e["browser"] = browser(e.pop("ua", None))
            e["network"] = _network(e.get("ip"), nets)
        return jsonify({"events": ev, "more": len(ev) == p["lim"]})

    def body() -> dict:
        return request.get_json(silent=True) or {}

    @bp.route("/api/security/session/close", methods=["POST"])
    def security_close():  # noqa: ANN202
        if not admin():
            return refuse()
        b = body()
        with engine().begin() as c:
            if b.get("user"):
                n = c.execute(text("""update health.audit_session set ended_at = now(), closed_by = :me,
                                        end_reason = 'fermée par ' || :me where username = :u and ended_at is null"""),
                              {"me": current_user.username, "u": b["user"]}).rowcount
            else:
                n = c.execute(text("""update health.audit_session set ended_at = now(), closed_by = :me,
                                        end_reason = 'fermée par ' || :me where sid = :sid and ended_at is null"""),
                              {"me": current_user.username, "sid": b.get("sid", "")}).rowcount
            c.execute(text("""insert into health.audit_event (sid, user_id, username, kind, method, path, status, ip, ua, detail)
                              values (null, :uid, :me, 'admin', 'POST', :path, 200, cast(:ip as inet), :ua, cast(:d as jsonb))"""),
                      {"uid": current_user.id, "me": current_user.username, "path": request.path, "ip": request.remote_addr,
                       "ua": request.user_agent.string[:400], "d": json.dumps({"action": "fermer des sessions", **b, "closed": n})})
        global _closed_at
        _closed_at = 0
        return jsonify({"closed": n})

    @bp.route("/api/security/block", methods=["POST"])
    def security_block():  # noqa: ANN202
        if not admin():
            return refuse()
        b = body()
        target = str(b.get("target", ""))[:200]
        if not re.match(r"^(ip|user):.+", target):
            return jsonify({"message": "Cible invalide."}), 400
        if not b.get("remove") and (target == "ip:" + (request.remote_addr or "") or target == "user:" + current_user.username):
            return jsonify({"message": "Vous ne pouvez pas bloquer votre propre adresse ni votre propre compte."}), 400
        with engine().begin() as c:
            if b.get("remove"):
                c.execute(text("update health.audit_block set until = now() where target = :t"), {"t": target})
                what = "débloquer"
            else:
                hours = b.get("hours")
                c.execute(text("""insert into health.audit_block (target, reason, until, by_whom)
                                  values (:t, :r, case when cast(:h as int) is null then null
                                                       else now() + make_interval(hours => cast(:h as int)) end, :me)
                                  on conflict (target) do update set reason = excluded.reason, until = excluded.until,
                                                                    by_whom = excluded.by_whom, at = now()"""),
                          {"t": target, "r": str(b.get("reason") or "bloqué à la main")[:300], "h": hours, "me": current_user.username})
                what = "bloquer"
            c.execute(text("""insert into health.audit_event (user_id, username, kind, method, path, status, ip, ua, detail)
                              values (:uid, :me, 'admin', 'POST', :path, 200, cast(:ip as inet), :ua, cast(:d as jsonb))"""),
                      {"uid": current_user.id, "me": current_user.username, "path": request.path, "ip": request.remote_addr,
                       "ua": request.user_agent.string[:400],
                       "d": json.dumps({"action": what, "cible": target, "heures": b.get("hours")}, ensure_ascii=False)})
        global _blocks_at
        _blocks_at = 0
        return jsonify({"ok": True})

    @bp.route("/api/security/ack", methods=["POST"])
    def security_ack():  # noqa: ANN202
        if not admin():
            return refuse()
        key = str(body().get("key", ""))[:300]
        with engine().begin() as c:
            if body().get("undo"):
                c.execute(text("delete from health.audit_ack where alert_key = :k"), {"k": key})
            else:
                c.execute(text("""insert into health.audit_ack (alert_key, acked_by) values (:k, :me)
                                  on conflict (alert_key) do update set acked_by = excluded.acked_by, acked_at = now()"""),
                          {"k": key, "me": current_user.username})
        return jsonify({"ok": True})

    @bp.route("/api/security/network", methods=["POST"])
    def security_network():  # noqa: ANN202
        if not admin():
            return refuse()
        b = body()
        try:
            cidr = str(ipaddress.ip_network(str(b.get("cidr", "")).strip(), strict=False))
        except ValueError:
            return jsonify({"message": "Réseau invalide : écrivez-le comme 10.254.147.0/24."}), 400
        with engine().begin() as c:
            if b.get("remove"):
                c.execute(text("delete from health.audit_network where cidr = cast(:c as cidr)"), {"c": cidr})
                what = "retirer un réseau connu"
            else:
                label = (str(b.get("label") or "").strip() or "Réseau ajouté")[:120]
                c.execute(text("""insert into health.audit_network (cidr, label, added_by) values (cast(:c as cidr), :l, :me)
                                  on conflict (cidr) do update set label = excluded.label, added_by = excluded.added_by, added_at = now()"""),
                          {"c": cidr, "l": label, "me": current_user.username})
                what = "ajouter un réseau connu"
            c.execute(text("""insert into health.audit_event (user_id, username, kind, method, path, status, ip, ua, detail)
                              values (:uid, :me, 'admin', 'POST', :path, 200, cast(:ip as inet), :ua, cast(:d as jsonb))"""),
                      {"uid": current_user.id, "me": current_user.username, "path": request.path, "ip": request.remote_addr,
                       "ua": request.user_agent.string[:400], "d": json.dumps({"action": what, "cidr": cidr}, ensure_ascii=False)})
        return jsonify({"cidr": cidr})


def _alerts(rows, nets, users, learn_until) -> list[dict]:  # noqa: ANN001,C901
    """What an administrator should look at, over the last 7 days. Each alert has a stable key, so « vu » sticks."""
    roles = {u["username"]: (u.get("roles") or "") for u in users}
    known_users = set(roles)
    out: list[dict] = []

    def sev_for(user: str | None, base: str) -> str:
        r = roles.get(user or "", "")
        if READER_ROLE in r:
            return "crit"                     # a platform reader account: only the gateway should ever use it
        return base

    # 1. a sign-in from an address this account never used before (after the first day of the journal)
    for r in rows("""
        select e.username, host(e.ip) as ip, min(e.at) as at, count(*) as n, (array_agg(e.ua))[1] as ua
          from health.audit_event e
         where e.kind = 'login' and e.at > now() - interval '7 days' and e.ip is not null
           and (cast(:learn as timestamptz) is null or e.at > cast(:learn as timestamptz))
           and not exists (select 1 from health.audit_event p where p.username = e.username and p.ip = e.ip
                            and p.at < e.at - interval '1 minute' and p.at > now() - interval '180 days' and p.kind <> 'login_failed')
         group by 1, 2""", learn=learn_until):
        out.append({"key": f"new_ip:{r['username']}:{r['ip']}", "kind": sev_for(r["username"], "serious"), "type": "new_ip",
                    "at": r["at"], "user": r["username"], "ip": r["ip"], "network": _network(r["ip"], nets),
                    "browser": browser(r["ua"]), "suggest": _slash24(r["ip"]),
                    "title": f"{r['username']} s’est connecté depuis une adresse jamais vue pour ce compte",
                    "sub": f"{r['ip']} · {_network(r['ip'], nets) or 'réseau inconnu'} · {browser(r['ua'])}"})
    # 2. any activity from outside the known networks
    for r in rows("""
        select host(ip) as ip, string_agg(distinct coalesce(username, '(sans compte)'), ', ') as users, count(*) as n,
               min(at) as first_at, max(at) as at, count(*) filter (where kind = 'login') as logins,
               count(*) filter (where kind = 'login_failed') as failed, (array_agg(ua order by at desc))[1] as ua
          from health.audit_event where at > now() - interval '7 days' and ip is not null
         group by ip"""):
        if _network(r["ip"], nets):
            continue
        out.append({"key": f"net:{r['ip']}", "kind": "serious", "type": "unknown_net", "at": r["at"], "ip": r["ip"],
                    "suggest": _slash24(r["ip"]), "browser": browser(r["ua"]),
                    "title": f"Adresse hors des réseaux connus : {r['ip']}",
                    "sub": f"{r['users']} · {r['n']} requêtes, {r['logins']} connexion(s), {r['failed']} échec(s) · {browser(r['ua'])}"})
    # 3. failed sign-ins: 3 or more for one name within 15 minutes, or a name that is no account
    for r in rows("""
        select coalesce(detail->>'username', username, '') as name, host(ip) as ip,
               date_trunc('hour', at) as hour, count(*) as n, min(at) as first_at, max(at) as at
          from health.audit_event where kind = 'login_failed' and at > now() - interval '7 days'
         group by 1, 2, 3"""):
        name = r["name"] or "(vide)"
        unknown = r["name"] not in known_users
        if r["n"] < 3 and not unknown:
            continue
        out.append({"key": f"fail:{name}:{r['ip']}:{r['hour']}", "type": "failed", "at": r["at"], "ip": r["ip"],
                    "user": None if unknown else name, "suggest": _slash24(r["ip"]) if r["ip"] else None,
                    "kind": "crit" if unknown or r["n"] >= 10 or READER_ROLE in roles.get(name, "") else "serious",
                    "title": (f"Tentative avec un compte qui n’existe pas : « {name} »" if unknown
                              else f"{r['n']} échecs de connexion pour {name}"),
                    "sub": f"depuis {r['ip'] or '?'} · {r['n']} essai(s) dans l’heure"})
    # 4. one session seen from two networks: the cookie may have been copied
    for r in rows("""
        select sid, username, array(select host(x) from unnest(ips) x) as ips, last_seen as at, ua
          from health.audit_session where last_seen > now() - interval '7 days' and cardinality(ips) > 1"""):
        nets24 = {_slash24(i) for i in r["ips"]}
        if len(nets24) < 2:
            continue
        out.append({"key": f"sess_ip:{r['sid']}", "kind": "crit", "type": "session_ip", "at": r["at"], "user": r["username"],
                    "sid": r["sid"], "ip": r["ips"][-1],
                    "title": f"Une même session de {r['username']} utilisée depuis plusieurs réseaux",
                    "sub": f"{', '.join(r['ips'])} · le cookie de session a pu être copié ; fermez-la si ce n’est pas un changement de réseau connu"})
    # 5. many refusals for one account in one hour
    for r in rows("""
        select username, date_trunc('hour', at) as hour, count(*) as n, max(at) as at, host((array_agg(ip order by at desc))[1]) as ip
          from health.audit_event where kind = 'denied' and at > now() - interval '7 days' and username is not null
         group by 1, 2 having count(*) >= 20"""):
        out.append({"key": f"denied:{r['username']}:{r['hour']}", "kind": sev_for(r["username"], "warn"), "type": "denied",
                    "at": r["at"], "user": r["username"], "ip": r["ip"],
                    "title": f"{r['n']} accès refusés pour {r['username']} en une heure",
                    "sub": "Le compte demande des pages ou des données que ses droits ne permettent pas."})
    # 6. many exports or SQL Lab queries by one account in one day
    for r in rows("""
        select username, date_trunc('day', at at time zone 'Africa/Casablanca') as day,
               count(*) filter (where kind = 'export' or detail->>'format' in ('csv', 'xlsx')) as exports,
               count(*) filter (where kind = 'sql') as sqls, max(at) as at
          from health.audit_event where at > now() - interval '7 days' and username is not null
         group by 1, 2"""):
        if r["exports"] >= 20:
            out.append({"key": f"exports:{r['username']}:{r['day']}", "kind": sev_for(r["username"], "warn"), "type": "exports",
                        "at": r["at"], "user": r["username"], "title": f"{r['exports']} exports de données par {r['username']} en une journée",
                        "sub": "CSV, Excel ou exports d’objets : vérifier que c’est un usage prévu."})
        if r["sqls"] >= 100:
            out.append({"key": f"sql:{r['username']}:{r['day']}", "kind": "warn", "type": "sql", "at": r["at"], "user": r["username"],
                        "title": f"{r['sqls']} requêtes SQL Lab par {r['username']} en une journée",
                        "sub": "SQL Lab interroge les sources directement (Oracle compris, hors du créneau de 07:00)."})
    # 7. sign-ins out of hours (22:00–06:00, Moroccan time) by named accounts
    for r in rows("""
        select username, host(ip) as ip, at, ua from health.audit_event
         where kind = 'login' and at > now() - interval '7 days'
           and (extract(hour from at at time zone 'Africa/Casablanca') >= 22
                or extract(hour from at at time zone 'Africa/Casablanca') < 6)"""):
        if r["username"] in EXEMPT_ACCOUNTS:
            continue
        out.append({"key": f"night:{r['username']}:{r['at']}", "kind": "warn", "type": "night", "at": r["at"], "user": r["username"],
                    "ip": r["ip"], "title": f"Connexion de {r['username']} en pleine nuit", "sub": f"{r['ip']} · {browser(r['ua'])}"})
    # 8. requests refused by a block
    for r in rows("""
        select host(ip) as ip, coalesce(username, detail->>'username') as who, count(*) as n, max(at) as at
          from health.audit_event where kind = 'blocked' and at > now() - interval '7 days' group by 1, 2"""):
        out.append({"key": f"blocked:{r['ip']}:{r['who']}", "kind": "serious", "type": "blocked", "at": r["at"], "ip": r["ip"],
                    "user": r["who"], "title": f"{r['n']} requête(s) refusée(s) par un blocage", "sub": f"{r['ip']} · {r['who'] or 'sans compte'}"})
    # 9. rights and database connections changed
    for r in rows("""
        select id, at, area, object_kind, object_name, action, changed_by from health.audit_change
         where at > now() - interval '7 days' and (area = 'rights' or object_kind = 'database')"""):
        name = r["object_name"] or ""
        sensitive = r["area"] == "rights" and ("Admin" in name or READER_ROLE in name
                                                or any(p in name for p in ("access", "sqllab", "guest", "désactivé", "actif")))
        out.append({"key": f"change:{r['id']}", "kind": "crit" if sensitive or r["object_kind"] == "database" else "warn",
                    "type": "change", "at": r["at"], "user": r["changed_by"], "change_id": r["id"],
                    "title": ("Droits modifiés : " if r["area"] == "rights" else "Connexion à une base modifiée : ") + name,
                    "sub": f"{r['action']}{' par ' + r['changed_by'] if r['changed_by'] else ''}"})
    order = {"crit": 0, "serious": 1, "warn": 2, "none": 3}
    out.sort(key=lambda a: (order[a["kind"]], -(_ts(a.get("at")))))
    return out


def _ts(v) -> float:  # noqa: ANN001
    import datetime as dt
    try:
        return dt.datetime.fromisoformat(str(v)).timestamp()
    except ValueError:
        return 0.0
