"""« Santé et usage de la plateforme » (dashboard 425, slug sante-graphiques-datasets): who uses what, how fresh the
data is, how long queries take (and which ones time out), what the platform holds, and what fails.

Run inside the Superset container, AFTER health-views.sql and platform-views.sql (and with health-sync.py scheduled):
  docker exec -i -e HEALTH_PW=… $C python - < build-health-dashboard.py
HEALTH_PW (the read-only login's password) is needed only the first time, to create the connection.

First run creates the connection « Santé Superset (lecture seule) » (postgresql as superset_health, which reads schema
health only), the datasets, the charts and the dashboard, tagged refresh:30m. Later runs REBUILD it in place (same id,
same address, same tags and roles): its charts are replaced, the datasets' columns are synced with the views, and the
layout and filters are written again.

v2 (2026-12-02): tabs, a reading guide, links, « Que faire », French column names, coloured states.
v3 (2026-12-05): renamed « Santé et usage de la plateforme »; new tabs Utilisation, Fraîcheur des données,
Performance et délais, Inventaire (platform_* views); the error tabs of v2 kept. v2 export:
/app/superset_home/health-dashboard-v2-20261205.zip
"""
import json
import os
import uuid

from flask import g

from superset.app import create_app

TITLE = "Santé et usage de la plateforme"
SLUG = "sante-graphiques-datasets"
CONN = "Santé Superset (lecture seule)"

LABELS = {
    # v2 error views
    "state": "État", "dashboard": "Tableau de bord", "dashboard_link": "Tableau de bord", "dashboard_links": "Tableaux de bord",
    "chart": "Graphique", "chart_link": "Graphique", "dataset": "Dataset", "dataset_link": "Dataset",
    "connection": "Connexion", "error_type": "Type d'erreur", "advice": "Que faire", "error": "Erreur",
    "last_error": "Dernière erreur", "last_error_at": "Dernière erreur le", "last_ok_at": "Dernier affichage réussi",
    "last_opened_at": "Dernière ouverture", "errors_7d": "Erreurs (7 j)", "errors_30d": "Erreurs (30 j)",
    "users_7d": "Utilisateurs touchés (7 j)", "viewers_30d": "Utilisateurs (30 j)", "charts": "Graphiques",
    "charts_in_error": "En erreur", "charts_no_dataset": "Sans dataset", "missing_charts": "Cartes vides",
    "summary": "Problèmes", "main_error": "Erreur principale (30 j)", "owners": "Propriétaires", "published": "Statut",
    "viz_type": "Type", "kind": "Type", "dttm": "Date", "user_name": "Utilisateur", "chart_id": "N° graphique",
    "dataset_id": "N° dataset", "dashboard_id": "N° tableau de bord", "n_dashboards": "Nb tableaux de bord",
    "has_error": "En erreur", "ok_30d": "Affichages réussis (30 j)", "state_rank": "Ordre",
    # v3 platform views
    "opens_7d": "Ouvertures (7 j)", "opens_30d": "Ouvertures (30 j)", "platform_opens_30d": "Via la plateforme (30 j)",
    "users_30d": "Utilisateurs (30 j)", "last_opened_by": "Ouvert en dernier par", "refresh_state": "Fraîcheur",
    "schedule": "Planification", "last_refresh_at": "Données du", "next_refresh_at": "Prochain rafraîchissement",
    "refresh_cached": "Requêtes en cache", "refresh_failing": "Requêtes en échec", "refresh_error": "Erreur du rafraîchissement",
    "queries_30d": "Requêtes (30 j)", "cache_pct": "% depuis le cache", "avg_s": "Attente moyenne (s)",
    "p95_s": "95 % en moins de (s)", "max_s": "Plus longue (s)", "slow_30d": "> 1 min (30 j)", "timeouts_30d": "> 5 min (30 j)",
    "health_state": "Santé", "health_summary": "Problèmes", "changed_on": "Modifié le", "created_on": "Créé le",
    "day": "Jour", "channel": "Canal", "hour": "Heure", "weekday": "Jour de la semaine", "n": "Requêtes",
    "n_cached": "Depuis le cache", "total_s": "Temps total (s)", "n_10s": "> 10 s", "n_60s": "> 1 min", "n_300s": "> 5 min",
    "last_slow_day": "Dernière lenteur", "last_read_at": "Dernière lecture réussie", "failed_at": "Échec le",
    "fails": "Échecs de suite", "seen_at": "Enregistrée le", "backend": "Type de base", "server": "Serveur",
    "datasets": "Datasets", "datasets_unused": "Datasets inutilisés", "charts_off_dash": "Graphiques hors tableau de bord",
    "dashboards": "Tableaux de bord", "refresh_requests": "Requêtes rafraîchies", "oldest_data_at": "Donnée la plus ancienne",
    "full_name": "Nom", "roles": "Rôles", "active": "Compte", "last_login": "Dernière connexion",
    "dashboards_30d": "Tableaux de bord ouverts (30 j)", "last_dashboard": "Dernier tableau de bord ouvert",
    "week": "Semaine",
}
DTTM = {"dttm", "last_error_at", "last_ok_at", "last_opened_at", "changed_on", "created_on", "last_refresh_at",
        "next_refresh_at", "day", "last_slow_day", "last_read_at", "failed_at", "seen_at", "oldest_data_at", "last_login",
        "week"}
