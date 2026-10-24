"""sharpsight-bi.supx — the bundle Superset's extension loader reads — is what its sources build, and is laid
out the way that loader reads a bundle (superset/extensions/utils.py in 6.1.0)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import zipfile
from pathlib import Path

import pytest


def _folder() -> Path:
    here = Path(__file__).resolve()
    # studio/extension/ under /app in the container, under the checkout's root otherwise: the same relative path
    for folder in (Path("/app/studio/extension"), *(parent / "studio" / "extension" for parent in here.parents)):
        if (folder / "build.py").is_file():
            return folder
    pytest.skip("studio/extension/ is not beside this checkout")


def _build(folder: Path):
    loaded = importlib.util.spec_from_file_location("sharpsight_bi_build", folder / "build.py")
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    return module


def test_the_recorded_bundle_is_the_one_its_sources_build():
    """Superset's loader checks nothing about a bundle; the kit's configuration layer checks the recorded
    checksum. That only means something if the recorded bundle is these sources — rebuilt here, byte for byte."""
    folder = _folder()
    name, content = _build(folder).bundle()
    recorded = folder / "bundle" / name
    assert recorded.is_file(), f"run python studio/extension/build.py: {name} is not in bundle/"
    assert recorded.read_bytes() == content, "the sources changed since the bundle was built: run build.py"
    digest, said = (folder / "bundle" / (name + ".sha256")).read_text(encoding="utf-8").split()
    assert (digest, said) == (hashlib.sha256(content).hexdigest(), name)
    assert sorted(p.name for p in (folder / "bundle").iterdir()) == [name, name + ".sha256"]      # one bundle
    # what Superset's configuration verifies is the checksum the compose file names — not one lying in the
    # bundle's own folder, which whoever replaced the bundle could replace with it
    compose = next((c for c in (Path("/app/docker-compose.ai-bi.yaml"), folder.parents[1] / "docker-compose.ai-bi.yaml")
                    if c.is_file()), None)
    if compose is not None:
        assert f'SHARPSIGHT_EXTENSION_SHA256: "{digest}"' in compose.read_text(encoding="utf-8"), "run build.py"


def test_the_bundle_is_laid_out_as_superset_reads_one():
    folder = _folder()
    name, content = _build(folder).bundle()
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        backend = {n: archive.read(n).decode("utf-8") for n in names if n.startswith("backend/")}
    # the loader refuses a bundle holding anything but these three kinds of file
    frontend, python = re.compile(r"^frontend/dist/([^/]+)$"), re.compile(r"^backend/src/(.+)$")
    assert all(n == "manifest.json" or frontend.match(n) or python.match(n) for n in names), names
    assert manifest["id"] == f"{manifest['publisher']}.{manifest['name']}" == "sharpsight.bi"
    assert name == f"sharpsight-bi-{manifest['version']}.supx"
    assert "backend/src/" + manifest["backend"]["entrypoint"].replace(".", "/") + ".py" in names
    assert "frontend/dist/" + manifest["frontend"]["remoteEntry"] in names
    assert manifest["frontend"]["moduleFederationName"] == "sharpsight_bi"
    assert manifest["permissions"] == ["can_read", "can_write", "can_decide"]
    # what the extension can do, read from its own endpoints
    api = backend["backend/src/sharpsight/bi/api.py"]
    exposed = re.findall(r'@expose\("([^"]+)", methods=\("(\w+)",\)\)', api)
    assert exposed == [("/projects", "GET"), ("/projects/<project_id>/changes", "GET"),
                       ("/projects/<project_id>/commit", "POST"), ("/runs/<run_id>", "GET"),
                       # the Studio (the brief's sections 46–60): what it draws, the draft it keeps, its tiles
                       ("/projects/<project_id>/studio", "GET"), ("/projects/<project_id>/draft", "PUT"),
                       ("/projects/<project_id>/draft", "DELETE"),
                       ("/projects/<project_id>/draft/validate", "POST"),
                       ("/projects/<project_id>/draft/commit", "POST"),
                       ("/projects/<project_id>/pictures", "POST"),
                       ("/projects/<project_id>/picture/<slot>", "GET"),
                       ("/datasets", "GET"), ("/metrics", "GET"), ("/templates", "GET"),
                       # the copilot, the gallery, and what the last run found
                       ("/projects/<project_id>/propose", "POST"), ("/projects/<project_id>/compose", "POST"),
                       ("/projects/<project_id>/report", "GET"),
                       # one dataset with its columns, and where it comes from: the modelling screen
                       ("/datasets/<dataset_id>", "GET"), ("/datasets/<dataset_id>/lineage", "GET"),
                       ("/projects/<project_id>/versions/<version>/package", "GET"),
                       ("/projects/<project_id>/alter", "POST"),
                       # where a version may go and where it has been — taking it there is a decision now
                       ("/targets", "GET"), ("/projects/<project_id>/deployments", "GET"),
                       # ADR 0026: the mode, a new dashboard as a draft, the models, lineage of anything
                       ("/me/preferences", "GET"), ("/me/preferences", "PUT"), ("/projects/generate", "POST"),
                       ("/models", "GET"), ("/lineage/<kind>/<ident>", "GET"),
                       # …and the decisions, behind a permission, a token and an Origin of their own
                       ("/projects/<project_id>/versions/<version>/decisions/approve", "POST"),
                       ("/projects/<project_id>/versions/<version>/decisions/reject", "POST"),
                       ("/projects/<project_id>/versions/<version>/publish", "POST")]
    assert not re.search(r"/deploy\b", api)                 # /deployments, what went where, stays
    assert not re.search(r"restore|discard|/audit|/people|/registry", api.split('"""', 2)[2])
    # a decision is its own permission, and nothing else is protected by it
    permissions = dict(re.findall(r'"(\w+)": "(read|write|decide)"', api))
    assert sorted(m for m, p in permissions.items() if p == "decide") == ["approve", "publish", "reject"]
    # a POST is refused without Superset's CSRF token: Flask-AppBuilder exempts an API unless told otherwise
    assert "    csrf_exempt = False\n" in api
    # who is asking comes from Superset's session, on the server — and from nothing the browser sends: the
    # only header of the request read is where it came from (Origin, Referer), through Werkzeug's own names
    assert api.count('"X-SharpSight-User": g.user.username') == 2 and api.count("X-SharpSight-User") == 2
    assert "request.headers" not in api and "request.environ" not in api
    assert not re.search(r'\.get\("(user|username|user_id|as_user|on_behalf_of|identity)"', api)


