"""SharpSight: what the two pages check beyond usage. Read by sharpsight_health.py (/api/state) and security_audit.py
(/api/security); the background part runs every 10 minutes from the journal's writer thread (one worker at a time).

Santé de la plateforme
  · rules: the platform's own rules that broke something before (reader role without data access, every Oracle
    connection on the expected database, the map dashboards' hidden helper charts, refresher and sync alive, the
    request journal writing);
  · services (Postgres, Redis, nginx, the refresher's heartbeat) and sources (a TCP connection to each database's
    host and port: no SQL, so no Oracle session is ever opened by this check);
  · the Redis cache (memory against its limit, evictions, hits), the night's Oracle pass, backups, growth, and the
    server errors (HTTP 5xx) the journal saw.
Sécurité et connexions
  · rights: every role → permission and user → role link, compared with the previous look; a difference is a change
    line (added / removed), with the administration request seen in the journal just before it;
  · objects: connections, datasets, dashboards and charts, versioned when Superset says they changed (changed_on), so a
    change shows before → after field by field (a connection's password is kept as a fingerprint only);
  · account hygiene and the security settings (posture), and IP / account blocks.
"""
from __future__ import annotations

import datetime as dt
import decimal
import glob
import hashlib
import json
import logging
import os
import re
import socket
import ssl
import time
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

ORACLE_EXPECT = os.environ.get("SHARPSIGHT_ORACLE_EXPECT", "10.99.177.70:1523/refbo")
MAP_DASHBOARDS = [int(x) for x in os.environ.get("SHARPSIGHT_MAP_DASHBOARDS", "313,378,408,421,422,426").split(",") if x]
SERVICE_ACCOUNTS = set(os.environ.get("SHARPSIGHT_SERVICE_ACCOUNTS",
                                      "devkit-refresh,cloud-export,sharpsight-reader,sharpsight-prod-reader").split(","))
READER_ROLE = "sharpsight_reader"
UNSAFE_PERMS = ("all_database_access", "all_datasource_access", "all_query_access", "database_access",
                "catalog_access", "schema_access", "datasource_access", "can_sqllab", "can_execute_sql_query",
                "can_grant_guest_token", "can_set_embedded")
UNSAFE_ROLES = ("Admin", "Alpha", "sql_lab")
PERIOD_S = 600

DDL = """
create table if not exists health.source_check (
  at timestamptz not null default now(), db_id int not null, name text, backend text, host text, port int,
  ok boolean not null, ms int, error text);
create index if not exists source_check_at on health.source_check (at);
create table if not exists health.redis_sample (
  at timestamptz primary key default now(), used bigint, maxmemory bigint, evicted bigint, hits bigint, misses bigint,
  keys bigint, uptime_s bigint);
create table if not exists health.rights_state (item text primary key, kind text not null, since timestamptz not null default now());
create table if not exists health.audit_change (
  id bigserial primary key, at timestamptz not null default now(), area text not null, object_kind text,
  object_id int, object_name text, action text not null, before jsonb, after jsonb, changed_by text, hint text);
create index if not exists audit_change_at on health.audit_change (at);
create table if not exists health.object_version (
  kind text not null, id int not null, at timestamptz not null default now(), changed_on timestamp, changed_by text,
  content jsonb not null, primary key (kind, id, at));
create table if not exists health.audit_block (
  target text primary key, reason text, until timestamptz, by_whom text, at timestamptz not null default now());
-- the journals are append-only: rows leave only through the retention purge, which says so for its own transaction
create or replace function health.append_only() returns trigger language plpgsql as $$
begin
  if coalesce(current_setting('sharpsight.purge', true), '') = 'on' then return old; end if;
  raise exception 'health.% est en ajout seul : on ne modifie ni ne supprime une ligne du journal', tg_table_name;
end $$;
drop trigger if exists append_only on health.audit_event;
create trigger append_only before update or delete on health.audit_event for each row execute function health.append_only();
drop trigger if exists append_only on health.audit_change;
create trigger append_only before update or delete on health.audit_change for each row execute function health.append_only();
"""


def _plain(v):  # noqa: ANN001
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if v is not None and not isinstance(v, (int, float, str, bool, dict)):
        return str(v)
    return v


def rows(conn, sql: str, **p) -> list[dict]:  # noqa: ANN001
    from sqlalchemy import text
    return [{k: _plain(v) for k, v in r._mapping.items()} for r in conn.execute(text(sql), p)]


def ensure_schema(conn) -> None:  # noqa: ANN001
    from sqlalchemy import text
    conn.execute(text(DDL))


# ═════ background, every 10 minutes ═════
def periodic(app, engine) -> None:  # noqa: ANN001
    from sqlalchemy import text
    with engine.begin() as c:
        if not c.execute(text("select pg_try_advisory_xact_lock(724013)")).scalar():
            return
        last = c.execute(text("select at from health.sync_state where part = 'checks'")).scalar()
        if last and (dt.datetime.now(dt.timezone.utc) - last).total_seconds() < PERIOD_S - 30:
            return
        c.execute(text("""insert into health.sync_state (part, at, info) values ('checks', now(), 'running')
                          on conflict (part) do update set at = now(), info = 'running'"""))
    done = []
    for name, job in (("sources", _sources), ("redis", _redis_sample), ("rights", _rights), ("objects", _objects),
                      ("blocks", _auto_block)):
        t0 = time.time()
        try:
            with engine.begin() as c:
                job(app, c)
            done.append(f"{name} {time.time() - t0:.1f}s")
        except Exception:  # noqa: BLE001
            log.exception("sharpsight checks: %s", name)
            done.append(f"{name} ÉCHEC")
    with engine.begin() as c:
        c.execute(text("update health.sync_state set info = :i where part = 'checks'"), {"i": ", ".join(done)})
        c.execute(text("delete from health.source_check where at < now() - interval '30 days'"))
        c.execute(text("delete from health.redis_sample where at < now() - interval '30 days'"))


