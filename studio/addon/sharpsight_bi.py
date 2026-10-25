"""What SharpSight adds to Superset itself when the AI BI engine is on.

Superset is the interface. What is here is entries in Superset's own top bar, and SharpSight's pages under
that same bar (the Projects page and the Studio), rendered with Superset's own template.

    SharpSight ▸ Projects            the BI projects, each opening its Studio     a page of ours
               ▸ Audit trail         every action, by whom, how it ended          a Superset dashboard over
                                                                                  the engine's own records

The dashboard is made by the engine through Superset's REST API, like any other dashboard. The four that drew
the engine's other tables raw (BI Factory, Data Quality, Impact Analysis, Releases) left v1 (ADR 0027): a
person finds their work on the Projects page, so the menu no longer leads to them.

WHO SEES WHAT. An entry is shown to a person who may open what it leads to, and to nobody else. The rule is
SharpSight's — governance/registry/security/rbac.yaml, mounted here read-only — and it is the same rule the engine uses to
grant the dashboards (aibi/people.py, aibi/superset_view.py): a capability, held by a role, carried into
Superset as the role `sharpsight_<role>`.

    the projects       bi.generate, bi.approve_uat or bi.approve_prod
    the audit trail    audit.read

The permissions behind the entries (Superset's `menu_access`, and the views of the extension the Projects page
and the Studio talk through) are granted to those `sharpsight_*` roles and to the administrator, and to no other
role. Superset's own Alpha and Gamma hold none of them (ADR 0027): a Superset account is not a SharpSight user
because Superset made it, and whatever an earlier start of this file — or `superset init`, which hands an entry
it does not know to every standard role — granted them is taken back at every start.

A page a person may not open is answered with a page, under Superset's top bar, that says so and says whom to
ask (templates/sharpsight/refused.html) — never Superset's raw JSON. Each page checks the rule itself: hiding an
entry is not what protects a page.

Everything goes through Flask-AppBuilder's public API (`add_link`, a blueprint, the security manager) — the same
calls Superset makes for its own menu — so a Superset upgrade does not have to know about it.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import yaml

CATEGORY = "SharpSight"
ROLE_PREFIX = "sharpsight_"                       # aibi/people.py: an rbac.yaml role, as a Superset role
FACTORY = ("bi.generate", "bi.approve_uat", "bi.approve_prod")
TRAIL = ("audit.read",)
# whoever may hand out SharpSight's roles (rbac.yaml) is who a refused person is told to ask
MANAGES_ACCESS = "access.manage"
# The entry into the Studio: the projects of SharpSight, each opening its own workspace. A page of ours,
# not a dashboard — so its audience is stated here and nowhere else.
PROJECTS = "Projects"
# name, French label, where it leads, the capabilities it is for
LINKS = (
    (PROJECTS, "Projets", "/sharpsight/projects/", FACTORY),
    ("Audit trail", "Journal d’audit", "/superset/dashboard/sharpsight-audit-trail/", TRAIL),
)
# the Studio's own files, served as they are in the repository — named here, so that nothing else in that
# folder (anything a developer leaves there) is reachable from Superset
STUDIO_FILES = ("studio.js", "view.js", "state.js", "api.js", "ui.js", "studio.css")
# Superset's own extensions API, and the one sharpsight-bi.supx contributes (studio/extension/). The Projects
# page and the Studio are what use them, so they go with the Projects entry's audience.
EXTENSION_APIS = ("ExtensionsRestApi", "SharpSightBiApi")
# The one Superset role that holds all of SharpSight's permissions; Superset's other roles hold none of them.
ADMIN = "Admin"

log = logging.getLogger("sharpsight")


def _rbac(rbac_file: Path) -> dict:
    try:
        return yaml.safe_load(rbac_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def audiences(rbac_file: Path) -> dict[str, set[str]]:
    """For each entry, the Superset roles that may open it — read from rbac.yaml. Empty when the file is
    not there: an administrator still sees everything, nobody else anything."""
    roles = _rbac(rbac_file).get("roles") or {}

    def holding(capabilities: tuple[str, ...]) -> set[str]:
        return {ROLE_PREFIX + name for name, role in roles.items()
                if any(c in ((role or {}).get("capabilities") or []) for c in capabilities)}

    return {name: holding(capabilities) for name, _, _, capabilities in LINKS}


def menu_grants(rbac_file: Path) -> dict[str, set[str]]:
    """For each `sharpsight_*` role that opens at least one entry, the menus it is given `menu_access` to: its
    entries, and the category they sit in. A role that opens nothing is not in the answer, and gets nothing."""
    granted: dict[str, set[str]] = {}
    for entry, roles in audiences(rbac_file).items():
        for role in roles:
            granted.setdefault(role, {CATEGORY}).add(entry)
    return granted


def extension_roles(rbac_file: Path) -> set[str]:
    """The roles given the extension's view permissions: those who open the Projects page and the Studio,
    which talk to the engine through it. What the engine then answers each of them is the engine's decision."""
    return set(audiences(rbac_file)[PROJECTS])