def _forwards(api: str) -> tuple[set, set]:
    """What the extension's backend asks the engine, by the token it asks with: the gateway's (_engine,
    _engine_file) and the decision token (_decision). A path parameter is written {} on both sides, so the
    comparison is of routes, not of what each side calls its parameters."""
    shape = lambda path: re.sub(r"\{[^}]+\}", "{}", path)       # noqa: E731
    gateway = {(m, shape(p)) for m, p in
               re.findall(r'self\._engine(?:_file)?\("(GET|POST|PUT|DELETE)", f?"([^"]+)"', api)}
    decision = {(m, shape(p)) for m, p in re.findall(r'self\._decision\("(GET|POST|PUT|DELETE)", f?"([^"]+)"', api)}
    return gateway, decision


def test_the_engine_answers_superset_s_tokens_each_for_its_own_routes_and_no_other():
    """Superset holds two tokens of its own (ADR 0026). « The gateway token decides nothing » must not rest on
    the extension's source: with it the engine itself refuses everything but what a developer DOES. With the
    decision token it answers approve, send back and publish, and nothing else. Neither reaches restore, the
    audit trail, the people sync or deploy."""
    from aibi.main import SUPERSET_DECIDE, SUPERSET_MAY, app, superset_may

    routes = {(method, route.path) for route in app.routes for method in getattr(route, "methods", None) or ()
              if method not in ("HEAD", "OPTIONS")}
    assert SUPERSET_MAY <= routes, "a call Superset may make is not a route of the engine"
    assert SUPERSET_DECIDE <= routes, "a decision Superset may take is not a route of the engine"
    assert not SUPERSET_MAY & SUPERSET_DECIDE, "a route is reached by both of Superset's tokens"
    allowed = sorted(pair for pair in routes if superset_may(*pair))
    assert allowed == sorted(SUPERSET_MAY)
    assert sorted(SUPERSET_DECIDE) == [("POST", "/projects/{project_id}/versions/{version}/decisions/approve"),
                                       ("POST", "/projects/{project_id}/versions/{version}/decisions/reject"),
                                       ("POST", "/projects/{project_id}/versions/{version}/publish")]
    may = {(m, re.sub(r"\{[^}]+\}", "{}", p)) for m, p in SUPERSET_MAY}
    for added in (("GET", "/me/preferences"), ("PUT", "/me/preferences"), ("POST", "/projects/generate"),
                  ("GET", "/models"), ("GET", "/lineage/{}/{}"), ("GET", "/projects")):
        assert added in may, added
    # deploying leaves the gateway: a version reaches another Superset through Publish, or the command line
    for refused in (("POST", "/projects/{project_id}/versions/{version}/deploy"),
                    ("POST", "/projects/{project_id}/approve"), ("POST", "/projects/{project_id}/reject"),
                    ("POST", "/projects/{project_id}/restore"), ("POST", "/projects/{project_id}/discard"),
                    ("GET", "/audit"), ("POST", "/people/sync"), ("POST", "/tools/{name}")):
        assert refused in routes and not superset_may(*refused) and refused not in SUPERSET_DECIDE, refused
    # and what the extension's backend asks, with each token, is exactly what the engine answers it for
    api = (_folder() / "backend" / "src" / "sharpsight" / "bi" / "api.py").read_text(encoding="utf-8")
    gateway, decision = _forwards(api)
    shape = lambda pairs: {(m, re.sub(r"\{[^}]+\}", "{}", p)) for m, p in pairs}      # noqa: E731
    assert gateway == shape(SUPERSET_MAY)
    assert decision == shape(SUPERSET_DECIDE)


