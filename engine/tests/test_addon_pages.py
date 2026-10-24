"""The Superset side of ADR 0026: who Superset gives which SharpSight permission, the pages' templates, and the
French of their labels.

studio/addon/ runs inside Superset, not here. Its rules are plain functions over rbac.yaml and are read from
its file; its templates are rendered with Jinja over a stand-in for Superset's own spa.html, which is enough to
see what the page writes where. Each part is skipped when the folder it reads is not beside this checkout."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve()


def _folder(*parts: str) -> Path | None:
    for base in (Path("/app"), *HERE.parents):
        if (base.joinpath(*parts)).exists():
            return base.joinpath(*parts)
    return None


def _load(name: str, path: Path | None):
    if path is None or not path.is_file():
        pytest.skip(f"{name} is not beside this checkout")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def addon():
    return _load("sharpsight_bi_pages", _folder("studio", "addon", "sharpsight_bi.py"))


@pytest.fixture(scope="module")
def rbac() -> Path:
    found = _folder("governance", "registry", "security", "rbac.yaml")
    if found is None:
        pytest.skip("governance/registry is not beside this checkout")
    return found


# ── who Superset gives what ─────────────────────────────────────────────────────────────────────────────────
def test_only_the_two_roles_that_decide_are_given_can_decide(addon, rbac):
    assert addon.deciders(rbac) == {"sharpsight_bi_reviewer", "sharpsight_bi_release_manager"}
    assert "bi.publish" in addon.FACTORY
    # the release manager works in the factory, so the Projects page and the Studio are theirs to open
    assert "sharpsight_bi_release_manager" in addon.audiences(rbac)[addon.PROJECTS]
    assert addon.deciders(rbac.parent / "no-such-file.yaml") == set()


def test_the_menu_entry_of_dbt_leads_to_the_page_under_the_top_bar(addon):
    entry = next(link for link in addon.LINKS if link[0] == addon.DBT_DOCS)
    assert entry[2] == addon.DATA_MODELS_PAGE == "/sharpsight/data-models/"
    assert not any("/sharpsight/dbt-docs/" in link[2] for link in addon.LINKS)
    assert {"review.js", "review.css"} <= set(addon.STUDIO_FILES)


class _Security:
    """Enough of Flask-AppBuilder's security manager to see what `grant` gives and takes."""

    def __init__(self, roles):
        self.roles = {name: SimpleNamespace(name=name, permissions=[]) for name in roles}
        self.pvms: dict[tuple[str, str], str] = {}

    def find_role(self, name):
        return self.roles.get(name)

    def add_permission_view_menu(self, permission, view):
        return self.pvms.setdefault((permission, view), f"{permission} on {view}")

    def find_permission_view_menu(self, permission, view):
        return self.pvms.get((permission, view))

    def add_permissions_menu(self, name):
        self.add_permission_role(self.roles["Admin"], self.add_permission_view_menu("menu_access", name))

    def add_permissions_view(self, permissions, view):
        for permission in permissions:
            self.add_permission_role(self.roles["Admin"], self.add_permission_view_menu(permission, view))

    def add_permission_role(self, role, pvm):
        if pvm not in role.permissions:
            role.permissions.append(pvm)

    def del_permission_role(self, role, pvm):
        if pvm in role.permissions:
            role.permissions.remove(pvm)

    def holders(self, pvm):
        return sorted(name for name, role in self.roles.items() if pvm in role.permissions)


def test_alpha_and_gamma_stop_receiving_every_sharpsight_permission(addon, rbac):
    names = ["Admin", "Alpha", "Gamma", *sorted(addon.sharpsight_roles(rbac))]
    security = _Security(names)
    # as Superset held it before ADR 0026: everything SharpSight's, to Alpha and Gamma
    for permission in ("can_read", "can_write"):
        pvm = security.add_permission_view_menu(permission, "SharpSightBI")
        for role in ("Alpha", "Gamma"):
            security.add_permission_role(security.roles[role], pvm)
    menu = security.add_permission_view_menu("menu_access", "SharpSight")
    security.add_permission_role(security.roles["Gamma"], menu)
    views = [type("SharpSightBiApi", (), {"base_permissions": ["can_read", "can_write", "can_decide"],
                                          "class_permission_name": "SharpSightBI"})(),
             type("ExtensionsRestApi", (), {"base_permissions": ["can_get_list"],
                                            "class_permission_name": "ExtensionsRestApi"})()]

    done = addon.grant(security, rbac, views)

    decide = security.find_permission_view_menu("can_decide", "SharpSightBI")
    assert security.holders(decide) == ["Admin", "sharpsight_bi_release_manager", "sharpsight_bi_reviewer"]
    write = security.find_permission_view_menu("can_write", "SharpSightBI")
    assert security.holders(write) == ["Admin", "sharpsight_bi_developer", "sharpsight_bi_release_manager",
                                       "sharpsight_bi_reviewer"]
    read = security.find_permission_view_menu("can_read", "SharpSightBI")
    assert "sharpsight_cem_analyst" in security.holders(read)
    for role in ("Alpha", "Gamma"):
        assert not [p for p in security.roles[role].permissions if "SharpSight" in p or "Projects" in p
                    or "Data models" in p], role
    # Superset's own list of extensions is not SharpSight's: a browser still needs it
    assert "Gamma" in security.holders(security.find_permission_view_menu("can_get_list", "ExtensionsRestApi"))
    assert "Gamma: menu_access on SharpSight" in done["revoked"]
    # a second run changes nothing
    assert addon.grant(security, rbac, views) == {"granted": [], "revoked": []}