def stewards(rbac_file: Path) -> list[str]:
    """The users of rbac.yaml who may hand out SharpSight's roles: whom a refused person should ask."""
    rbac = _rbac(rbac_file)
    roles = rbac.get("roles") or {}
    managing = {name for name, role in roles.items() if MANAGES_ACCESS in ((role or {}).get("capabilities") or [])}
    return sorted(user for user, body in (rbac.get("users") or {}).items()
                  if (body or {}).get("type", "human") == "human" and managing & set((body or {}).get("roles") or []))


def reconcile(security, ours: list, wanted: dict[str, set]) -> None:  # noqa: ANN001  (FAB's security manager)
    """Make the roles hold exactly what they should of OUR permissions — the permission-views in `ours` — and
    leave everything else they hold alone. `wanted` maps a role's name to the permission-views it should hold;
    a role it names is created when it does not exist yet, so a grant does not wait for the engine's first sync
    (aibi/people.py finds the same role by name). Every other role but the administrator loses ours: Alpha and
    Gamma first, and a `sharpsight_*` role rbac.yaml no longer gives them to."""
    ours = [pv for pv in ours if pv is not None]
    for name, permissions in wanted.items():
        role = security.add_role(name)
        if role is None:
            continue
        for permission in permissions:
            if permission is not None:
                security.add_permission_role(role, permission)
    for role in list(security.get_all_roles() or []):
        if role.name == ADMIN:
            continue
        keep = wanted.get(role.name, set())
        for permission in ours:
            if permission not in keep and permission in role.permissions:
                security.del_permission_role(role, permission)


