"""What SharpSight adds to Superset itself when the AI BI engine is on.

Superset is the interface. Every page here is a page of Superset's own: its top bar, its session, its theme,
and SharpSight's part below the bar. Nothing opens another application.

    SharpSight ▸ Projects            the projects, the step each is at, what is waiting on you, a new dashboard
               ▸ BI Factory          projects, gates, the checks of each validation      ┐
               ▸ Data Quality        governed datasets, dbt models and their tests       │ Superset dashboards
               ▸ Impact Analysis     what a change to a dataset or a metric would touch  │ over the engine's
               ▸ Releases            what was approved, by whom, and what shipped        │ own records
               ▸ Audit trail         every action, by whom, how it ended                 ┘
               ▸ Data models (dbt)   /sharpsight/data-models/: dbt's own site in a frame under the bar, the last
                                     build, the metrics catalogue, and how a model or a metric is changed

The dashboards are made by the engine through Superset's REST API, like any other dashboard. dbt's site is the
file `dbt docs generate` writes; the dbt-runner publishes it, with the build-status file of every build, into a
volume this container mounts read-only. /sharpsight/dbt-docs/ serves those files to the frame and nothing links
to it directly: on its own it has no top bar.

WHO SEES WHAT. An entry is shown to a person who may open what it leads to, and to nobody else. The rule is
SharpSight's — governance/registry/security/rbac.yaml, mounted here read-only — and it is the same rule the engine uses to
grant the dashboards (aibi/people.py, aibi/superset_view.py): a capability, held by a role, carried into
Superset as the role `sharpsight_<role>`.

    the Projects page and the Studio,
    the four dashboards of the factory   bi.generate, bi.approve_uat, bi.approve_prod or bi.publish
    the audit trail                      audit.read
    the Data models page                 a role that is granted at least one dataset, or one of the above —
                                         the engine refuses a model's schema to anyone else, so this does too

Superset's own permissions follow the same file (ADR 0026). The SharpSight menu and the extension's read
permission are given to the `sharpsight_*` roles, its write permission to the roles that work in the factory,
and all of it is taken back from Alpha and Gamma, which every
account of the kit holds and which therefore said nothing about who a person is. `can_decide` — approve, send
back, publish — is given only to the roles that hold a decision in rbac.yaml (today bi_reviewer and
bi_release_manager) and to the administrator. That permission only opens the door: who may decide on WHICH
version stays the engine's.

A person refused a page is told so in a sentence under the top bar, never with a bare 403 or a JSON body. An
administrator of Superset sees all of it. The routes check the rule themselves: hiding an entry is not what
protects a page.

Everything goes through Flask-AppBuilder's public API (`add_link`, a blueprint, the security manager) — the same
calls Superset makes for its own menu — so a Superset upgrade does not have to know about it.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

CATEGORY = "SharpSight"
ROLE_PREFIX = "sharpsight_"                       # aibi/people.py: an rbac.yaml role, as a Superset role
FACTORY = ("bi.generate", "bi.approve_uat", "bi.approve_prod", "bi.publish")
TRAIL = ("audit.read",)
# The capabilities a decision rests on (ADR 0026). A role holding one of them is given can_decide; no other is.
DECIDE = ("bi.approve_uat", "bi.approve_prod", "bi.publish", "bi.reject")
GENERATE = ("bi.generate",)
DBT_DOCS = "Data models (dbt)"
# The entry into the Studio: the projects of SharpSight, each opening its own workspace. A page of ours,
# not a dashboard — so its audience is stated here and nowhere else.
PROJECTS = "Projects"
DATA_MODELS_PAGE = "/sharpsight/data-models/"
# name, French label, where it leads, the capabilities it is for (None: the documentation's own rule)
LINKS = (
    (PROJECTS, "Projets", "/sharpsight/projects/", FACTORY),
    ("BI Factory", "Fabrique BI", "/superset/dashboard/sharpsight-bi-factory/", FACTORY),
    ("Data Quality", "Qualité des données", "/superset/dashboard/sharpsight-data-quality/", FACTORY),
    ("Impact Analysis", "Analyse d’impact", "/superset/dashboard/sharpsight-impact-analysis/", FACTORY),
    ("Releases", "Livraisons", "/superset/dashboard/sharpsight-releases/", FACTORY),
    ("Audit trail", "Journal d’audit", "/superset/dashboard/sharpsight-audit-trail/", TRAIL),
    # the entry keeps its name, so the permission Superset already holds for it stays the same one
    (DBT_DOCS, "Modèles de données (dbt)", DATA_MODELS_PAGE, None),
)
# dbt's site is one file that reads these from beside it; nothing else in the volume is served
_DOCS_FILES = ("index.html", "manifest.json", "catalog.json")
# written by the dbt-runner on every build, passed or failed (engine/aibi/dbt_build.py, BUILD_STATUS)
BUILD_STATUS = "build-status.json"
# the Studio's own files, served as they are in the repository — named here, so that nothing else in that
# folder (its preview server, anything a developer leaves there) is reachable from Superset
STUDIO_FILES = ("studio.js", "view.js", "state.js", "api.js", "ui.js", "review.js", "studio.css", "review.css")
# Superset's own extensions API, and the one sharpsight-bi.supx contributes (studio/extension/)
EXTENSION_APIS = ("ExtensionsRestApi", "SharpSightBiApi")
EXTENSION_VIEW = "SharpSightBI"                   # the extension's class_permission_name
DECISION_PERMISSION = "can_decide"
# Superset's standard roles. Every account of the kit holds one of them (people.py gives Gamma), so a
# SharpSight permission granted to them would be granted to everybody.
STANDARD_ROLES = ("Alpha", "Gamma")
# A project made by tools/e2e.sh. The Projects page hides it unless asked: it is not anybody's work.
TEST_PROJECT_PREFIX = "end-to-end-check-"
# What a model name and a relation may be: nothing that leaves the frame's own address
_MODEL = re.compile(r"[A-Za-z0-9_]{1,120}")
_RELATION = re.compile(r"[A-Za-z0-9_\"]{1,120}(\.[A-Za-z0-9_\"]{1,120}){0,2}")

# Every sentence and label of these pages, in English. The French is the kit's translations' (OVERRIDES in
# kit/superset/sharpsight_translations.py, compiled into Superset's catalogue at image build), read through
# Flask-Babel — the same catalogue Superset's own strings and the Studio's language pack come from. A label
# with {name} is filled in by the page.
TEXT = {
    # the steps people are shown (ADR 0026), and their detail lines when the engine gives none
    "step_draft": "Draft", "step_review": "In review", "step_uat": "Live · UAT", "step_prod": "Live · PROD",
    "step_superseded": "Superseded",
    "detail_checking": "Checking…", "detail_failed": "Checks found problems",
    "detail_review": "Waiting for a reviewer", "detail_sent_back": "Sent back",
    "detail_approved_prod": "Approved for PROD, waiting to be published",
    # the Projects page
    "projects_title": "Projects",
    "projects_lead": "Every BI project you may see, the step it is at, and what is waiting on you.",
    "waiting": "Waiting on you", "waiting_none": "Nothing is waiting on you.",
    "all_projects": "All projects", "show_tests": "Show test projects ({count})",
    "col_project": "Project", "col_step": "Step", "col_version": "Version", "col_dashboard": "Dashboard",
    "open_dashboard": "Open dashboard", "open_studio": "Open in Studio",
    "review": "Review", "publish": "Publish",
    "awaiting_approve_uat": "Approve for UAT", "awaiting_approve_prod": "Approve for PROD",
    "awaiting_publish": "Publish to PROD", "awaiting_review": "A decision is yours to take",
    "no_dashboard_failed": "No dashboard: the last generation failed — {error}",
    "no_dashboard_none": "No dashboard yet: nothing has been made in Superset for it.",
    "no_dashboard_draft": "No dashboard yet: it is made when the draft is submitted for review.",
    "no_projects": "There is no project yet.",
    "new_dashboard": "New dashboard",
    "new_title": "A new dashboard, from a request in words",
    "new_hint": "SharpSight drafts it from the governed metrics. Nothing is submitted or published: you see the "
                "draft and its checks in the Studio, then submit it for review.",
    "new_placeholder": "For example: QoE score and degraded users by region over the last 30 days",
    "new_short": "Write at least 10 characters.",
    "create": "Create", "cancel": "Cancel",
    "drafting": "Drafting… {step}", "drafting_wait": "Drafting… the engine has started.",
    "drafted": "Draft ready: opening the Studio.",
    "draft_failed": "The draft was not made: {error}",
    "draft_no_project": "The engine finished without naming a project: open Projects again to find it.",
    "busy": "Another generation is running; this kit runs one at a time. Try again in a minute.",
    "lost": "The engine stopped answering about this draft. Open Projects again in a moment: it is listed there "
            "once it is made.",
    # what a refusal or a failure says, when the engine's own words are not there
    "refused": "You may not see this. Your roles do not include it.",
    "not_found": "This was not found.", "changed": "This changed since you opened it. Open the page again.",
    "engine_down": "The SharpSight engine did not answer. Try again in a minute.",
    "failed": "Something went wrong ({status}).", "retry": "Retry",
    "loading": "Loading…",
    # the refusals of the pages themselves
    "refused_projects": "The Projects page and the Studio are for the people who build, review and publish "
                        "dashboards. Your roles hold none of that (bi.generate, bi.approve_uat, bi.approve_prod "
                        "or bi.publish), so there is nothing here for you to open.",
    "refused_projects_more": "The dashboards made for you are in Superset's Dashboards, and where their numbers "
                             "come from is in Data models.",
    "refused_models": "The Data models page shows the governed models behind the datasets your roles are "
                      "granted. Your roles are granted none, so there is nothing here for you to read.",
    "open_data_models": "Open Data models",
    # the Data models page
    "models_title": "Data models",
    "models_lead": "The governed dbt models behind SharpSight's datasets, the metrics computed on them, and "
                   "how either is changed.",
    "tab_overview": "Overview", "tab_metrics": "Metrics catalogue", "tab_howto": "How to change",
    "build_last": "Last build", "build_passed": "passed", "build_failed": "failed", "build_running": "running",
    "build_none": "No build has been recorded yet: the dbt-runner writes its status on every build "
                  "(bash ai-bi.sh dbt-build).",
    "build_failed_node": "{kind} {name}: {message}",
    "build_kept": "The last good build ({at}) is still what is published.",
    "tests_prod": "Tests, production build: {passed} passed of {total}",
    "tests_failed": "{count} failed",
    "tests_dev": "AI dev branch, counted apart: {passed} passed of {total}",
    "tests_dev_none": "AI dev branch: not counted ({reason})",
    "docs_missing": "dbt's documentation has not been published yet: it is written by the engine's production "
                    "build (bash ai-bi.sh dbt-build).",
    "frame_at": "Showing the model {name}.", "frame_overview": "Back to the overview",
    "frame_title": "dbt documentation",
    "search": "Search by metric, synonym or table name",
    "search_hint": "A table name copied from « View query » finds the metrics computed on it.",
    "metrics_none": "No metric matches « {q} ».", "metrics_count": "{count} metrics",
    "certified": "Certified", "not_certified": "Not certified",
    "generated_for": "Generated for {project}, not certified",
    "f_expression": "Expression", "f_aggregation": "Aggregation", "f_owner": "Owner", "f_dataset": "Dataset",
    "f_model": "dbt model", "f_tests": "Last tests", "f_synonyms": "Also called",
    "tests_pass": "passed", "tests_fail": "failed", "tests_unknown": "not known",
    "open_model": "Show in the dbt site",
    "howto_metric": "Add or change a metric", "howto_model": "Add or change a dbt model",
    "howto_aigen": "Models the AI generated",
}


def _roles(rbac_file: Path) -> dict[str, Any]:
    try:
        return (yaml.safe_load(rbac_file.read_text(encoding="utf-8")) or {}).get("roles") or {}
    except (OSError, yaml.YAMLError):
        return {}


def _holding(roles: dict[str, Any], capabilities: tuple[str, ...]) -> set[str]:
    return {ROLE_PREFIX + name for name, role in roles.items()
            if any(c in ((role or {}).get("capabilities") or []) for c in capabilities)}


def audiences(rbac_file: Path) -> dict[str, set[str]]:
    """For each entry, the Superset roles that may open it — read from rbac.yaml. Empty when the file is
    not there: an administrator still sees everything, nobody else anything."""
    roles = _roles(rbac_file)
    reads_models = {ROLE_PREFIX + name for name, role in roles.items() if (role or {}).get("datasets")}
    return {name: (reads_models | _holding(roles, FACTORY + TRAIL)) if capabilities is None
            else _holding(roles, capabilities) for name, _, _, capabilities in LINKS}


def deciders(rbac_file: Path) -> set[str]:
    """The Superset roles given can_decide: those whose rbac.yaml role holds a decision. Today that is
    sharpsight_bi_reviewer and sharpsight_bi_release_manager, and no other."""
    return _holding(_roles(rbac_file), DECIDE)


def sharpsight_roles(rbac_file: Path) -> set[str]:
    """Every role of rbac.yaml, as the Superset role people.py makes of it."""
    return {ROLE_PREFIX + name for name in _roles(rbac_file)}


def capabilities_of(rbac_file: Path, held: set[str]) -> list[str]:
    """What the Superset roles a person holds stand for in rbac.yaml. Shown, never enforced: the Projects page
    reads it only to know which hint to print where the engine has not said what is waiting on whom."""
    found: set[str] = set()
    for name, role in _roles(rbac_file).items():
        if ROLE_PREFIX + name in held:
            found.update((role or {}).get("capabilities") or [])
    return sorted(found)


def model_from(model: str | None, table: str | None) -> str | None:
    """The dbt model the frame opens at, from ?model=<name> or ?table=<schema.table>. A table is named the way
    « View query » prints it, possibly quoted and with its schema; dbt names a model by the table it builds."""
    if model and _MODEL.fullmatch(model):
        return model
    if table and _RELATION.fullmatch(table.strip()):
        name = table.strip().split(".")[-1].strip('"')
        return name if _MODEL.fullmatch(name) else None
    return None


def build_status(docs_dir: Path) -> dict[str, Any] | None:
    """The dbt-runner's last word on the production build, or None when it has written none."""
    try:
        body = json.loads((docs_dir / BUILD_STATUS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def grant(security, rbac_file: Path, views=()) -> dict[str, list[str]]:  # noqa: ANN001  (FAB's security manager)
    """Superset's permissions for SharpSight, made to follow rbac.yaml. Find-or-create, then:

      · the SharpSight menu and each of its entries (menu_access): every sharpsight_* role, and the
        administrator role (add_permissions_menu gives it);
      · the extension's permissions (SharpSightBI): can_read to every sharpsight_* role, can_write to the
        roles that work in the factory, can_decide to the deciders — each to the administrator too;
      · taken back from Alpha and Gamma, which were given all of it before ADR 0026, and can_decide taken back
        from any sharpsight_* role that no longer holds a decision.

    Superset's own extensions API (ExtensionsRestApi) is not SharpSight's: a browser must be able to ask which
    extensions there are, so Alpha and Gamma keep it. `views`: the views Flask-AppBuilder registered, whose
    permissions are written as `superset init` would have written them. Returns what was granted, for the log
    and for a test; callable from `superset shell` too."""
    ours = {name for name in sharpsight_roles(rbac_file) if security.find_role(name) is not None}
    deciding = deciders(rbac_file) & ours
    # every write of the extension (a draft, a commit, a proposal, a new dashboard) is work in the factory
    writing = _holding(_roles(rbac_file), FACTORY) & ours
    done: dict[str, list[str]] = {"granted": [], "revoked": []}

    def give(role_name: str, permission) -> None:  # noqa: ANN001
        role = security.find_role(role_name)
        if role is not None and permission is not None and permission not in role.permissions:
            security.add_permission_role(role, permission)
            done["granted"].append(f"{role_name}: {permission}")

    def take(role_name: str, permission) -> None:  # noqa: ANN001
        role = security.find_role(role_name)
        if role is not None and permission is not None and permission in role.permissions:
            security.del_permission_role(role, permission)
            done["revoked"].append(f"{role_name}: {permission}")

    for name in (CATEGORY, *(link[0] for link in LINKS)):
        security.add_permissions_menu(name)
        permission = security.find_permission_view_menu("menu_access", name)
        for role_name in ours:
            give(role_name, permission)
        for role_name in STANDARD_ROLES:
            take(role_name, permission)

    for view in views:
        if type(view).__name__ not in EXTENSION_APIS:
            continue
        security.add_permissions_view(view.base_permissions, view.class_permission_name)
        if view.class_permission_name != EXTENSION_VIEW:
            # Superset's own list of extensions: every permission of it, to its standard roles
            for permission_name in view.base_permissions:
                permission = security.find_permission_view_menu(permission_name, view.class_permission_name)
                for role_name in STANDARD_ROLES:
                    give(role_name, permission)

    # The extension's own permissions, written whether or not this Superset loaded the bundle: a grant must not
    # depend on the order in which views were registered. can_decide is created after add_permissions_view,
    # which removes from a view any permission its methods do not name.
    for permission_name in ("can_read", "can_write", DECISION_PERMISSION):
        if security.find_permission_view_menu(permission_name, EXTENSION_VIEW) is None:
            security.add_permission_view_menu(permission_name, EXTENSION_VIEW)
        permission = security.find_permission_view_menu(permission_name, EXTENSION_VIEW)
        for role_name in STANDARD_ROLES:
            take(role_name, permission)
        if permission_name in (DECISION_PERMISSION, "can_write"):
            give("Admin", permission)
            given = deciding if permission_name == DECISION_PERMISSION else writing
            for role_name in ours:
                (give if role_name in given else take)(role_name, permission)
        else:
            for role_name in ours:
                give(role_name, permission)
    return done


def install(app) -> None:  # noqa: ANN001  (the Flask application Superset built)
    # imported here, not at the top: `audiences` above is also read by the engine's tests, where there is no Flask
    from flask import Blueprint, abort, redirect, request, send_from_directory
    from flask_login import current_user
    from superset.extensions import appbuilder

    rbac_file = Path(os.environ.get("SHARPSIGHT_RBAC_FILE", "/app/sharpsight/rbac.yaml"))
    allowed = audiences(rbac_file)
    may_generate = _holding(_roles(rbac_file), GENERATE)

    def held() -> set[str]:
        return {role.name for role in current_user.roles} if getattr(current_user, "is_authenticated", False) \
            else set()

    def may(entry: str) -> bool:
        roles = held()
        return "Admin" in roles or bool(roles & allowed[entry])

    def may_decide() -> bool:
        """Whether Superset gives this person the decision permission. It shows the « Waiting on you » list
        first; it opens no decision by itself — the engine judges each one."""
        try:
            return bool(appbuilder.sm.can_access(DECISION_PERMISSION, EXTENSION_VIEW))
        except Exception:  # noqa: BLE001  (a permission not written yet is a no, not a broken page)
            return False

    french = os.environ.get("DEVKIT_LOCALE", "fr") == "fr"
    for name, label, href, _ in LINKS:
        appbuilder.add_link(name, href=href, label=label if french else name, category=CATEGORY,
                            category_label=CATEGORY, cond=lambda name=name: may(name))
    # the category itself, for someone who may open none of its entries: not an empty menu, no menu
    category = appbuilder.menu.find(CATEGORY)
    if category is not None:
        category.cond = lambda: any(may(link[0]) for link in LINKS)

    state = {"ordered": False}

    @app.before_request
    def _sharpsight_menu_last():  # noqa: ANN202
        """This hook was called before Superset added its own entries, which puts ours first. Moved to the
        end at the first request, and never looked at again.

        The permissions are written here too. Superset builds its AppBuilder with update_perms=False: they are
        written by `superset init`, which the kit runs with its own configuration and so has never heard of
        these entries — nor of the extension's API, registered only when ENABLE_EXTENSIONS is on, which it
        was not when the kit ran `init`. At the first request every view is registered and the sharpsight_*
        roles exist (people.py makes them); `grant` makes Superset's permissions follow rbac.yaml."""
        if state["ordered"]:
            return
        entries = appbuilder.menu.menu
        ours = next((entry for entry in entries if entry.name == CATEGORY), None)
        if ours is not None and entries[-1] is not ours:
            entries.remove(ours)
            entries.append(ours)
        try:
            done = grant(appbuilder.sm, rbac_file, appbuilder.baseviews)
            app.logger.info("sharpsight: permissions follow rbac.yaml — %d granted, %d taken back",
                            len(done["granted"]), len(done["revoked"]))
        except Exception:  # noqa: BLE001  (a page must still open; the next process tries again)
            app.logger.exception("sharpsight: the permissions could not be written")
        state["ordered"] = True

    docs_dir = Path(os.environ.get("SHARPSIGHT_DBT_DOCS_DIR", "/app/sharpsight/dbt-docs"))
    pages = Blueprint("sharpsight_bi", __name__, url_prefix="/sharpsight")

    # A page of ours under Superset's own top bar. 6.1.0 takes an extension panel in SQL Lab and nowhere
    # else, so the Studio is this: Superset's own page template, its application, its session, its theme.
    import jinja2
    from flask import render_template

    templates = os.environ.get("SHARPSIGHT_TEMPLATES_DIR", "/app/sharpsight/templates")
    app.jinja_loader = jinja2.ChoiceLoader([app.jinja_loader, jinja2.FileSystemLoader(templates)])

    def say(key: str) -> str:
        from flask_babel import gettext
        return gettext(TEXT[key])

    def locale() -> str:
        try:
            from flask_babel import get_locale
            return str(get_locale() or "en")
        except Exception:  # noqa: BLE001
            return "fr" if french else "en"

    def links() -> list[dict[str, str]]:
        """The SharpSight entries this person may open — the same rule the menu obeys, applied once here."""
        return [{"name": name, "label": label if french else name, "href": href}
                for name, label, href, _ in LINKS if may(name)]

    def page(template: str, *, page_name: str, title: str, lead: str, status: int = 200,
             refusal: list[str] | None = None, data: dict[str, Any] | None = None, **more: Any):  # noqa: ANN202
        from superset.views.base import get_spa_template_context

        context = get_spa_template_context(os.environ.get("SHARPSIGHT_PAGE_ENTRY", "spa"), None)
        # Superset's template asks for `appbuilder`: Flask-AppBuilder's own views put it in every context
        body = render_template(template, **context, appbuilder=appbuilder, title=f"{title} · SharpSight",
                               sharpsight_page=page_name, sharpsight_user=current_user.username,
                               sharpsight_locale=locale(), sharpsight_title=title, sharpsight_lead=lead,
                               sharpsight_refusal=refusal or [], sharpsight_data=data or {}, **more)
        return body, status

    def refused(page_name: str, sentences: list[str], *, title: str, lead: str = ""):  # noqa: ANN202
        """A 403 as a page: the top bar, and why in words. Never Superset's bare refusal, never JSON."""
        data = {"links": links()}
        if page_name != "data-models" and may(DBT_DOCS):
            data["more"] = {"href": DATA_MODELS_PAGE, "label": say("open_data_models")}
        return page("sharpsight/page.html", page_name=page_name, title=title, lead=lead, status=403,
                    refusal=sentences, data=data)

    def signed_in():  # noqa: ANN202
        if not current_user.is_authenticated:
            return redirect(f"{appbuilder.get_url_for_login}?next={request.full_path.rstrip('?')}")
        return None

    @pages.route("/dbt-docs/")
    @pages.route("/dbt-docs/<path:name>")
    def dbt_docs(name: str = "index.html"):  # noqa: ANN202
        """The raw files of dbt's site, for the frame of the Data models page."""
        if (gone := signed_in()) is not None:
            return gone
        if not may(DBT_DOCS):
            return say("refused_models"), 403, {"Content-Type": "text/plain; charset=utf-8"}
        if name not in _DOCS_FILES:
            abort(404)
        if not (docs_dir / name).is_file():
            return say("docs_missing"), 404, {"Content-Type": "text/plain; charset=utf-8"}
        return send_from_directory(docs_dir, name, max_age=0)

    @pages.route("/data-models/")
    def data_models_page():  # noqa: ANN202
        """dbt, inside the top bar (ADR 0026): dbt's site in a same-origin frame, the last build, the metrics
        catalogue (asked of the engine with the person's session) and how a model or a metric is changed."""
        if (gone := signed_in()) is not None:
            return gone
        title = say("models_title")
        if not may(DBT_DOCS):
            return refused("data-models", [say("refused_models")], title=title)
        model = model_from(request.args.get("model"), request.args.get("table"))
        wanted = request.args.get("tab") or ""
        tab = wanted if wanted in ("overview", "metrics", "howto") else ("metrics" if request.args.get("q")
                                                                         else "overview")
        data = {"labels": {key: say(key) for key in TEXT}, "model": model, "tab": tab,
                "q": str(request.args.get("q") or "")[:120], "docs": (docs_dir / "index.html").is_file(),
                "build": build_status(docs_dir), "package": "sharpsight_bi", "links": links()}
        return page("sharpsight/data_models.html", page_name="data-models", title=title,
                    lead=say("models_lead"), data=data)

    @pages.route("/projects/")
    def projects_page():  # noqa: ANN202
        if (gone := signed_in()) is not None:
            return gone
        title = say("projects_title")
        if not may(PROJECTS):
            return refused("projects", [say("refused_projects"), say("refused_projects_more")], title=title)
        roles = held()
        data = {"labels": {key: say(key) for key in TEXT}, "user": current_user.username,
                "decider": may_decide(), "may_generate": "Admin" in roles or bool(roles & may_generate),
                "capabilities": capabilities_of(rbac_file, roles), "test_prefix": TEST_PROJECT_PREFIX,
                "links": links()}
        return page("sharpsight/page.html", page_name="projects", title=title, lead=say("projects_lead"),
                    data=data)

    studio_dir = Path(os.environ.get("SHARPSIGHT_STUDIO_DIR", "/app/sharpsight/studio"))

    @pages.route("/studio/<project_id>/")
    def studio_page(project_id: str):  # noqa: ANN202
        """The Studio: the visual builder, for one BI project (studio/web/studio.js).

        Everything it shows it asks of the extension's own API with the person's Superset session, and the
        engine answers for that person — so this route decides nothing about who may see what. It renders a
        page for a project id it has not checked exists: the workspace says so itself, in the engine's own
        words, rather than this route holding a second copy of the rule. ?review=1 — the « Waiting on you »
        row of the Projects page — opens it with the Review panel showing."""
        if (gone := signed_in()) is not None:
            return gone
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", project_id or ""):
            abort(404)
        if not may(PROJECTS):
            return refused("studio", [say("refused_projects"), say("refused_projects_more")],
                           title=say("projects_title"))
        from superset.views.base import get_spa_template_context

        context = get_spa_template_context(os.environ.get("SHARPSIGHT_PAGE_ENTRY", "spa"), None)
        return render_template("sharpsight/studio.html", **context, appbuilder=appbuilder,
                               title=f"{project_id} · SharpSight Studio",
                               sharpsight_user=current_user.username, sharpsight_project=project_id,
                               sharpsight_locale=locale(), sharpsight_review=request.args.get("review") == "1",
                               sharpsight_links=links(), sharpsight_assets="/sharpsight/studio-assets")

    @pages.route("/studio-assets/<name>")
    def studio_assets(name: str):  # noqa: ANN202
        """The Studio's own stylesheets and scripts. No build step: they are read as they are in the repository
        (studio/web/), which is why the kit needs no Node to ship a workspace.

        Somebody not signed in is sent to the login, as the pages above send them: a 403 says « you may
        not », which is not true of a person who has not said who they are yet."""
        if (gone := signed_in()) is not None:
            return gone
        if name not in STUDIO_FILES:
            abort(404)
        if not (studio_dir / name).is_file():
            return ("the Studio's files are not mounted: ./studio/web is bind-mounted at /app/sharpsight/studio "
                    "by docker-compose.ai-bi.yaml", 404, {"Content-Type": "text/plain; charset=utf-8"})
        return send_from_directory(studio_dir, name, max_age=0)

    app.register_blueprint(pages)
    app.logger.info("sharpsight: %d menu entries under « %s », dbt documentation from %s, audiences of %d roles, "
                    "can_decide for %s", len(LINKS), CATEGORY, docs_dir, len(set().union(*allowed.values())),
                    ", ".join(sorted(deciders(rbac_file))) or "nobody")