def _sources(app, c) -> None:  # noqa: ANN001
    from sqlalchemy import text
    from superset.extensions import db
    from superset.models.core import Database
    for d in db.session.query(Database).all():
        try:
            u = d.url_object
            host, port = u.host, u.port
        except Exception:  # noqa: BLE001
            continue
        if not host:
            continue
        port = port or {"oracle": 1521, "postgresql": 5432, "mssql": 1433, "mysql": 3306, "trino": 8080,
                        "hive": 10000, "clickhouse": 8123}.get(d.backend, 0)
        if not port:
            continue
        t0, ok, err = time.time(), True, None
        try:
            socket.create_connection((host, int(port)), timeout=3).close()
        except OSError as e:
            ok, err = False, str(e)[:300]
        c.execute(text("""insert into health.source_check (db_id, name, backend, host, port, ok, ms, error)
                          values (:i, :n, :b, :h, :p, :ok, :ms, :e)"""),
                  {"i": d.id, "n": d.database_name, "b": d.backend, "h": host, "p": int(port), "ok": ok,
                   "ms": int((time.time() - t0) * 1000), "e": err})
    db.session.rollback()


def _redis():
    import redis
    return redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"], decode_responses=True, socket_timeout=3)


def _redis_sample(app, c) -> None:  # noqa: ANN001
    from sqlalchemy import text
    r = _redis()
    info = r.info()
    keys = sum(v.get("keys", 0) for k, v in info.items() if re.match(r"db\d+$", k) and isinstance(v, dict))
    c.execute(text("""insert into health.redis_sample (used, maxmemory, evicted, hits, misses, keys, uptime_s)
                      values (:u, :m, :e, :h, :mi, :k, :up)"""),
              {"u": info.get("used_memory"), "m": info.get("maxmemory"), "e": info.get("evicted_keys"),
               "h": info.get("keyspace_hits"), "mi": info.get("keyspace_misses"), "k": keys, "up": info.get("uptime_in_seconds")})


def _rights(app, c) -> None:  # noqa: ANN001
    """Every role → permission and user → role link, compared with the previous look."""
    from sqlalchemy import text
    now = {r["item"]: r["kind"] for r in rows(c, """
        select 'role:' || r.name || ' → ' || p.name || ' sur ' || v.name as item, 'permission' as kind
          from ab_permission_view_role pvr join ab_role r on r.id = pvr.role_id
          join ab_permission_view pv on pv.id = pvr.permission_view_id
          join ab_permission p on p.id = pv.permission_id join ab_view_menu v on v.id = pv.view_menu_id
        union all
        select 'user:' || u.username || ' → rôle ' || r.name, 'role' from ab_user_role ur
          join ab_user u on u.id = ur.user_id join ab_role r on r.id = ur.role_id
        union all
        select 'account:' || u.username || ' → ' || case when u.active then 'actif' else 'désactivé' end, 'account' from ab_user u""")}
    before = {r["item"]: r["kind"] for r in rows(c, "select item, kind from health.rights_state")}
    if not before:                                   # first look: the baseline, no change lines
        for item, kind in now.items():
            c.execute(text("insert into health.rights_state (item, kind) values (:i, :k)"), {"i": item, "k": kind})
        return
    added, removed = set(now) - set(before), set(before) - set(now)
    if not added and not removed:
        return
    hint = _admin_hint(c, ("/roles", "/users", "/api/v1/security", "/list_users", "/rolemodelview", "/usermodelview",
                           "/permissions", "/roles/"))
    for item in sorted(added):
        c.execute(text("insert into health.rights_state (item, kind) values (:i, :k)"), {"i": item, "k": now[item]})
        c.execute(text("""insert into health.audit_change (area, object_kind, object_name, action, after, changed_by, hint)
                          values ('rights', :k, :n, 'ajouté', cast(:a as jsonb), :by, :h)"""),
                  {"k": now[item], "n": item, "a": json.dumps({"lien": item}, ensure_ascii=False), "by": hint[0], "h": hint[1]})
    for item in sorted(removed):
        c.execute(text("delete from health.rights_state where item = :i"), {"i": item})
        c.execute(text("""insert into health.audit_change (area, object_kind, object_name, action, before, changed_by, hint)
                          values ('rights', :k, :n, 'retiré', cast(:b as jsonb), :by, :h)"""),
                  {"k": before[item], "n": item, "b": json.dumps({"lien": item}, ensure_ascii=False), "by": hint[0], "h": hint[1]})


def _admin_hint(c, prefixes) -> tuple[str | None, str | None]:  # noqa: ANN001
    """The administration requests of the last 10 minutes: who most probably made the change."""
    hits = rows(c, """select username, method, path, at from health.audit_event
                       where at > now() - interval '11 minutes' and kind in ('write', 'admin')
                       order by at desc limit 200""")
    hits = [h for h in hits if any(p in (h["path"] or "") for p in prefixes)]
    if not hits:
        return None, "aucune requête d’administration vue dans Superset juste avant (changement fait hors de l’interface ?)"
    who = sorted({h["username"] for h in hits if h["username"]})
    return ", ".join(who) or None, "; ".join(f"{h['method']} {h['path']}" for h in hits[:4])


def _fp(v) -> str | None:  # noqa: ANN001
    return hashlib.sha256(str(v).encode()).hexdigest()[:12] if v else None