def test_a_model_or_a_table_opens_the_frame_and_nothing_else_does(addon):
    assert addon.model_from("mart_cem_qoe_daily", None) == "mart_cem_qoe_daily"
    assert addon.model_from(None, 'bi_dev."aigen_cem_qoe__qoe_daily_region_iso"') == "aigen_cem_qoe__qoe_daily_region_iso"
    assert addon.model_from(None, "devkit.bi.mart_cem_qoe_daily") == "mart_cem_qoe_daily"
    for wrong in ('a"><script>', "../index", "x/y", "#!/x"):
        assert addon.model_from(wrong, wrong) is None


def test_the_build_status_is_read_as_written_and_its_absence_is_none(addon, tmp_path):
    assert addon.build_status(tmp_path) is None
    (tmp_path / addon.BUILD_STATUS).write_text("not json", encoding="utf-8")
    assert addon.build_status(tmp_path) is None
    (tmp_path / addon.BUILD_STATUS).write_text(json.dumps({"status": "failed"}), encoding="utf-8")
    assert addon.build_status(tmp_path) == {"status": "failed"}


# ── the templates ───────────────────────────────────────────────────────────────────────────────────────────
SPA = """{% import "superset/macros.html" as macros %}<html><head>{% block head_css %}{% endblock %}</head>
<body>{% block body %}{% endblock %}{% block tail_js %}{% endblock %}</body></html>"""
NASTY = "Q'uote </script><b id=\"x\">bold</b> & <!--"


@pytest.fixture(scope="module")
def render():
    jinja2 = pytest.importorskip("jinja2")
    templates = _folder("studio", "addon", "templates")
    if templates is None:
        pytest.skip("studio/addon/templates is not beside this checkout")
    env = jinja2.Environment(autoescape=True, loader=jinja2.ChoiceLoader([
        jinja2.DictLoader({"superset/spa.html": SPA,
                           "superset/macros.html": "{% macro get_nonce() %}n0nce{% endmacro %}"}),
        jinja2.FileSystemLoader(str(templates))]))
    base = {"bootstrap_data": "{}", "theme_tokens": {}, "sharpsight_user": "dev.user", "sharpsight_locale": "fr"}
    return lambda name, **context: env.get_template(name).render(**base, **context)


def _json_script(page: str, element_id: str):
    found = re.search(rf'<script type="application/json" id="{element_id}">(.*?)</script>', page, re.S)
    assert found, element_id
    return json.loads(found.group(1))


def test_a_link_label_holding_a_quote_and_a_tag_stays_text_in_the_studio(render):
    links = [{"name": NASTY, "label": NASTY, "href": "/sharpsight/projects/"}]
    page = render("sharpsight/studio.html", sharpsight_project="cem-qoe", sharpsight_review=True,
                  sharpsight_links=links, sharpsight_assets="/sharpsight/studio-assets")
    # nothing the label holds became markup: one </script> per script, and no <b> anywhere
    assert '<b id="x">' not in page and "<!--" not in page
    assert _json_script(page, "sharpsight-links") == links
    assert "data-links" not in page
    assert 'data-review="1"' in page and 'data-locale="fr"' in page and 'data-user="dev.user"' in page
    assert "/sharpsight/studio-assets/review.css" in page
    without = render("sharpsight/studio.html", sharpsight_project="cem-qoe", sharpsight_review=False,
                     sharpsight_links=[], sharpsight_assets="/a")
    assert 'data-review="0"' in without