def install(app) -> None:  # noqa: ANN001  (the Flask application Superset built)
    # imported here, not at the top: `audiences` above is also read by the engine's tests, where there is no Flask
    from flask import Blueprint, abort, redirect, request, send_from_directory
    from flask_login import current_user
    from superset.extensions import appbuilder

    rbac_file = Path(os.environ.get("SHARPSIGHT_RBAC_FILE", "/app/sharpsight/rbac.yaml"))
    allowed = audiences(rbac_file)
    menus = menu_grants(rbac_file)
    using_the_extension = extension_roles(rbac_file)
    ask = stewards(rbac_file)

    def may(entry: str) -> bool:
        if not getattr(current_user, "is_authenticated", False):
            return False
        held = {role.name for role in current_user.roles}
        return ADMIN in held or bool(held & allowed[entry])

    french = os.environ.get("DEVKIT_LOCALE", "fr") == "fr"
    for name, label, href, _ in LINKS:
        appbuilder.add_link(name, href=href, label=label if french else name, category=CATEGORY,
                            category_label=CATEGORY, cond=lambda name=name: may(name))
    # the category itself, for someone who may open none of its entries: not an empty menu, no menu
    category = appbuilder.menu.find(CATEGORY)
    if category is not None:
        category.cond = lambda: any(may(link[0]) for link in LINKS)
    # Superset builds its AppBuilder with update_perms=False: permissions are written by `superset init`, which
    # the kit runs with its own configuration and so has never heard of these entries. Find-or-create (which
    # gives the administrator role each of them, as `init` does for Superset's own menu), then held by exactly
    # the `sharpsight_*` roles whose entries they are. Holding the permission shows nothing by itself: `cond`
    # above decides; but without it Superset's menu leaves the entry out even when `cond` says yes.
    security = appbuilder.sm
    names = (CATEGORY, *(link[0] for link in LINKS))
    try:
        for name in names:
            security.add_permissions_menu(name)
        menu_access = {name: security.find_permission_view_menu("menu_access", name) for name in names}
        reconcile(security, list(menu_access.values()),
                  {role: {menu_access[name] for name in granted} for role, granted in menus.items()})
    except Exception:  # noqa: BLE001  — Superset must still start; the log says what was not granted
        log.exception("sharpsight: the menu's permissions could not be reconciled")

    state = {"ordered": False}

    @app.before_request
    def _sharpsight_menu_last():  # noqa: ANN202
        """This hook was called before Superset added its own entries, which puts ours first. Moved to the
        end at the first request, and never looked at again."""
        if state["ordered"]:
            return
        state["ordered"] = True
        entries = appbuilder.menu.menu
        ours = next((entry for entry in entries if entry.name == CATEGORY), None)
        if ours is not None and entries[-1] is not ours:
            entries.remove(ours)
            entries.append(ours)
        # Superset's extension system. Its own API (the list of extensions a browser asks for) and the API our
        # bundle contributes are registered only when ENABLE_EXTENSIONS is on — which it is here and was not when
        # the kit ran `superset init`: their permissions exist nowhere, and even an administrator is answered
        # 403. Written now, the way `init` would have: every permission of the view, to the administrator role
        # (add_permissions_view) — and to the roles of the Projects entry, and to nobody else. A browser that
        # is refused the list of extensions logs it and goes on (read from 6.1.0's ExtensionsLoader).
        views = [view for view in appbuilder.baseviews if type(view).__name__ in EXTENSION_APIS]
        try:
            granted = []
            for view in views:
                security.add_permissions_view(view.base_permissions, view.class_permission_name)
                granted += [security.find_permission_view_menu(permission, view.class_permission_name)
                            for permission in view.base_permissions]
            if views:
                reconcile(security, granted, {role: set(granted) for role in using_the_extension})
        except Exception:  # noqa: BLE001  — a page must still be served; the log says what was not granted
            log.exception("sharpsight: the extension's permissions could not be reconciled")

    pages = Blueprint("sharpsight_bi", __name__, url_prefix="/sharpsight")

    # A page of ours under Superset's own top bar. 6.1.0 takes an extension panel in SQL Lab and nowhere
    # else, so the Studio is this: Superset's own page template, its application, its session, its theme.
    import jinja2
    from flask import render_template

    templates = os.environ.get("SHARPSIGHT_TEMPLATES_DIR", "/app/sharpsight/templates")
    app.jinja_loader = jinja2.ChoiceLoader([app.jinja_loader, jinja2.FileSystemLoader(templates)])

    def spa_context() -> dict:
        from superset.views.base import get_spa_template_context

        # Superset's template asks for `appbuilder`: Flask-AppBuilder's own views put it in every context
        return {**get_spa_template_context(os.environ.get("SHARPSIGHT_PAGE_ENTRY", "spa"), None),
                "appbuilder": appbuilder}

    def refused(sentence: str, status: int = 403, detail: str = ""):  # noqa: ANN202
        """The answer to a person who may not open a page: Superset's page, its top bar, and below it what
        happened and whom to ask — with the status that says so, for anything that reads the status."""
        return render_template("sharpsight/refused.html", **spa_context(), sharpsight_status=status,
                               sharpsight_sentence=sentence, sharpsight_detail=detail[:400],
                               sharpsight_ask=ask, sharpsight_french=french,
                               sharpsight_user=current_user.username), status

    def not_for_you():  # noqa: ANN202
        return refused("Cette page est réservée à ceux qui conçoivent, revoient ou publient des tableaux de bord "
                       "SharpSight. Votre compte n’a pas ce rôle." if french else
                       "This page is for the people who build, review or publish SharpSight dashboards. Your "
                       "account does not hold that role.")

    def engine_refusal():  # noqa: ANN202
        """What the engine says of this person, asked once before a page is drawn: a page whose every call
        would be refused (a Superset account that is not a user of rbac.yaml, an assertion the engine does not
        accept) is answered with the refusal, not with an empty page. Asked through the extension's own
        gateway, so the call carries the same token and the same signed assertion as the page's own calls.
        When the engine cannot be asked, the page is drawn and says so itself."""
        gateway = next((view for view in appbuilder.baseviews if type(view).__name__ == "SharpSightBiApi"), None)
        if gateway is None or not hasattr(gateway, "ask"):
            return None
        status, said = gateway.ask("GET", "/projects", user=current_user.username, timeout=15)
        if status not in (401, 403):
            return None
        detail = str(said.get("message") if isinstance(said, dict) else said or "")
        return refused("Le moteur SharpSight refuse cette demande pour votre compte." if french else
                       "The SharpSight engine refuses this for your account.", status, detail)

    @pages.route("/projects/")
    def projects_page():  # noqa: ANN202
        if not current_user.is_authenticated:
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not may(PROJECTS):
            return not_for_you()
        said_no = engine_refusal()
        if said_no is not None:
            return said_no
        return render_template("sharpsight/page.html", **spa_context(), sharpsight_page="projects",
                               sharpsight_user=current_user.username, sharpsight_title="Projects",
                               sharpsight_ask=ask, sharpsight_french=french,
                               sharpsight_lead="A page of SharpSight's, inside Superset: its top bar, its session, its theme.")

    studio_dir = Path(os.environ.get("SHARPSIGHT_STUDIO_DIR", "/app/sharpsight/studio"))

    @pages.route("/studio/<project_id>/")
    def studio_page(project_id: str):  # noqa: ANN202
        """The Studio: the visual builder, for one BI project (studio/web/studio.js).

        Everything it shows it asks of the extension's own API with the person's Superset session, and the
        engine answers for that person — so this route decides nothing about who may see what in a project.
        It renders a page for a project id it has not checked exists: the workspace says so itself, in the
        engine's own words, rather than this route holding a second copy of the rule."""
        if not current_user.is_authenticated:
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", project_id or ""):
            return refused("Ce nom n’est pas celui d’un projet SharpSight." if french else
                           "That is not the name of a SharpSight project.", 404)
        if not may(PROJECTS):
            return not_for_you()
        said_no = engine_refusal()
        if said_no is not None:
            return said_no
        # the Studio's own rail shows the SharpSight entries this person may open — the same rule the menu
        # obeys, applied once here rather than copied into the page
        links = json.dumps([{"name": name, "href": href} for name, _, href, _ in LINKS if may(name)])
        return render_template("sharpsight/studio.html", **spa_context(),
                               sharpsight_user=current_user.username, sharpsight_project=project_id,
                               sharpsight_links=links, sharpsight_ask=ask,
                               sharpsight_assets="/sharpsight/studio-assets")

    @pages.route("/studio-assets/<name>")
    def studio_assets(name: str):  # noqa: ANN202
        """The Studio's own stylesheet and script. No build step: they are read as they are in the repository
        (studio/web/), which is why the kit needs no Node to ship a workspace.

        Somebody not signed in is sent to the login, as the pages above send them: a 403 says « you may
        not », which is not true of a person who has not said who they are yet."""
        if not current_user.is_authenticated:
            return redirect(f"{appbuilder.get_url_for_login}?next={request.path}")
        if name not in STUDIO_FILES:
            abort(404)
        if not (studio_dir / name).is_file():
            return ("the Studio's files are not mounted: ./studio/web is bind-mounted at /app/sharpsight/studio "
                    "by docker-compose.ai-bi.yaml", 404, {"Content-Type": "text/plain; charset=utf-8"})
        return send_from_directory(studio_dir, name, max_age=0)

    app.register_blueprint(pages)
    app.logger.info("sharpsight: %d menu entries under « %s », granted to %d roles (Alpha and Gamma: none)",
                    len(LINKS), CATEGORY, len(menus))