def _snapshot(kind: str, o) -> dict:  # noqa: ANN001,C901
    if kind == "database":
        try:
            u = o.url_object
            uri = f"{u.drivername}://{u.username or ''}@{u.host or ''}:{u.port or ''}/{u.database or ''}" + (
                ("?" + "&".join(f"{k}={v}" for k, v in sorted(u.query.items()))) if u.query else "")
        except Exception:  # noqa: BLE001
            uri = "?"
        pw = None
        try:
            pw = _fp(o.password)
        except Exception:  # noqa: BLE001
            pass
        return {"nom": o.database_name, "connexion": uri, "mot de passe (empreinte)": pw, "extra": o.extra,
                "exposée dans SQL Lab": getattr(o, "expose_in_sqllab", None), "DML permis": getattr(o, "allow_dml", None),
                "CSV permis": getattr(o, "allow_file_upload", None), "délai du cache": o.cache_timeout,
                "requêtes asynchrones": getattr(o, "allow_run_async", None)}
    if kind == "dataset":
        return {"table": o.table_name, "schéma": o.schema, "connexion": o.database_id, "SQL": o.sql,
                "délai du cache": o.cache_timeout, "filtre": getattr(o, "filter_select_enabled", None),
                "propriétaires": sorted(x.username for x in (o.owners or []))}
    if kind == "dashboard":
        return {"titre": o.dashboard_title, "slug": o.slug, "publié": o.published,
                "disposition (empreinte)": _fp(o.position_json), "taille de la disposition": len(o.position_json or ""),
                "css (empreinte)": _fp(o.css), "métadonnées": o.json_metadata,
                "graphiques": sorted(s.id for s in (o.slices or [])), "propriétaires": sorted(x.username for x in (o.owners or [])),
                "rôles": sorted(r.name for r in (getattr(o, "roles", None) or []))}
    if kind == "chart":
        params = o.params or ""
        return {"nom": o.slice_name, "type": o.viz_type, "dataset": o.datasource_id,
                "paramètres": params if len(params) <= 20000 else None, "paramètres (empreinte)": _fp(params),
                "délai du cache": o.cache_timeout, "propriétaires": sorted(x.username for x in (o.owners or []))}
    return {}


def _objects(app, c) -> None:  # noqa: ANN001,C901
    """A new version of each connection / dataset / dashboard / chart Superset marked as changed since the last look;
    the first look keeps a version of everything (the baseline)."""
    from sqlalchemy import text
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice
    since = c.execute(text("select max(changed_on) from health.object_version")).scalar()
    first = since is None
    for kind, model, name_of in (("database", Database, lambda o: o.database_name), ("dataset", SqlaTable, lambda o: o.table_name),
                                 ("dashboard", Dashboard, lambda o: o.dashboard_title), ("chart", Slice, lambda o: o.slice_name)):
        q = db.session.query(model)
        if not first:
            q = q.filter(model.changed_on > since - dt.timedelta(minutes=1))
        for o in q.all():
            try:
                snap = json.loads(json.dumps(_snapshot(kind, o), ensure_ascii=False, default=str))
            except Exception:  # noqa: BLE001 — one odd object must not stop the others
                log.exception("sharpsight checks: %s %s not versioned", kind, o.id)
                continue
            prev = c.execute(text("""select content from health.object_version where kind = :k and id = :i
                                     order by at desc limit 1"""), {"k": kind, "i": o.id}).scalar()
            if prev == snap:
                continue
            by = getattr(getattr(o, "changed_by", None), "username", None)
            c.execute(text("""insert into health.object_version (kind, id, changed_on, changed_by, content)
                              values (:k, :i, :co, :by, cast(:c as jsonb))"""),
                      {"k": kind, "i": o.id, "co": o.changed_on, "by": by, "c": json.dumps(snap, ensure_ascii=False, default=str)})
            if first:
                continue
            diff_b, diff_a = {}, {}
            for key in sorted(set(snap) | set(prev or {})):
                if (prev or {}).get(key) != snap.get(key):
                    diff_b[key], diff_a[key] = (prev or {}).get(key), snap.get(key)
            c.execute(text("""insert into health.audit_change (area, object_kind, object_id, object_name, action, before, after, changed_by)
                              values ('objects', :k, :i, :n, :a, cast(:b as jsonb), cast(:af as jsonb), :by)"""),
                      {"k": kind, "i": o.id, "n": (name_of(o) or "")[:300], "a": "créé" if prev is None else "modifié",
                       "b": json.dumps(diff_b, ensure_ascii=False, default=str) if prev is not None else None,
                       "af": json.dumps(diff_a, ensure_ascii=False, default=str), "by": by})
        # deletions: what had a version and is no longer there
        if not first:
            ids = {r[0] for r in db.session.query(model.id).all()}
            for r in rows(c, """select distinct on (id) id, content from health.object_version where kind = :k
                                order by id, at desc""", k=kind):
                if r["id"] in ids or (r["content"] or {}).get("_supprimé"):
                    continue
                c.execute(text("""insert into health.object_version (kind, id, content) values (:k, :i, cast(:c as jsonb))"""),
                          {"k": kind, "i": r["id"], "c": json.dumps({"_supprimé": True})})
                nm = (r["content"] or {}).get("nom") or (r["content"] or {}).get("titre") or (r["content"] or {}).get("table")
                hint = _admin_hint(c, ("/api/v1/", "/superset/", "/tablemodelview", "/databaseview"))
                c.execute(text("""insert into health.audit_change (area, object_kind, object_id, object_name, action, before, changed_by, hint)
                                  values ('objects', :k, :i, :n, 'supprimé', cast(:b as jsonb), :by, :h)"""),
                          {"k": kind, "i": r["id"], "n": nm, "b": json.dumps(r["content"], ensure_ascii=False), "by": hint[0], "h": hint[1]})
    db.session.rollback()


def _auto_block(app, c) -> None:  # noqa: ANN001
    """An address outside the known networks with 10 failed sign-ins in 15 minutes is refused for an hour. Known
    networks and the SharpSight reader accounts are never blocked automatically."""
    from sqlalchemy import text
    import ipaddress
    nets = [ipaddress.ip_network(r["cidr"], strict=False) for r in rows(c, "select cidr::text as cidr from health.audit_network")]
    for r in rows(c, """select host(ip) as ip, count(*) as n from health.audit_event
                        where kind = 'login_failed' and at > now() - interval '15 minutes' and ip is not null
                        group by ip having count(*) >= 10"""):
        a = ipaddress.ip_address(r["ip"])
        if any(a in n for n in nets):
            continue
        c.execute(text("""insert into health.audit_block (target, reason, until, by_whom)
                          values (:t, :r, now() + interval '1 hour', 'automatique')
                          on conflict (target) do update set until = greatest(health.audit_block.until, excluded.until),
                                                            reason = excluded.reason"""),
                  {"t": "ip:" + r["ip"], "r": f"{r['n']} échecs de connexion en 15 minutes"})