# ── the gateway itself, run: Flask and Superset are not in the engine's image, so their few names are stood in ──

class _Said:
    """What the stand-in for Superset's RestApi.response answers: a status and what it would say."""

    def __init__(self, status: int, **said):
        self.status, self.said = status, said


@pytest.fixture()
def gateway(monkeypatch):
    import sys
    import types

    import requests

    request = types.SimpleNamespace(origin=None, referrer=None, host="127.0.0.1:3002", args={}, body=None,
                                    # what a forged request would carry, and the gateway must never read
                                    headers={"X-SharpSight-User": "lead.reviewer"})
    request.get_json = lambda silent=False: request.body
    request.get_data = lambda: json.dumps(request.body or {}).encode()
    flask = types.ModuleType("flask")
    flask.Response, flask.g, flask.request = object, types.SimpleNamespace(user=types.SimpleNamespace(
        username="dev.user")), request
    passthrough = lambda *a, **k: (lambda f: f)                                 # noqa: E731
    fab = types.ModuleType("flask_appbuilder.api")
    fab.expose, fab.protect, fab.safe = passthrough, passthrough, (lambda f: f)
    core = types.ModuleType("superset_core.rest_api.api")
    core.RestApi = type("RestApi", (), {"response": lambda self, status, **said: _Said(status, **said)})
    decorators = types.ModuleType("superset_core.rest_api.decorators")
    decorators.api = passthrough
    for name, module in {"flask": flask, "flask_appbuilder": types.ModuleType("flask_appbuilder"),
                         "flask_appbuilder.api": fab, "superset_core": types.ModuleType("superset_core"),
                         "superset_core.rest_api": types.ModuleType("superset_core.rest_api"),
                         "superset_core.rest_api.api": core,
                         "superset_core.rest_api.decorators": decorators}.items():
        monkeypatch.setitem(sys.modules, name, module)
    path = _folder() / "backend" / "src" / "sharpsight" / "bi" / "api.py"
    loaded = importlib.util.spec_from_file_location("sharpsight_bi_api_under_test", path)
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)

    asked = []

    class Answer:
        status_code, text = 200, "{}"

        @staticmethod
        def json():
            return {"ok": True}

    def ask(method, url, **sent):
        asked.append({"method": method, "url": url, **sent})
        return Answer()

    monkeypatch.setattr(requests, "request", ask)
    monkeypatch.setenv("SHARPSIGHT_ENGINE_URL", "http://engine:8080")
    monkeypatch.setenv("SHARPSIGHT_ENGINE_TOKEN", "gateway-secret")
    monkeypatch.setenv("SHARPSIGHT_DECISION_TOKEN", "decision-secret")
    return types.SimpleNamespace(api=module.SharpSightBiApi(), request=request, asked=asked, module=module)


