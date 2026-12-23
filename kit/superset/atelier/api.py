"""The routes, and who may reach them.

Two audiences, enforced separately:

  READING  — any signed-in person may open the Atelier and run a published view. They never choose a
             relation, a schema or a source; they choose among what was published.
  PUBLISHING — only someone who may already administer Superset's database connections. Publishing a view
             is an exposure decision, so it needs the same standing as creating the connection it reads.

Nothing here trusts a client string. See compiler.py for why that is structural rather than careful.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import math
import re
import time

from sqlalchemy import text

from . import exporters, sources, store
from .compiler import (
    HARD_MAX_ROWS,
    HARD_TIMEOUT_MS,
    Refused,
    compile_query,
    compile_totals,
    compile_values,
)

log = logging.getLogger("sharpsight.atelier")


#: What the database said → what the person reading the screen needs to know. A client cannot act on
#: "see the log", and an administrator cannot act on a message the client never reported.
_DB_REASONS = (
    ("permission denied", "Ces données ne sont pas accessibles : la connexion n’a pas le droit de les lire. "
                          "Contactez votre administrateur."),
    ("does not exist", "Ces données n’existent plus dans la source. Contactez votre administrateur."),
    ("undefined table", "Ces données n’existent plus dans la source. Contactez votre administrateur."),
    ("undefined column", "Une colonne n’existe plus dans la source. "
                         "Contactez votre administrateur."),
    ("timeout", "La requête a dépassé 30 secondes. Ajoutez un filtre ou retirez des colonnes."),
    ("canceling statement", "La requête a dépassé 30 secondes. Ajoutez un filtre ou retirez des colonnes."),
    ("could not connect", "La source est injoignable."),
    ("connection refused", "La source est injoignable."),
    ("authentication failed", "La source refuse les identifiants enregistrés pour cette connexion."),
)


def explain(exc: Exception) -> str:
    text_of = str(exc).lower()
    for needle, reason in _DB_REASONS:
        if needle in text_of:
            return reason
    return "La requête a échoué. Réessayez, puis contactez votre administrateur si le problème persiste."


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


def install(app) -> None:  # noqa: ANN001
    from flask import Blueprint, jsonify, redirect, render_template, request, send_file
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
        if may_publish():
            return True
        try:
            return bool(appbuilder.sm.has_access("menu_access", "Atelier de rapports"))
        except Exception:  # noqa: BLE001 — if we cannot establish it, the answer is no
            return False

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
                               may_publish=may_publish())

    @bp.route("/config/")
    def page_config():
        if not signed_in():
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may_publish():
            return redirect("/sharpsight/atelier/")
        return render_template("sharpsight/atelier_config.html", **spa_context(),
                               may_publish=may_publish())

    @bp.route("/rapports/")
    def page_reports():
        if not signed_in():
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may_read():
            return render_template("sharpsight/atelier_closed.html", **spa_context()), 403
        return render_template("sharpsight/atelier_rapports.html", **spa_context(),
                               may_publish=may_publish())

    # ── reading: what a client may use ────────────────────────────────────────────────────────────────
    @bp.route("/api/views")
    def api_views():
        stop = refuse_read()
        if stop:
            return stop
        out = []
        for v in store.all_views():
            out.append({
                "id": v["view_id"], "label": v["label"], "description": v.get("description"),
                "certified": v["certified"], "rows": v.get("row_estimate"),
                "relation": f'{v["schema_name"]}.{v["object_name"]}',
                "max_rows": v["max_rows"],
                "exportable": v.get("exportable", True),
                "columns": [c for c in v["columns"] if not c.get("hidden")],
            })
        return jsonify({"views": out, "hard_max_rows": HARD_MAX_ROWS, "may_publish": may_publish()})

    def _open(view):
        """The view's source, as an engine, or a Refused with a reason the client can read."""
        database = sources.get_database(view["database_id"])
        if database is None:
            raise Refused("La connexion de cette vue n’existe plus.", 400)
        return sources.engine_for(database)

    def _cap_time(conn, dialect: str) -> bool:
        """Ask the source to give up after HARD_TIMEOUT_MS. True when it was asked.

        Every tick of a checkbox runs a query, so a client clicking around a slow source would otherwise
        hold a worker until the web timeout. Each engine spells this differently and there is no portable
        form; what we cannot set, we report, so `run_meta` can say the query was not bounded rather than
        let the caller assume it was.
        """
        secs = max(1, HARD_TIMEOUT_MS // 1000)
        try:
            if dialect == "postgresql":
                # LOCAL: it ends with this transaction, so a pooled connection is handed back unchanged.
                conn.execute(text(f"set local statement_timeout = {HARD_TIMEOUT_MS}"))
            elif dialect == "mssql":
                conn.execute(text(f"set lock_timeout {HARD_TIMEOUT_MS}"))
            elif dialect in ("mysql", "mariadb"):
                conn.execute(text(f"set max_execution_time = {HARD_TIMEOUT_MS}"))
            elif dialect in ("hive", "sparksql", "yacht"):
                conn.execute(text(f"set hive.query.timeout.seconds = {secs}"))
            else:
                # Oracle bounds a query by a resource-manager plan, not by a session statement, and a
                # JDBC bridge takes it from the driver. Neither is ours to set from here.
                return False
        except Exception:  # noqa: BLE001 — a source that refuses the setting still answers the query
            log.warning("atelier: %s refused a query time limit", dialect)
            return False
        return True

    def _execute(engine, compiled):
        started = time.time()
        with engine.connect() as conn, conn.begin():
            bounded = _cap_time(conn, engine.dialect.name)
            result = conn.execute(compiled.statement(), compiled.params)
            names = list(result.keys())
            rows = result.fetchall()
        ms = int((time.time() - started) * 1000)
        if not bounded:
            log.info("atelier: %s takes no query time limit from us — %d ms", engine.dialect.name, ms)
        return names, rows[:compiled.cap], ms, len(rows) > compiled.cap

    @bp.route("/api/run", methods=["POST"])
    def api_run():
        stop = refuse_read()
        if stop:
            return stop
        body = request.get_json(silent=True) or {}
        view = store.get_view(body.get("view") or "")
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)

        columns = body.get("columns") or []
        filters = body.get("filters") or []
        wants_totals = bool(body.get("totals"))

        try:
            with _open(view) as engine:
                compiled = compile_query(view, engine, columns, filters, body.get("sort"),
                                         int(body.get("limit") or view["max_rows"]))
                names, rows, ms, truncated = _execute(engine, compiled)

                totals = None
                if wants_totals:
                    # Asked separately, and never fatal: a report is still a report without its total.
                    try:
                        tot = compile_totals(view, engine, columns, filters)
                        if tot is not None:
                            _n, trows, _ms, _cut = _execute(engine, tot)
                            if trows:
                                totals = [None] * len(columns)
                                for slot, (idx, _name, _agg) in enumerate(tot.measures):
                                    totals[idx] = _jsonable(trows[0][slot])
                    except Exception as exc:  # noqa: BLE001
                        log.warning("atelier: totals failed on %s: %s", view["view_id"], exc)
        except Refused as exc:
            return jsonify({"error": exc.message}), exc.status
        except Exception as exc:  # noqa: BLE001 — never a stack trace in the browser
            log.warning("atelier: run failed on %s: %s", view["view_id"], exc)
            return jsonify({"error": explain(exc)}), 500

        who = getattr(current_user, "username", "?")
        log.info("atelier: %s ran %s — %d cols, %d rows, %d ms",
                 who, view["view_id"], len(names), len(rows), ms)
        return jsonify({
            "columns": names,
            "rows": [[_jsonable(c) for c in r] for r in rows],
            # The statement names schemas and relations: it is for whoever publishes, not for a client.
            "sql": compiled.sql if may_publish() else None,
            "params": {k: str(v) for k, v in compiled.params.items()} if may_publish() else None,
            "grouped": compiled.grouped, "ms": ms,
            "truncated": truncated, "cap": compiled.cap,
            "totals": totals,
        })

    @bp.route("/api/values")
    def api_values():
        """The values a published column actually holds, for the filter picker.

        Measured trap this closes: the regions in this data carry the OLD administrative names, so a
        filter typed from today's map matches nothing — no error, no rows, no clue why.
        """
        stop = refuse_read()
        if stop:
            return stop
        view = store.get_view(request.args.get("view") or "")
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)
        try:
            with _open(view) as engine:
                compiled = compile_values(view, engine, request.args.get("column") or "",
                                          request.args.get("q") or None)
                _names, rows, _ms, capped = _execute(engine, compiled)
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

        view = store.get_view(payload.get("view") or "")
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)
        if view.get("exportable") is False:
            return deny("L’export n’est pas autorisé pour ces données.", 403)

        columns = payload.get("columns") or []
        filters = payload.get("filters") or []
        who = getattr(current_user, "username", "?")

        try:
            with _open(view) as engine:
                compiled = compile_query(view, engine, columns, filters, payload.get("sort"),
                                         int(payload.get("limit") or view["max_rows"]))
                _names, rows, ms, truncated = _execute(engine, compiled)
                totals = None
                tot = compile_totals(view, engine, columns, filters)
                if tot is not None:
                    _n, trows, _m, _cut = _execute(engine, tot)
                    if trows:
                        totals = [None] * len(columns)
                        for slot, (idx, _name, _agg) in enumerate(tot.measures):
                            totals[idx] = _jsonable(trows[0][slot])
        except Refused as exc:
            return deny(exc.message, exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: export failed on %s: %s", view["view_id"], exc)
            return deny(explain(exc), 500)

        values = [[_jsonable(c) for c in r] for r in rows]
        build = exporters.to_xlsx if shape == "xlsx" else exporters.to_csv
        buf = build(view, columns, values, totals, filters, who, truncated, compiled.cap)

        stem = re.sub(r"[^\w\-]+", "-", (payload.get("name") or view["view_id"]), flags=re.UNICODE).strip("-")
        name = f"{stem or 'rapport'}-{dt.datetime.now():%Y%m%d-%H%M}.{shape}"
        log.info("atelier: %s exported %s as %s — %d rows%s, %d ms",
                 who, view["view_id"], shape, len(rows), " (TRUNCATED)" if truncated else "", ms)
        return send_file(
            buf, as_attachment=True, download_name=name,
            mimetype=("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                      if shape == "xlsx" else "text/csv"),  # Flask appends the charset itself
        )

    # ── saved reports ─────────────────────────────────────────────────────────────────────────────────
    @bp.route("/api/reports", methods=["GET", "POST"])
    def api_reports():
        stop = refuse_read()
        if stop:
            return stop
        who = getattr(current_user, "username", "?")
        if request.method == "GET":
            everyone = request.args.get("scope") == "all" and may_publish()
            reports = store.all_reports() if everyone else store.reports_for(who)
            views = {v["view_id"]: v for v in store.all_views(include_disabled=True)}
            for r in reports:
                v = views.get(r["view_id"]) or {}
                r["mine"] = r["owner"] == who
                r["view_label"] = v.get("label")
                r["published"] = bool(v.get("enabled"))
                r["exportable"] = v.get("exportable", True)
            return jsonify({"reports": reports})

        body = request.get_json(silent=True) or {}
        state = body.get("state") or {}
        view = store.get_view(state.get("view") or "")
        if not view:
            return deny("Ces données ne sont plus publiées.", 400)

        # Compile before storing. A report that cannot be compiled is a report that will fail silently
        # the day somebody opens it, and a stored column that is no longer published is exactly the kind
        # of thing that outlives the decision to publish it.
        try:
            database = sources.get_database(view["database_id"])
            if database is None:
                return deny("La connexion de cette vue n’existe plus.", 400)
            with sources.engine_for(database) as engine:
                compile_query(view, engine, state.get("columns") or [], state.get("filters") or [],
                              state.get("sort"), int(state.get("limit") or view["max_rows"]))
        except Refused as exc:
            return deny(f"Ce rapport ne peut pas être enregistré : {exc.message}", exc.status)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: report check failed: %s", exc)
            return deny(explain(exc), 500)

        try:
            saved = store.save_report(body.get("slug"), body.get("name") or "Rapport", who,
                                      view["view_id"], state)
        except PermissionError as exc:
            return deny(str(exc), 403)
        return jsonify(saved)

    @bp.route("/api/reports/<slug>", methods=["GET", "DELETE"])
    def api_report(slug: str):
        stop = refuse_read()
        if stop:
            return stop
        who = getattr(current_user, "username", "?")
        if request.method == "DELETE":
            return jsonify({"ok": store.delete_report(slug, who)})

        # An administrator may open anybody's report. Changing or deleting it stays with its owner.
        report = store.get_report(slug, None if may_publish() else who)
        if not report:
            return deny("Rapport introuvable.", 404)
        report["mine"] = report["owner"] == who

        # Re-check it against what is published TODAY, and say so plainly rather than failing later.
        # This is the answer to "withdrawing a view silently breaks the reports built on it".
        view = store.get_view(report["view_id"])
        report["stale"] = None
        if not view:
            report["stale"] = (f"La vue « {report['view_id']} » n’est plus publiée. "
                               "Ce rapport ne peut plus être ouvert.")
        else:
            published = {c["name"] for c in view.get("columns", []) if not c.get("hidden")}
            missing = [c.get("name") for c in (report["state"].get("columns") or [])
                       if c.get("name") not in published]
            if missing:
                report["stale"] = ("Ces colonnes ne sont plus publiées : "
                                   + ", ".join(f"« {m} »" for m in missing) + ".")
        return jsonify(report)

    # ── publishing: what an administrator configures ──────────────────────────────────────────────────
    @bp.route("/api/sources")
    def api_sources():
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
        return jsonify({"databases": sources.list_databases()})

    @bp.route("/api/sources/<int:database_id>/schemas")
    def api_schemas(database_id: int):
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
        try:
            return jsonify({"schemas": sources.list_schemas(database_id)})
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: schemas failed on database %s: %s", database_id, exc)
            return jsonify({"error": "La source n’a pas répondu."}), 502

    @bp.route("/api/sources/<int:database_id>/relations")
    def api_relations(database_id: int):
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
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

    @bp.route("/api/sources/<int:database_id>/describe")
    def api_describe(database_id: int):
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
        schema, name = request.args.get("schema", ""), request.args.get("name", "")
        existing = store.get_view(f"{schema}.{name}", include_disabled=True)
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
        try:
            with sources.engine_for(database) as engine:
                relation = (f'{sources.quote(engine, record["schema_name"])}.'
                            f'{sources.quote(engine, record["object_name"])}')
                names = [c["name"] for c in record["columns"] if not c.get("hidden")][:25]
                picked = ", ".join(sources.quote(engine, n) for n in names) or "*"
                top, tail = ("top (1) ", "") if getattr(engine.dialect, "name", "") == "mssql" \
                    else ("", "\nfetch first 1 rows only" if getattr(engine.dialect, "name", "") == "oracle"
                          else "\nlimit 1")
                with engine.connect() as conn:
                    conn.execute(text(f"select {top}{picked} from {relation}{tail}")).fetchall()
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: publish probe failed on %s.%s: %s",
                        record["schema_name"], record["object_name"], exc)
            if "permission denied" in str(exc).lower():
                return (f'La connexion « {database.database_name} » n’a pas le droit de lire '
                        f'{record["schema_name"]}.{record["object_name"]}. Choisissez une autre connexion.')
            return f"Publication impossible. {explain(exc)}"
        return None

    @bp.route("/api/published", methods=["GET", "POST"])
    def api_published():
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
        if request.method == "GET":
            names = {d["id"]: d["name"] for d in sources.list_databases()}
            used = store.report_counts()
            views = store.all_views(include_disabled=True)
            for v in views:
                v["database_name"] = names.get(v["database_id"])
                v["reports"] = used.get(v["view_id"], 0)
            return jsonify({"views": views})
        body = request.get_json(silent=True) or {}
        for field in ("database_id", "schema_name", "object_name"):
            if not body.get(field):
                return deny(f"Champ manquant : {field}.", 400)
        columns = [c for c in (body.get("columns") or []) if c.get("name")]
        if not any(not c.get("hidden") for c in columns):
            return deny("Publiez au moins une colonne visible.", 400)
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
        }
        # PROVE IT CAN BE READ BEFORE PUBLISHING IT. Superset listing a relation means the connection
        # may see it in the catalogue, not that it may select from it. We published `bi.dim_region` this
        # way on 2026-12-21 and every client query died with "permission denied for schema bi" — the
        # failure landed on the client, hours after the mistake was made, as an error about a log file.
        probe = _probe(record)
        if probe:
            return deny(probe, 400)

        record["exportable"] = bool(body.get("exportable", True))
        return jsonify(store.upsert(record, getattr(current_user, "username", "?")))

    @bp.route("/api/published/<path:view_id>/enabled", methods=["POST"])
    def api_enabled(view_id: str):
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
        body = request.get_json(silent=True) or {}
        store.set_enabled(view_id, bool(body.get("enabled")), getattr(current_user, "username", "?"))
        return jsonify({"ok": True})

    @bp.route("/api/published/<path:view_id>/contract")
    def api_contract(view_id: str):
        """The same decision as a registry YAML, so it can be committed beside the governed files."""
        if not may_publish():
            return deny("Réservé aux administrateurs des connexions.")
        view = store.get_view(view_id, include_disabled=True)
        if not view:
            return deny("Vue inconnue.", 404)
        return (store.to_contract(view), 200, {"Content-Type": "text/plain; charset=utf-8"})

    app.register_blueprint(bp)

    # ── the table, and the menu ───────────────────────────────────────────────────────────────────────
    with app.app_context():
        try:
            store.ensure_schema()
            published = len(store.all_views())
        except Exception:  # noqa: BLE001
            log.exception("atelier: its table could not be prepared — the pages will not work")
            published = 0

        from . import CATEGORY, CLIENT_ROLES, MENU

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
        try:
            sm = appbuilder.sm
            admin = sm.find_role("Admin")
            readers = [(n, sm.find_role(n)) for n in CLIENT_ROLES]
            for name, _label, _href, who in (*MENU, (CATEGORY, None, None, "client")):
                pv = sm.add_permission_view_menu("menu_access", name)
                if pv is None:
                    continue
                if admin is not None:
                    sm.add_permission_role(admin, pv)
                if who != "client":
                    continue
                for role_name, role in readers:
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

        missing = [n for n in CLIENT_ROLES if n not in granted]
        if missing:
            log.info("atelier: no such role, so nothing was granted to it: %s", ", ".join(missing))

    log.info("atelier: installed — %d menu entries under \u00ab %s \u00bb, %d published view(s)",
             len(MENU), CATEGORY, published)