# ═════ read by the health page ═════
def _state(kind: str, ok: bool, warn: bool = False) -> str:
    return "good" if ok else ("warn" if warn else "crit")


def health_extras(app, conn) -> dict:  # noqa: ANN001,C901
    out: dict = {}
    checks = []

    def check(key, label, state, detail, fix=None, link=None):  # noqa: ANN001
        checks.append({"key": key, "label": label, "state": state, "detail": detail, "fix": fix, "link": link})

    # 1. the reader role
    bad = rows(conn, """
        select distinct u.username, coalesce(p.name, '') as perm, r.name as role
          from ab_user u join ab_user_role ur on ur.user_id = u.id join ab_role r on r.id = ur.role_id
          left join ab_permission_view_role pvr on pvr.role_id = r.id
          left join ab_permission_view pv on pv.id = pvr.permission_view_id
          left join ab_permission p on p.id = pv.permission_id
         where u.id in (select ur2.user_id from ab_user_role ur2 join ab_role r2 on r2.id = ur2.role_id where r2.name = :rr)
           and (p.name = any(:perms) or r.name = any(:roles))""", rr=READER_ROLE, perms=list(UNSAFE_PERMS), roles=list(UNSAFE_ROLES))
    if bad:
        what = sorted({f"{b['role']}/{b['perm'] or 'rôle'}" for b in bad})
        check("reader", "Comptes de lecture SharpSight sans accès aux données", "crit",
              f"{len(bad)} droit(s) interdit(s) : {', '.join(what[:4])}{'…' if len(what) > 4 else ''}. La plateforme ferme alors toutes les applications de .119 (503 remote_reader_unsafe).",
              "Retirer ces droits du rôle sharpsight_reader (Paramètres ▸ Lister les rôles).", "/roles/list/")
    else:
        check("reader", "Comptes de lecture SharpSight sans accès aux données", "good",
              "Aucun droit d’accès aux données, aucun rôle Admin/Alpha/sql_lab : la plateforme accepte la connexion.")
    # 2. Oracle connections
    try:
        from superset.extensions import db
        from superset.models.core import Database
        exp_host, rest = ORACLE_EXPECT.split(":", 1)
        exp_port, exp_service = rest.split("/", 1)
        off = []
        oracle = 0
        for d in db.session.query(Database).all():
            if d.backend != "oracle":
                continue
            oracle += 1
            u = d.url_object
            service = (u.query.get("service_name") or u.database or "")
            if (u.host, str(u.port), service.lower()) != (exp_host, exp_port, exp_service.lower()):
                off.append(f"#{d.id} {d.database_name} → {u.host}:{u.port}/{service}")
        db.session.rollback()
        check("oracle", "Connexions Oracle sur la base attendue", "crit" if off else "good",
              (f"{len(off)} sur {oracle} pointe(nt) ailleurs que {ORACLE_EXPECT} : {'; '.join(off)}" if off
               else f"Les {oracle} connexions Oracle pointent sur {ORACLE_EXPECT}."),
              "Vérifier la connexion dans Paramètres ▸ Connexions aux bases de données." if off else None, "/databaseview/list/")
    except Exception as e:  # noqa: BLE001
        check("oracle", "Connexions Oracle sur la base attendue", "warn", f"Contrôle impossible : {e}")
    # 2b. every Oracle query stops at 15 minutes (owner, 2026-12-09; superset_config.py, DEVKIT_ORACLE_TIMEOUT)
    try:
        lim = int(app.config.get("ORACLE_TIMEOUT_S") or 0)
        on = bool(app.config.get("ORACLE_TIMEOUT_ON"))
        stopped = []
        try:
            r = _redis()
            stopped = [json.loads(x) for x in r.zrangebyscore("devkit_oracle_timeout:stopped", time.time() - 86400, "+inf")]
        except Exception:  # noqa: BLE001
            pass
        if on and lim > 0:
            last = ""
            if stopped:
                t = dt.datetime.fromtimestamp(stopped[-1]["at"], ZoneInfo("Africa/Casablanca")).strftime("%H:%M")
                last = f" Dernière à {t} : {stopped[-1].get('sql', '')[:120]}…"
            check("oracle_timeout", f"Durée maximale d’une requête Oracle : {lim // 60} min", "warn" if stopped else "good",
                  (f"Chaque requête Oracle est arrêtée par le pilote après {lim // 60} min (call_timeout), sur les trois Superset. "
                   + (f"{len(stopped)} requête(s) arrêtée(s) sur 24 h : leurs graphiques affichent une erreur et gardent l’ancienne donnée en cache.{last}"
                      if stopped else "Aucune requête arrêtée sur 24 h.")),
                  ("Une vue Oracle trop lente pour 15 min : demander au DBA Oracle une vue plus étroite ou un résumé calculé côté Oracle." if stopped else None))
        else:
            check("oracle_timeout", "Durée maximale d’une requête Oracle", "crit",
                  "Aucune limite : une requête Oracle peut tenir un fil Superset et une session Oracle jusqu’à 2 h.",
                  "Remettre DEVKIT_ORACLE_TIMEOUT=900 dans .env et recréer superset-devkit, superset-data, superset-refresh-api.")
    except Exception as e:  # noqa: BLE001
        check("oracle_timeout", "Durée maximale d’une requête Oracle", "warn", f"Contrôle impossible : {e}")
    # 3. map dashboards' helpers
    miss = rows(conn, """
        select ds.dashboard_id, d.dashboard_title as title, s.id as slice_id
          from dashboard_slices ds join slices s on s.id = ds.slice_id join dashboards d on d.id = ds.dashboard_id
         where ds.dashboard_id = any(:ids) and s.slice_name like '⚙ Source de carte%'
           and coalesce(d.position_json, '') !~ ('"chartId": ?' || s.id::text || '[^0-9]')""", ids=MAP_DASHBOARDS)
    helpers = rows(conn, """select count(*) as n from dashboard_slices ds join slices s on s.id = ds.slice_id
                            where ds.dashboard_id = any(:ids) and s.slice_name like '⚙ Source de carte%'""", ids=MAP_DASHBOARDS)[0]["n"]
    if miss:
        dashes = sorted({f"{m['dashboard_id']} {m['title']}" for m in miss})
        check("maps", "Cartes : graphiques sources cachés en place", "crit",
              f"{len(miss)} graphique(s) source absent(s) de la disposition sur : {'; '.join(dashes)}. Le tableau de bord a été enregistré et la rangée cachée a disparu : les cartes s’affichent vides via SharpSight.",
              "Relancer tools/migrate/map-sources-shim.py (ou map-sources-via-charts.py pour 378) avec APPLY=1.")
    else:
        check("maps", "Cartes : graphiques sources cachés en place", "good",
              f"{helpers} graphiques sources sur les {len(MAP_DASHBOARDS)} tableaux de bord à cartes, tous dans leur rangée cachée.")
    # 4. refresher alive
    hb = None
    try:
        hb = int(_redis().get("devkit_refresh:heartbeat") or 0)
    except Exception:  # noqa: BLE001
        pass
    age = time.time() - hb if hb else None
    HB_MAX = 7500  # as the container's own healthcheck (A7, 2026-12-10): one request may take up to 2 h
    check("refresher", "Rafraîchissement automatique actif", "good" if age is not None and age < HB_MAX else "crit",
          f"Dernier signe de vie il y a {int(age // 60)} min." if age is not None else "Aucun signe de vie dans Redis.",
          None if age is not None and age < HB_MAX else "docker compose ps devkit-refresh ; docker compose logs --tail 50 devkit-refresh")
    # 5. history continuous (the health-sync cron)
    gaps = rows(conn, """select count(*) as n from (select at - lag(at) over (order by at) as gap from health.server_sample
                         where at > now() - interval '24 hours') x where gap > interval '25 minutes'""")[0]["n"]
    check("sync", "Relevés du serveur toutes les 10 minutes", "good" if not gaps else "warn",
          "Historique continu sur 24 h." if not gaps else f"{gaps} trou(s) de plus de 25 min sur 24 h : les relevés ne se font que quand quelqu’un ouvre la page.",
          None if not gaps else "Ajouter la tâche cron de health-sync sur .119 (toutes les 10 minutes).")
    # 5b. Postgres deadlocks (health-sync.py keeps the counter and when it last went up). 14 from 9 to 12 Dec 2026, all
    # the same one: the sync's TRUNCATE against the page's read, the page answered 500. Red for 24 h after a new one.
    dl = rows(conn, "select info from health.sync_state where part = 'pg_deadlocks'")
    if dl and dl[0]["info"]:
        n, _, last = dl[0]["info"].partition("|")
        hours = None
        if last:
            hours = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last)).total_seconds() / 3600
        recent = hours is not None and hours < 24
        check("deadlocks", "Base Superset sans blocage mutuel (deadlock)", "crit" if recent else "good",
              (f"Postgres a annulé une requête pour blocage mutuel il y a {hours:.0f} h ({n} depuis le dernier redémarrage de la base). "
               "La requête annulée répond 500 à son auteur (page, graphique ou rafraîchissement)." if recent else
               f"Aucun nouveau blocage mutuel{f' depuis {hours / 24:.0f} j' if hours is not None else ''} "
               f"({n} au compteur de Postgres, tous antérieurs)."),
              ("docker compose logs devkit-db | grep -A8 'deadlock detected' : les deux requêtes en cause y sont nommées. "
               "Une écriture qui prend un verrou exclusif (vidage de table, instantané rafraîchi sans CONCURRENTLY, verrou explicite, DDL) sur une table "
               "que la page lit en est la cause habituelle." if recent else None))
    else:
        check("deadlocks", "Base Superset sans blocage mutuel (deadlock)", "warn",
              "Compteur pas encore relevé : health-sync.py (version du 2026-12-12) ne tourne pas encore.")
    # 6. the request journal
    jl = rows(conn, "select extract(epoch from now() - max(at)) as s from health.audit_event")[0]["s"]
    check("journal", "Journal des connexions et des requêtes", "good" if jl is not None and jl < 1800 else "warn",
          f"Dernière ligne il y a {int(jl // 60)} min." if jl is not None else "Aucune ligne encore.", None, "/sharpsight/sante/securite/")
    # 7. backups
    b = rows(conn, "select at, info from health.sync_state where part = 'backup'")
    files = sorted(glob.glob(os.environ.get("SHARPSIGHT_BACKUP_GLOB", "/app/superset_home/backups/*.dump")), key=os.path.getmtime)
    last_at, last_info = None, None
    if b:
        last_at, last_info = b[0]["at"], b[0]["info"]
    elif files:
        last_at = dt.datetime.fromtimestamp(os.path.getmtime(files[-1]), dt.timezone.utc).isoformat()
        last_info = f"{os.path.basename(files[-1])}, {os.path.getsize(files[-1]) / 1e9:.2f} Go"
    if last_at:
        hours = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last_at)).total_seconds() / 3600
        check("backup", "Sauvegarde de la base Superset", "good" if hours < 30 else "crit",
              f"Dernière sauvegarde il y a {hours:.0f} h ({last_info}).", None if hours < 30 else "La sauvegarde de nuit ne tourne plus : vérifier la tâche cron.")
    else:
        check("backup", "Sauvegarde de la base Superset", "crit",
              "Aucune sauvegarde trouvée. Une perte du disque ou de la base efface tous les tableaux de bord, graphiques et connexions.",
              "Installer tools/migrate/health-119/backup-superset-db.sh en tâche cron (chaque nuit).")
    # 8. the copy on .70 (backup-superset-db.sh): the dump is only safe once it is off this server
    b70 = rows(conn, "select at, info from health.sync_state where part = 'backup_70'")
    if not b70:
        check("backup70", "Copie de la sauvegarde sur .70 (D:\\BACKUPS\\Superset)", "crit",
              "Aucune copie enregistrée sur .70 : une sauvegarde gardée sur le même serveur disparaît avec lui.",
              "Installer backup-superset-db.sh en tâche cron et le fichier d’identifiants du partage (~/.backup-70.cred).")
    else:
        hours70 = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(b70[0]["at"])).total_seconds() / 3600
        failed = (b70[0]["info"] or "").startswith("ÉCHEC")
        check("backup70", "Copie de la sauvegarde sur .70 (D:\\BACKUPS\\Superset)",
              "crit" if failed or hours70 > 30 else "good",
              f"{b70[0]['info']} (il y a {hours70:.0f} h).",
              ("Vérifier le partage, le compte et le port 445 depuis .119 ; le détail est dans ~/backup-superset-db.log."
               if failed or hours70 > 30 else None))
    out["checks"] = checks
    out["checks_at"] = rows(conn, "select at, info from health.sync_state where part = 'checks'")

    # services
    svc = [{"name": "Base Superset (Postgres)", "ok": True, "detail": "répond"}]
    try:
        t0 = time.time()
        _redis().ping()
        svc.append({"name": "Cache (Redis)", "ok": True, "detail": f"répond en {int((time.time() - t0) * 1000)} ms"})
    except Exception as e:  # noqa: BLE001
        svc.append({"name": "Cache (Redis)", "ok": False, "detail": str(e)[:200]})
    try:
        t0 = time.time()
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with socket.create_connection(("devkit-proxy", 8443), timeout=3) as s_, ctx.wrap_socket(s_) as tls:
            tls.sendall(b"GET /health HTTP/1.1\r\nHost: devkit-proxy\r\nConnection: close\r\n\r\n")
            head = tls.recv(64).decode(errors="replace")
        svc.append({"name": "Entrée HTTPS (nginx, 8443)", "ok": " 200 " in head, "detail": f"{head.splitlines()[0] if head else '?'} en {int((time.time() - t0) * 1000)} ms"})
    except Exception as e:  # noqa: BLE001
        svc.append({"name": "Entrée HTTPS (nginx, 8443)", "ok": False, "detail": str(e)[:200]})
    # the Superset that serves only the refresher (2026-12-08), so its long Oracle queries never hold people's threads
    try:
        t0 = time.time()
        with socket.create_connection(("superset-refresh-api", 8088), timeout=3) as s_:
            s_.sendall(b"GET /health HTTP/1.1\r\nHost: superset-refresh-api\r\nConnection: close\r\n\r\n")
            head = s_.recv(64).decode(errors="replace")
        svc.append({"name": "Superset du rafraîchissement (superset-refresh-api)", "ok": " 200 " in head,
                    "detail": f"{head.splitlines()[0] if head else '?'} en {int((time.time() - t0) * 1000)} ms"})
    except Exception as e:  # noqa: BLE001
        svc.append({"name": "Superset du rafraîchissement (superset-refresh-api)", "ok": False, "detail": str(e)[:200]})
    # the Superset that answers the charts' data (2026-12-09), so long Oracle queries never hold the pages' threads
    try:
        t0 = time.time()
        with socket.create_connection(("superset-data", 8088), timeout=3) as s_:
            s_.sendall(b"GET /health HTTP/1.1\r\nHost: superset-data\r\nConnection: close\r\n\r\n")
            head = s_.recv(64).decode(errors="replace")
        svc.append({"name": "Superset des données de graphiques (superset-data)", "ok": " 200 " in head,
                    "detail": f"{head.splitlines()[0] if head else '?'} en {int((time.time() - t0) * 1000)} ms"})
    except Exception as e:  # noqa: BLE001
        svc.append({"name": "Superset des données de graphiques (superset-data)", "ok": False, "detail": str(e)[:200]})
    svc.append({"name": "Rafraîchissement (devkit-refresh)", "ok": age is not None and age < HB_MAX,
                "detail": f"signe de vie il y a {int(age // 60)} min" if age is not None else "aucun signe de vie"})
    out["services"] = svc

    # sources: last check per connection, and its availability over 24 h
    out["sources"] = rows(conn, """
        with last as (select distinct on (db_id) * from health.source_check order by db_id, at desc)
        select l.db_id, l.name, l.backend, l.host, l.port, l.ok, l.ms, l.error, l.at,
               (select round(100.0 * count(*) filter (where ok) / nullif(count(*), 0), 1) from health.source_check x
                 where x.db_id = l.db_id and x.at > now() - interval '24 hours') as up_24h,
               (select count(*) from tables t where t.database_id = l.db_id) as datasets
          from last l order by l.ok, l.backend, l.name""")

    # Redis
    rs = rows(conn, "select * from health.redis_sample where at > now() - interval '7 days' order by at")
    red = {"samples": rs}
    try:
        info = _redis().info()
        red["now"] = {"used": info.get("used_memory"), "max": info.get("maxmemory"), "evicted": info.get("evicted_keys"),
                      "hits": info.get("keyspace_hits"), "misses": info.get("keyspace_misses"),
                      "policy": info.get("maxmemory_policy"), "uptime_s": info.get("uptime_in_seconds")}
    except Exception as e:  # noqa: BLE001
        red["error"] = str(e)[:200]
    if len(rs) >= 2:
        a, z = rs[0], rs[-1]
        red["evicted_7d"] = max(0, (z["evicted"] or 0) - (a["evicted"] or 0)) if (z["uptime_s"] or 0) > (a["uptime_s"] or 0) else z["evicted"]
        dh, dm = (z["hits"] or 0) - (a["hits"] or 0), (z["misses"] or 0) - (a["misses"] or 0)
        red["hit_pct_7d"] = round(100 * dh / (dh + dm), 1) if dh + dm > 0 else None
    out["redis"] = red

    # the night's Oracle pass, from the refresher's own state
    out["night"] = rows(conn, """
        with t as (select (date_trunc('day', now() at time zone 'Africa/Casablanca') + interval '30 minutes')
                          at time zone 'Africa/Casablanca' as start0),
             s as (select case when now() >= start0 then start0 else start0 - interval '1 day' end as start from t)
        select (select start from s) as start,
               count(*) as requests,
               count(*) filter (where read_at >= (select start from s)) as read,
               count(*) filter (where failed_at >= (select start from s) and (read_at is null or read_at < failed_at)) as failed,
               count(*) filter (where (read_at is null or read_at < (select start from s))
                                  and (failed_at is null or failed_at < (select start from s))) as not_yet,
               min(read_at) filter (where read_at >= (select start from s)) as first_read,
               max(greatest(read_at, failed_at)) filter (where greatest(read_at, failed_at) >= (select start from s)) as last_read
          from health.refresh_request where daily""")[0]

    # growth: 30 days of the database, its log table and the disk
    g = rows(conn, """
        with a as (select * from health.server_sample where at > now() - interval '30 days' order by at limit 1),
             z as (select * from health.server_sample order by at desc limit 1)
        select extract(epoch from z.at - a.at) / 86400 as days, a.pg_size as pg0, z.pg_size as pg1, a.logs_size as logs0,
               z.logs_size as logs1, a.disk_avail as free0, z.disk_avail as free1, z.disk_total as disk
          from a, z""")
    gr = g[0] if g else {}
    if gr and (gr.get("days") or 0) > 0.5:
        d = gr["days"]
        gr["pg_per_day"] = (gr["pg1"] - gr["pg0"]) / d
        gr["logs_per_day"] = (gr["logs1"] - gr["logs0"]) / d
        used_per_day = (gr["free0"] - gr["free1"]) / d
        gr["disk_per_day"] = used_per_day
        gr["days_to_full"] = (gr["free1"] / used_per_day) if used_per_day > 0 else None
    gr["logs_rows"] = rows(conn, "select reltuples::bigint as n from pg_class where oid = 'public.logs'::regclass")[0]["n"]
    gr["logs_oldest"] = rows(conn, "select min(dttm) as t from logs")[0]["t"]
    out["growth"] = gr

    # server errors the journal saw
    out["errors_5xx"] = rows(conn, """
        select regexp_replace(path, '/[0-9]+(/|$)', '/…\\1', 'g') as path, count(*) as n, max(at) as last_at,
               count(distinct username) as users, max(status) as status
          from health.audit_event where kind = 'error' and at > now() - interval '7 days'
         group by 1 order by 2 desc limit 50""")
    return out


