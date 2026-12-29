"""The routes, and who may reach them.

Two audiences, enforced separately:

  READING  — any signed-in person may open the Atelier and run a published view. They never choose a
             relation, a schema or a source; they choose among what was published.
  PUBLISHING — only someone who may already administer Superset's database connections. Publishing a view
             is an exposure decision, so it needs the same standing as creating the connection it reads.

Nothing here trusts a client string. See compiler.py for why that is structural rather than careful.
"""

from __future__ import annotations

import base64
import datetime as dt
import decimal
import json
import logging
import math
import re
import time

from sqlalchemy import text

from . import access, cache, calc, compose, exporters, files, params, sources, store
from .compiler import (
    HARD_MAX_ROWS,
    HARD_TIMEOUT_MS,
    Refused,
    IMPORTED_MAX_SQL,
    check_definition,
    hoist_tsql,
    is_imported,
    compile_query,
    compile_totals,
    compile_values,
    relation_of,
)

log = logging.getLogger("sharpsight.atelier")
kept = cache.Cache()


#: What the database said → what the person reading the screen needs to know. A client cannot act on
#: "see the log", and an administrator cannot act on a message the client never reported.
UNREACHABLE = "La base de données ne répond pas : elle est arrêtée ou injoignable depuis ce serveur."

#: A source that does not answer holds a worker until its connection attempt gives up, and a report asks
#: it once per table: a single outage slowed every page for everybody (2026-12-26, the reports list went
#: from 2 s to 8 s). So a failure to connect is remembered for a moment and the next tables are told at once.
DOWN_FOR = 20

#: Opening a report may take as long as its query needs, up to 15 minutes; building a table keeps the short HARD_TIMEOUT_MS.
READ_WITHIN_MS = 900_000

#: A whole report is exported within the web server's own limit (300 s here), three tables at a time.
#: What is not back by then is named in the file as missing.
EXPORT_WITHIN, EXPORT_AT_ONCE = 240, 3
NO_DRIVER = "Le pilote de cette base n’est pas installé sur ce serveur."
#: Reasons that say something about this machine, not about the query: a definition edited away from its
#: database is still worth keeping, and is checked for real where the database answers.
WAITS = "Cette requête attend les paramètres d’un rapport : elle se vérifie en ouvrant ce rapport."
OFFLINE = (UNREACHABLE, NO_DRIVER, WAITS)
_down: dict[int, float] = {}

_DB_REASONS = (
    ("dpy-6005", UNREACHABLE),
    ("dpy-6001", UNREACHABLE),
    ("unable to connect: adaptive server", UNREACHABLE),
    ("could not translate host name", UNREACHABLE),
    ("name or service not known", UNREACHABLE),
    ("can't load plugin", NO_DRIVER),
    ("no module named", NO_DRIVER),
    ("permission denied", "Ces données ne sont pas accessibles : la connexion n’a pas le droit de les lire. "
                          "Contactez votre administrateur."),
    ("does not exist", "Ces données n’existent plus dans la source. Contactez votre administrateur."),
    ("undefined table", "Ces données n’existent plus dans la source. Contactez votre administrateur."),
    ("undefined column", "Une colonne n’existe plus dans la source. "
                         "Contactez votre administrateur."),
    ("timeout", "La requête a pris trop de temps. Ajoutez un filtre ou retirez des colonnes."),
    ("canceling statement", "La requête a pris trop de temps. Ajoutez un filtre ou retirez des colonnes."),
    ("could not connect", UNREACHABLE),
    ("connection refused", UNREACHABLE),
    ("authentication failed", "La source refuse les identifiants enregistrés pour cette connexion."),
)


def explain(exc: Exception) -> str:
    text_of = str(exc).lower()
    for needle, reason in _DB_REASONS:
        if needle in text_of:
            return reason
    return "La requête a échoué. Réessayez, puis contactez votre administrateur si le problème persiste."


_PLAIN = {type(None), str, int, float, bool, decimal.Decimal, dt.date, dt.datetime, dt.time, bytes}
_JAVA = {"BigDecimal": decimal.Decimal, "BigInteger": int, "Byte": int, "Short": int, "Integer": int, "Long": int,
         "Float": float, "Double": float}


def _python(value):
    """A value of the source as Python has it. The CEM's driver is Java: it hands its decimals over as
    `java.math.BigDecimal`, which neither a page nor a workbook can write (seen on .119, 2026-12-28)."""
    if type(value) in _PLAIN or not type(value).__module__.startswith(("java", "jpype")):
        return value
    kind = type(value).__name__.rsplit(".", 1)[-1]
    if kind == "Boolean":
        return str(value).lower() == "true"
    text = str(value)
    if kind in _JAVA:
        try:
            return _JAVA[kind](text)
        except (ArithmeticError, ValueError):
            return None                   # NaN and the like
    if kind in ("Timestamp", "Date"):
        try:
            when = dt.datetime.fromisoformat(text[:19])
            return when.date() if kind == "Date" else when
        except ValueError:
            pass
    return text


def _jsonable(value):
    if isinstance(value, decimal.Decimal):
        value = float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None                       # NaN is not JSON: one of them would lose the whole answer
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()[:19]
    if isinstance(value, (bytes, bytearray)):
        return "<binaire>"
    return value


def _native(value):
    """A value as a workbook takes it: dates stay dates, numbers numbers, the rest text."""
    if isinstance(value, (dt.date, dt.datetime, str, bool, int)) or value is None:
        return value
    value = _jsonable(value)
    return value if isinstance(value, (int, float, str)) or value is None else str(value)