def test_a_refusal_is_sentences_under_the_bar_and_no_script_runs(render):
    page = render("sharpsight/page.html", sharpsight_page="projects", sharpsight_title="Projects",
                  sharpsight_lead="", sharpsight_refusal=[NASTY, "second"],
                  sharpsight_data={"more": {"href": "/sharpsight/data-models/", "label": "Open Data models"}})
    assert 'id="sharpsight-refusal"' in page and 'role="alert"' in page
    assert "Q&#39;uote &lt;/script&gt;&lt;b" in page and '<b id="x">' not in page
    assert "window.SharpSight" not in page and "/extensions/sharpsight/bi/projects" not in page
    assert 'href="/sharpsight/data-models/"' in page


def test_the_projects_page_and_its_data_are_written_once_and_escaped(render):
    data = {"labels": {"loading": NASTY, "waiting": "Waiting on you"}, "decider": True, "may_generate": True,
            "user": NASTY, "capabilities": ["bi.approve_uat"], "test_prefix": "end-to-end-check-", "links": []}
    page = render("sharpsight/page.html", sharpsight_page="projects", sharpsight_title="Projects",
                  sharpsight_lead="lead", sharpsight_refusal=[], sharpsight_data=data)
    assert _json_script(page, "sharpsight-data") == data
    assert '<b id="x">' not in page
    assert "'/projects/generate'" in page and "as_draft: true" in page and "X-CSRFToken" in page
    assert "?review=1" in page and "sharpsight-show-tests" in page


def test_the_data_models_page_frames_the_model_and_shows_three_tabs(render):
    data = {"labels": {"models_title": "Data models", "tab_overview": "Overview", "tab_metrics": "Metrics catalogue",
                       "tab_howto": "How to change", "frame_title": "dbt", "search": "Search", "search_hint": "",
                       "loading": "…", "docs_missing": "missing", "howto_metric": "m", "howto_model": "d",
                       "howto_aigen": "a"},
            "model": "mart_cem_qoe_daily", "tab": "overview", "q": NASTY, "docs": True, "package": "sharpsight_bi",
            "build": {"status": "failed", "failed_nodes": [{"name": NASTY}]}, "links": []}
    page = render("sharpsight/data_models.html", sharpsight_page="data-models", sharpsight_title="Data models",
                  sharpsight_lead="", sharpsight_refusal=[], sharpsight_data=data)
    assert 'src="/sharpsight/dbt-docs/index.html#!/model/model.sharpsight_bi.mart_cem_qoe_daily"' in page
    assert re.findall(r'role="tab"[^>]*data-tab="(\w+)"', page) == ["overview", "metrics", "howto"]
    assert 'data-status="failed"' in page and '<b id="x">' not in page
    assert "bash ai-bi.sh check" in page and "governance/registry/metrics/" in page
    overview = render("sharpsight/data_models.html", sharpsight_page="data-models", sharpsight_title="Data models",
                      sharpsight_lead="", sharpsight_refusal=[], sharpsight_data={**data, "model": None, "docs": False})
    assert "ss-dbt" not in overview.split("<script")[0] and 'id="ss-docs-missing"' in overview


# ── the French ──────────────────────────────────────────────────────────────────────────────────────────────
def test_every_label_of_the_pages_has_its_french(addon):
    translations = _load("sharpsight_translations_pages", _folder("kit", "superset", "sharpsight_translations.py"))
    french = translations.OVERRIDES["fr"]
    untranslated = [text for text in addon.TEXT.values()
                    if text not in french and text not in translations.SUPERSET_TRANSLATES]
    assert untranslated == []
    braces = re.compile(r"\{\w+\}")
    assert [k for k, v in french.items() if sorted(braces.findall(k)) != sorted(braces.findall(v))] == []
    for step in ("Draft", "In review", "Live · UAT", "Live · PROD", "Submit for review", "Approve for UAT",
                 "Approve for PROD", "Publish to PROD", "Send back", "Analyst", "Engineer", "New dashboard"):
        assert step in french, step


def test_an_override_of_a_string_superset_already_has_replaces_its_translation():
    catalog_module = pytest.importorskip("babel.messages.catalog")
    translations = _load("sharpsight_translations_apply", _folder("kit", "superset", "sharpsight_translations.py"))
    catalog = catalog_module.Catalog(locale="fr", domain="superset")
    catalog.add("Draft", "VERSION PRÉLIMINAIRE", flags=("fuzzy",))
    translations.apply_overrides(catalog, "fr")
    assert catalog.get("Draft").string == "Brouillon" and not catalog.get("Draft").fuzzy
    assert catalog.get("In review").string == "En revue"