# ═════ read by the security page ═════
def security_extras(app, conn) -> dict:  # noqa: ANN001,C901
    out: dict = {}
    out["changes"] = rows(conn, """select id, at, area, object_kind, object_id, object_name, action, before, after, changed_by, hint
                                     from health.audit_change order by id desc limit 400""")
    out["changes_baseline"] = rows(conn, """select (select min(since) from health.rights_state) as rights,
                                                   (select min(at) from health.object_version) as objects,
                                                   (select count(*) from health.object_version) as versions""")[0]
    # account hygiene
    users = rows(conn, """
        select u.id, u.username, u.active, u.last_login, u.created_on, u.fail_login_count, u.login_count,
               coalesce((select string_agg(r.name, ', ' order by r.name) from ab_user_role ur join ab_role r on r.id = ur.role_id
                          where ur.user_id = u.id), '') as roles
          from ab_user u order by u.username""")
    now = dt.datetime.utcnow()
    hyg = []
    admins = [u for u in users if u["active"] and "Admin" in u["roles"].split(", ")]
    humans = [u for u in users if u["username"] not in SERVICE_ACCOUNTS]
    hyg.append({"key": "admins", "state": "crit" if len(admins) > max(3, len(users) // 3) else "good",
                "label": f"{len(admins)} comptes Admin sur {len([u for u in users if u['active']])} actifs",
                "detail": "Un Admin voit et modifie tout : connexions, mots de passe des bases, droits. Gardez 2 ou 3 Admins nommés ; donnez aux autres un rôle sur mesure (Alpha, Gamma + accès aux tableaux de bord).",
                "who": [u["username"] for u in admins]})
    svc_admin = [u["username"] for u in admins if u["username"] in SERVICE_ACCOUNTS]
    hyg.append({"key": "svc", "state": "serious" if svc_admin else "good",
                "label": f"{len(svc_admin)} compte(s) de service avec le rôle Admin",
                "detail": "Un compte de service ne se connecte qu’avec un mot de passe partagé ou stocké sur un serveur. Admin en fait la cible la plus intéressante.",
                "who": svc_admin})
    stale = [u["username"] for u in humans if u["active"] and u["last_login"] and
             (now - dt.datetime.fromisoformat(u["last_login"])).days > 60]
    hyg.append({"key": "stale", "state": "warn" if stale else "good", "label": f"{len(stale)} compte(s) actif(s) sans connexion depuis 60 jours",
                "detail": "À désactiver s’ils ne servent plus : un compte oublié garde son mot de passe et ses droits.", "who": stale})
    never = [u["username"] for u in humans if u["active"] and not u["last_login"]]
    hyg.append({"key": "never", "state": "warn" if never else "good", "label": f"{len(never)} compte(s) jamais connecté(s)",
                "detail": "Créés mais jamais utilisés : mot de passe initial peut-être encore valable.", "who": never})
    fails = [f"{u['username']} ({u['fail_login_count']})" for u in users if (u["fail_login_count"] or 0) > 0]
    hyg.append({"key": "fails", "state": "warn" if fails else "good", "label": f"{len(fails)} compte(s) avec des échecs de mot de passe au compteur",
                "detail": "Le compteur de Superset (il ne se remet à zéro qu’à une connexion réussie).", "who": fails})
    out["hygiene"] = hyg

    # posture
    cfg = app.config
    post = []

    def p(label, state, value, why):  # noqa: ANN001
        post.append({"label": label, "state": state, "value": value, "why": why})
    auth = {0: "OID", 1: "base de données (mot de passe)", 2: "LDAP", 3: "REMOTE_USER", 4: "OAuth"}.get(cfg.get("AUTH_TYPE"), str(cfg.get("AUTH_TYPE")))
    p("Méthode de connexion", "warn" if cfg.get("AUTH_TYPE") == 1 else "good", auth,
      "Mot de passe seul, sans second facteur ni annuaire : un mot de passe volé suffit. LDAP/AD ou OAuth (Azure AD) ajouterait la politique de l’entreprise.")
    p("Inscription libre", "crit" if cfg.get("AUTH_USER_REGISTRATION") else "good", "ouverte" if cfg.get("AUTH_USER_REGISTRATION") else "fermée",
      "Fermée : seul un Admin crée des comptes.")
    life = cfg.get("PERMANENT_SESSION_LIFETIME")
    idle_h = float(os.environ.get("SHARPSIGHT_IDLE_HOURS", "12"))
    p("Durée d’une session", "good" if idle_h else "warn",
      f"{life} au plus ; déconnexion après {idle_h:g} h sans activité" if idle_h else str(life),
      "Superset garde le cookie 31 jours ; le journal déconnecte un compte nominatif inactif depuis ce délai (les comptes de service et de lecture SharpSight sont exemptés).")
    p("Cookie de session « Secure »", "warn" if not cfg.get("SESSION_COOKIE_SECURE") else "good",
      "non" if not cfg.get("SESSION_COOKIE_SECURE") else "oui",
      "Laissé à non exprès : le rafraîchissement automatique se connecte en HTTP dans le réseau Docker. L’entrée publique n’accepte que HTTPS (8443), donc le cookie ne passe en clair que sur le serveur lui-même.")
    p("Protection CSRF", "good" if cfg.get("WTF_CSRF_ENABLED", True) else "crit", "active" if cfg.get("WTF_CSRF_ENABLED", True) else "désactivée",
      "Empêche un autre site de faire agir un utilisateur connecté.")
    p("En-têtes de sécurité (CSP, Talisman)", "warn" if not cfg.get("TALISMAN_ENABLED") else "good",
      "absents" if not cfg.get("TALISMAN_ENABLED") else "actifs",
      "Sans politique de contenu, un script injecté dans un graphique HTML peut s’exécuter. Superset l’écrit dans ses journaux à chaque démarrage.")
    p("Nettoyage du HTML des graphiques", "warn" if not cfg.get("HTML_SANITIZATION", True) else "good",
      "désactivé" if not cfg.get("HTML_SANITIZATION", True) else "actif",
      "Désactivé exprès : les cartes sont des applications HTML dans un graphique. Conséquence : quiconque peut modifier un graphique peut y mettre du code qui s’exécute chez les lecteurs. D’où l’importance de limiter les Admins.")
    p("Proxy de confiance", "good" if cfg.get("ENABLE_PROXY_FIX") else "warn", "oui (nginx)" if cfg.get("ENABLE_PROXY_FIX") else "non",
      "Permet au journal d’enregistrer l’adresse réelle du navigateur.")
    try:
        pem = ssl.get_server_certificate(("devkit-proxy", 8443), timeout=3)
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(pem.encode())
        end = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=dt.timezone.utc)
        days = (end - dt.datetime.now(dt.timezone.utc)).days
        selfsigned = cert.issuer == cert.subject
        p("Certificat HTTPS", "crit" if days < 15 else "warn" if (days < 45 or selfsigned) else "good",
          f"expire le {end:%d/%m/%Y} (dans {days} j){' · auto-signé' if selfsigned else ''}",
          "Auto-signé : les navigateurs affichent un avertissement et les utilisateurs apprennent à l’ignorer. Un certificat de l’autorité interne de l’entreprise le supprime.")
    except Exception as e:  # noqa: BLE001
        p("Certificat HTTPS", "warn", "illisible", str(e)[:200])
    dml = rows(conn, "select database_name from dbs where allow_dml")
    p("Connexions qui permettent d’écrire (DML)", "warn" if dml else "good", ", ".join(d["database_name"] for d in dml) or "aucune",
      "SQL Lab peut y lancer INSERT/UPDATE/DELETE.")
    sqllab = rows(conn, "select count(*) as n from dbs where expose_in_sqllab")[0]["n"]
    p("Connexions visibles dans SQL Lab", "warn" if sqllab else "good", str(sqllab),
      "Chaque connexion visible permet à un Admin ou à un rôle sql_lab d’écrire n’importe quelle requête sur la source (Oracle compris, hors du créneau de 07:00).")
    pub = rows(conn, """select count(*) as n from ab_permission_view_role pvr join ab_role r on r.id = pvr.role_id
                        where r.name = :r""", r=cfg.get("AUTH_ROLE_PUBLIC", "Public"))[0]["n"]
    p("Rôle Public (sans connexion)", "crit" if pub else "good", f"{pub} droit(s)", "Ce que voit quelqu’un qui n’est pas connecté.")
    p("Accès hors de Superset", "warn", "non journalisé",
      "SSH sur le serveur, docker exec, connexion directe à Postgres : ce journal ne les voit pas. Le journal système du serveur (auth.log) et celui de Docker en gardent la trace.")
    p("Identité derrière la plateforme SharpSight", "warn", "compte de lecture partagé",
      "Toutes les personnes passant par SharpSight apparaissent sous sharpsight-reader, avec l’adresse de la passerelle. Il faudrait que la passerelle transmette l’utilisateur (signé) pour les distinguer.")
    p("Journal protégé", "good", "ajout seul",
      "Les lignes du journal et des modifications ne peuvent être ni modifiées ni supprimées, sauf par la purge de rétention.")
    out["posture"] = post
    out["blocks"] = rows(conn, "select target, reason, until, by_whom, at from health.audit_block where until is null or until > now() order by at desc")
    return out
