"""SharpSight inside Superset grants its pages to SharpSight's roles, and signs who is asking (ADR 0027).

Two halves of what Superset adds, tried without Superset: the addon (studio/addon/sharpsight_bi.py) run against
fakes of Flask-AppBuilder's security manager, and the extension's gateway (studio/extension/.../api.py) loaded
with stand-ins for Flask and superset_core — so that what is checked is the code Superset runs, not a copy.

  · install() gives Superset's Alpha and Gamma nothing of SharpSight's, and takes back what they were given;
  · each `sharpsight_*` role of rbac.yaml holds exactly the entries its capabilities open, and the extension's
    view permissions with the Projects entry;
  · the assertion the gateway mints is the one the engine verifies (aibi/identity.py), for the same key, method
    and path — and for no other.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest
import yaml

from aibi import identity


def _repo_file(*parts: str) -> Path:
    here = Path(__file__).resolve()
    for root in (Path("/app"), *here.parents):
        candidate = root.joinpath(*parts)
        if candidate.is_file():
            return candidate
    pytest.skip(f"{'/'.join(parts)} is not beside this checkout")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── Flask-AppBuilder's security manager, as far as the addon uses it ────────────────────────────────────────


class FakePV:
    def __init__(self, permission: str, view: str):
        self.permission, self.view = permission, view

    def __repr__(self) -> str:
        return f"{self.permission} on {self.view}"


class FakeRole:
    def __init__(self, name: str):
        self.name, self.permissions = name, []


class FakeSecurity:
    def __init__(self):
        self.roles: dict[str, FakeRole] = {}
        self.pvs: dict[tuple[str, str], FakePV] = {}
        for name in ("Admin", "Alpha", "Gamma", "sql_lab"):
            self.roles[name] = FakeRole(name)

    def _pv(self, permission: str, view: str) -> FakePV:
        return self.pvs.setdefault((permission, view), FakePV(permission, view))

    def find_role(self, name):
        return self.roles.get(name)

    def add_role(self, name):
        return self.roles.setdefault(name, FakeRole(name))

    def get_all_roles(self):
        return list(self.roles.values())

    def add_permissions_menu(self, name):
        self.add_permission_role(self.roles["Admin"], self._pv("menu_access", name))

    def add_permissions_view(self, permissions, view):
        for permission in permissions:
            self.add_permission_role(self.roles["Admin"], self._pv(permission, view))

    def find_permission_view_menu(self, permission, view):
        return self.pvs.get((permission, view))

    def add_permission_role(self, role, pv):
        if pv is not None and pv not in role.permissions:
            role.permissions.append(pv)

    def del_permission_role(self, role, pv):
        if pv in role.permissions:
            role.permissions.remove(pv)

    def held(self, role: str) -> set[tuple[str, str]]:
        return {(pv.permission, pv.view) for pv in self.roles[role].permissions}


class FakeMenu:
    def __init__(self):
        self.menu = []

    def find(self, name):
        return next((item for item in self.menu if item.name == name), None)


class FakeAppBuilder:
    get_url_for_login = "/login/"

    def __init__(self, views):
        self.sm, self.menu, self.baseviews = FakeSecurity(), FakeMenu(), views

    def add_link(self, name, href, label, category, category_label, cond):
        if self.menu.find(category) is None:
            self.menu.menu.append(types.SimpleNamespace(name=category, cond=None))


class FakeApp:
    def __init__(self):
        self.hooks, self.jinja_loader, self.blueprints = [], None, []
        self.logger = types.SimpleNamespace(info=lambda *a, **k: None)

    def before_request(self, function):
        self.hooks.append(function)
        return function

    def register_blueprint(self, blueprint):
        self.blueprints.append(blueprint)


class FakeBlueprint:
    def __init__(self, *args, **kwargs):
        self.routes = {}

    def route(self, rule, **kwargs):
        def keep(function):
            self.routes[rule] = function
            return function
        return keep


# Superset's view classes are found by their class's name: these stand for the two extension APIs.
ExtensionsRestApi = type("ExtensionsRestApi", (), {"base_permissions": ["can_read"],
                                                   "class_permission_name": "Extensions"})
SharpSightBiApi = type("SharpSightBiApi", (), {"base_permissions": ["can_read", "can_write"],
                                               "class_permission_name": "SharpSightBI"})


def _install(monkeypatch, rbac: Path):
    """install() against the fakes, then the first request's hook: what Superset holds afterwards."""
    builder = FakeAppBuilder([ExtensionsRestApi(), SharpSightBiApi()])
    security = builder.sm
    # what an earlier start of the addon, and `superset init`, left: every SharpSight permission on Alpha and
    # Gamma — and one of Superset's own on each, which is not ours to take
    for view in ("SharpSight", "Projects", "Audit trail"):
        security.add_permissions_menu(view)
    security.add_permissions_view(["can_read"], "Extensions")
    security.add_permissions_view(["can_read", "can_write"], "SharpSightBI")
    for name in ("Alpha", "Gamma"):
        for pv in list(security.pvs.values()):
            security.add_permission_role(security.roles[name], pv)
        security.add_permission_role(security.roles[name], security._pv("can_read", "Dashboard"))
    # and a stale grant on a SharpSight role rbac.yaml does not give the trail to
    security.add_permission_role(security.add_role("sharpsight_bi_developer"),
                                 security.pvs[("menu_access", "Audit trail")])

    flask = types.ModuleType("flask")
    flask.Blueprint, flask.abort, flask.redirect = FakeBlueprint, lambda *a: None, lambda *a: None
    flask.request, flask.send_from_directory = types.SimpleNamespace(path="/"), lambda *a, **k: None
    flask.render_template = lambda *a, **k: ""
    flask_login = types.ModuleType("flask_login")
    flask_login.current_user = types.SimpleNamespace(is_authenticated=False, roles=[], username="")
    extensions = types.ModuleType("superset.extensions")
    extensions.appbuilder = builder
    superset = types.ModuleType("superset")
    superset.extensions = extensions
    jinja2 = types.ModuleType("jinja2")
    jinja2.ChoiceLoader, jinja2.FileSystemLoader = (lambda loaders: loaders), (lambda folder: folder)
    for name, module in (("flask", flask), ("flask_login", flask_login), ("superset", superset),
                         ("superset.extensions", extensions), ("jinja2", jinja2)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setenv("SHARPSIGHT_RBAC_FILE", str(rbac))

    addon = _load(_repo_file("studio", "addon", "sharpsight_bi.py"), "sharpsight_bi_under_test")
    app = FakeApp()
    addon.install(app)
    for hook in app.hooks:
        hook()
    return security


OURS = {("menu_access", "SharpSight"), ("menu_access", "Projects"), ("menu_access", "Audit trail"),
        ("can_read", "Extensions"), ("can_read", "SharpSightBI"), ("can_write", "SharpSightBI")}


def _expected(rbac: Path) -> dict[str, set[tuple[str, str]]]:
    """Read here from rbac.yaml without the addon's code: the Projects entry and the extension's API for a
    role that builds, reviews or publishes; the Audit trail for one that reads the audit; the category with
    either; nothing for any other."""
    roles = yaml.safe_load(rbac.read_text(encoding="utf-8"))["roles"]
    expected = {}
    for name, role in roles.items():
        capabilities = set(role.get("capabilities") or [])
        held = set()
        if capabilities & {"bi.generate", "bi.approve_uat", "bi.approve_prod"}:
            held |= {("menu_access", "Projects"), ("can_read", "Extensions"), ("can_read", "SharpSightBI"),
                     ("can_write", "SharpSightBI")}
        if "audit.read" in capabilities:
            held.add(("menu_access", "Audit trail"))
        if held:
            held.add(("menu_access", "SharpSight"))
        expected["sharpsight_" + name] = held
    return expected


def test_install_grants_nothing_to_alpha_or_gamma_and_takes_back_what_they_had(monkeypatch):
    security = _install(monkeypatch, _repo_file("governance", "registry", "security", "rbac.yaml"))
    for name in ("Alpha", "Gamma", "sql_lab"):
        assert not security.held(name) & OURS, (name, security.held(name) & OURS)
    # what was Superset's own stays where it was
    assert ("can_read", "Dashboard") in security.held("Alpha") and ("can_read", "Dashboard") in security.held("Gamma")
    # the administrator keeps every one of them
    assert OURS <= security.held("Admin")


def test_each_sharpsight_role_holds_exactly_its_rbac_entries(monkeypatch):
    rbac = _repo_file("governance", "registry", "security", "rbac.yaml")
    security = _install(monkeypatch, rbac)
    expected = _expected(rbac)
    assert any(expected.values()), "rbac.yaml gives no role a SharpSight page: the test would prove nothing"
    for role, held in expected.items():
        got = security.held(role) & OURS if role in security.roles else set()
        assert got == held, (role, got, held)
    # the developer's stale Audit trail grant is gone; the auditor's is there
    assert ("menu_access", "Audit trail") not in security.held("sharpsight_bi_developer")
    assert ("menu_access", "Audit trail") in security.held("sharpsight_auditor")


def test_without_rbac_yaml_only_the_administrator_holds_anything(monkeypatch, tmp_path):
    security = _install(monkeypatch, tmp_path / "missing.yaml")
    for role in security.roles:
        if role != "Admin":
            assert not security.held(role) & OURS, role


def test_whom_a_refused_person_is_told_to_ask_comes_from_rbac_yaml():
    addon = _load(_repo_file("studio", "addon", "sharpsight_bi.py"), "sharpsight_bi_stewards")
    rbac = _repo_file("governance", "registry", "security", "rbac.yaml")
    body = yaml.safe_load(rbac.read_text(encoding="utf-8"))
    managing = {n for n, r in body["roles"].items() if "access.manage" in (r.get("capabilities") or [])}
    assert addon.stewards(rbac) == sorted(u for u, b in body["users"].items()
                                          if b.get("type") == "human" and managing & set(b.get("roles") or []))
    assert "release.manager" in addon.stewards(rbac)


def test_no_page_of_the_addon_is_refused_with_superset_s_raw_403():
    source = _repo_file("studio", "addon", "sharpsight_bi.py").read_text(encoding="utf-8")
    assert "abort(403)" not in source
    assert '"sharpsight/refused.html"' in source
    template = _repo_file("studio", "addon", "templates", "sharpsight", "refused.html").read_text(encoding="utf-8")
    assert '{% extends "superset/spa.html" %}' in template and "sharpsight_ask" in template


# ── the gateway's assertion ───────────────────────────────────────────────────────────────────────────────


def _gateway(monkeypatch):
    """api.py, loaded with stand-ins for what Superset gives it: Flask's `g` with a signed-in person, and the
    decorators of Flask-AppBuilder and superset_core, which change nothing about a method here."""
    passthrough = lambda *a, **k: (lambda function: function)          # noqa: E731
    flask = types.ModuleType("flask")
    flask.Response = lambda *a, **k: ("file", a, k)
    flask.g = types.SimpleNamespace(user=types.SimpleNamespace(username="dev.user"))
    flask.request = types.SimpleNamespace(get_json=lambda silent=True: {}, get_data=lambda: b"")
    fab = types.ModuleType("flask_appbuilder.api")
    fab.expose, fab.protect, fab.safe = passthrough, passthrough, (lambda function: function)
    core_api = types.ModuleType("superset_core.rest_api.api")

    class RestApi:
        def response(self, status, **body):
            return status, body
    core_api.RestApi = RestApi
    core_decorators = types.ModuleType("superset_core.rest_api.decorators")
    core_decorators.api = passthrough
    for name, module in (("flask", flask), ("flask_appbuilder", types.ModuleType("flask_appbuilder")),
                         ("flask_appbuilder.api", fab), ("superset_core", types.ModuleType("superset_core")),
                         ("superset_core.rest_api", types.ModuleType("superset_core.rest_api")),
                         ("superset_core.rest_api.api", core_api),
                         ("superset_core.rest_api.decorators", core_decorators)):
        monkeypatch.setitem(sys.modules, name, module)
    return _load(_repo_file("studio", "extension", "backend", "src", "sharpsight", "bi", "api.py"),
                 "sharpsight_bi_api_under_test")


KEY = "0f" * 32


def test_the_minted_assertion_verifies_for_the_same_key_method_and_path(monkeypatch):
    gateway = _gateway(monkeypatch)
    minted = gateway.assertion(KEY, "dev.user", "post", "/projects/cem-qoe/propose")
    assert identity.verify(minted, KEY, "POST", "/projects/cem-qoe/propose") == "dev.user"
    # and for nothing else: another key, method or path, or an assertion past its minute
    for key, method, path in ((("1e" * 32), "POST", "/projects/cem-qoe/propose"),
                              (KEY, "GET", "/projects/cem-qoe/propose"),
                              (KEY, "POST", "/projects/other/propose")):
        with pytest.raises(identity.AssertionInvalid):
            identity.verify(minted, key, method, path)
    old = gateway.assertion(KEY, "dev.user", "GET", "/projects", ts=1_000_000)
    with pytest.raises(identity.AssertionInvalid):
        identity.verify(old, KEY, "GET", "/projects")
    # byte for byte the engine's own minting: one contract, written twice
    assert gateway.assertion(KEY, "dev.user", "GET", "/projects", ts=1_700_000_000) == \
        identity.mint(KEY, "dev.user", "GET", "/projects", ts=1_700_000_000)


def test_every_engine_call_carries_the_assertion_and_no_user_header(monkeypatch):
    gateway = _gateway(monkeypatch)
    monkeypatch.setenv("SHARPSIGHT_ENGINE_URL", "http://engine:8080")
    monkeypatch.setenv("SHARPSIGHT_ENGINE_TOKEN", "gateway-token")
    monkeypatch.setenv("SHARPSIGHT_ASSERTION_KEY", KEY)
    sent = []

    class Answer:
        status_code, text, content = 200, "", b"\x89PNG"
        headers = {"Content-Type": "image/png"}

        def json(self):
            return {"ok": True}

    def request(method, url, timeout, headers, **kwargs):
        sent.append((method, url, headers))
        return Answer()

    monkeypatch.setattr(gateway.requests, "request", request)
    api = gateway.SharpSightBiApi()
    assert api.projects() == (200, {"result": {"ok": True}})
    api.picture("cem-qoe", "trend")
    assert len(sent) == 2
    for (method, url, headers), path in zip(sent, ("/projects", "/projects/cem-qoe/picture/trend")):
        assert url == "http://engine:8080" + path
        assert headers["Authorization"] == "Bearer gateway-token"
        assert "X-SharpSight-User" not in headers
        assert identity.verify(headers[identity.HEADER], KEY, method, path) == "dev.user"


def test_without_the_key_nothing_is_sent_and_the_refusal_is_a_message(monkeypatch):
    gateway = _gateway(monkeypatch)
    monkeypatch.setenv("SHARPSIGHT_ENGINE_URL", "http://engine:8080")
    monkeypatch.setenv("SHARPSIGHT_ENGINE_TOKEN", "gateway-token")
    monkeypatch.delenv("SHARPSIGHT_ASSERTION_KEY", raising=False)
    monkeypatch.setattr(gateway.requests, "request", lambda *a, **k: pytest.fail("a call left without a key"))
    status, body = gateway.SharpSightBiApi().projects()
    assert status == 503 and "SHARPSIGHT_ASSERTION_KEY" in body["message"]


def test_an_engine_refusal_comes_back_as_a_message_with_its_status(monkeypatch):
    gateway = _gateway(monkeypatch)
    monkeypatch.setenv("SHARPSIGHT_ENGINE_URL", "http://engine:8080")
    monkeypatch.setenv("SHARPSIGHT_ENGINE_TOKEN", "gateway-token")
    monkeypatch.setenv("SHARPSIGHT_ASSERTION_KEY", KEY)

    class Refused:
        status_code, text = 403, ""
        headers = {"Content-Type": "application/json"}

        def json(self):
            return {"detail": "cem.analyst may not bi.generate"}

    monkeypatch.setattr(gateway.requests, "request", lambda *a, **k: Refused())
    api = gateway.SharpSightBiApi()
    assert api.projects() == (403, {"message": "cem.analyst may not bi.generate"})
    assert api.picture("cem-qoe", "trend") == (403, {"message": "cem.analyst may not bi.generate"})


def test_a_decision_names_the_version_and_the_sha256_it_was_shown(monkeypatch):
    gateway = _gateway(monkeypatch)
    monkeypatch.setenv("SHARPSIGHT_ENGINE_URL", "http://engine:8080")
    monkeypatch.setenv("SHARPSIGHT_ENGINE_TOKEN", "gateway-token")
    monkeypatch.setenv("SHARPSIGHT_ASSERTION_KEY", KEY)
    sent = []

    class Decided:
        status_code, text = 200, ""

        def json(self):
            return {"status": "UAT"}

    monkeypatch.setattr(gateway.requests, "request",
                        lambda method, url, timeout, headers, **kw: sent.append((method, url, headers, kw)) or Decided())
    api = gateway.SharpSightBiApi()
    asked = {"version": "1.2.0", "sha256": "AB" * 32, "comment": "ok"}
    gateway.request.get_json = lambda silent=True: asked
    assert api.approve("cem-qoe") == (200, {"result": {"status": "UAT"}})
    method, url, headers, kw = sent[-1]
    assert (method, url) == ("POST", "http://engine:8080/projects/cem-qoe/approve")
    assert kw["json"] == {"version": "1.2.0", "sha256": "ab" * 32, "comment": "ok"}
    assert identity.verify(headers[identity.HEADER], KEY, "POST", "/projects/cem-qoe/approve") == "dev.user"
    # without the version or the checksum shown, nothing is asked
    gateway.request.get_json = lambda silent=True: {"version": "1.2.0"}
    status, body = api.reject("cem-qoe")
    assert status == 400 and "sha256" in body["message"] and len(sent) == 1