def test_a_decision_from_another_site_or_from_nowhere_is_refused_before_the_engine_is_asked(gateway):
    for origin, referrer in ((None, None), ("http://evil.example", None),
                             (None, "http://evil.example/superset/welcome/"), ("null", None),
                             ("http://127.0.0.1:3002", "http://evil.example/"),
                             ("http://127.0.0.1:3003", None)):
        gateway.request.origin, gateway.request.referrer = origin, referrer
        gateway.request.body = {"target": "UAT", "sha256": "a" * 64}
        for method in (gateway.api.approve, gateway.api.reject, gateway.api.publish):
            said = method("cem-qoe", "1.2.0")
            assert said.status == 403, (origin, referrer, method.__name__)
    assert gateway.asked == []


def test_a_decision_carries_the_decision_token_the_signed_in_person_and_what_they_decided_only(gateway):
    gateway.request.origin = "http://127.0.0.1:3002"
    gateway.request.body = {"target": "PROD", "sha256": "b" * 64, "comment": "checked the map", "confirm": True,
                            "step_up": "a password", "user": "lead.reviewer", "username": "lead.reviewer",
                            "gate": "PROD", "created_by": "someone"}
    said = gateway.api.approve("cem-qoe", "1.2.0")
    assert said.status == 200
    (asked,) = gateway.asked
    assert asked["method"] == "POST"
    assert asked["url"] == "http://engine:8080/projects/cem-qoe/versions/1.2.0/decisions/approve"
    assert asked["headers"] == {"Authorization": "Bearer decision-secret", "X-SharpSight-User": "dev.user"}
    assert asked["json"] == {"target": "PROD", "sha256": "b" * 64, "comment": "checked the map", "confirm": True,
                             "step_up": "a password"}
    # a confirmation is a yes only when it says yes; a missing key is not invented
    gateway.asked.clear()
    gateway.request.body = {"sha256": "c" * 64, "comment": "the map reads bi_dev", "confirm": "true"}
    gateway.request.origin, gateway.request.referrer = None, "http://127.0.0.1:3002/sharpsight/studio/cem-qoe"
    gateway.api.reject("cem-qoe", "1.2.0")
    assert gateway.asked[0]["json"] == {"sha256": "c" * 64, "comment": "the map reads bi_dev", "confirm": False}
    assert gateway.asked[0]["url"].endswith("/projects/cem-qoe/versions/1.2.0/decisions/reject")
    gateway.asked.clear()
    gateway.request.body = ["not", "an", "object"]
    gateway.api.publish("cem-qoe", "1.2.0")
    assert gateway.asked[0]["json"] == {} and gateway.asked[0]["url"].endswith("/versions/1.2.0/publish")


def test_a_decision_names_a_project_and_a_version_and_needs_its_own_token(gateway, monkeypatch):
    gateway.request.origin = "http://127.0.0.1:3002"
    gateway.request.body = {"sha256": "d" * 64}
    for project, version in (("../audit", "1"), ("cem-qoe", "1/../../audit"), ("", "1"), ("cem-qoe", "")):
        assert gateway.api.approve(project, version).status == 400
    monkeypatch.delenv("SHARPSIGHT_DECISION_TOKEN")
    said = gateway.api.publish("cem-qoe", "1.2.0")
    assert said.status == 503 and "SHARPSIGHT_DECISION_TOKEN" in said.said["message"]
    assert gateway.asked == []


def test_everything_else_is_asked_with_the_gateway_token_and_a_new_dashboard_is_always_a_draft(gateway):
    gateway.request.body = {"request": "Create a QoE dashboard by region", "as_draft": False, "wait": True}
    gateway.api.generate()
    gateway.request.body = {"studio_mode": "engineer", "user": "lead.reviewer"}
    gateway.api.save_preferences()
    gateway.api.preferences()
    gateway.request.args = {"q": "aigen_cem_qoe__qoe_daily_region_iso"}
    gateway.api.models()
    gateway.api.lineage_of("metric", "cem.qoe_score")
    assert gateway.api.lineage_of("metric", "../audit").status == 400
    assert [a["headers"] for a in gateway.asked] == [
        {"Authorization": "Bearer gateway-secret", "X-SharpSight-User": "dev.user"}] * 5
    assert gateway.asked[0]["json"] == {"prompt": "Create a QoE dashboard by region", "as_draft": True}
    assert gateway.asked[1]["json"] == {"studio_mode": "engineer"}
    assert gateway.asked[3]["params"] == {"q": "aigen_cem_qoe__qoe_daily_region_iso"}
    assert gateway.asked[4]["url"] == "http://engine:8080/lineage/metric/cem.qoe_score"
    assert not hasattr(gateway.api, "deploy")