MAIN_DTTM = {"chart_events": "dttm", "platform_open": "dttm", "platform_query": "day", "platform_created": "week"}
TIMED = ("chart_events", "platform_open", "platform_query")     # what the « Période » filter acts on

GUIDE = """
<div style="font-size:14px;line-height:1.55">
<h3 style="margin:0 0 6px">Santé et usage de la plateforme</h3>
<b>Utilisation</b> : qui ouvre quels tableaux de bord, depuis Superset ou depuis la plateforme SharpSight ·
<b>Fraîcheur des données</b> : quand chaque tableau de bord a été rafraîchi, le prochain passage, les requêtes en échec ·
<b>Performance et délais</b> : temps d'attente, requêtes de plus d'1 min et de plus de 5 min (coupées par Superset) ·
<b>Inventaire</b> : connexions, datasets, graphiques, utilisateurs · <b>Erreurs</b> : ce que les utilisateurs ont vu échouer.<br>
Les noms en bleu sont des <b>liens</b> (nouvel onglet).
🔴 à corriger · 🟠 à surveiller · 🟢 bon · ⚪ inconnu / pas encore utilisé.
<span style="color:#888">Données recopiées toutes les 10 minutes, heure du Maroc. Canal « Rafraîchissement automatique » = les requêtes
que Superset fait seul la nuit (Oracle à 00:30) et toutes les 6 h pour les autres sources.</span>
</div>
""".strip()

DATASETS = ("dashboard_status", "chart_status", "dataset_status", "chart_events", "platform_kpi", "platform_dashboard",
            "platform_open", "platform_query", "platform_slow_chart", "platform_refresh", "platform_connection",
            "platform_user", "platform_created")