def install(app) -> None:  # noqa: ANN001
    from flask import Blueprint, current_app, g, jsonify, redirect, render_template, request, send_file
    from flask_login import current_user
    from superset.extensions import appbuilder

    bp = Blueprint("atelier", __name__, url_prefix="/sharpsight/atelier")

    # ── who is who ────────────────────────────────────────────────────────────────────────────────────
    def signed_in() -> bool:
        try:
            return bool(current_user and current_user.is_authenticated)
        except Exception:  # noqa: BLE001
            return False

    def may_publish() -> bool:
        """Whoever may administer a database connection may decide what it exposes. Anyone else may not,
        including a perfectly legitimate analyst — publishing is not an analysis act."""
        if not signed_in():
            return False
        try:
            sm = appbuilder.sm
            if any(r.name == "Admin" for r in getattr(current_user, "roles", [])):
                return True
            return bool(sm.can_access("can_write", "Database"))
        except Exception:  # noqa: BLE001 — if we cannot establish it, the answer is no
            return False

    def may_read() -> bool:
        """Whether this person may use the Atelier at all.

        Granting the menu entry and then letting anybody signed in call the API would make
        SHARPSIGHT_ATELIER_ROLES a setting about a link: every Superset user could read every published
        view by typing the URL. The menu grant IS the permission, so we ask the same question the menu
        asks. An administrator passes by way of `may_publish`, whose own menu entry is a different one.
        """
        if not signed_in():
            return False
        return may_publish() or _invited() or bool(_granted_views())

    def _invited() -> bool:
        """A reader of the Atelier at large: what is open to clients is open to them. Somebody who comes in only through
        a report opened to their role is not: that report's data, and nothing else."""
        def ask():
            try:
                return bool(appbuilder.sm.has_access("menu_access", "Atelier de rapports"))
            except Exception:  # noqa: BLE001 — if we cannot establish it, the answer is no
                return False
        return _once("_atelier_invited", ask)

    def may_define() -> bool:
        """Whether this person may define views and release reports — the analytics team.

        Deliberately NOT `may_publish()`. That one answers « may you administer a Superset connection »,
        and it also governs all eighteen connections, everybody's reports and whether the compiled SQL
        comes back in an answer. An analyst needs none of that; they need the « Vues publiées » page.
        """
        if not signed_in():
            return False
        if may_publish():
            return True
        try:
            return bool(appbuilder.sm.has_access("menu_access", "Vues publiées"))
        except Exception:  # noqa: BLE001
            return False

    def may_release() -> bool:
        """Whether this person may hand a view to the client audience, or share somebody else's report.
        An administrator only: releasing data to every client is not an analyst's call to make."""
        return may_publish()

    def _may_use_database(database_id) -> bool:
        """Whether this person may define a view on that connection.

        An administrator may use any. Everybody else gets what Superset itself granted them, asked of
        Superset rather than inferred here — otherwise « analyst » would quietly mean « every connection
        on this server », including the metadata database and the one holding the bootstrap superuser.
        """
        if may_publish():
            return True
        try:
            database = sources.get_database(int(database_id))
            if database is None:
                return False
            return bool(appbuilder.sm.can_access_database(database))
        except Exception:  # noqa: BLE001
            return False

    # ── roles: what was decided report by report, and line by line (access.py) ──
    def _once(key: str, work):
        """Worked out once per request."""
        if key not in g:
            setattr(g, key, work())
        return getattr(g, key)

    def _roles() -> frozenset:
        def ask():
            try:
                found = appbuilder.sm.get_user_roles()          # the roles of the person's groups included
            except Exception:  # noqa: BLE001
                found = getattr(current_user, "roles", [])
            return frozenset(r.name for r in found or [])
        return _once("_atelier_roles", ask)

    def _granted_views() -> set:
        """The views of the reports opened to one of this person's roles."""
        return _once("_atelier_granted", lambda: {v for rights, views in store.granted() if access.level(rights, _roles())
                                                  for v in views} if signed_in() else set())

    def _opened_views() -> set:
        """The views any role reads through a report: only an administrator changes what they answer."""
        return _once("_atelier_opened", lambda: {v for rights, views in store.granted() if rights for v in views})

    def _view(view_id: str, include_disabled: bool = False) -> dict | None:
        """A view as this person may read it. The routes load theirs here, never from the store: a view whose lines
        are kept apart by role does not compile otherwise."""
        view = store.get_view(view_id, include_disabled)
        return access.seen_by(view, _roles(), may_publish()) if view and view.get("rules") else view

    def _level(report: dict, heads: dict | None = None) -> str | None:
        """What this person may do with a report: « own », « edit », « view », or nothing."""
        if report["owner"] == getattr(current_user, "username", "?") or may_publish():
            return "own"
        if report.get("access") is not None:
            return access.level(report["access"], _roles())
        return "view" if report.get("shared") and may_see_all(report["views"], heads) else None

    def _widens(report: dict | None, state: dict) -> str | None:
        """Whoever changes a report opened to roles would open to them whatever they make it read."""
        if not report or not report.get("access") or may_release():
            return None
        # Views open to clients count too: these roles may not be readers of the Atelier at large.
        more = [v for v in store.views_of_state(state) if v not in report["views"]]
        return ("Ce rapport est ouvert à des rôles. Seul un administrateur peut lui faire lire d’autres données : "
                + ", ".join(more[:3]) + ".") if more else None

    def may_see_view(view, through: bool = True) -> bool:
        """THE one answer to « may this person read this view », asked by every route that touches data.

        Filtering only the list would be theatre: a client who knows a view_id could still run, page
        through and export a team view by calling the API with it. So /views, /run, /values, /export,
        /describe and opening a report all come through here.
        """
        if not view:
            return False
        if may_define():                       # the team sees its own work and the released views
            return True
        if (view.get("audience") or "clients") == "clients" and _invited():
            return True
        # through a report opened to one of their roles. `through=False`: to start a report of their own, no.
        return through and view.get("view_id") in _granted_views()

    def may_see_all(view_ids: list, heads: dict | None = None) -> bool:
        """A report of several tables opens only for somebody who may read every one of them."""
        found = [(heads.get(v) if heads is not None else _view(v)) for v in view_ids]
        return bool(found) and all(v and v.get("enabled") and may_see_view(v, through=False) for v in found)

    def deny(message: str, status: int = 403):
        return jsonify({"error": message}), status

    def refuse_read():
        """The answer for a reader endpoint, or None when the caller may go on."""
        if not signed_in():
            return deny("Authentification requise.", 401)
        if not may_read():
            return deny("L’atelier de rapports n’est pas ouvert à votre profil. "
                        "Demandez l’accès à votre administrateur.", 403)
        return None

    # ── pages ─────────────────────────────────────────────────────────────────────────────────────────
    def spa_context() -> dict:
        """Everything `superset/spa.html` needs to draw ITSELF — the asset bundles, the theme tokens and
        the bootstrap payload its React application reads to render the top bar.

        Without this a page of ours renders as bare HTML with no bar, and the complaint it earns answers
        itself: it feels like leaving Superset, because it has left. `appbuilder` is added because the
        template asks for it and Flask-AppBuilder only puts it in the context of its own views.
        """
        from superset.views.base import get_spa_template_context

        return {**get_spa_template_context("spa", None), "appbuilder": appbuilder}

    @bp.route("/")
    def page_atelier():
        if not signed_in():
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may_read():
            return render_template("sharpsight/atelier_closed.html", **spa_context()), 403
        return render_template("sharpsight/atelier.html", **spa_context(),
                               may_publish=may_publish(), may_define=may_define(),
                               may_release=may_release())

    @bp.route("/config/")
    def page_config():
        if not signed_in():
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may_define():
            return redirect("/sharpsight/atelier/")
        return render_template("sharpsight/atelier_config.html", **spa_context(),
                               may_publish=may_publish(), may_define=may_define(),
                               may_release=may_release())

    @bp.route("/lire/<slug>")
    def page_read(slug: str):
        """A report of several tables, to read. The page is empty until `/api/reports/<slug>` agrees."""
        if not signed_in():
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may_read():
            return render_template("sharpsight/atelier_closed.html", **spa_context()), 403
        return render_template("sharpsight/atelier_lire.html", **spa_context(), slug=slug,
                               may_define=may_define())

    @bp.route("/rapports/")
    def page_reports():
        if not signed_in():
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may_read():
            return render_template("sharpsight/atelier_closed.html", **spa_context()), 403
        return render_template("sharpsight/atelier_rapports.html", **spa_context(),
                               may_publish=may_publish(), may_define=may_define(),
                               may_release=may_release())

    # ── reading: what a client may use ────────────────────────────────────────────────────────────────
    @bp.route("/api/views")
    def api_views():
        stop = refuse_read()
        if stop:
            return stop
        out = []
        kinds = sources.kinds()
        one = _view(request.args["seule"]) if request.args.get("seule") else None
        listed, more = ([one] if one else []) if request.args.get("seule") else store.all_views(), request.args.get("avec")
        if more and all(v["view_id"] != more for v in listed):
            # the query behind an imported table is not in the catalogue; the table being edited needs it
            one = _view(more)
            listed = listed + ([one] if one else [])
        for v in listed:
            if not may_see_view(v, through=bool(request.args.get("seule") or v["view_id"] == more)):
                continue
            out.append({
                "id": v["view_id"], "label": v["label"], "description": v.get("description"),
                "certified": v["certified"], "rows": v.get("row_estimate"),
                # The relation, and with it the schema and the connection, is for whoever defines a view.
                # A client picks « Qualité par région », not rapports.v_qualite_region_jour.
                "relation": f'{v["schema_name"]}.{v["object_name"]}' if may_define() else None,
                "max_rows": v["max_rows"],
                "exportable": v.get("exportable", True),
                "domaine": v.get("domaine"), "thematique": v.get("thematique"),
                "kind": kinds.get(v["database_id"]),
                "audience": v.get("audience") or "clients",
                "columns": [c for c in v["columns"] if not c.get("hidden")],
            })
        return jsonify({"views": out, "hard_max_rows": HARD_MAX_ROWS, "may_publish": may_publish(),
                        "may_define": may_define(), "may_release": may_release()})

    @bp.route("/api/catalogue")
    def api_catalogue():
        """The data a report may start from, as light lines for the picker. The team sees every published query, the
        ones that came from SSRS included; a client sees what is offered to clients."""
        stop = refuse_read()
        if stop:
            return stop
        kinds, names = sources.kinds(), _connection_names() if may_define() else {}
        return jsonify({"views": [{
            "id": v["id"], "label": v["label"], "description": v["description"], "certified": v["certified"], "domaine": v["domaine"],
            "thematique": v["thematique"], "kind": names.get(v["database_id"]) or kinds.get(v["database_id"]), "ssrs": v["ssrs"], "asks": v["asks"],
        } for v in store.offered(may_define()) if may_see_view(v, through=False)]})

    # ── what was already read (see cache.py) ──
    def _how(body: dict, reader: bool | None = None) -> cache.How:
        """`chosen` comes from the page of a report: that person reads. Without it somebody is building a table.
        `fresh` is how many seconds ago they asked for a fresh reading, so that one click reads each query once."""
        who = getattr(current_user, "username", "") or ""
        reader = isinstance(body.get("chosen"), list) if reader is None else reader
        try:
            since = time.time() - min(3600.0, max(0.0, float(body["fresh"]))) if body.get("fresh") is not None else 0
        except (TypeError, ValueError):
            raise Refused("Requête illisible.") from None
        return cache.How(who, since, reader)

    def _read(view, engine, compiled, how: cache.How, keep: int | None = None):
        """`_execute`, unless the answer is already here. Only what a person reads comes this way: the checks made
        when a view is defined always ask the source."""
        def ask():
            if _down.get(view["database_id"], 0) > time.time():
                raise Refused(UNREACHABLE, 503)
            return _execute(engine, compiled, READ_WITHIN_MS if how.reader else HARD_TIMEOUT_MS)
        return kept.read(sources.get_database(view["database_id"]), compiled, how, ask, keep)

    def _open(view):
        """The view's source, as an engine, or a Refused with a reason the client can read."""
        database = sources.get_database(view["database_id"])
        if database is None:
            raise Refused("La connexion de cette vue n’existe plus.", 400)
        return sources.engine_for(database)

    def _cap_time(conn, dialect: str, limit: int = HARD_TIMEOUT_MS) -> bool:
        """Ask the source to give up after `limit` milliseconds. True when it was asked.

        Every tick of a checkbox runs a query, so a client clicking around a slow source would otherwise
        hold a worker until the web timeout. Each engine spells this differently and there is no portable
        form; what we cannot set, we report, so `run_meta` can say the query was not bounded rather than
        let the caller assume it was.
        """
        secs = max(1, limit // 1000)
        try:
            if dialect == "postgresql":
                # LOCAL: it ends with this transaction, so a pooled connection is handed back unchanged.
                conn.execute(text(f"set local statement_timeout = {limit}"))
            elif dialect == "mssql":
                # NOT a query timeout: `set lock_timeout` bounds how long a statement waits for a LOCK,
                # and a slow scan takes none. SQL Server has no server-side statement timeout — the real
                # one lives in the driver's connect arguments — so this is set because a lock wait is
                # worth bounding, and the call still reports the query as unbounded.
                conn.execute(text(f"set lock_timeout {limit}"))
                return False
            elif dialect in ("mysql", "mariadb"):
                conn.execute(text(f"set max_execution_time = {limit}"))
            elif dialect in ("hive", "sparksql", "yacht"):
                conn.execute(text(f"set hive.query.timeout.seconds = {secs}"))
            else:
                # Oracle bounds a query by a resource-manager plan or the driver's call_timeout, not by
                # a session statement; a JDBC bridge takes it from the driver too. Neither is ours to set
                # from here, so neither is claimed.
                return False
        except Exception:  # noqa: BLE001 — a source that refuses the setting still answers the query
            log.warning("atelier: %s refused a query time limit", dialect)
            return False
        return True

    def _read_only(conn, dialect: str) -> None:
        """Ask the server to refuse a write for the rest of this transaction.

        A view an analyst wrote went through Superset's parser, which is a good check and still only a
        parser: `select write_something()` reads, as far as any parser is concerned. PostgreSQL will
        enforce the thing the parser only believes, so we ask it to.
        """
        if dialect == "postgresql":
            try:
                conn.execute(text("set transaction read only"))
            except Exception:  # noqa: BLE001
                log.warning("atelier: postgresql refused a read-only transaction")

    def _fetch_part(how):
        """Run one part of a composition, on a worker thread.

        The parts are fetched side by side, so the wall time is the slower source rather than the sum.
        A thread started by `ThreadPoolExecutor` carries none of Flask's context, and looking a
        connection up needs it, so the app is captured here and pushed inside each worker.
        """
        from flask import current_app
        app_object = current_app._get_current_object()

        def fetch(src: dict, columns: list, filters: list, cap: int) -> dict:
            with app_object.app_context():
                with _open(src) as engine:
                    compiled = compile_query(src, engine, columns, filters, None, cap)
                    names, rows, ms, cut = _read(src, engine, compiled, how)
            return {"names": names, "rows": rows, "ms": ms, "cut": cut}
        return fetch

    def _members_for(view: dict) -> dict:
        """The published views a composed view joins, as this person may see them.

        Read fresh on every run, never trusted from the recipe: a part that was withdrawn, or closed to
        this audience since the composition was saved, has to stop the report rather than keep serving.
        """
        out = {}
        for part in (view.get("compose") or {}).get("parts", []):
            src = _view(part.get("view") or "")
            if not src or not may_see_view(src):
                raise Refused("Une des vues combinées n’est plus publiée, ou ne vous est plus ouverte.", 400)
            out[src["view_id"]] = src
        return out

    def _execute(engine, compiled, limit: int = HARD_TIMEOUT_MS):
        started = time.time()
        with engine.connect() as conn, conn.begin():
            _read_only(conn, engine.dialect.name)
            bounded = _cap_time(conn, engine.dialect.name, limit)
            result = conn.execute(compiled.statement(), compiled.params)
            names = list(result.keys())
            rows = [tuple(map(_python, r)) for r in result.fetchall()]
        ms = int((time.time() - started) * 1000)
        if not bounded:
            log.info("atelier: %s takes no query time limit from us — %d ms", engine.dialect.name, ms)
        return names, rows[:compiled.cap], ms, len(rows) > compiled.cap

    # ── what a report asks its reader (see params.py) ──
    def _params_of(slug) -> list:
        """The questions of the report a table belongs to. Only somebody who may open it gets them."""
        report = store.get_report_any(str(slug)) if slug else None
        return (report["state"].get("params") or []) if report and _readable(report) else []

    def _asker(how):
        """Reads the choices and the defaults that come from a query, under the rules of any other read."""
        known = {}

        def ask(view_id: str, names: list, given) -> list:
            view = _view(view_id)
            if not may_see_view(view) or compose.is_composed(view):
                raise Refused("Les choix de ce paramètre viennent de données qui ne sont plus publiées.")
            try:
                with _open(view) as engine:
                    compiled = compile_query(given.view(view, engine.dialect.name), engine,
                                             [{"name": n, "agg": "none"} for n in names], [],
                                             params.order_of(view.get("definition_sql"), names), 5000)
                    key = (view_id, compiled.sql, repr(compiled.params))
                    if key not in known:
                        known[key] = [[_jsonable(c) for c in r] for r in _read(view, engine, compiled, how)[1]]
            except Refused:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("atelier: parameter query failed on %s: %s", view_id, exc)
                if explain(exc) is UNREACHABLE:
                    _down[view["database_id"]] = time.time() + DOWN_FOR
                raise Refused(explain(exc), 503) from exc
            return known[key]
        return ask

    def _given(body: dict, how) -> params.Given:
        return params.Given(_params_of(body.get("of")), body.get("given"), _asker(how))

    def _look_up(table, given, how=None) -> None:
        """What a table reads in other views, under the same rules as its own: published, allowed, capped.
        Without `how` nothing is sent, the statements are only checked."""
        for other in table.others:
            view = _view(other.view)
            if not may_see_view(view) or compose.is_composed(view):
                raise Refused("Ce tableau lit aussi une vue qui n’est plus publiée.")
            if how is None:
                with sources.engine_for(sources.get_database(view["database_id"])) as engine:
                    compile_query(given.view(view, engine.dialect.name), engine, other.columns, other.filters)
                continue
            with _open(view) as engine:
                compiled = compile_query(given.view(view, engine.dialect.name), engine, other.columns, other.filters)
                _names, rows, _ms, cut = _read(view, engine, compiled, how)
            other.give([[_jsonable(c) for c in r] for r in rows], cut)

    @bp.route("/api/run", methods=["POST"])
    def api_run():
        stop = refuse_read()
        if stop:
            return stop
        body = request.get_json(silent=True) or {}
        view = _view(body.get("view") or "")
        if not may_see_view(view):
            view = None
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)

        columns = body.get("columns") or []
        wants_totals = bool(body.get("totals"))
        try:
            how = _how(body)
            given = _given(body, how)
            table = calc.of(view, given.spec(body))
        except Refused as exc:
            return jsonify({"error": exc.message}), exc.status

        # A COMPOSED VIEW HAS NO SINGLE CONNECTION TO OPEN. Each part is asked its own database, already
        # grouped, and the parts are joined here — see compose.py for why that ordering is the whole trick.
        if compose.is_composed(view):
            try:
                out = compose.run(view, _members_for(view), table.base, table.filters, table.sort,
                                  table.limit, _fetch_part(how))
                rows, totals, cut = table.finish(
                    [[_jsonable(c) for c in r] for r in out["rows"]],
                    [_jsonable(v) for v in compose.totals(view, out["names"], out["rows"], table.base)]
                    if wants_totals else None, out["truncated"])
            except Refused as exc:
                return jsonify({"error": exc.message}), exc.status
            except Exception as exc:  # noqa: BLE001
                log.warning("atelier: composed run failed on %s: %s", view["view_id"], exc)
                return jsonify({"error": explain(exc)}), 500
            who = getattr(current_user, "username", "?")
            log.info("atelier: %s ran composed %s — %d cols, %d rows, %d ms",
                     who, view["view_id"], len(out["names"]), len(rows), out["ms"])
            return jsonify({
                "columns": out["names"] if not table.active else [c["name"] for c in table.shown], "rows": rows,
                "sql": None, "params": None, "grouped": True, "ms": out["ms"],
                "truncated": cut, "cap": int(view["max_rows"]),
                "totals": totals, "paint": table.paint and table.paint.doc(),
                "parts": out["parts"] if may_publish() else None, **how.doc(),
            })

        try:
            with _open(view) as engine:
                view = given.view(view, engine.dialect.name)
                compiled = compile_query(view, engine, table.base, table.filters, table.sort, table.limit)
                names, rows, ms, truncated = _read(view, engine, compiled, how)
                _look_up(table, given, how)

                totals = None
                if wants_totals and not table.tests and not table.tops:
                    # Asked separately, and never fatal: a report is still a report without its total.
                    try:
                        tot = compile_totals(view, engine, table.base, table.filters)
                        if tot is not None:
                            _n, trows, _ms, _cut = _read(view, engine, tot, how)
                            if trows:
                                totals = [None] * len(table.base)
                                for slot, (idx, _name, _agg) in enumerate(tot.measures):
                                    totals[idx] = _jsonable(trows[0][slot])
                    except Exception as exc:  # noqa: BLE001
                        log.warning("atelier: totals failed on %s: %s", view["view_id"], exc)
        except Refused as exc:
            return jsonify({"error": exc.message}), exc.status
        except Exception as exc:  # noqa: BLE001 — never a stack trace in the browser
            log.warning("atelier: run failed on %s: %s", view["view_id"], exc)
            why = explain(exc)
            if why is UNREACHABLE:
                _down[view["database_id"]] = time.time() + DOWN_FOR
                return jsonify({"error": why}), 503
            return jsonify({"error": why}), 500

        try:
            rows, totals, truncated = table.finish([[_jsonable(c) for c in r] for r in rows], totals, truncated)
        except Refused as exc:
            return jsonify({"error": exc.message}), exc.status
        if table.active:
            names = [c["name"] for c in table.shown]
        who = getattr(current_user, "username", "?")
        log.info("atelier: %s ran %s — %d cols, %d rows, %d ms",
                 who, view["view_id"], len(names), len(rows), ms)
        return jsonify({
            "columns": names,
            "rows": rows,
            # The statement names schemas and relations: it is for whoever publishes, not for a client.
            "sql": compiled.sql if may_publish() else None,
            "params": {k: str(v) for k, v in compiled.params.items()} if may_publish() else None,
            "grouped": compiled.grouped, "ms": ms,
            "truncated": truncated, "cap": min(compiled.cap, table.cap) if table.late else compiled.cap,
            "totals": totals, "heads": table.heads or None, "paint": table.paint and table.paint.doc(),
            **how.doc(),
        })

    @bp.route("/api/values", methods=["GET", "POST"])
    def api_values():
        """The values a published column actually holds, for the filter picker.

        Measured trap this closes: the regions in this data carry the OLD administrative names, so a
        filter typed from today's map matches nothing — no error, no rows, no clue why.
        """
        stop = refuse_read()
        if stop:
            return stop
        asked = (request.get_json(silent=True) or {}) if request.method == "POST" else request.args
        view = _view(asked.get("view") or "")
        if not may_see_view(view):
            view = None
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)
        column = asked.get("column") or ""
        how = _how({})
        # A composed column belongs to one of the parts. Ask THAT source for its values: the composition
        # has no connection of its own, and the values of a key are the first part's values.
        if compose.is_composed(view):
            try:
                view, column = compose.owner_of(view, _members_for(view), column)
            except Refused as exc:
                return jsonify({"error": exc.message}), exc.status
        try:
            with _open(view) as engine:
                compiled = compile_values(_given(asked, how).view(view, engine.dialect.name), engine, column, asked.get("q") or None)
                _names, rows, _ms, capped = _read(view, engine, compiled, how, 3600 if asked.get("q") else None)
        except Refused as exc:
            return jsonify({"error": exc.message}), exc.status
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: values failed on %s: %s", view["view_id"], exc)
            return jsonify({"error": explain(exc)}), 500
        return jsonify({"values": [_jsonable(r[0]) for r in rows], "capped": capped})

    @bp.route("/api/export", methods=["POST"])
    def api_export():
        """The same query as `/api/run`, written to a file.

        It goes through `compile_query` as well, so every refusal, the view's own ceiling and the platform
        row cap all apply to the file exactly as they apply to the screen. There is no second path to the
        data, which is the only way to be sure the file cannot hold what the screen may not show.

        The browser posts a form rather than JSON: a form carries Superset's CSRF field, the response is a
        plain attachment, and nothing has to be assembled from a blob under the page's own CSP.
        """
        stop = refuse_read()
        if stop:
            return stop

        shape = (request.form.get("format") or "xlsx").lower()
        if shape not in ("xlsx", "csv"):
            return deny("Format inconnu.", 400)
        try:
            payload = json.loads(request.form.get("state") or "{}")
        except ValueError:
            return deny("Requête illisible.", 400)
        if payload.get("report"):
            return _export_report(str(payload["report"]), payload.get("given"), _how({}, reader=True))

        view = _view(payload.get("view") or "")
        if not may_see_view(view):
            view = None
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)
        if view.get("exportable") is False:
            return deny("L’export n’est pas autorisé pour ces données.", 403)

        columns = payload.get("columns") or []
        who = getattr(current_user, "username", "?")

        try:
            how = _how(payload)
            given = _given(payload, how)
            payload = given.spec(payload)
            table, filters = calc.of(view, payload), payload["filters"]
            if compose.is_composed(view):
                # The file is the screen, so it takes the same path: the same parts, the same caps and
                # the same refusal when one of them is truncated.
                out = compose.run(view, _members_for(view), table.base, table.filters, table.sort,
                                  table.limit, _fetch_part(how))
                rows, ms, truncated = out["rows"], out["ms"], out["truncated"]
                totals = [_jsonable(v) for v in compose.totals(view, out["names"], rows, table.base)]
                cap = int(view["max_rows"])
                # the exporter writes columns in the caller's order; compose.run already returned them
                # that way, so nothing is reshuffled here
            else:
                with _open(view) as engine:
                    view = given.view(view, engine.dialect.name)
                    compiled = compile_query(view, engine, table.base, table.filters, table.sort, table.limit)
                    _names, rows, ms, truncated = _read(view, engine, compiled, how)
                    cap = min(compiled.cap, table.cap) if table.late else compiled.cap
                    totals = None
                    tot = None if table.tests or table.tops else compile_totals(view, engine, table.base, table.filters)
                    if tot is not None:
                        _n, trows, _m, _cut = _read(view, engine, tot, how)
                        if trows:
                            totals = [None] * len(table.base)
                            for slot, (idx, _name, _agg) in enumerate(tot.measures):
                                totals[idx] = _jsonable(trows[0][slot])
                    _look_up(table, given, how)
            values, totals, truncated = table.finish([[_jsonable(c) for c in r] for r in rows], totals, truncated)
        except Refused as exc:
            return deny(exc.message, exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: export failed on %s: %s", view["view_id"], exc)
            return deny(explain(exc), 500)

        build = exporters.to_xlsx if shape == "xlsx" else exporters.to_csv
        buf = build(dict(table.describe(view, values), formulas=table.formulas(), said=given.said(), read_at=how.at), table.shown, values, totals,
                    filters, who, truncated, cap, table.paint)

        stem = re.sub(r"[^\w\-]+", "-", (payload.get("name") or view["view_id"]), flags=re.UNICODE).strip("-")
        name = f"{stem or 'rapport'}-{dt.datetime.now():%Y%m%d-%H%M}.{shape}"
        log.info("atelier: %s exported %s as %s — %d rows%s, %d ms",
                 who, view["view_id"], shape, len(values), " (TRUNCATED)" if truncated else "", ms)
        return send_file(
            buf, as_attachment=True, download_name=name,
            mimetype=("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                      if shape == "xlsx" else "text/csv"),  # Flask appends the charset itself
        )

    def _export_report(slug: str, sent, how):
        """Every table of a report in one workbook, a sheet each. Each goes through `compile_query` and the
        same access rules as on screen; tables that ask the same question share one answer."""
        from concurrent.futures import ThreadPoolExecutor, wait

        report = store.get_report_any(slug)
        if not report or not _readable(report):
            return deny("Rapport introuvable.", 404)
        blocks = report["state"].get("blocks")
        if blocks is None:
            blocks = [dict(report["state"], title=report["name"])]
        names, tables, asked = {d["id"]: d["name"] for d in sources.list_databases()}, [], {}
        app_object = current_app._get_current_object()
        try:
            given = params.Given(report["state"].get("params"), sent, _asker(how), choices=True)
            given.need()
        except Refused as exc:
            return deny(exc.message, exc.status)

        def fetch(view, table):
            own = how.part()
            with app_object.app_context():
                try:
                    with _open(view) as engine:
                        compiled = compile_query(given.view(view, engine.dialect.name), engine, table.base, table.filters,
                                                 table.sort, table.limit)
                        _names, rows, _ms, cut = _read(view, engine, compiled, own)
                except Refused:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("atelier: export of %s failed on %s: %s", slug, view["view_id"], exc)
                    if explain(exc) is UNREACHABLE:
                        _down[view["database_id"]] = time.time() + DOWN_FOR
                    raise Refused(explain(exc)) from exc
            return [[_native(c) for c in r] for r in rows], cut, own.at

        pool, started = ThreadPoolExecutor(EXPORT_AT_ONCE), time.time()
        try:
            for b in blocks:
                view = _view(b["view"]) if b.get("view") else None
                labels = {c["name"]: c.get("label") for c in (view or {}).get("columns") or []}
                t = {"title": b.get("title") or "Tableau", "pivot": b.get("pivot"), "chart": b.get("chart"), "rows": [], "truncated": False,
                     "columns": [dict(c, label=c.get("label") or labels.get(c["name"])) for c in b.get("columns") or [] if not c.get("hidden")],
                     "source": names.get((view or {}).get("database_id")) if may_define() else None,
                     "notes": (b.get("notes") or []) if may_define() else [], "error": b.get("problem")}
                tables.append(t)
                if t["error"]:
                    continue
                if not may_see_view(view):
                    t["error"] = "Ces données ne sont plus publiées."
                elif view.get("exportable") is False:
                    t["error"] = "L’export n’est pas autorisé pour ces données."
                if t["error"]:
                    continue
                try:
                    t["table"] = table = calc.of(view, given.spec(b))
                except Refused as exc:
                    t["error"] = exc.message
                    continue
                if compose.is_composed(view):
                    try:
                        own = how.part()
                        got = compose.run(view, _members_for(view), table.base, table.filters, table.sort,
                                          table.limit, _fetch_part(own))
                        t["read_at"] = own.at
                        t.update(rows=[[_native(c) for c in r] for r in got["rows"]], truncated=got["truncated"])
                    except Refused as exc:
                        t["error"] = exc.message
                    except Exception as exc:  # noqa: BLE001
                        t["error"] = explain(exc)
                else:
                    key = json.dumps([b["view"], [(c["name"], c.get("agg")) for c in table.base], table.filters,
                                      table.sort, table.limit], default=str)
                    t["job"] = asked[key] = asked.get(key) or pool.submit(fetch, view, table)
            wait(asked.values(), timeout=max(1, EXPORT_WITHIN - (time.time() - started)))
            for t in tables:
                job = t.pop("job", None)
                if job is None:
                    continue
                if not job.done():
                    t["error"] = f"pas de réponse en {EXPORT_WITHIN // 60} minutes."
                    continue
                try:
                    t["rows"], t["truncated"], t["read_at"] = job.result()
                except Refused as exc:
                    t["error"] = exc.message
            for t in tables:
                table = t.pop("table", None)
                if table and not t["error"]:
                    try:
                        own = how.part()
                        _look_up(table, given, own)
                        t["read_at"] = min((x for x in (t.get("read_at"), own.at) if x), default=None)
                        t["rows"], t["totals"], t["truncated"] = table.finish(t["rows"], None, t["truncated"])
                        t["paint"] = table.paint
                        for c in t["columns"]:
                            c["label"] = table.heads.get(c["name"]) or c["label"]
                    except Refused as exc:
                        t["error"] = exc.message
                    except Exception as exc:  # noqa: BLE001
                        t["error"] = explain(exc)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        good = [t for t in tables if not t["error"]]
        if not good:
            return deny("Aucun tableau n’a pu être exporté. " + (tables[0]["error"] if tables else "Ce rapport est vide."), 503)
        who = getattr(current_user, "username", "?")
        buf = exporters.report_to_xlsx(dict(report, said=given.said()), who, tables)
        log.info("atelier: %s exported report %s — %d of %d tables, %d s", who, slug, len(good), len(tables),
                 time.time() - started)
        stem = re.sub(r"[^\w\-]+", "-", report["name"], flags=re.UNICODE).strip("-") or "rapport"
        return send_file(buf, as_attachment=True, download_name=f"{stem}-{dt.datetime.now():%Y%m%d-%H%M}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    # ── saved reports ─────────────────────────────────────────────────────────────────────────────────
    @bp.route("/api/reports", methods=["GET", "POST"])
    def api_reports():
        stop = refuse_read()
        if stop:
            return stop
        who = getattr(current_user, "username", "?")
        if request.method == "GET" and request.args.get("light"):
            heads, kinds, out = store.view_heads(), sources.kinds(), []
            for r in store.report_heads():
                r["mine"], lvl = r["owner"] == who, _level(r, heads)
                if not lvl:
                    continue
                v = heads.get(r["view_id"]) or {}
                live = [x for x in r["views"] if (heads.get(x) or {}).get("enabled")]
                r["may_change"], r["may_own"] = lvl != "view", lvl == "own"
                if not may_release():
                    r.pop("access")
                r["view_label"], r["domaine"], r["thematique"] = v.get("label"), v.get("domaine"), v.get("thematique")
                r["kind"] = " + ".join(sorted({kinds.get(heads[x]["database_id"]) or "?" for x in r["views"] if x in heads}))
                r["published"] = bool(live) or r["multi"]
                r["exportable"] = v.get("exportable", True)
                r.pop("views")
                out.append(r)
            return jsonify({"reports": out, "may_share": may_define(), "may_grant": may_release(),
                            "folders": [x["name"] for x in store.labels()["dossier"]] if may_define() else []})
        if request.method == "GET":
            everyone = request.args.get("scope") == "all" and may_publish()
            views, kinds, out = store.view_heads(), sources.kinds(), []
            for r in store.all_reports(single=True):      # the one-table builder cannot open the others
                lvl = _level(r, views)
                if not lvl or (r["owner"] != who and not everyone and not r["shared"] and r["access"] is None):
                    continue
                v = views.get(r["view_id"]) or {}
                if r["owner"] != who and not may_see_view(v):
                    continue
                r["mine"] = r["owner"] == who
                r["may_change"], r["may_own"] = lvl != "view", lvl == "own"
                if not may_release():
                    r.pop("access")
                r["view_label"] = v.get("label")
                r["domaine"] = v.get("domaine")
                r["thematique"] = v.get("thematique")
                r["kind"] = kinds.get(v.get("database_id"))
                r["published"] = bool(v.get("enabled"))
                r["exportable"] = v.get("exportable", True)
                out.append(r)
            return jsonify({"reports": out, "may_share": may_define()})

        body = request.get_json(silent=True) or {}
        state = body.get("state") or {}
        before = store.get_report_any(body.get("slug")) if body.get("slug") else None
        if before and before["multi"]:
            return deny("Ce rapport contient plusieurs tableaux : l’enregistrer ici effacerait les autres.", 409)
        lvl = _level(before) if before else None
        if before and lvl not in ("own", "edit"):
            return deny("Vous pouvez lire ce rapport, pas le modifier.", 403)
        if _widens(before, state):
            return deny(_widens(before, state), 403)
        view = _view(state.get("view") or "")
        if not may_see_view(view, through=bool(before)):
            view = None
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)

        # Compile before storing. A report that cannot be compiled is a report that will fail silently
        # the day somebody opens it, and a stored column that is no longer published is exactly the kind
        # of thing that outlives the decision to publish it.
        try:
            database = sources.get_database(view["database_id"])
            if database is None:
                return deny("La connexion de cette vue n’existe plus.", 400)
            table = calc.of(view, state)
            with sources.engine_for(database) as engine:
                compile_query(view, engine, table.base, table.filters, table.sort, table.limit)
        except Refused as exc:
            return deny(f"Ce rapport ne peut pas être enregistré : {exc.message}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: report check failed: %s", exc)
            return deny(explain(exc), 500)

        try:
            # An administrator editing somebody else's report keeps that person as the author and
            # signs the change themselves. Everyone else owns what they save.
            existing = before
            owner = existing["owner"] if existing else who
            saved = store.save_report(body.get("slug"), body.get("name") or "Rapport", owner,
                                      view["view_id"], state,
                                      # the builder does not show these two, so it must not erase them
                                      description=body.get("description", (existing or {}).get("description")),
                                      tags=body.get("tags", (existing or {}).get("tags")), by=who)
        except PermissionError as exc:
            return deny(str(exc), 403)
        return jsonify(saved)

    @bp.route("/api/formula", methods=["POST"])
    def api_formula():
        """Whether a formula can be read, said while its author is still looking at it. Asks no database."""
        stop = refuse_read()
        if stop:
            return stop
        body = request.get_json(silent=True) or {}
        view = _view(body.get("view") or "")
        if not may_see_view(view):
            return deny("Ces données ne sont plus publiées.", 400)
        try:
            table = calc.of(view, params.rehearsal(_params_of(body.get("of"))).spec(body))
            if body.get("colours") and table.why:          # said to whoever is writing the rule; a reader only sees it plain
                raise Refused(table.why)
        except Refused as exc:
            return deny(exc.message, exc.status)
        return jsonify({"ok": True})

    @bp.route("/api/reports/<slug>/tables", methods=["POST"])
    def api_report_tables(slug: str):
        """Change one table of a report of several: replace or add it, move it, remove it. The others are
        not sent, so they cannot be lost; and a report somebody else changed meanwhile is refused."""
        stop = refuse_read()
        if stop:
            return stop
        who, report = getattr(current_user, "username", "?"), store.get_report_any(slug)
        if not report or not _readable(report):
            return deny("Rapport introuvable.", 404)
        if _level(report) == "view":
            return deny("Vous pouvez lire ce rapport, pas le modifier.", 403)
        if not report["multi"]:
            return deny("Ce rapport n’a qu’un tableau : ouvrez-le dans l’atelier.", 400)
        body = request.get_json(silent=True) or {}
        if body.get("was") != report["updated_at"]:
            return deny("Ce rapport a été modifié entre-temps. Rechargez la page avant de le changer.", 409)
        blocks, at, action = list(report["state"].get("blocks") or []), body.get("at"), body.get("action")
        if action != "add" and (not isinstance(at, int) or not 0 <= at < len(blocks)):
            return deny("Ce tableau n’existe plus.", 404)
        if action in ("save", "add"):
            state, old = body.get("state") or {}, blocks[at] if action == "save" else {}
            view = _view(state.get("view") or "")
            if not may_see_view(view):
                return deny("Ces données ne sont plus publiées.", 400)
            if action == "add" and len(blocks) >= 200:
                return deny("200 tableaux au maximum dans un rapport.", 400)
            limit = int(state.get("limit") or view["max_rows"])
            try:
                given = params.rehearsal(report["state"].get("params"))
                table = calc.of(view, given.spec(state))
                if not compose.is_composed(view):
                    database = sources.get_database(view["database_id"])
                    if database is None:
                        return deny("La connexion de cette vue n’existe plus.", 400)
                    with sources.engine_for(database) as engine:
                        compile_query(given.view(view, engine.dialect.name), engine, table.base, table.filters, table.sort, table.limit)
                    _look_up(table, given)
            except Refused as exc:
                return deny(f"Ce tableau ne peut pas être enregistré : {exc.message}", exc.status)
            except Exception as exc:  # noqa: BLE001
                log.warning("atelier: table check failed: %s", exc)
                return deny(explain(exc), 500)
            block = store.fit_block(old, state, " ".join(str(body.get("title") or "").split())[:120], view)
            if action == "add":
                blocks.append(block)
                at = len(blocks) - 1
            else:
                blocks[at] = block
            said = f"tableau « {block['title']} » " + ("ajouté" if action == "add" else "modifié")
        elif action == "delete":
            if len(blocks) == 1:
                return deny("C’est le dernier tableau. Supprimez plutôt le rapport.", 400)
            said = f"tableau « {blocks.pop(at)['title']} » retiré"
        elif action == "move":
            to = body.get("to")
            if not isinstance(to, int) or not 0 <= to < len(blocks):
                return deny("Déplacement impossible.", 400)
            blocks.insert(to, blocks.pop(at))
            said = f"tableau « {blocks[to]['title']} » déplacé"
        else:
            return deny("Action inconnue.", 400)
        wider = _widens(report, dict(report["state"], blocks=blocks))
        if wider:
            return deny(wider, 403)
        after = store.change_blocks(slug, blocks, who, report["updated_at"], said)
        if not after:
            return deny("Ce rapport a été modifié entre-temps. Rechargez la page avant de le changer.", 409)
        return jsonify({"ok": True, "at": at, "updated_at": after})

    @bp.route("/api/reports/<slug>/params", methods=["POST"])
    def api_report_params(slug: str):
        """What the report asks, with the choices and the values it starts on. `given` holds what the reader has
        already answered: a default that reads another answer follows it."""
        stop = refuse_read()
        if stop:
            return stop
        report = store.get_report_any(slug)
        if not report or not _readable(report):
            return deny("Rapport introuvable.", 404)
        body = request.get_json(silent=True) or {}
        asks = report["state"].get("params") or []
        try:
            given = params.Given(asks, body.get("given"), _asker(_how(body)), choices=True)
        except Refused as exc:
            return deny(exc.message, exc.status)
        return jsonify({"params": given.asked(), "missing": [p["name"] for p in given.missing if not p.get("hidden")]})

    @bp.route("/api/reports/<slug>", methods=["GET", "DELETE"])
    def api_report(slug: str):
        stop = refuse_read()
        if stop:
            return stop
        who = getattr(current_user, "username", "?")
        if request.method == "DELETE":
            # Deleting stays with the owner (or an administrator), whatever sharing says. GET and DELETE
            # share this route, so widening the lookup for reading would have made every shared report
            # deletable by whoever could open it.
            #
            # And a delete that deleted nothing answers as a refusal, not as `{"ok": false}` with a 200.
            # The page believed the 200 and said « Rapport supprimé » over a report that was still there.
            if may_publish():
                if store.delete_report_any(slug):
                    return jsonify({"ok": True})
                return deny("Rapport introuvable.", 404)
            if store.delete_report(slug, who):
                return jsonify({"ok": True})
            if store.get_report_any(slug):
                return deny("Ce rapport appartient à quelqu’un d’autre.", 403)
            return deny("Rapport introuvable.", 404)

        # One's own, or one the team shared, or — for an administrator — anybody's. A shared report is
        # still gated on its view just below: sharing a report never opens the data behind it.
        report = store.get_report_any(slug)
        lvl = _level(report) if report else None
        if not lvl:
            return deny("Rapport introuvable.", 404)
        report["mine"], report["level"] = report["owner"] == who, lvl
        report["may_change"], report["may_own"] = lvl != "view", lvl == "own"
        if not may_release():
            report.pop("access")
        if lvl == "view" and not may_define():
            report["history"] = []                # who changed what is the team's business

        heads, named = store.view_heads(), _connection_names() if may_define() else {}
        report["reads"] = [{"view_id": x, "label": heads[x]["label"], "audience": heads[x]["audience"],
                            "enabled": heads[x]["enabled"], "connection": named.get(heads[x]["database_id"])}
                           for x in report["views"] if x in heads and may_see_view(heads[x])]
        if report["multi"]:
            kinds = sources.kinds()
            for b in report["state"].get("blocks") or []:
                v = _view(b["view"]) if b.get("view") else None
                if b.get("view") and not may_see_view(v):
                    b["problem"], v = "Ces données ne sont plus publiées.", None
                b["source"] = kinds.get(v["database_id"]) if v else None
                b["exportable"] = bool(v and v.get("exportable", True))
                if v and may_define():
                    b["sql"] = v.get("definition_sql")
                elif not may_define():
                    b.pop("sql", None)
            return jsonify(report)

        # Re-check it against what is published TODAY, and say so plainly rather than failing later.
        # This is the answer to "withdrawing a view silently breaks the reports built on it".
        view = _view(report["view_id"])
        if not may_see_view(view):
            view = None
        report["stale"] = None
        if not view:
            report["stale"] = (f"La vue « {report['view_id']} » n’est plus publiée. "
                               "Ce rapport ne peut plus être ouvert.")
        else:
            published = {c["name"] for c in view.get("columns", []) if not c.get("hidden")}
            missing = [c.get("name") for c in (report["state"].get("columns") or [])
                       if c.get("name") not in published and not calc.worked(c)]
            if missing:
                report["stale"] = ("Ces colonnes ne sont plus publiées : "
                                   + ", ".join(f"« {m} »" for m in missing) + ".")
        return jsonify(report)

    @bp.route("/api/reports/<slug>/shared", methods=["POST"])
    def api_report_shared(slug: str):
        """Share a report with everybody who may read its view, or take it back.

        This is how the analytics team hands its work on: the report is the recipe, the view decides who
        may run it. Sharing therefore opens no data that was not already open — a client who may not see
        the view does not get the report either, which `/api/reports` and this route both check.
        """
        stop = refuse_read()
        if stop:
            return stop
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        who = getattr(current_user, "username", "?")
        report = store.get_report_any(slug)
        if not report:
            return deny("Rapport introuvable.", 404)
        if report["owner"] != who and not may_release():
            return deny("Ce rapport appartient à quelqu’un d’autre.", 403)
        wanted = bool((request.get_json(silent=True) or {}).get("shared"))
        store.set_shared(slug, wanted, None if may_release() else who)
        store.note_history(slug, who, "partagé" if wanted else "retiré du partage")
        log.info("atelier: %s %s report %s", who, "shared" if wanted else "unshared", slug)
        return jsonify({"ok": True, "shared": wanted})

    def _open_menu(names) -> None:
        """A role that was opened a report also sees « Rapports » in the SharpSight menu, or nobody finds it."""
        from . import CATEGORY
        from superset.extensions import db

        for entry in ("Rapports", CATEGORY):
            grant = appbuilder.sm.add_permission_view_menu("menu_access", entry)
            for role in filter(None, (appbuilder.sm.find_role(n) for n in names or [])):
                if grant and grant not in role.permissions:
                    appbuilder.sm.add_permission_role(role, grant)
        db.session.commit()

    @bp.route("/api/access/roles")
    def api_access_roles():
        """Superset's roles, for whoever decides which of them opens what."""
        if not may_release():
            return deny("Réservé aux administrateurs.")
        return jsonify({"roles": sorted((r.name for r in appbuilder.sm.get_all_roles() if r.name not in access.RESERVED),
                                        key=str.lower)})

    def _known_roles(names) -> None:
        missing = sorted(set(names) - {r.name for r in appbuilder.sm.get_all_roles()})
        if missing:
            raise Refused("Rôle inconnu dans Superset : " + ", ".join(missing[:5]) + ".")

    @bp.route("/api/reports/access", methods=["POST"])
    def api_reports_access():
        """Which roles open these reports, and whether they may change them. `add`: beside what is there; `set`: instead;
        `clear`: nothing decided any more, the older sharing rule holds again."""
        if not may_release():
            return deny("Seul un administrateur ouvre un rapport à un rôle : cela ouvre aussi ses données.")
        body, who = request.get_json(silent=True) or {}, getattr(current_user, "username", "?")
        slugs, mode = [str(x) for x in body.get("reports") or []][:2000], body.get("mode") or "set"
        if mode not in ("set", "add", "clear") or not slugs:
            return deny("Requête illisible.", 400)
        try:
            rights = None if mode == "clear" else access.clean_rights(body.get("roles") or {})
            _known_roles(rights or {})
        except Refused as exc:
            return deny(exc.message, exc.status)
        done, said = 0, {"view": "lecture", "edit": "modification"}
        for slug in slugs:
            report = store.get_report_any(slug)
            if not report:
                continue
            new = dict(report["access"] or {}, **rights) if mode == "add" else rights
            if new != report["access"]:
                store.set_access(slug, new)
                store.note_history(slug, who, "droits modifiés", "aucun rôle désigné" if new is None else
                                   ", ".join(f"{n} : {said[v]}" for n, v in new.items()) or "aucun rôle")
            done += 1
        _open_menu(rights)
        log.info("atelier: %s set the roles of %d report(s): %s %s", who, done, mode, rights)
        return jsonify({"changed": done})

    @bp.route("/api/published/rows", methods=["POST"])
    def api_published_rows():
        """Which lines of these views each role sees. The views without that column are left as they are, and named."""
        if not may_release():
            return deny("Seul un administrateur filtre les données par rôle.")
        body, who = request.get_json(silent=True) or {}, getattr(current_user, "username", "?")
        ids, asked, done, left = [str(x) for x in body.get("views") or []][:3000], body.get("rows"), [], []
        try:
            if asked:
                _known_roles((access.clean_rows(asked) or {}).get("roles") or {})
            for vid in ids:
                view = store.get_view(vid, include_disabled=True)
                if not view:
                    continue
                rules = None
                if asked:
                    want = str(asked["column"]).lower()
                    name = next((c["name"] for c in view["columns"] if c["name"].lower() == want), None)
                    if view.get("compose") or not name:
                        left.append(view.get("label") or vid)
                        continue
                    try:
                        rules = access.clean_rows(dict(asked, column=name), view["columns"])
                    except Refused:
                        left.append(view.get("label") or vid)
                        continue
                store.set_rules(vid, rules)
                done.append(vid)
        except Refused as exc:
            return deny(exc.message, exc.status)
        log.info("atelier: %s set the lines by role of %d view(s): %s", who, len(done), asked)
        return jsonify({"changed": len(done), "left": left})

    @bp.route("/api/reports/<slug>/properties", methods=["POST"])
    def api_report_properties(slug: str):
        """The title, the description and the tags, without re-sending the query.

        Its own route because the save route compiles the state before storing, and renaming a report
        or filing it under a tag is not a reason to go back to the database — nor a reason to fail
        because the view behind it is momentarily unreachable.
        """
        stop = refuse_read()
        if stop:
            return stop
        who = getattr(current_user, "username", "?")
        report = store.get_report_any(slug)
        if not report:
            return deny("Rapport introuvable.", 404)
        if _level(report) not in ("own", "edit"):
            return deny("Vous pouvez lire ce rapport, pas le modifier." if _readable(report)
                        else "Ce rapport appartient à quelqu’un d’autre.", 403)
        body = request.get_json(silent=True) or {}
        name = " ".join(str(body.get("name") or report["name"]).split())[:200] or report["name"]
        try:                                       # a field left out is a field left as it is
            saved = store.save_report(slug, name, report["owner"], report["view_id"], report["state"],
                                      description=body.get("description", report.get("description")),
                                      tags=body.get("tags", report["tags"]), by=who)
            if "folder" in body:
                store.file_report(slug, {}, folder=body["folder"])
        except PermissionError as exc:
            return deny(str(exc), 403)
        return jsonify(saved)

    @bp.route("/api/tags")
    def api_tags():
        """The tags people made in Superset, so a report is filed with the same words as the dashboards.
        Only the words are shared: Superset attaches its tags to dashboards, charts, datasets and queries,
        and knows no other object, so a report keeps its own list."""
        stop = refuse_read()
        if stop:
            return stop
        if not appbuilder.sm.can_access("can_read", "Tag"):
            return jsonify({"tags": []})
        from superset.extensions import db
        from superset.tags.models import Tag, TagType

        rows = db.session.query(Tag.name).filter(Tag.type == TagType.custom).order_by(Tag.name).all()
        return jsonify({"tags": [r[0] for r in rows if r[0]]})

    # ── a report as a file ────────────────────────────────────────────────────────────────────────────
    #
    # The ask these answer, in the user's words: « if I select a report I can download the YAML, modify
    # it, and import it back ». So a bundle holds the report AND every view it needs, because a report
    # that arrives pointing at a view the receiving Superset has not got is not portable, it is a
    # broken link with a filename.
    #
    # Export and import are both for people who may define views: the file contains SQL, composition
    # recipes and column notes. A reader of a report never sees any of that, and gets 403 here.

    def _views_behind(report: dict) -> list[dict]:
        """Every view a report needs to run: the one it reads, plus a composition's parts."""
        out, seen = [], set()

        def take(view_id: str):
            if not view_id or view_id in seen:
                return
            seen.add(view_id)
            view = _view(view_id, include_disabled=True)
            if not view:
                return
            out.append(view)
            for part in ((view.get("compose") or {}).get("parts") or []):
                take(str(part.get("view") or ""))

        for view_id in report["views"]:
            take(view_id)
        # parts before the combination, so the file imports in the order it is written
        return list(reversed(out))

    def _bundle_for(reports: list[dict]):
        views, seen = [], set()
        for report in reports:
            for view in _views_behind(report):
                if view["view_id"] not in seen:
                    seen.add(view["view_id"])
                    views.append(view)
        kinds = sources.kinds()
        names = _connection_names()
        connections = {v["database_id"]: (names.get(v["database_id"]) or f'#{v["database_id"]}',
                                          kinds.get(v["database_id"]) or "?")
                       for v in views}
        return store.to_bundle(reports, views, connections)

    def _readable(report: dict) -> bool:
        """Whether this caller may have this report at all — the same rule the report routes use."""
        return _level(report) is not None

    @bp.route("/api/reports/<slug>/bundle")
    def api_report_bundle(slug: str):
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        report = store.get_report_any(slug)
        if not report or not _readable(report):
            return deny("Rapport introuvable.", 404)
        name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", report.get("name") or slug).strip("_")[:60] or slug
        return _as_file(_bundle_for([report]), f"rapport-{name}.yaml")

    @bp.route("/api/reports/bundle")
    def api_reports_bundle():
        """Several reports in one file, or every one this person may have. The console sends the slugs
        it ticked; no slugs means « all of mine, and everybody's if I may »."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        asked = [s for s in (request.args.get("slugs") or "").split(",") if s.strip()]
        every = store.all_reports() if may_release() else store.reports_for(
            getattr(current_user, "username", "?"))
        if asked:
            wanted = {s.strip() for s in asked}
            every = [r for r in every if r["slug"] in wanted]
        every = [r for r in every if _readable(r)]
        if not every:
            return deny("Aucun rapport à exporter.", 404)
        return _as_file(_bundle_for(every), f"rapports-{len(every)}.yaml")

    def _code_reports() -> list[dict]:
        """The reports this person may take out as files, as list lines."""
        heads = store.view_heads()
        return [r for r in store.report_heads() if _level(r, heads)]

    def _code_files(slugs: set, view_ids: set) -> list[dict]:
        """The chosen reports, and every view they read, as files."""
        paths = files.report_paths(_code_reports())
        names, out, views = _connection_names(), [], {}
        for slug in slugs:
            report = store.get_report_any(slug) if slug in paths else None
            if not report:
                continue
            behind = {v["view_id"]: v for v in _views_behind(report)}
            views.update(behind)
            out.append({"kind": "report", "id": slug, "path": paths[slug],
                        "text": files.report_file(report, {k: files.view_path(v) for k, v in behind.items()})})
        for vid in view_ids - set(views):
            v = _view(vid, include_disabled=True)
            if v and may_see_view(v):
                views[vid] = v
        return out + [{"kind": "view", "id": vid, "path": files.view_path(v),
                       "text": files.view_file(v, names.get(v["database_id"]))} for vid, v in views.items()]

    @bp.route("/api/code")
    def api_code_index():
        """Every report this person may edit as a file, and where it goes. Read by tools/atelier/code.mjs."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        heads = _code_reports()
        paths = files.report_paths(heads)
        return jsonify({"reports": [{"id": r["slug"], "name": r["name"], "path": paths[r["slug"]]} for r in heads]})

    @bp.route("/api/code/files", methods=["POST"])
    def api_code_files():
        """Some of them, as files: JSON for the command line, a zip for the page."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        body = request.get_json(silent=True) or {}
        slugs, vids = set(map(str, body.get("reports") or [])), set(map(str, body.get("views") or []))
        if len(slugs) > 1000 or len(vids) > 1000:
            return deny("1 000 rapports au maximum par envoi.", 400)
        got = _code_files(slugs, vids)
        if not body.get("zip"):
            return jsonify({"files": got})
        if not got:
            return deny("Aucun rapport à exporter.", 404)
        return (files.to_zip({f["path"]: f["text"] for f in got}), 200,
                {"Content-Type": "application/zip",
                 "Content-Disposition": f'attachment; filename="rapports-{len(slugs)}.zip"'})

    @bp.route("/api/reports/import", methods=["POST"])
    def api_reports_import():
        """Read a bundle: publish the views it carries, then save the reports that read them.

        What the file does NOT decide: who owns a report, and who it is shared with. A report that is
        new here belongs to whoever imported it and starts private; one that is replaced keeps its
        author and its sharing. A file is an input, not a permission — the same sentence as for views,
        and it has to stay true now that a file can carry both.
        """
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        body = request.get_json(silent=True) or {}
        dry = bool(body.get("dry_run"))
        replace = bool(body.get("replace"))
        replace_views = bool(body.get("replace_views"))
        who = getattr(current_user, "username", "?")
        try:
            if body.get("zip"):
                sent = files.from_zip(base64.b64decode(str(body["zip"])))
            else:
                sent = body.get("files") or {"": body.get("yaml") or ""}
            read = files.read({str(k): str(v) for k, v in dict(sent).items()})
        except store.ContractError as exc:
            return deny(str(exc), 400)
        except (ValueError, TypeError):
            return deny("Ce fichier n’est pas lisible.", 400)

        # WHAT THE FILE SAYS THAT IS ALREADY SO. A folder comes back whole after one line changed in it:
        # the rest is neither checked again nor rewritten nor logged as a change.
        names, unchanged, differs, fresh, twice = _connection_names(), [], [], [], set()
        for rec in read["views"]:
            vid = f'{rec["schema_name"]}.{rec["object_name"]}'
            if vid in twice:
                return deny(f"La vue « {vid} » est écrite deux fois dans ces fichiers.", 400)
            twice.add(vid)
            known = _view(vid, include_disabled=True)
            if known and may_see_view(known) and files.same_view(rec, known, names.get(known["database_id"])):
                unchanged.append(vid)
            else:
                (differs if known else fresh).append(rec)
        kept_reports = []
        for rec in list(read["reports"]):
            if rec.get("slug") and rec["slug"] in twice:
                return deny(f"Le rapport « {rec['name']} » est écrit deux fois dans ces fichiers.", 400)
            twice.add(rec.get("slug"))
            known = store.get_report_any(rec["slug"]) if rec.get("slug") else None
            if replace and known and _readable(known) and files.same_report(rec, known):
                kept_reports.append(rec["name"])
                read["reports"].remove(rec)
        if len(read["reports"]) > 200 or len(differs) + len(fresh) > 200:
            return deny("Trop de changements en une fois (200 rapports et 200 vues au maximum).", 400)

        # THE VIEWS FIRST, THROUGH THE SAME DOOR AS THE VIEW BUTTON. `replace_views` is deliberately
        # its own tick: importing a report is a routine act, and silently rewriting the shared view it
        # reads is not — other people's reports read that view too.
        vplan, vrefused, planned = _plan_views(fresh + (differs if replace_views else []), replace_views, True)
        ignored = [] if replace_views else [f'{rec["schema_name"]}.{rec["object_name"]}' for rec in differs]
        untouched = unchanged + ignored
        here = {vid: _view(vid, include_disabled=True) for vid in untouched}
        # who else reads a view this import rewrites: the question to ask before rewriting it
        inside, readers = {rec.get("slug") for rec in read["reports"]}, {}
        if differs:
            for head in store.report_heads():
                if head["slug"] not in inside:
                    for vid in head["views"]:
                        readers[vid] = readers.get(vid, 0) + 1

        rplan, rrefused = [], []

        def check_blocks(rec) -> str | None:
            """Every table of a several-table report, compiled the way a run compiles it."""
            try:
                given = params.rehearsal(rec["state"].get("params"))
            except Refused as exc:
                return exc.message
            for vid in params.views_of(rec["state"].get("params")):
                v = planned.get(vid) or _view(vid) or here.get(vid)
                if not v or not may_see_view(v):
                    return f"Un paramètre prend ses choix dans « {vid} », qui n’est ni ici ni dans le fichier."
            for b in rec["state"]["blocks"]:
                if not b.get("view"):
                    continue
                v = planned.get(b["view"]) or _view(b["view"]) or here.get(b["view"])
                if not v:
                    return f"« {b['title']} » : la vue « {b['view']} » n’est ni ici ni dans le fichier."
                if not may_see_view(v):
                    return f"« {b['title']} » : vous n’avez pas accès à « {b['view']} »."
                try:
                    table = calc.of(v, given.spec(b))
                    if compose.is_composed(v):
                        continue
                    database = sources.get_database(v["database_id"])
                    if database is None:
                        raise Refused("La connexion de cette vue n’existe plus.", 400)
                    with sources.engine_for(database) as engine:
                        compile_query(given.view(dict(v, view_id=b["view"]), engine.dialect.name), engine, table.base,
                                      table.filters, table.sort, table.limit)
                except Refused as exc:
                    return f"« {b['title']} » : {exc.message}"
                except Exception as exc:  # noqa: BLE001
                    return f"« {b['title']} » : {explain(exc)}"
            return None

        for rec in read["reports"]:
            vid = rec["view_id"]
            if "blocks" in rec["state"]:
                why = check_blocks(rec)
                mine = store.get_report_any(rec["slug"]) if rec.get("slug") else None
                if not why and mine and not replace:
                    why = "Ce rapport existe déjà. Cochez « Remplacer »."
                if not why and mine and _level(mine) not in ("own", "edit"):
                    why = "Ce rapport appartient à quelqu’un d’autre."
                why = why or _widens(mine, rec["state"])
                if why:
                    rrefused.append({"view_id": rec["name"], "why": why})
                    continue
                rplan.append({"record": rec, "replacing": bool(mine), "owner": mine["owner"] if mine else who,
                              "shared": bool(mine["shared"]) if mine else False, "name": rec["name"],
                              "data": f"{len(rec['state']['blocks'])} tableaux"})
                continue
            view = planned.get(vid) or _view(vid) or here.get(vid)
            if not view:
                known = _view(vid, include_disabled=True)
                rrefused.append({"view_id": rec["name"], "why": (
                    f"La vue « {vid} » est retirée sur ce Superset." if known else
                    f"La vue « {vid} » n’existe pas ici et le fichier ne la contient pas.")})
                continue
            if not may_see_view(view if view.get("audience") else _view(vid)):
                rrefused.append({"view_id": rec["name"], "why": f"Vous n’avez pas accès à « {vid} »."})
                continue
            # A STATE IS CHECKED BY COMPILING IT, not by trusting that a file names real columns. A
            # hand-edited bundle is the expected way to use this, so a typo has to come back as a
            # sentence here rather than as a broken report later.
            try:
                probe = dict(view)
                probe.setdefault("view_id", vid)
                asked = rec["state"]
                table = calc.of(probe, asked, int(asked.get("limit") or probe.get("max_rows") or 1000))
                if compose.is_composed(probe):
                    # a composition has no single connection; checking its recipe is the equivalent
                    compose.check_recipe(probe["compose"], _members_for(probe))
                    compose.catalogue(probe["compose"], _members_for(probe))
                else:
                    database = sources.get_database(probe["database_id"])
                    if database is None:
                        raise Refused("La connexion de cette vue n’existe plus.", 400)
                    with sources.engine_for(database) as engine:
                        compile_query(probe, engine, table.base, table.filters, table.sort, table.limit)
            except Refused as exc:
                rrefused.append({"view_id": rec["name"], "why": exc.message})
                continue
            except Exception as exc:  # noqa: BLE001
                rrefused.append({"view_id": rec["name"], "why": explain(exc)})
                continue
            mine = store.get_report_any(rec["slug"]) if rec.get("slug") else None
            if mine and not replace:
                rrefused.append({"view_id": rec["name"],
                                 "why": "Ce rapport existe déjà. Cochez « Remplacer »."})
                continue
            why = "Ce rapport appartient à quelqu’un d’autre." if mine and _level(mine) not in ("own", "edit") else _widens(mine, rec["state"])
            if why:
                rrefused.append({"view_id": rec["name"], "why": why})
                continue
            rplan.append({"record": rec, "replacing": bool(mine),
                          "owner": mine["owner"] if mine else who,
                          "shared": bool(mine["shared"]) if mine else False,
                          "name": rec["name"], "data": vid})

        # RIGHTS NEVER ARRIVE WITHOUT THE LINES THAT GO WITH THEM. The file keeps lines apart by role and the view here does
        # not, or not the same way: opening the report would show the role what the author of the file kept from it.
        said_rules = {f'{rec["schema_name"]}.{rec["object_name"]}': rec["rules"] for rec in read["views"] if rec.get("rules")}

        def unkept(state: dict) -> list[str]:
            vids = store.views_of_state(state)
            vids += [part.get("view") for v in vids for part in ((_view(v, include_disabled=True) or {}).get("compose") or {}).get("parts", [])]
            return [v for v in dict.fromkeys(vids) if v in said_rules
                    and (store.get_view(v, include_disabled=True) or {}).get("rules") != access.clean_rows(said_rules[v])]
        # before anything is written: which existing views the rights depend on, for the tick « save the views too »
        waits_for = sorted({v for p in rplan if p["record"].get("access") for v in unkept(p["record"]["state"])
                            if store.get_view(v, include_disabled=True)}) if may_release() else []
        held = []
        done_views, done_reports, written = [], [], []
        if not dry:
            for item in vplan:
                try:
                    _store_planned(item, who)
                    done_views.append(item["view_id"])
                except PermissionError as exc:
                    vrefused.append({"view_id": item["view_id"], "why": str(exc)})
            for item in rplan:
                rec = item["record"]
                try:
                    saved = store.save_report(rec.get("slug"), rec["name"], item["owner"],
                                              rec["view_id"], rec["state"],
                                              description=rec.get("description"),
                                              tags=rec.get("tags"), by=who)
                    store.note_history(saved["slug"], who,
                                       "importé" if not item["replacing"] else "remplacé par import")
                    store.file_report(saved["slug"], rec["state"],
                                      **({"folder": rec["folder"]} if "folder" in rec else {}))
                    if rec.get("access") and may_release() and unkept(rec["state"]):
                        held.append(rec["name"])
                    elif "access" in rec and may_release():
                        store.set_access(saved["slug"], rec["access"])
                        _open_menu(rec["access"])
                    written.append({"file": rec.get("file"), "slug": saved["slug"], "name": rec["name"]})
                    done_reports.append(saved["slug"])
                except PermissionError as exc:
                    rrefused.append({"view_id": item["name"], "why": str(exc)})
            log.info("atelier: %s imported %d report(s), %d view(s)", who,
                     len(done_reports), len(done_views))
        here_roles = {r.name for r in appbuilder.sm.get_all_roles()}
        named = {n for p in rplan for n in p["record"].get("access") or {}} | {n for p in vplan for n in (p["rules"] or {}).get("roles") or {}}
        return jsonify({
            "dry_run": dry,
            # a role this Superset does not have opens nothing to anybody, until somebody creates it
            "unknown_roles": sorted(named - here_roles),
            "rights_wait_for": waits_for,          # their lines by role differ here: without these views, no rights
            "rights_held": held,                   # …and the reports whose rights were not applied for that reason
            "rights_ignored": 0 if may_release() else sum("access" in p["record"] for p in rplan),
            "views": [{"view_id": p["view_id"], "label": p["record"]["label"],
                       "replacing": p["replacing"], "enabled": p["enabled"], "rules": p["rules"],
                       "audience": p["audience"], "downgraded": p["asked"] != p["audience"],
                       "file": p["file"], "readers": readers.get(p["view_id"], 0), "untested": p["untested"]}
                      for p in vplan],
            "views_untouched": untouched,
            "views_ignored": ignored,
            "unchanged": {"reports": len(kept_reports), "views": len(unchanged)},
            "written": written,
            "reports": [{"name": p["name"], "data": p["data"], "replacing": p["replacing"],
                         "owner": p["owner"], "shared": p["shared"], "access": p["record"].get("access")} for p in rplan],
            "refused": vrefused + rrefused,
            "imported": done_reports,
            "imported_views": done_views,
        })

    # ── carrying SSRS reports over ─────────────────────────────────────────────────────────────────────
    def _check_imported(sql: str, database_id) -> str:
        """The check every definition goes through. CEM is asked as Hive, whose rules its names follow
        (`2g_drop_rate` starts with a digit); the length allowed is the longest report's."""
        backend = getattr(sources.get_database(int(database_id)), "backend", None) or "postgresql"
        return check_definition(sql, "hive" if backend == "yacht" else backend, IMPORTED_MAX_SQL)

    @bp.route("/api/rdl/connections", methods=["POST"])
    def api_rdl_connections():
        """The connections an RDL source can be tied to, and the choice made last time for each."""
        if not may_publish():
            return deny("Réservé aux administrateurs.")
        return jsonify({"databases": sources.list_databases(), "last": store.last_rdl_sources()})

    @bp.route("/api/rdl/import", methods=["POST"])
    def api_rdl_import():
        """A few RDL files. The browser sends the folder in small batches, because checking 1 800 queries
        takes minutes and no request should. Nothing is sent to a source: this reads files and writes our
        own two tables. Everything arrives private to the importer, on views only the team can read."""
        if not may_publish():
            return deny("Réservé aux administrateurs.")
        from . import rdl

        body = request.get_json(silent=True) or {}
        batch, mapping = body.get("files") or [], {}
        if not isinstance(batch, list) or len(batch) > 25:
            return deny("25 fichiers au maximum par envoi.", 400)
        for key, value in (body.get("sources") or {}).items():
            if value and sources.get_database(int(value)) is not None:
                mapping[str(key)] = int(value)
        who, out = getattr(current_user, "username", "?"), []
        for f in batch:
            path = str(f.get("path") or "")
            try:
                r = rdl.parse(str(f.get("xml") or "").lstrip("\ufeff").encode("utf-8"), path)
            except Refused as exc:
                out.append({"path": path, "status": "refused", "why": exc.message})
                continue
            used = {d["source"]: mapping.get(d["source"]) for d in r["datasets"].values()}
            stamp = f"{rdl.VERSION}:{r['sha']}:{json.dumps(used, sort_keys=True)}"
            known = store.get_report_any(r["slug"])
            if known and (known.get("origin") or {}).get("stamp") == stamp:
                out.append({"path": path, "slug": r["slug"], "status": known["origin"]["status"], "unchanged": True})
                continue
            if known and (known.get("origin") or {}).get("edited") and not body.get("overwrite"):
                # somebody has worked on it here since: the file does not undo that on its own
                out.append({"path": path, "slug": r["slug"], "status": known["origin"]["status"], "unchanged": True,
                            "why": "Modifié ici depuis l’import : gardé tel quel."})
                continue
            ready = {}
            reads = [c["lookup"]["dataset"] for b in r["blocks"] for c in b["columns"] if c.get("lookup")]
            reads += [p[k]["dataset"] for p in r["params"] for k in ("options", "default") if isinstance(p.get(k), dict)]
            for name in dict.fromkeys([b["dataset"] for b in r["blocks"]] + reads):
                d, vid = r["datasets"][name], None
                db_id = mapping.get(d["source"])
                if not d["problem"] and not db_id:
                    d["problem"] = f"La source « {d['source']} » n’est reliée à aucune connexion."
                if not d["problem"]:
                    vid = rdl.view_id(db_id, d["sql"])
                    try:
                        if not _view(vid, include_disabled=True):
                            _check_imported(d["sql"], db_id)
                            if _backend_of(db_id) == "mssql":
                                hoist_tsql(params.sample(d["sql"].strip().rstrip(";")))
                    except Refused as exc:
                        d["problem"] = exc.message
                if not d["problem"]:
                    store.put_imported_view({"view_id": vid, "database_id": db_id, "sql": d["sql"].strip(),
                                             "label": f"{r['name']} · {name}", "columns": d["columns"],
                                             "domaine": r["folder"].split("/")[0] or None}, who)
                    ready[name] = vid
            blocks = []
            for b in r["blocks"]:
                d = r["datasets"][b["dataset"]]
                for c in b["columns"]:
                    if c.get("lookup"):
                        where = c["lookup"].pop("dataset")
                        c["lookup"]["view"] = ready.get(where)
                        d["problem"] = d["problem"] or (None if ready.get(where) else
                                                        f"Ce tableau lit aussi la requête « {where} » : {r['datasets'][where]['problem']}")
                blocks.append({"title": b["title"], "view": ready.get(b["dataset"]), "columns": b["columns"],
                               "filters": b["filters"], "sort": b["sort"], "limit": rdl.BLOCK_LIMIT, "pivot": b["pivot"],
                               **{k: b[k] for k in ("group", "chart") if b.get(k) is not None}, "notes": b["notes"], "problem": d["problem"],
                               **({} if ready.get(b["dataset"]) else {"sql": d["sql"]})})
            asked, lost = [], []
            for p in r["params"]:
                for k, what in (("options", "Les choix de"), ("default", "La valeur proposée pour")):
                    if isinstance(p.get(k), dict):
                        there = p[k].pop("dataset")
                        if ready.get(there):
                            p[k] = {"view": ready[there], **p[k]}
                        else:
                            p.pop(k)
                            lost.append(f"{what} « {p['label']} » ne sont pas repris : {r['datasets'][there]['problem']}")
                            if k == "default":
                                p.pop("hidden", None)
                asked.append(p)
            state = {"blocks": blocks}
            try:
                if asked:
                    state["params"] = params.read(asked)
                    params.rehearsal(state["params"])
            except Refused as exc:
                for b in blocks:
                    b["problem"] = b["problem"] or f"Les paramètres de ce rapport ne sont pas repris : {exc.message}"
                state.pop("params", None)
            r["notes"] += lost
            status = rdl.status_of(blocks, r["notes"])
            bad = [b for b in blocks if b["problem"]]
            store.put_imported_report(r["slug"], r["name"], who, state, r["folder"], {
                "from": "rdl", "path": r["path"], "stamp": stamp, "status": status, "notes": r["notes"],
                "tables": len(blocks), "problems": len(bad), "sources": used}, r["about"])
            out.append({"path": path, "slug": r["slug"], "status": status,
                        "why": bad[0]["problem"] if bad else None})
        log.info("atelier: %s imported %d RDL file(s)", who, len(out))
        return jsonify({"files": out})

    # ── defining: what the analytics team publishes ────────────────────────────────────────────────────
    @bp.route("/api/sources")
    def api_sources():
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        # Only the connections Superset granted this person — an analyst must not be handed
        # the metadata database or the one holding the image’s bootstrap superuser.
        every = sources.list_databases()
        return jsonify({"databases": [d for d in every if _may_use_database(d["id"])]})

    @bp.route("/api/sources/<int:database_id>/schemas")
    def api_schemas(database_id: int):
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        if not _may_use_database(database_id):
            return deny("Cette connexion ne vous est pas ouverte.")
        try:
            return jsonify({"schemas": sources.list_schemas(database_id)})
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: schemas failed on database %s: %s", database_id, exc)
            return jsonify({"error": "La source n’a pas répondu."}), 502

    @bp.route("/api/sources/<int:database_id>/relations")
    def api_relations(database_id: int):
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        if not _may_use_database(database_id):
            return deny("Cette connexion ne vous est pas ouverte.")
        schema = request.args.get("schema", "")
        published = {v["view_id"] for v in store.all_views(include_disabled=True)}
        try:
            rels = sources.list_relations(database_id, schema)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: relations failed on %s.%s: %s", database_id, schema, exc)
            return jsonify({"error": "La source n’a pas répondu."}), 502
        for r in rels:
            r["published"] = f"{schema}.{r['name']}" in published
        return jsonify({"relations": rels})

    @bp.route("/api/sources/<int:database_id>/describe-sql", methods=["POST"])
    def api_describe_sql(database_id: int):
        """What an analyst's SELECT produces: its columns, ready to configure."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        if not _may_use_database(database_id):
            return deny("Cette connexion ne vous est pas ouverte.")
        body = request.get_json(silent=True) or {}
        try:
            database = sources.get_database(database_id)
            backend = getattr(database, "backend", None) if database else None
            sql = check_definition(body.get("sql") or "", backend or "postgresql")
            if params.has_marks(sql):
                raise Refused("Cette requête attend les paramètres d’un rapport : ses colonnes ne peuvent pas être relues ici. "
                              "Gardez celles de la vue.")
            out = sources.describe_sql(database_id, sql)
        except Refused as exc:
            return deny(exc.message, exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: describe-sql failed: %s", exc)
            return deny(explain(exc), 500)
        out["sql"] = sql
        return jsonify(out)

    @bp.route("/api/sources/<int:database_id>/describe")
    def api_describe(database_id: int):
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        if not _may_use_database(database_id):
            return deny("Cette connexion ne vous est pas ouverte.")
        schema, name = request.args.get("schema", ""), request.args.get("name", "")
        existing = _view(f"{schema}.{name}", include_disabled=True)
        try:
            described = sources.describe(database_id, schema, name)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: describe failed on %s.%s: %s", schema, name, exc)
            return jsonify({"error": "La source n’a pas répondu."}), 502
        if existing:
            # keep what somebody already configured; add columns the relation has gained since
            by_name = {c["name"]: c for c in existing["columns"]}
            merged = []
            for c in described["columns"]:
                merged.append({**c, **by_name.get(c["name"], {})})
            described["columns"] = merged
            described["existing"] = {k: existing[k] for k in
                                     ("label", "description", "certified", "max_rows", "deny_raw_over",
                                      "exportable", "enabled")}
        return jsonify(described)

    def _probe(record: dict) -> str | None:
        """Read one row from the relation, as the connection that will serve it. Returns a reason to
        refuse, or None when the relation really can be read."""
        database = sources.get_database(record["database_id"])
        if database is None:
            return "Cette source n’existe plus dans Superset."
        if params.has_marks(record.get("definition_sql")):
            return WAITS
        if _down.get(record["database_id"], 0) > time.time():
            return UNREACHABLE
        try:
            with sources.engine_for(database) as engine:
                if is_imported(record):             # wrapped the way a run wraps it, WITH and ORDER BY included
                    shown = [{"name": c["name"], "agg": "none"} for c in record["columns"] if not c.get("hidden")]
                    _execute(engine, compile_query(record, engine, shown, [], None, 1))
                    return None
                relation = relation_of(record, engine)
                names = [c["name"] for c in record["columns"] if not c.get("hidden")][:25]
                picked = ", ".join(sources.quote(engine, n) for n in names) or "*"
                top, tail = ("top (1) ", "") if getattr(engine.dialect, "name", "") == "mssql" \
                    else ("", "\nfetch first 1 rows only" if getattr(engine.dialect, "name", "") == "oracle"
                          else "\nlimit 1")
                with engine.connect() as conn, conn.begin():
                    _read_only(conn, engine.dialect.name)
                    _cap_time(conn, engine.dialect.name)
                    conn.execute(text(f"select {top}{picked} from {relation}{tail}")).fetchall()
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: publish probe failed on %s.%s: %s",
                        record["schema_name"], record["object_name"], exc)
            why = explain(exc)
            if why in OFFLINE:
                _down[record["database_id"]] = time.time() + DOWN_FOR
                return why
            if "permission denied" in str(exc).lower():
                return (f'La connexion « {database.database_name} » n’a pas le droit de lire '
                        f'{record["schema_name"]}.{record["object_name"]}. Choisissez une autre connexion.')
            return f"Publication impossible. {explain(exc)}"
        return None

    def _mine(view) -> bool:
        """Whether this person may change that view. An administrator may change any; an analyst may
        change the ones they defined, and only while those are still their team's. Once a view is
        released to clients it is the administrator's to maintain, because every client now reads it."""
        if may_release():
            return True
        if (view.get("audience") or "clients") != "team" or view.get("rules") or view.get("view_id") in _opened_views():
            return False
        return view.get("created_by") == getattr(current_user, "username", "?")

    @bp.route("/api/published", methods=["GET", "POST"])
    def api_published():
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        if request.method == "GET":
            names = {d["id"]: d["name"] for d in sources.list_databases()}
            kinds = sources.kinds()
            used = store.report_counts()
            if request.args.get("light"):
                views, known = store.catalogue(), store.labels()
                for v in views:
                    v["database_name"], v["database_kind"] = names.get(v["database_id"]), kinds.get(v["database_id"])
                    v["reports"], v["may_edit"] = used.get(v["view_id"], 0), _mine(v)
                return jsonify({"views": views, "may_release": may_release(), "labels": known})
            views = store.all_views(include_disabled=True)
            for v in views:
                v["database_name"] = names.get(v["database_id"])
                v["database_kind"] = kinds.get(v["database_id"])
                v["reports"] = used.get(v["view_id"], 0)
                v["may_edit"] = _mine(v)
            return jsonify({"views": views, "may_release": may_release(),
                            "domaines": sorted({v["domaine"] for v in views if v.get("domaine")}),
                            "thematiques": sorted({v["thematique"] for v in views if v.get("thematique")})})
        body = request.get_json(silent=True) or {}
        for field in ("database_id", "schema_name", "object_name"):
            if not body.get(field):
                return deny(f"Champ manquant : {field}.", 400)
        # A COMPOSITION IS NOT GATED ON ITS FILING CONNECTION. It never opens one: each part is read
        # through its own published view, and /api/run and /api/export both branch away from the home
        # connection for a composed row. Publishing one therefore asks exactly what reading one asks —
        # that every part is published and visible — and the parts are checked just below. Demanding
        # « database_access » here instead would refuse an analyst a combination of two views they are
        # already free to report on one at a time. The filing connection is still pinned to a part's,
        # so the row cannot name a connection the composition does not actually touch.
        if not body.get("compose") and not _may_use_database(body["database_id"]):
            return deny("Cette connexion ne vous est pas ouverte.")
        # A definition is checked again HERE, not only where it was described. The describe call is a
        # convenience of the page; this route is the one anybody can reach with curl.
        definition = (body.get("definition_sql") or "").strip()
        if definition:
            try:
                if is_imported({"view_id": f'{body["schema_name"]}.{body["object_name"]}'}):
                    definition = _check_imported(definition, body["database_id"])
                else:
                    definition = check_definition(definition, _backend_of(body["database_id"]))
            except Refused as exc:
                return deny(exc.message, exc.status)
        # A COMPOSED VIEW DOES NOT GET ITS COLUMNS FROM THE FORM. They are derived from the parts it
        # joins, so a column cannot be invented, renamed into another part's, or kept after the part that
        # produced it was withdrawn.
        recipe = None
        if body.get("compose"):
            member = {}
            for part in (body["compose"].get("parts") or []):
                src = _view(str(part.get("view") or ""), include_disabled=True)
                if src and may_see_view(src) and src.get("enabled"):
                    member[src["view_id"]] = src
            try:
                recipe = compose.check_recipe(body["compose"], member)
            except Refused as exc:
                return deny(exc.message, exc.status)
            homes = {member[p["view"]]["database_id"] for p in recipe["parts"]}
            if int(body["database_id"]) not in homes:
                return deny("La connexion de classement d’une combinaison doit être celle d’une de ses "
                            "sources.", 400)
            derived = {c["name"]: c for c in compose.catalogue(recipe, member)}
            asked = {c.get("name"): c for c in (body.get("columns") or []) if c.get("name")}
            columns = []
            for name, col in derived.items():
                said = asked.get(name) or {}
                out = dict(col)
                out["label"] = (said.get("label") or col.get("label") or name)
                out["hidden"] = bool(said.get("hidden"))
                if col.get("type") == "number":
                    out["unit"] = said.get("unit") or col.get("unit")
                    out["decimals"] = said.get("decimals") if isinstance(said.get("decimals"), int) else col.get("decimals") or 0
                columns.append(out)
        else:
            columns = [c for c in (body.get("columns") or []) if c.get("name")]
        if not any(not c.get("hidden") for c in columns):
            return deny("Publiez au moins une colonne visible.", 400)
        known = _view(f'{body["schema_name"]}.{body["object_name"]}', include_disabled=True)
        # « Je crée » is not « je modifie ». The console says which it is, and a name already taken is
        # refused by its name rather than quietly becoming an edit of somebody else's work.
        if known and body.get("creating"):
            return deny(f'« {known.get("label") or known["view_id"]} » existe déjà sur cet identifiant. '
                        "Choisissez-en un autre, ou ouvrez la vue existante pour la modifier.", 409)
        if not known and str(body["schema_name"]) == "rdl":
            return deny("Le schéma « rdl » est réservé aux requêtes importées.", 400)
        if known and not _mine(known):
            return deny("Cette vue appartient à quelqu’un d’autre, ou elle est déjà ouverte aux "
                        "clients. Demandez à un administrateur.", 403)
        # WHO THE VIEW IS FOR. An analyst's work stays with the team until an administrator releases it;
        # asking for « clients » without the right to release simply keeps it where it was.
        asked = body.get("audience") or (known or {}).get("audience") or "team"
        if asked not in ("team", "clients"):
            asked = "team"
        if asked == "clients" and not may_release():
            asked = (known or {}).get("audience") or "team"
        record = {
            "view_id": f'{body["schema_name"]}.{body["object_name"]}',
            "database_id": body["database_id"],
            "schema_name": body["schema_name"],
            "object_name": body["object_name"],
            "label": body.get("label"),
            "description": body.get("description"),
            "certified": body.get("certified"),
            "max_rows": min(int(body.get("max_rows") or HARD_MAX_ROWS), HARD_MAX_ROWS),
            "deny_raw_over": body.get("deny_raw_over"),
            "row_estimate": body.get("row_estimate"),
            "columns": columns,
            "domaine": body.get("domaine"),
            "thematique": body.get("thematique"),
            "audience": asked,
            "definition_sql": definition or ("" if body.get("definition_sql") == "" else None),
            "compose": recipe,
        }
        # PROVE IT CAN BE READ BEFORE PUBLISHING IT. Superset listing a relation means the connection
        # may see it in the catalogue, not that it may select from it. We published `bi.dim_region` this
        # way on 2026-12-21 and every client query died with "permission denied for schema bi" — the
        # failure landed on the client, hours after the mistake was made, as an error about a log file.
        # A composition reads nothing of its own: its parts were probed when THEY were published, and
        # each run re-checks they are still published and still open to the reader.
        untested = None
        if not recipe:
            probe = _probe(record)
            # A view that already exists can be configured away from its database; a new one cannot be made.
            if probe and not (known and probe in OFFLINE):
                return deny(probe, 400)
            untested = probe

        record["exportable"] = bool(body.get("exportable", True))
        # Pressing « Publier » on a view that was withdrawn means publishing it. The form is the one
        # caller allowed to decide that, so it says so here rather than relying on what upsert defaults
        # to; `enabled` is never read from the request body, so nobody can withdraw a view this way.
        record["enabled"] = True
        try:
            saved = store.upsert(record, getattr(current_user, "username", "?"))
            if "listed" in body:
                store.change_views([record["view_id"]], listed=bool(body["listed"]))
            return jsonify(dict(saved, untested=untested))
        except PermissionError as exc:
            return deny(str(exc), 409)

    @bp.route("/api/view")
    def api_view():
        """One view whole, for the editor: the list carries neither its columns nor its SQL."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        view = _view(request.args.get("id") or "", include_disabled=True)
        if not may_see_view(view):
            return deny("Vue introuvable.", 404)
        view["may_edit"] = _mine(view)
        view["database_name"] = _connection_names().get(view["database_id"])
        view["used_by"] = [{"slug": r["slug"], "name": r["name"], "multi": r["multi"]}
                           for r in _code_reports() if view["view_id"] in r["views"]]
        return jsonify(view)

    @bp.route("/api/published/bulk", methods=["POST"])
    def api_published_bulk():
        """File, open, offer or withdraw several views at once. What is left out is left alone."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        body = request.get_json(silent=True) or {}
        ids = [str(v) for v in body.get("views") or []][:3000]
        change = {k: store.clean_label(k, body[k]) for k in ("domaine", "thematique") if k in body}
        change.update({k: bool(body[k]) for k in ("listed", "enabled") if k in body})
        if "audience" in body:
            if not may_release():
                return deny("Seul un administrateur ouvre une vue aux clients.")
            if body["audience"] not in ("team", "clients"):
                return deny("Audience inconnue.", 400)
            change["audience"] = body["audience"]
        heads = {v["view_id"]: v for v in store.catalogue()}
        mine = [i for i in ids if i in heads and _mine(heads[i])]
        done = store.change_views(mine, **change)
        log.info("atelier: %s changed %d view(s): %s", getattr(current_user, "username", "?"), done, sorted(change))
        return jsonify({"changed": done, "skipped": len(ids) - done})

    @bp.route("/api/published/<path:view_id>/delete", methods=["POST"])
    def api_view_delete(view_id: str):
        """Remove a withdrawn view nothing reads. The source database is never touched."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        view = _view(view_id, include_disabled=True)
        if not view or not _mine(view):
            return deny("Vue introuvable.", 404)
        if view["enabled"]:
            return deny("Retirez d’abord cette vue.", 409)
        n = store.report_counts().get(view_id, 0)
        if n:
            return deny(f"{n} rapport(s) lisent cette vue.", 409)
        for other in store.all_views(include_disabled=True):
            if any(p.get("view") == view_id for p in (other.get("compose") or {}).get("parts") or []):
                return deny(f"« {other['label']} » combine cette vue.", 409)
        log.info("atelier: %s deleted view %s", getattr(current_user, "username", "?"), view_id)
        return jsonify({"ok": store.delete_view(view_id)})

    @bp.route("/api/labels", methods=["GET", "POST"])
    def api_labels():
        """The domains, themes and folders work is filed under. Changing one changes it everywhere, for
        everybody, so it is an administrator's."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        if request.method == "GET":
            return jsonify({"labels": store.labels(), "may_manage": may_release()})
        if not may_release():
            return deny("Réservé aux administrateurs.")
        body = request.get_json(silent=True) or {}
        kind, action = body.get("kind"), body.get("action")
        if kind not in store.LABEL_KINDS or action not in ("add", "rename", "delete"):
            return deny("Demande illisible.", 400)
        name, to = store.clean_label(kind, body.get("name")), store.clean_label(kind, body.get("to"))
        if not name or (action == "rename" and not to):
            return deny("Donnez un nom.", 400)
        have = {x["name"] for x in store.labels()[kind]}
        done = 0
        if action == "add":
            if name.lower() in {h.lower() for h in have}:
                return deny(f"« {name} » existe déjà.", 409)
            store.add_label(kind, name)
        else:
            if name not in have:
                return deny(f"« {name} » n’existe plus.", 404)
            if action == "rename" and kind == "dossier" and (to + "/").startswith(name + "/") and to != name:
                return deny("Un dossier ne peut pas entrer dans lui-même.", 400)
            if to != name:
                done = store.rename_label(kind, name, to if action == "rename" else None)
        log.info("atelier: %s %s %s %r → %r (%d)", getattr(current_user, "username", "?"), action, kind, name, to, done)
        return jsonify({"changed": done, "labels": store.labels()})

    @bp.route("/api/reports/move", methods=["POST"])
    def api_reports_move():
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        body = request.get_json(silent=True) or {}
        slugs = [str(s) for s in body.get("reports") or []][:2000]
        done = store.move_reports(slugs, store.clean_folder(body.get("folder")),
                                  None if may_publish() else getattr(current_user, "username", "?"))
        return jsonify({"moved": done, "skipped": len(slugs) - done})

    @bp.route("/api/published/<path:view_id>/enabled", methods=["POST"])
    def api_enabled(view_id: str):
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        known = _view(view_id, include_disabled=True)
        if not known:
            return deny("Vue inconnue.", 404)
        if not _mine(known):
            return deny("Cette vue appartient à quelqu’un d’autre, ou elle est déjà ouverte aux "
                        "clients. Demandez à un administrateur.", 403)
        body = request.get_json(silent=True) or {}
        store.set_enabled(view_id, bool(body.get("enabled")), getattr(current_user, "username", "?"))
        return jsonify({"ok": True})

    @bp.route("/api/published/<path:view_id>/usage")
    def api_view_usage(view_id: str):
        """Which saved reports read this view, and which columns they name.

        Changing a view is not a private act once somebody has built on it: hiding a column, or dropping
        it from a rewritten query, silently empties a colleague's report the next time they open it. The
        console asks this before it saves, and names the reports it would break.
        """
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        view = _view(view_id, include_disabled=True)
        if not view:
            return deny("Vue inconnue.", 404)
        out = []
        for r in store.all_reports():
            if r["view_id"] != view_id:
                continue
            state = r.get("state") or {}
            wanted = {c.get("name") for c in (state.get("columns") or []) if c.get("name")}
            wanted |= {f.get("column") for f in (state.get("filters") or []) if f.get("column")}
            for srt in (state.get("sort") if isinstance(state.get("sort"), list) else [state.get("sort")]):
                if isinstance(srt, dict) and srt.get("name"):
                    wanted.add(srt["name"])
            out.append({"slug": r["slug"], "name": r["name"], "owner": r["owner"],
                        "shared": bool(r.get("shared")), "columns": sorted(c for c in wanted if c)})
        return jsonify({"reports": out})

    def _backend_of(database_id: int) -> str:
        database = sources.get_database(int(database_id))
        return getattr(database, "backend", None) or "postgresql"

    def _shape_contract_columns(cols: list) -> list[dict]:
        """A contract names a column and how it is presented. It does not get to invent a type the
        source does not have, so an unknown type is read as text and the aggregations are filtered to
        the ones the Atelier knows — a YAML must not widen what a number may be asked to do."""
        known_aggs = {"sum", "avg", "min", "max", "count", "count_distinct"}
        out = []
        for c in cols:
            name = str(c.get("name") or "").strip()
            if not name:
                continue
            kind = str(c.get("type") or "string").strip().lower()
            if kind not in ("number", "string", "date", "timestamptz", "datetime", "boolean"):
                kind = "string"
            aggs = [a for a in (c.get("agg") or c.get("aggs") or []) if a in known_aggs]
            decimals = c.get("decimals")
            out.append({
                "name": name, "type": kind,
                "label": c.get("label") or name,
                "unit": c.get("unit") or None,
                "scale": c.get("scale") or None,
                "note": c.get("note") or None,
                "decimals": max(0, min(4, int(decimals))) if isinstance(decimals, int) else 0,
                "aggs": aggs if kind == "number" else [],
                "hidden": bool(c.get("hidden")),
            })
        return out

    def _connection_names() -> dict[int, str]:
        return {d["id"]: d["name"] for d in sources.list_databases()}

    def _as_file(body: str, name: str):
        return (body, 200, {"Content-Type": "text/yaml; charset=utf-8",
                            "Content-Disposition": f'attachment; filename="{name}"'})

    @bp.route("/api/published/<path:view_id>/contract")
    def api_contract(view_id: str):
        """The same decision as a registry YAML, so it can be committed beside the governed files."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        view = _view(view_id, include_disabled=True)
        if not view:
            return deny("Vue inconnue.", 404)
        name = _connection_names().get(view["database_id"])
        return _as_file(store.to_contract(view, name), f"{view_id}.yaml")

    @bp.route("/api/compose/sources")
    def api_compose_sources():
        """The published views a composition may be built from, with their columns.

        Only views this person may see, and never a composition: the console needs to offer the key
        columns of each candidate, and a composition of compositions is refused anyway.
        """
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        names = _connection_names()
        out = []
        for v in store.all_views():
            if compose.is_composed(v) or not may_see_view(v):
                continue
            out.append({
                "id": v["view_id"], "label": v.get("label") or v["view_id"],
                "connection": names.get(v["database_id"]), "database_id": v["database_id"],
                "domaine": v.get("domaine"), "thematique": v.get("thematique"),
                "columns": [{"name": c["name"], "type": c.get("type"),
                             "label": c.get("label") or c["name"]}
                            for c in v.get("columns", []) if not c.get("hidden")],
            })
        return jsonify({"views": out, "kinds": compose.KINDS, "max_parts": compose.MAX_PARTS})

    @bp.route("/api/compose/preview", methods=["POST"])
    def api_compose_preview():
        """What a recipe WOULD publish: its columns, and which part each one comes from.

        It writes nothing, so the console can show the shape while the analyst is still choosing — and
        refuse a recipe with a sentence instead of a failed publish.
        """
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        body = request.get_json(silent=True) or {}
        member = {}
        for part in ((body.get("compose") or {}).get("parts") or []):
            src = _view(str(part.get("view") or ""))
            if src and may_see_view(src):
                member[src["view_id"]] = src
        try:
            recipe = compose.check_recipe(body.get("compose") or {}, member)
        except Refused as exc:
            return deny(exc.message, exc.status)
        names = _connection_names()
        return jsonify({
            "compose": recipe,
            "columns": compose.catalogue(recipe, member),
            "parts": [{"prefix": p["prefix"], "view": p["view"],
                       "label": member[p["view"]].get("label") or p["view"],
                       "connection": names.get(member[p["view"]]["database_id"]),
                       "key": p["key"]} for p in recipe["parts"]],
        })

    @bp.route("/api/published/contracts")
    def api_contracts():
        """Every view this person may see, as one file of YAML documents — what gets committed."""
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        names = _connection_names()
        views = [v for v in store.all_views(include_disabled=True) if may_see_view(v)]
        if not views:
            return deny("Aucune vue à exporter.", 404)
        # « --- » between them, or safe_load_all reads the whole file as ONE document and the later
        # views overwrite the earlier ones key by key.
        body = "---\n" + "\n---\n".join(store.to_contract(v, names.get(v["database_id"])) for v in
                                          sorted(views, key=lambda v: v["view_id"]))
        return _as_file(body, f"atelier-contrats-{time.strftime('%Y%m%d')}.yaml")

    def _store_planned(item: dict, who: str) -> None:
        """Write one planned view, its lines by role first: it must not be readable for a moment without them."""
        vid, rules = item["view_id"], item["rules"]
        if not rules:
            store.upsert(item["record"], who)
        elif store.get_view(vid, include_disabled=True):
            store.set_rules(vid, rules)
            store.upsert(item["record"], who)
        else:
            store.upsert(dict(item["record"], enabled=False), who)
            store.set_rules(vid, rules)
            store.set_enabled(vid, True, who)

    def _plan_views(records: list, replace: bool, offline_ok: bool = False):
        """Decide what each view contract WOULD do, writing nothing.

        Both importers run this and only this: the view button, and the report bundle that carries its
        views inside it. A second copy of these checks is how a bundle would quietly become a way to
        publish a view that the view button refuses.

        Returns the plan, the refusals, and the views the plan would create — the last so a caller can
        tell « this report reads a view this same file is about to publish » from « it reads nothing ».
        """
        by_name = {d["name"]: d["id"] for d in sources.list_databases()}
        plan, refused = [], []
        # PARTS BEFORE THE COMBINATION THAT JOINS THEM. A bundle that carries a composition together
        # with the views it is built from used to be refused outright: recipes were checked against what
        # was already stored, and the parts in the same file had not been written yet. Ordering is
        # enough here because a composition may not join another composition — compose.check_recipe
        # refuses that — so the graph is only ever one level deep.
        records = sorted(records, key=lambda rec: 1 if rec.get("compose") else 0)
        planned: dict[str, dict] = {}
        for rec in records:
            vid = f'{rec["schema_name"]}.{rec["object_name"]}'
            db_id = by_name.get(rec["connection"]) if rec.get("connection") else None
            if db_id is None and rec.get("database_id") is not None:
                # the name is what travels between instances; the id is only a hint, and only if it
                # still names a connection here
                db_id = int(rec["database_id"]) if int(rec["database_id"]) in by_name.values() else None
            if db_id is None:
                refused.append({"view_id": vid, "why": f'Connexion « {rec.get("connection") or rec.get("database_id")} » introuvable sur ce Superset.'})
                continue
            if not _may_use_database(db_id):
                refused.append({"view_id": vid, "why": "Vous n’avez pas accès à cette connexion."})
                continue
            known = _view(vid, include_disabled=True)
            if known and not _mine(known):
                refused.append({"view_id": vid, "why": "Cette vue appartient à quelqu’un d’autre, ou elle est déjà ouverte aux clients."})
                continue
            if known and not replace:
                refused.append({"view_id": vid, "why": "Cette vue existe déjà. Cochez « Remplacer » pour la mettre à jour."})
                continue
            # A COMPOSITION IMPORTS AS A COMPOSITION, or not at all. Its parts are resolved against what
            # is published HERE and re-validated, so a bundle cannot smuggle in a view it was not given.
            recipe = None
            if rec.get("compose"):
                member = {}
                for part in (rec["compose"].get("parts") or []):
                    pid = str(part.get("view") or "")
                    psrc = _view(pid, include_disabled=True)
                    if psrc and may_see_view(psrc) and psrc.get("enabled"):
                        member[pid] = psrc
                    elif pid in planned:
                        # a part this same file is about to create: it has passed every check above
                        # already, and this importer is the one creating it
                        member[pid] = planned[pid]
                try:
                    recipe = compose.check_recipe(rec["compose"], member)
                except Refused as exc:
                    refused.append({"view_id": vid, "why": exc.message})
                    continue
                saved = {c.get("name"): c for c in rec["columns"]}
                rec["columns"] = []
                for col in compose.catalogue(recipe, member):
                    said = saved.get(col["name"]) or {}
                    out_col = dict(col)
                    out_col["label"] = said.get("label") or col.get("label") or col["name"]
                    out_col["hidden"] = bool(said.get("hidden"))
                    rec["columns"].append(out_col)

            definition = None
            if rec.get("definition_sql"):
                try:
                    definition = (_check_imported(rec["definition_sql"], db_id) if is_imported({"view_id": vid})
                                  else check_definition(rec["definition_sql"], _backend_of(db_id)))
                except Refused as exc:
                    refused.append({"view_id": vid, "why": str(exc)})
                    continue
            audience = rec["audience"]
            if audience == "clients" and not may_release():
                audience = (known or {}).get("audience") or "team"
            record = {
                "view_id": vid, "database_id": db_id,
                "schema_name": rec["schema_name"], "object_name": rec["object_name"],
                "label": rec.get("label"), "description": rec.get("description"),
                "certified": rec.get("certified"),
                "max_rows": min(int(rec.get("max_rows") or HARD_MAX_ROWS), HARD_MAX_ROWS),
                "deny_raw_over": rec.get("deny_raw_over"),
                # A ROW COUNT IS THIS INSTANCE'S MEASUREMENT, NOT A CONTRACT TERM. `to_contract` writes
                # one into the file for a reader, and `from_contract` deliberately never reads it back.
                # Nulling it here lost it on every replace, and with it the « exiger un calcul au-delà
                # de » threshold, which cannot fire without an estimate.
                "row_estimate": (known or {}).get("row_estimate"),
                # a composed catalogue was just derived here and already carries which part each
                # column came from; the shaper is for columns a file described
                "columns": rec["columns"] if recipe else _shape_contract_columns(rec["columns"]),
                "domaine": rec.get("domaine"), "thematique": rec.get("thematique"),
                "audience": audience,
                "definition_sql": definition or ("" if not rec.get("definition_sql") else None),
                "compose": recipe,
                # Silence keeps, like every other field: a file that says nothing about export does not
                # switch it back on for a view whose export was deliberately turned off.
                "exportable": (bool(rec["exportable"]) if rec.get("exportable") is not None
                               else (bool(known["exportable"]) if known else True)),
                # A FILE DOES NOT DECIDE WHAT IS IN FRONT OF THE CLIENTS. A contract carries the
                # definition, the presentation and the filing; whether the view is currently published
                # is this instance's own decision, and a view withdrawn here stays withdrawn when its
                # contract is imported again. A view this Superset has never seen arrives published —
                # the audience clamp above already governs who that means.
                "enabled": bool(known["enabled"]) if known else True,
            }
            if not any(not c.get("hidden") for c in record["columns"]):
                refused.append({"view_id": vid, "why": "Ce contrat ne publie aucune colonne visible."})
                continue
            if not recipe:
                probe = _probe(record)
                if probe and not (offline_ok and probe in OFFLINE):
                    refused.append({"view_id": vid, "why": probe})
                    continue
            rules = None
            if rec.get("rules"):
                try:
                    if recipe:
                        raise Refused("Filtrez par rôle les vues combinées, pas leur combinaison.")
                    rules = access.clean_rows(rec["rules"], record["columns"])
                except Refused as exc:
                    refused.append({"view_id": vid, "why": exc.message})
                    continue
            planned[vid] = dict(record, view_id=vid, enabled=True)
            plan.append({"rules": rules, "record": record, "view_id": vid, "replacing": bool(known),
                         "audience": audience, "asked": rec["audience"],
                         "enabled": record["enabled"], "file": rec.get("file"),
                         "untested": probe if not recipe else None})
        return plan, refused, planned

    @bp.route("/api/published/import", methods=["POST"])
    def api_import():
        """Publish from a contract file.

        A contract decides presentation, filing and limits. It decides nothing about rights: the
        connection must be one this person may use, the relation must actually read, a written
        definition goes through the same refusals as one typed into the box, and « clients » is granted
        only to somebody who may release. `dry_run` answers what WOULD happen and writes nothing.
        """
        if not may_define():
            return deny("Réservé à l’équipe analytique et aux administrateurs.")
        body = request.get_json(silent=True) or {}
        dry = bool(body.get("dry_run"))
        replace = bool(body.get("replace"))
        try:
            records = store.from_contract(body.get("yaml") or "")
        except store.ContractError as exc:
            return deny(str(exc), 400)
        if len(records) > 200:
            return deny("Ce fichier contient trop de contrats (200 au maximum).", 400)
        plan, refused, _planned = _plan_views(records, replace)
        who = getattr(current_user, "username", "?")


        done = []
        if not dry:
            for item in plan:
                try:
                    _store_planned(item, who)
                    log.info("atelier: %s imported %s", who, item["view_id"])
                    done.append(item["view_id"])
                except PermissionError as exc:
                    refused.append({"view_id": item["view_id"], "why": str(exc)})
        return jsonify({
            "dry_run": dry,
            "ready": [{"view_id": p["view_id"], "label": p["record"]["label"], "replacing": p["replacing"],
                       "columns": len(p["record"]["columns"]), "audience": p["audience"], "rules": p["rules"],
                       "enabled": p["enabled"],
                       "downgraded": p["asked"] != p["audience"]} for p in plan],
            "refused": refused,
            "imported": done,
        })

    app.register_blueprint(bp)

    # ── the table, and the menu ───────────────────────────────────────────────────────────────────────
    with app.app_context():
        try:
            store.ensure_schema()
            published = len(store.all_views())
        except Exception:  # noqa: BLE001
            log.exception("atelier: its table could not be prepared — the pages will not work")
            published = 0

        from . import ANALYST_ROLES, CATEGORY, CLIENT_ROLES, MENU

        def already_there(entry_name: str) -> bool:
            for cat in (appbuilder.menu.menu or []):
                if cat.name == CATEGORY:
                    return any(child.name == entry_name for child in (cat.childs or []))
            return False

        for name, label, href, _who in MENU:
            if not already_there(name):
                appbuilder.add_link(name, href=href, label=label,
                                    category=CATEGORY, category_label=CATEGORY)

        # AND THE PERMISSION THAT MAKES THE ENTRY VISIBLE. `add_link` creates `menu_access` for us only
        # when the security manager is already wired, which it is not this early in the start-up: measured
        # 2026-12-21, the two entries appeared in the menu object and in no role, so even Admin saw nothing.
        # The kit's other add-on (studio/addon/sharpsight_bi.py) reconciles the same way, for the same
        # reason. Idempotent: FAB returns the existing rows when they are already there.
        #
        # WHO GETS WHICH ENTRY. Granting only Admin, as this did until 2026-12-23, means the layer built
        # for clients is visible to nobody but us. The two client entries therefore also go to every role
        # named in SHARPSIGHT_ATELIER_ROLES; « Vues publiées » does not, because that page decides what
        # the whole client audience may read. A menu entry is all a role receives: the pages themselves
        # check `may_publish()` on every administrative call, so a stray grant exposes a link, not data.
        granted = []
        wanted = {"client": CLIENT_ROLES, "analyst": ANALYST_ROLES}
        try:
            sm = appbuilder.sm
            admin = sm.find_role("Admin")
            found = {n: sm.find_role(n) for n in (*CLIENT_ROLES, *ANALYST_ROLES)}
            # The category itself has to reach everybody, or the entries hang under a heading no one sees.
            for name, _label, _href, who in (*MENU, (CATEGORY, None, None, ("client", "analyst"))):
                pv = sm.add_permission_view_menu("menu_access", name)
                if pv is None:
                    continue
                if admin is not None:
                    sm.add_permission_role(admin, pv)
                for audience in who:
                    for role_name in wanted[audience]:
                        role = found.get(role_name)
                        if role is None:
                            continue
                        sm.add_permission_role(role, pv)
                        granted.append(role_name)
            # FAB commits each grant itself; Superset 6.1's security manager has no `get_session`
            # (AttributeError, measured 2026-12-21) and asking for one is how this line used to fail.
            from superset.extensions import db as _db

            _db.session.commit()
        except Exception:  # noqa: BLE001
            log.exception("atelier: the menu entries exist but could not be granted")

        missing = [n for n in (*CLIENT_ROLES, *ANALYST_ROLES) if n not in granted]
        if missing:
            log.info("atelier: no such role, so nothing was granted to it: %s", ", ".join(missing))

    log.info("atelier: installed — %d menu entries under \u00ab %s \u00bb, %d published view(s)",
             len(MENU), CATEGORY, published)