app = create_app()
with app.test_request_context():
    from superset import security_manager as sm
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    U, R = sm.user_model, sm.role_model
    admin = (db.session.query(U).join(U.roles).filter(R.name == "Admin", U.active.is_(True))
             .order_by(U.id).first())
    g.user = admin
    dash = db.session.query(Dashboard).filter_by(slug=SLUG).one_or_none()

    # ── the connection ──
    hdb = db.session.query(Database).filter_by(database_name=CONN).one_or_none()
    if hdb is None:
        hdb = Database(database_name=CONN, expose_in_sqllab=True, cache_timeout=300)
        hdb.set_sqlalchemy_uri(f"postgresql+psycopg2://superset_health:{os.environ['HEALTH_PW']}@devkit-db:5432/superset")
        db.session.add(hdb)
        db.session.flush()

    # ── the datasets (columns synced with the views every run) ──
    ds = {}
    for name in DATASETS:
        t = db.session.query(SqlaTable).filter_by(table_name=name, schema="health", database_id=hdb.id).one_or_none()
        if t is None:
            t = SqlaTable(table_name=name, schema="health", database=hdb, owners=[admin])
            db.session.add(t)
            db.session.flush()
        t.fetch_metadata()
        for col in t.columns:
            col.verbose_name = LABELS.get(col.column_name, col.verbose_name)
            if col.column_name in DTTM:
                col.is_dttm = True
        if name in MAIN_DTTM:
            t.main_dttm_col = MAIN_DTTM[name]
        ds[name] = t
    db.session.flush()

    # ── the old charts go (a rebuild replaces them all) ──
    if dash is not None:
        old = list(dash.slices)
        dash.slices = []
        db.session.flush()
        for s in old:
            db.session.delete(s)
        db.session.flush()

    def metric(label, sql="COUNT(*)"):
        return {"expressionType": "SQL", "sqlExpression": sql, "label": label, "optionName": "m_" + uuid.uuid4().hex[:8]}

    def where(expr):
        return {"expressionType": "SQL", "sqlExpression": expr, "clause": "WHERE",
                "filterOptionName": "f_" + uuid.uuid4().hex[:8]}

    def timefilter(dataset):
        # the slot the « Période » filter fills (Superset 6: a TEMPORAL_RANGE filter on the time column)
        return {"expressionType": "SIMPLE", "subject": MAIN_DTTM[dataset], "operator": "TEMPORAL_RANGE",
                "comparator": "No filter", "clause": "WHERE", "filterOptionName": "f_" + uuid.uuid4().hex[:8]}

    def chart(name, dataset, viz, description=None, filters=(), **params):
        af = [where(f) for f in filters]
        if dataset in TIMED:
            af.append(timefilter(dataset))
        p = {"viz_type": viz, "datasource": f"{ds[dataset].id}__table", "adhoc_filters": af, **params}
        s = Slice(slice_name=name, viz_type=viz, datasource_type="table", datasource_id=ds[dataset].id,
                  params=json.dumps(p), owners=[admin], description=description)
        db.session.add(s)
        db.session.flush()
        s._dataset = dataset
        return s

    def table(name, dataset, columns, filters, order, limit, description=None):
        return chart(name, dataset, "table", description=description, filters=filters, query_mode="raw",
                     all_columns=columns, order_by_cols=[json.dumps([c, asc]) for c, asc in order], row_limit=limit,
                     include_search=True, allow_render_html=True, table_timestamp_format="%d/%m/%Y %H:%M",
                     server_pagination=False, page_length=25, show_cell_bars=False)

    def big(name, dataset, label, sql, subheader, filters=()):
        return chart(name, dataset, "big_number_total", filters=filters, metric=metric(label, sql), subheader=subheader,
                     header_font_size=0.4, subheader_font_size=0.15)

    def kpi(name, label, sql, subheader):
        return big(name, "platform_kpi", label, sql, subheader)

    def bars(name, dataset, x, metrics, groupby=(), filters=(), horizontal=False, stack=True, limit=10000, **extra):
        p = dict(x_axis=x, metrics=metrics, groupby=list(groupby), row_limit=limit, show_legend=bool(groupby),
                 legendOrientation="bottom", rich_tooltip=True, x_axis_title="", y_axis_title="")
        if x in DTTM:
            p["time_grain_sqla"] = "P1D" if x == "day" or x == "dttm" else "P1W"
        if stack:
            p["stack"] = "Stack"
        if horizontal:
            p.update(orientation="horizontal", x_axis_sort=metrics[0]["label"], x_axis_sort_asc=False, show_value=True)
        p.update(extra)
        return chart(name, dataset, "echarts_timeseries_bar", filters=filters, **p)

    D30 = "dttm > health.now_local() - interval '30 days'"
    c = {}
    # ── Vue d'ensemble ──
    c["k_opens"] = kpi("Ouvertures de tableaux de bord (7 jours)", "Ouvertures", "SUM(opens_7d)", "toutes origines, 7 derniers jours")
    c["k_users"] = kpi("Utilisateurs Superset actifs (7 jours)", "Utilisateurs", "SUM(users_7d)", "comptes personnels ayant ouvert un tableau de bord")
    c["k_platform"] = kpi("Ouvertures depuis la plateforme SharpSight (7 jours)", "Plateforme", "SUM(platform_opens_7d)", "pages ouvertes via SharpSight")
    c["k_t300"] = kpi("Requêtes de plus de 5 minutes (7 jours)", "> 5 min", "SUM(timeouts_7d)", "coupées ou presque par Superset")
    c["k_rfail"] = kpi("Requêtes de rafraîchissement en échec", "En échec", "SUM(refresh_failing)", "leurs données ne se mettent plus à jour")
    c["k_dash"] = kpi("Tableaux de bord à corriger", "À corriger", "SUM(dashboards_to_fix)", "graphique en erreur, sans dataset ou carte vide")
    c["opens_day"] = bars("Ouvertures par jour et par canal", "platform_open", "dttm", [metric("Ouvertures")], ["channel"])
    c["top_dash"] = bars("Tableaux de bord les plus ouverts", "platform_open", "dashboard", [metric("Ouvertures")],
                         horizontal=True, stack=False, limit=15)
    c["t_dash_todo"] = table(
        "Tableaux de bord à vérifier", "dashboard_status",
        ["state", "dashboard_link", "summary", "main_error", "advice", "users_7d", "last_error_at", "owners"],
        ["state_rank <= 2"], [("state_rank", True), ("errors_7d", False)], 500,
        "Tableaux de bord avec un problème maintenant (🔴) ou des erreurs vues cette semaine (🟠).")
    # ── Utilisation ──
    c["t_usage"] = table(
        "Utilisation par tableau de bord", "platform_dashboard",
        ["dashboard_link", "published", "opens_7d", "opens_30d", "platform_opens_30d", "users_30d", "last_opened_at",
         "last_opened_by", "owners", "created_on"],
        [], [("opens_30d", False), ("last_opened_at", False)], 1000,
        "Ouvertures = pages chargées. « Via la plateforme » = ouvertes depuis SharpSight. En bas : jamais ouverts depuis 30 jours.")
    c["heat"] = chart("Quand les tableaux de bord sont ouverts", "platform_open", "heatmap_v2", x_axis="hour",
                      groupby="weekday", metric=metric("Ouvertures"), sort_x_axis="alpha_asc", sort_y_axis="alpha_asc",
                      normalize_across="heatmap", linear_color_scheme="blue_white_yellow", show_values=True,
                      show_legend=False, row_limit=10000, legend_type="continuous", xscale_interval=1, yscale_interval=1)
    c["t_users"] = table(
        "Utilisateurs", "platform_user",
        ["user_name", "full_name", "channel", "roles", "opens_30d", "dashboards_30d", "last_opened_at", "last_dashboard",
         "last_login", "errors_30d", "active"],
        [], [("opens_30d", False)], 500, "Chaque compte : ce qu'il ouvre, sa dernière connexion, les erreurs qu'il a vues.")
    c["t_opens"] = table(
        "Journal des ouvertures", "platform_open", ["dttm", "user_name", "channel", "dashboard_link"],
        [], [("dttm", False)], 2000, "Chaque tableau de bord ouvert, le plus récent en premier.")
    # ── Fraîcheur des données ──
    c["k_age"] = kpi("Âge de la plus vieille donnée Oracle (heures)", "Heures", "MAX(oracle_data_age_h)",
                     "normal : moins de 24 h (rafraîchi chaque nuit à 00:30)")
    c["k_req"] = kpi("Requêtes gardées à jour par le rafraîchissement", "Requêtes", "SUM(refresh_requests)",
                     "chaque graphique × filtre déjà vu sur un tableau de bord")
    c["k_rfail2"] = kpi("Requêtes de rafraîchissement en échec ", "En échec", "SUM(refresh_failing)", "voir la liste ci-dessous")
    c["t_fresh"] = table(
        "Fraîcheur par tableau de bord", "platform_dashboard",
        ["refresh_state", "dashboard_link", "connection", "schedule", "last_refresh_at", "next_refresh_at",
         "refresh_cached", "refresh_failing", "refresh_error"],
        ["refresh_state <> '⚪ Jamais rafraîchi'"], [("refresh_state", True), ("last_refresh_at", True)], 500,
        "« Données du » = la plus ancienne donnée affichée. 🔴 des requêtes échouent (leur graphique garde ses anciennes données). "
        "Un tableau de bord jamais ouvert n'est pas encore rafraîchi.")
    c["t_rfail"] = table(
        "Requêtes de rafraîchissement en échec", "platform_refresh",
        ["dashboard_link", "chart_link", "connection", "dataset", "error_type", "failed_at", "fails", "last_read_at", "error"],
        ["state_rank = 1"], [("failed_at", False)], 2000,
        "« Délai dépassé » : la requête dure plus de 5 min ; Superset l'abandonne et le graphique garde ses données d'avant.")
    c["refresh_time"] = bars("Temps de requêtes du rafraîchissement automatique, par nuit et par connexion (minutes)",
                             "platform_query", "day", [metric("Minutes", "SUM(total_s) / 60.0")], ["connection"],
                             ["channel = 'Rafraîchissement automatique'"])
    # ── Performance et délais ──
    c["k_wait"] = kpi("Attente moyenne d'un graphique (7 jours, secondes)", "Secondes", "MAX(avg_wait_s_7d)",
                      "pour les lecteurs (hors rafraîchissement)")
    c["k_cache"] = kpi("Graphiques servis depuis le cache (7 jours, %)", "%", "MAX(cache_pct_7d)", "le reste a interrogé la source")
    c["k_slow"] = kpi("Requêtes de plus d'1 minute (7 jours)", "> 1 min", "SUM(slow_7d)", "toutes origines")
    c["k_t300b"] = kpi("Requêtes de plus de 5 minutes (7 jours) ", "> 5 min", "SUM(timeouts_7d)", "limite de Superset : 300 s")
    c["t300_day"] = bars("Requêtes de plus de 5 minutes par jour et par connexion", "platform_query", "day",
                         [metric("> 5 min", "SUM(n_300s)")], ["connection"], ["n_300s > 0"])
    c["wait_day"] = chart("Attente moyenne par jour et par canal (secondes)", "platform_query", "echarts_timeseries_line",
                          x_axis="day", time_grain_sqla="P1D", metrics=[metric("Attente (s)", "SUM(total_s) / NULLIF(SUM(n), 0)")],
                          groupby=["channel"], row_limit=10000, show_legend=True, legendOrientation="bottom",
                          rich_tooltip=True, x_axis_title="", y_axis_title="")
    c["t_slow"] = table(
        "Graphiques les plus lents (30 jours)", "platform_slow_chart",
        ["state", "chart_link", "dashboard_links", "connection", "dataset", "n", "avg_s", "p95_s", "max_s", "n_60s",
         "n_300s", "last_slow_day", "advice"],
        ["state_rank <= 3"], [("state_rank", True), ("n_300s", False), ("max_s", False)], 2000,
        "Toutes origines confondues (le rafraîchissement de nuit compris : c'est lui qui interroge vraiment les sources).")
    c["t_dperf"] = table(
        "Performance par tableau de bord (30 jours)", "platform_dashboard",
        ["dashboard_link", "connection", "queries_30d", "cache_pct", "avg_s", "p95_s", "max_s", "slow_30d", "timeouts_30d"],
        ["queries_30d > 0 or timeouts_30d > 0"], [("timeouts_30d", False), ("max_s", False)], 500,
        "Requêtes, cache et attente : côté lecteurs. Plus longue, > 1 min, > 5 min : toutes origines.")
    # ── Inventaire ──
    c["k_ndash"] = kpi("Tableaux de bord", "Tableaux de bord", "SUM(dashboards)", "au total")
    c["k_ncharts"] = kpi("Graphiques", "Graphiques", "SUM(charts)", "au total (beaucoup hors tableau de bord)")
    c["k_nds"] = kpi("Datasets", "Datasets", "SUM(datasets)", "au total")
    c["k_nconn"] = kpi("Connexions", "Connexions", "SUM(connections)", "bases de données")
    c["k_nusers"] = kpi("Comptes actifs", "Comptes", "SUM(users_active)", "utilisateurs et comptes techniques")
    c["t_conn"] = table(
        "Connexions", "platform_connection",
        ["connection", "backend", "server", "dashboards", "datasets", "datasets_unused", "charts", "charts_off_dash",
         "queries_30d", "avg_s", "p95_s", "timeouts_30d", "refresh_requests", "refresh_failing", "last_refresh_at", "errors_30d"],
        [], [("charts", False)], 100,
        "Ce que chaque base porte et comment elle répond. Datasets inutilisés = ni graphique ni filtre.")
    c["created"] = bars("Créations par semaine", "platform_created", "week", [metric("Créés", "SUM(n)")], ["kind"],
                        ["week > now() - interval '180 days'"])
    # ── Erreurs (v2) ──
    c["t_dash_all"] = table(
        "Tous les tableaux de bord", "dashboard_status",
        ["state", "dashboard_link", "published", "charts", "charts_in_error", "charts_no_dataset", "missing_charts",
         "errors_7d", "errors_30d", "viewers_30d", "last_opened_at", "main_error", "owners"],
        [], [("state_rank", True), ("errors_30d", False)], 1000,
        "Chaque tableau de bord : ce qui est cassé maintenant et ce que ses utilisateurs ont vu échouer.")
    c["t_charts"] = table(
        "Graphiques à corriger", "chart_status",
        ["state", "chart_link", "dashboard_links", "error_type", "advice", "last_error", "last_error_at", "dataset",
         "connection", "errors_30d"],
        ["state_rank in (1, 2, 3)"], [("state_rank", True), ("last_error_at", False)], 5000,
        "🔴 en erreur au dernier affichage ou sans dataset ; 🟠 a eu des erreurs ce mois-ci mais s'affiche de nouveau.")
    c["t_ds"] = table(
        "Datasets à corriger", "dataset_status",
        ["state", "dataset_link", "connection", "kind", "charts", "charts_in_error", "error_type", "advice",
         "last_error", "last_error_at"],
        ["state_rank <> 4"], [("state_rank", True), ("charts_in_error", False)], 5000,
        "⚪ Sans graphique : avant de supprimer, vérifier qu'aucune carte intégrée (iframe) ne le lit par son nom.")
    c["t_events"] = table(
        "Dernières erreurs vues", "chart_events",
        ["dttm", "user_name", "dashboard_link", "chart_link", "error_type", "error", "advice", "connection"],
        ["has_error"], [("dttm", False)], 1000, "Chaque affichage en erreur, le plus récent en premier.")

    # ── the layout: a guide, then tabs ──
    pos = {"DASHBOARD_VERSION_KEY": "v2",
           "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
           "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
           "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": TITLE}}}

    def row(rid, parents):
        pos[rid] = {"type": "ROW", "id": rid, "children": [], "parents": parents,
                    "meta": {"background": "BACKGROUND_TRANSPARENT"}}
        return pos[rid]

    r = row("ROW-health-guide", ["ROOT_ID", "GRID_ID"])
    pos["GRID_ID"]["children"].append(r["id"])
    pos["MARKDOWN-health-guide"] = {"type": "MARKDOWN", "id": "MARKDOWN-health-guide", "children": [],
                                    "parents": ["ROOT_ID", "GRID_ID", r["id"]],
                                    "meta": {"width": 12, "height": 24, "code": GUIDE}}
    r["children"].append("MARKDOWN-health-guide")

    pos["TABS-health"] = {"type": "TABS", "id": "TABS-health", "children": [], "parents": ["ROOT_ID", "GRID_ID"]}
    pos["GRID_ID"]["children"].append("TABS-health")
    tabs = [
        ("Vue d'ensemble", [(["k_opens", "k_users", "k_platform", "k_t300", "k_rfail", "k_dash"], [2] * 6, 20),
                            (["opens_day", "top_dash"], [7, 5], 55), (["t_dash_todo"], [12], 55)]),
        ("Utilisation", [(["t_usage"], [12], 80), (["heat", "t_users"], [5, 7], 70), (["t_opens"], [12], 70)]),
        ("Fraîcheur des données", [(["k_age", "k_req", "k_rfail2"], [4, 4, 4], 20), (["t_fresh"], [12], 75),
                                   (["t_rfail"], [12], 70), (["refresh_time"], [12], 55)]),
        ("Performance et délais", [(["k_wait", "k_cache", "k_slow", "k_t300b"], [3, 3, 3, 3], 20),
                                   (["t300_day", "wait_day"], [6, 6], 55), (["t_slow"], [12], 80), (["t_dperf"], [12], 70)]),
        ("Inventaire", [(["k_ndash", "k_ncharts", "k_nds", "k_nconn", "k_nusers"], [3, 3, 2, 2, 2], 20),
                        (["t_conn"], [12], 60), (["created"], [12], 50)]),
        ("Erreurs : tableaux de bord", [(["t_dash_all"], [12], 110)]),
        ("Erreurs : graphiques", [(["t_charts"], [12], 110)]),
        ("Erreurs : datasets", [(["t_ds"], [12], 110)]),
        ("Journal des erreurs", [(["t_events"], [12], 110)]),
    ]
    for ti, (text, rows) in enumerate(tabs):
        tid = f"TAB-health-{ti}"
        pos["TABS-health"]["children"].append(tid)
        tparents = ["ROOT_ID", "GRID_ID", "TABS-health"]
        pos[tid] = {"type": "TAB", "id": tid, "children": [], "parents": tparents,
                    "meta": {"text": text, "defaultText": text, "placeholder": text}}
        for ri, (keys, widths, height) in enumerate(rows):
            rr = row(f"ROW-health-{ti}-{ri}", tparents + [tid])
            pos[tid]["children"].append(rr["id"])
            for k, w in zip(keys, widths):
                cid = f"CHART-health-{k}"
                rr["children"].append(cid)
                pos[cid] = {"type": "CHART", "id": cid, "children": [], "parents": tparents + [tid, rr["id"]],
                            "meta": {"width": w, "height": height, "chartId": c[k].id, "sliceName": c[k].slice_name,
                                     "uuid": str(c[k].uuid)}}
    placed = {k for _, rows in tabs for keys, _, _ in rows for k in keys}
    assert placed == set(c), f"charts not placed: {set(c) - placed}"

    # ── the filters: each acts only on charts whose dataset has its column ──
    all_ids = [s.id for s in c.values()]

    def on(*datasets):
        return [s.id for s in c.values() if s._dataset in datasets]

    def nfilter(fid, name, dataset, column, scope, description=""):
        return {"id": fid, "name": name, "filterType": "filter_select", "type": "NATIVE_FILTER",
                "targets": [{"datasetId": ds[dataset].id, "column": {"name": column}}],
                "controlValues": {"multiSelect": True, "enableEmptyFilter": False, "defaultToFirstItem": False,
                                  "inverseSelection": False, "searchAllOptions": False},
                "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
                "cascadeParentIds": [], "description": description,
                "scope": {"rootPath": ["ROOT_ID"], "excluded": [i for i in all_ids if i not in scope]},
                "chartsInScope": scope}

    timed = on(*TIMED)
    filters = [
        nfilter("NATIVE_FILTER-health-dash", "Tableau de bord", "platform_dashboard", "dashboard",
                on("platform_dashboard", "platform_open", "platform_query", "platform_refresh", "dashboard_status", "chart_events"),
                "Limiter à un ou plusieurs tableaux de bord"),
        nfilter("NATIVE_FILTER-health-conn", "Connexion", "platform_connection", "connection",
                on("platform_query", "platform_refresh", "platform_slow_chart", "platform_connection", "chart_status",
                   "dataset_status", "chart_events"), "La base de données interrogée"),
        nfilter("NATIVE_FILTER-health-channel", "Canal", "platform_open", "channel",
                on("platform_open", "platform_query", "platform_user"),
                "Superset direct, plateforme SharpSight ou rafraîchissement automatique"),
        nfilter("NATIVE_FILTER-health-type", "Type d'erreur", "chart_events", "error_type",
                on("chart_events", "chart_status", "dataset_status"), "Oracle, délai dépassé, SQL invalide…"),
        {"id": "NATIVE_FILTER-health-time", "name": "Période", "filterType": "filter_time", "type": "NATIVE_FILTER",
         "targets": [{}], "controlValues": {}, "cascadeParentIds": [],
         "description": "Pour les courbes et les journaux (les chiffres « 7 j » / « 30 j » gardent leur fenêtre)",
         "defaultDataMask": {"extraFormData": {"time_range": "Last month"}, "filterState": {"value": "Last month"}},
         "scope": {"rootPath": ["ROOT_ID"], "excluded": [i for i in all_ids if i not in timed]},
         "chartsInScope": timed},
    ]
    meta = {"native_filter_configuration": filters, "refresh_frequency": 0, "color_scheme": "",
            "cross_filters_enabled": False, "timed_refresh_immune_slices": [], "expanded_slices": {},
            "label_colors": {}, "shared_label_colors": [], "color_scheme_domain": []}

    created = dash is None
    if created:
        dash = Dashboard(dashboard_title=TITLE, slug=SLUG, published=True, owners=[admin])
        db.session.add(dash)
    dash.dashboard_title = TITLE
    dash.position_json = json.dumps(pos)
    dash.json_metadata = json.dumps(meta)
    dash.slices = list(c.values())
    db.session.commit()

    tagged = "tags kept"
    if created:
        try:
            from superset.daos.tag import TagDAO
            from superset.tags.models import ObjectType

            TagDAO.create_custom_tagged_objects(ObjectType.dashboard, dash.id, ["refresh:30m"])
            db.session.commit()
            tagged = "tagged refresh:30m"
        except Exception as ex:  # noqa: BLE001
            db.session.rollback()
            tagged = f"NOT tagged ({ex}) — add the tag refresh:30m in its properties"
    print(f"RESULT dashboard {dash.id} « {TITLE} » {'created' if created else 'rebuilt'}: /superset/dashboard/{SLUG}/ —",
          f"{len(c)} charts, {len(filters)} filters, {len(tabs)} tabs, {tagged}")
    print("RESULT datasets:", {k: v.id for k, v in ds.items()}, "connection:", hdb.id)
