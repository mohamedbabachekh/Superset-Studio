"""The AI BI service's API — what the SharpSight portal calls.

WHO IS CALLING. In the target architecture the portal authenticates a person with Keycloak and calls this
service on their behalf. That portal is not part of this kit, so the same two facts arrive as two headers:

    Authorization: Bearer <AIBI_API_TOKEN>     the caller is the gateway (one shared secret, in .env)
    X-SharpSight-User: dev.user                the person it is acting for (governance/registry/security/rbac.yaml)

The second header is trusted BECAUSE of the first, exactly as a gateway's identity header is — which is why
the port is published on loopback only and the token is never optional.

Superset holds two tokens of its own (ADR 0011, ADR 0026). The gateway token reaches what a developer DOES
(`SUPERSET_MAY`); the decision token reaches the three routes that DECIDE — approve, send back, publish —
and nothing else (`SUPERSET_DECIDE`). Neither reaches what the other does. A decision from Superset is then
held to the account Superset says is signed in (pinned through the engine's own admin session) and, for
what reaches the audience, to that person's password typed again (aibi/stepup.py).

The interactive documentation page is off: it loads its script from a CDN, and this kit calls nobody.
The machine-readable description is at /openapi.json.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import importlib
import inspect
import json
import os
import re
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, compatibility
from . import layout as layout_rules
from . import models as model_defs
from .audit import CHANNEL, AuditLog
from .config import Settings, get_settings
from .config import targets as config_targets
from .copilot import Copilot, diff as spec_diff
from .data_gateway import DataGateway
from .deploy import Deployer
from .dbt_runner import DbtRunner, lineage_from_artifacts, semantic_layer
from .git_adapter import GitAdapter, GitError
from .layout import problems as layout_problems
from .layout import resolve as layout_in_force
from .layout import source as layout_source
from .lifecycle import Lifecycle, LifecycleError
from .llm import get_parser
from .people import People
from .models import HELD, ComponentSpec, DashboardSpec, ProjectVersion, RunRecord, StepRecord, utcnow
from .picture import PictureError, Pictures
from .pipeline import Pipeline
from .planner import new_steps
from .policy_engine import DECISIONS, STATE_CODES, Identity, PolicyEngine, PolicyError
from .registry import Registry, RegistryError
from . import lineage as lineage_of
from .stepup import StepUp, StepUpError
from .store import Store
from .superset_adapter import SupersetAdapter, SupersetError
from .superset_view import SupersetView
from .tools import Toolbox, ToolContext, ToolError
from .visual_qa_agent import VisualQaAgent


STUDIO_MODES = ("analyst", "engineer")


class Preferences:
    """What a person chose for themselves, by user name, in one small JSON file of the engine's volume. A
    preference decides what is SHOWN, never what is allowed: nothing here is read by a gate."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _all(self) -> dict[str, dict[str, Any]]:
        try:
            body = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return body if isinstance(body, dict) else {}

    def get(self, user: str) -> dict[str, Any]:
        mine = self._all().get(user) or {}
        mode = mine.get("studio_mode")
        return {"studio_mode": mode if mode in STUDIO_MODES else STUDIO_MODES[0]}

    def set(self, user: str, **values: Any) -> dict[str, Any]:
        with self._lock:
            body = self._all()
            body[user] = {**(body.get(user) or {}), **values}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # written beside and moved over: a reader never meets half a file
            spare = self.path.with_suffix(".tmp")
            spare.write_text(json.dumps(body, sort_keys=True, indent=1), encoding="utf-8")
            os.replace(spare, self.path)
        return self.get(user)


class Service:
    def __init__(self, settings: Settings):
        self.settings = settings
        state = settings.state_dir
        self.registry = Registry(settings.registry_dir, generated_dir=state / "registry" / "datasets",
                                 prod_manifest=settings.dbt_prod_state_dir / "manifest.json")
        self.policy = PolicyEngine(self.registry)
        self.audit = AuditLog(state / "audit", settings.secrets())
        self.store = Store(state / "control-plane.sqlite")
        self.git = GitAdapter(state)
        self.superset = SupersetAdapter(settings.superset_url, settings.superset_user, settings.superset_password)
        self.tools = Toolbox(
            registry=self.registry, policy=self.policy, gateway=DataGateway(settings.reader_dsn, self.policy),
            dbt=DbtRunner(settings.dbt_env(), settings.dbt_prod_state_dir), git=self.git, superset=self.superset,
            store=self.store, audit=self.audit,
            visual=VisualQaAgent(settings.superset_url, settings.superset_user, settings.superset_password,
                                 self.registry.policies,
                                 {kind: v.engine_type for kind, v in self.registry.visualizations.items()}),
            state_dir=state, bi_database_name=settings.superset_database_name,
            bi_database_uri=settings.superset_database_uri, superset_public_url=settings.superset_public_url,
            dbt_dev_schema=settings.dbt_dev_schema)
        self.lifecycle = Lifecycle(self.tools, settings.exports_dir)
        # the Studio's tiles: one picture of the dashboard, cut per slot (aibi/picture.py)
        self.pictures = Pictures(self.tools.visual, state)
        # the Studio's copilot: a request in words, answered with a proposal and never with a change
        self.copilot = Copilot(self.registry, self.policy, self.tools.dashboards)
        # taking a version to another Superset — the « run » environment — and proving it arrived
        self.deployer = Deployer(self.store, self.audit, self.lifecycle, self.policy, self.registry)
        self.targets = config_targets()
        self.people = People(self.registry, self.policy, self.superset, self.audit, settings.superset_user)
        # the password asked again at Approve for PROD and at every Publish, checked by a fresh sign-in to
        # Superset and never kept (aibi/stepup.py)
        self.stepup = StepUp(self.people.check_password)
        # what each person chose for themselves — today the Studio's mode — kept by the engine so that it
        # follows them to another browser
        self.preferences = Preferences(state / "preferences.json")
        self.parser = get_parser(settings.llm_provider, self.registry, model=settings.llm_model,
                                 api_key=settings.llm_api_key, base_url=settings.llm_base_url)
        self.pipeline = Pipeline(self.tools, self.lifecycle, self.parser)
        # Superset is the interface: the engine's own records are shown there — tables, two dashboards, the
        # gate of each project as a tag (superset_view.py). A Superset session of its own: it runs beside a
        # generation, and a requests session is not shared between threads.
        self.view = SupersetView(
            self.registry, self.store, self.audit,
            SupersetAdapter(settings.superset_url, settings.superset_user, settings.superset_password),
            self.git.projects.path, settings.records_dsn,
            (settings.superset_database_name.replace("(read-only)", "records (read-only)"),
             settings.records_database_uri))
        # one generation at a time: each drives dbt and a browser, and two would also race on one dashboard
        self.busy = threading.Lock()
        self._compatibility: tuple[float, dict[str, Any]] = (0.0, {})

    def compatibility(self, fresh: bool = False) -> dict[str, Any]:
        """The matrix beside what is running. Asked of the BI engine and the warehouse at most every five
        minutes: /health is polled, and a version does not change between two polls."""
        asked_at, found = self._compatibility
        if fresh or not found or time.monotonic() - asked_at > 300:
            found = compatibility.report(self.registry.compatibility, __version__, compatibility.running(
                self.superset.version(), self.tools.gateway.server_version()))
            self._compatibility = (time.monotonic(), found)
        return found

    def bootstrap(self) -> None:
        commit = self.git.sync_governed_project(self.settings.dbt_project_dir)
        self.git.projects.ensure()
        nodes = lineage_from_artifacts(self.settings.dbt_prod_state_dir, "prod")
        self.store.save_lineage(nodes)
        self.dbt_semantic_layer = semantic_layer(self.settings.dbt_prod_state_dir,
                                                 [m.key for m in self.registry.metrics.values()])
        self.audit.record(action="service:start", user="system", request_id="-", actor="system",
                          ai_model=self.parser.name,
                          git_commit=commit,
                          detail={"version": __version__, "dbt_project_commit": commit, "dbt_models": len(nodes),
                                  "untested_components": self.compatibility(fresh=True)["untested"],
                                  "dbt_semantic_layer": self.dbt_semantic_layer,
                                  "datasets": len(self.registry.datasets), "metrics": len(self.registry.metrics),
                                  "templates": len(self.registry.templates)})


service: Optional[Service] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global service
    service = Service(get_settings())
    service.bootstrap()
    service.view.watch()
    yield


app = FastAPI(title="SharpSight AI BI", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)


def _channel_of(authorization: str) -> Optional[str]:
    """Which way a request came, from its token alone: what every audit record of the request carries."""
    if service is None:
        return None
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    settings = service.settings
    if _same(token, settings.api_token):
        return "command line"
    if _same(token, settings.superset_gateway_token) or _same(token, getattr(settings, "superset_decision_token", "")):
        return "Superset"
    return None


class _Channel:
    """Sets the audit's channel for the whole of a request, before any route or dependency runs. A plain ASGI
    layer, so that the value is in the context every thread of the request is started from."""

    def __init__(self, inner):  # noqa: ANN001
        self.inner = inner

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope.get("type") != "http":
            return await self.inner(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        mark = CHANNEL.set(_channel_of(headers.get("authorization", "")))
        try:
            return await self.inner(scope, receive, send)
        finally:
            CHANNEL.reset(mark)


app.add_middleware(_Channel)


# What each acting route is called in the audit trail, when it is refused before it could say so itself.
_ACTS = {
    ("POST", "/projects/{project_id}/commit"): "commit:edited_in_superset",
    ("POST", "/projects/{project_id}/draft/commit"): "commit:studio_draft",
    ("PUT", "/projects/{project_id}/draft"): "draft:save",
    ("DELETE", "/projects/{project_id}/draft"): "draft:discard",
    ("POST", "/projects/{project_id}/versions/{version}/deploy"): "deployment",
    ("POST", "/projects/{project_id}/versions/{version}/decisions/approve"): "decision:approve",
    ("POST", "/projects/{project_id}/versions/{version}/decisions/reject"): "decision:reject",
    ("POST", "/projects/{project_id}/versions/{version}/publish"): "decision:publish",
    ("POST", "/projects/{project_id}/approve"): "decision:approve",
    ("POST", "/projects/{project_id}/reject"): "decision:reject",
    ("POST", "/projects/{project_id}/restore"): "restore",
    ("POST", "/projects/{project_id}/discard"): "discard",
    ("POST", "/projects/generate"): "generate",
    ("POST", "/registry/reload"): "registry:reload",
    ("POST", "/people/sync"): "people:sync",
}


def _refusal_on_record(request: Request, exc: Exception, status: int) -> None:
    """A refused act is a fact of the trail like an accepted one (ADR 0026, « Audit »). Routes that know more
    record their own refusal and mark the exception; this records the others — a capability a route checks,
    a token used where it does not reach, a call made while another runs. Reading is not recorded: a refused
    GET changes nothing and would bury the trail."""
    if service is None or request.method == "GET" or getattr(exc, "audited", False):
        return
    route = getattr(request.scope.get("route"), "path", request.url.path)
    params = request.path_params or {}
    reason = getattr(exc, "detail", None) or str(exc)
    try:
        service.audit.record(action=_ACTS.get((request.method, route), "request"), actor="human",
                             user=getattr(request.state, "user", None) or request.headers.get("x-sharpsight-user")
                             or "-", request_id=str(uuid.uuid4()), project_id=params.get("project_id"),
                             version=params.get("version"), outcome="refused",
                             detail={"route": f"{request.method} {route}", "status": status,
                                     "reason": str(reason)[:600], "code": getattr(exc, "code", None)})
    except Exception:  # noqa: BLE001 — a trail that cannot be written must not turn a refusal into a 500
        pass


@app.exception_handler(PolicyError)
async def _policy(request: Request, exc: PolicyError):
    _refusal_on_record(request, exc, 403)
    return JSONResponse(status_code=403, content={"error": str(exc), "code": exc.code})


@app.exception_handler(RegistryError)
async def _registry(_, exc: RegistryError):
    return JSONResponse(status_code=404, content={"error": str(exc)})


@app.exception_handler(LifecycleError)
async def _lifecycle(request: Request, exc: LifecycleError):
    _refusal_on_record(request, exc, 409)
    return JSONResponse(status_code=409, content={"error": str(exc)})


@app.exception_handler(StarletteHTTPException)
async def _http(request: Request, exc: StarletteHTTPException):
    if exc.status_code in (403, 409, 429):
        _refusal_on_record(request, exc, exc.status_code)
    return await http_exception_handler(request, exc)


@app.exception_handler(ToolError)
async def _tool(_, exc: ToolError):
    return JSONResponse(status_code=400, content={"error": str(exc)})


@app.exception_handler(SupersetError)
async def _superset(_, exc: SupersetError):
    return JSONResponse(status_code=502, content={"error": f"the BI engine answered: {exc}"})


# What SUPERSET may ask with its gateway token — the token the extension and the SharpSight pages inside
# Superset carry, for the person signed in there. Everything a developer DOES in the Studio is here, and what
# anyone READS there; nothing that approves, sends back, publishes, deploys or restores is, so the rule that
# PROD needs a second person cannot be gone round with the only secret most of Superset's code can reach.
SUPERSET_MAY = frozenset({
    ("GET", "/projects"), ("GET", "/projects/{project_id}/changes"),
    ("POST", "/projects/{project_id}/commit"), ("GET", "/runs/{run_id}"),
    # the Studio: what it draws, the draft it keeps, and the tiles it shows
    ("GET", "/projects/{project_id}/studio"), ("PUT", "/projects/{project_id}/draft"),
    ("DELETE", "/projects/{project_id}/draft"), ("POST", "/projects/{project_id}/draft/validate"),
    ("POST", "/projects/{project_id}/draft/commit"), ("POST", "/projects/{project_id}/pictures"),
    ("GET", "/projects/{project_id}/picture/{slot}"),
    # the copilot and the gallery: both answer with a proposal and change nothing by themselves
    ("POST", "/projects/{project_id}/propose"), ("POST", "/projects/{project_id}/compose"),
    ("POST", "/projects/{project_id}/alter"),
    # a new dashboard from the Projects page: from Superset it always stops at the draft, so a person sees
    # it before it is submitted (ADR 0026, « New dashboard »)
    ("POST", "/projects/generate"),
    # what a run found, last time: the levels of validation only a run can produce
    ("GET", "/projects/{project_id}/report"), ("GET", "/datasets/{dataset_id}/lineage"),
    # the immutable package a version was cut as (§47.2 « Export Package »): reading it is not promoting it
    ("GET", "/projects/{project_id}/versions/{version}/package"),
    # where a version may go and where it has been. Taking it there is the decision token's (publish)
    ("GET", "/targets"), ("GET", "/projects/{project_id}/deployments"),
    # the explorer's governed lists (the brief's section 7): read-only, and filtered to this person
    ("GET", "/datasets"), ("GET", "/metrics"), ("GET", "/templates"),
    # one governed dataset, for the Studio's data-modelling screen: its registry metadata and its COLUMNS —
    # what each is called, its type, its role, its classification, whether this person may read it. Never a
    # row of it: the engine can sample a dataset and the Studio is given no way to ask (ADR 0013)
    ("GET", "/datasets/{dataset_id}"),
    # the Data models page and « Where this number comes from »: the catalogue and the chain, read-only
    ("GET", "/models"), ("GET", "/lineage/{kind}/{id}"),
    # the Studio's Analyst | Engineer switch, kept per person
    ("GET", "/me/preferences"), ("PUT", "/me/preferences"),
})

# What Superset may ask with its DECISION token, and nothing else (ADR 0026). Never in SUPERSET_MAY: the
# gateway token is refused here, as this one is refused everywhere else.
SUPERSET_DECIDE = frozenset({
    ("POST", "/projects/{project_id}/versions/{version}/decisions/approve"),
    ("POST", "/projects/{project_id}/versions/{version}/decisions/reject"),
    ("POST", "/projects/{project_id}/versions/{version}/publish"),
})


def superset_may(method: str, route: str) -> bool:
    return (method.upper(), route) in SUPERSET_MAY


def superset_decides(method: str, route: str) -> bool:
    return (method.upper(), route) in SUPERSET_DECIDE


def _same(presented: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(presented.encode(), expected.encode())


def _out_of_reach(request: Request, claimed: str, detail: str) -> HTTPException:
    """A token used on a route it does not reach: refused, and on the record under the name it claimed."""
    refused = HTTPException(status_code=403, detail=detail)
    request.state.user = claimed or "-"
    _refusal_on_record(request, refused, 403)
    refused.audited = True
    return refused


def caller(request: Request, authorization: str = Header(default=""),
           x_sharpsight_user: str = Header(default="")) -> Identity:
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    route = getattr(request.scope.get("route"), "path", "")
    if _same(token, service.settings.api_token):
        request.state.via = "command line"
    elif _same(token, service.settings.superset_gateway_token):
        request.state.via = "Superset"
        if not superset_may(request.method, route):
            raise _out_of_reach(request, x_sharpsight_user, (
                "this token is Superset's: with it the engine answers for the projects, the Studio, a validation, "
                "a commit and a run, and for nothing that decides — an approval, a send-back or a publication "
                "is asked with Superset's decision token, and anything else from the command line"))
    elif _same(token, getattr(service.settings, "superset_decision_token", "")):
        request.state.via = "Superset"
        request.state.decision = True
        if not superset_decides(request.method, route):
            raise _out_of_reach(request, x_sharpsight_user, (
                "this is Superset's decision token: with it the engine answers an approval, a send-back and a "
                "publication of a named version, and nothing else — not even a save"))
    else:
        raise HTTPException(status_code=401, detail="this API is called by the SharpSight gateway, with its token")
    identity = service.policy.identify(x_sharpsight_user)
    request.state.user = identity.user
    return identity


def reader(identity: Identity = Depends(caller)) -> Identity:
    service.policy.require(identity, "bi.read")
    return identity


# Who works in the factory: whoever makes a dashboard or decides on one. The Studio and a version's report
# are review material, so reading them needs one of these, not bi.read alone (ADR 0026, « Reading »).
FACTORY = ("bi.generate", "bi.approve_uat", "bi.approve_prod", "bi.publish", "bi.reject", "bi.restore")


def factory(identity: Identity = Depends(reader)) -> Identity:
    if not any(capability in identity.capabilities for capability in FACTORY):
        raise PolicyError(f"{identity.user} reads dashboards and the Data models page: the Studio, its versions "
                          "and their reports are for those who make a dashboard or decide on one",
                          "not_in_the_factory")
    return identity


def _project(project_id: str, identity: Identity) -> dict[str, Any]:
    body = service.store.get_project(project_id)
    if body is None or body.get("tenant") != identity.tenant:
        raise HTTPException(status_code=404, detail=f"no BI project {project_id}")
    return body


def _refused(exc: Exception, user: str, action: str, project_id: Optional[str] = None,
             version: Optional[str] = None, sha256: Optional[str] = None,
             detail: Optional[dict[str, Any]] = None) -> Exception:
    """Put a refusal on the record, with what the route knows, and mark it so the handler does not record it a
    second time. Returns the exception, to be raised again as it was."""
    service.audit.record(action=action, user=user, request_id=str(uuid.uuid4()), actor="human",
                         project_id=project_id, version=version, sha256=sha256, outcome="refused",
                         detail={"reason": str(getattr(exc, "detail", None) or exc)[:600],
                                 "code": getattr(exc, "code", None), **(detail or {})})
    return _marked(exc)


def _marked(exc: Exception) -> Exception:
    """An exception whose refusal is already on the record — by this API or by the lifecycle."""
    try:
        exc.audited = True  # type: ignore[attr-defined]
    except AttributeError:
        pass
    return exc


# ── the three steps people are shown, and who may do what (ADR 0026) ───────────────────────────────────────
def _step(record: Optional[ProjectVersion], latest: Optional[str] = None,
          attempt: Optional[dict[str, Any]] = None, problems: Optional[int] = None) -> dict[str, Any]:
    """step, step_detail and gate, from the one mapping in models.py."""
    return model_defs.step(record, latest=latest, attempt=(attempt or {}).get("status"), problems=problems)


def _makers(record: Optional[ProjectVersion]) -> list[str]:
    """Everyone who made this version: its requester and every person who saved its draft (kept on the
    version at commit, lifecycle.store_version)."""
    if record is None:
        return []
    return sorted({record.created_by, *(record.contributors or [])} - {""})


_LOCAL = {"edit": "bi.generate", "submit": "bi.generate", "discard": "bi.generate", "restore": "bi.restore",
          "deploy": "bi.publish"}


def _explain(identity: Identity, action: str, record: Optional[ProjectVersion],
             latest: Optional[str] = None) -> Optional[str]:
    """The sentence the engine would refuse this act with, or None when it would take it.

    A decision on a version (approve, send back, publish) is policy_engine.explain — the same code the
    lifecycle judges the click with. Someone who made the version is told THAT first, in the policy's own
    four-eyes sentence, rather than which role they lack: it is the reason that would stay true if they held
    it. Taking a version to another Superset is the publisher's rule without the PROD approval it does not
    rest on; editing, discarding and restoring are a capability each."""
    if action in DECISIONS:
        maker = getattr(service.policy, "_not_maker", None)
        if record is not None and action != "reject" and maker is not None:
            said = maker(identity, record.created_by, record.contributors or [], record.version,
                         "publish it" if action == "publish" else
                         f"approve it for {'UAT' if action == 'approve_uat' else 'PROD'}")
            if said is not None:
                return str(said)
        return service.policy.explain(identity, action, record, latest)
    capability = _LOCAL.get(action)
    if action == "deploy":
        if identity.type != "human":
            return "only a person can publish a version"
        if record is not None and identity.user in _makers(record):
            return (f"{identity.user} made version {record.version}: a second person, who did not make it, must "
                    "publish it")
    if capability and capability not in identity.capabilities:
        return f"{identity.user} may not do this (it needs {capability})"
    return None


def _require(identity: Identity, action: str, record: Optional[ProjectVersion],
             latest: Optional[str] = None) -> None:
    """Refuse as the lifecycle would: where the version stands is a conflict (409), who asks is a refusal
    (403) — with the sentence explain() gives."""
    reason = _explain(identity, action, record, latest)
    if not reason:
        return
    judged = service.policy.judge(identity, action, record, latest) if action in DECISIONS else None
    if judged is not None and str(judged) == reason:
        if judged.code in STATE_CODES:
            raise LifecycleError(reason)
        raise PolicyError(reason, judged.code)
    raise PolicyError(reason, "four_eyes" if action in DECISIONS else "not_allowed")


# ── the account a decision from Superset is held to ─────────────────────────────────────────────────────────
# The SharpSight role in Superset each decision is taken under: the person must hold it there, on the account
# the people sync granted it to (people.why_not_pinned).
DECIDES_AS = {"approve_uat": ("sharpsight_bi_reviewer",), "approve_prod": ("sharpsight_bi_reviewer",),
              "reject": ("sharpsight_bi_reviewer", "sharpsight_bi_release_manager"),
              "publish": ("sharpsight_bi_release_manager",), "deploy": ("sharpsight_bi_release_manager",)}


def _pin(identity: Identity, action: str) -> None:
    """The person Superset named, checked through the engine's OWN admin session before anything is decided:
    the account the people sync granted, still active, holding the role this decision is taken under. A name
    Superset passes for an account made some other way is refused (ADR 0026, « account pinning »)."""
    reasons = [service.people.why_not_pinned(identity.user, role) for role in DECIDES_AS[action]]
    if all(reasons):
        raise PolicyError(f"a decision from Superset is held to the account it names, and {reasons[0]}", "not_pinned")


def _version_entry(record: ProjectVersion, latest: Optional[str]) -> dict[str, Any]:
    package = record.package or {}
    shown = _step(record, latest)
    superseded = latest if record.status == "READY_FOR_REVIEW" and latest and latest != record.version else None
    return {"version": record.version, "status": record.status, "state": record.state, **shown,
            "created_at": record.created_at, "created_by": record.created_by,
            "title": record.title, "git_commit": record.git_commit,
            # the file's name — what the package records (lifecycle.build_package), and what Export asks for
            "package": package.get("file"), "sha256": package.get("sha256"),
            "packaged_at": package.get("packaged_at"), "superseded_by": superseded,
            "approvals": [a.model_dump() for a in record.approvals],
            "history": [h.model_dump() for h in record.history],
            "contributors": list(record.contributors or []),
            "validation": {k: record.validation.get(k) for k in ("passed", "checks", "failures", "warnings")
                           if k in record.validation}}


def _versions(project: dict[str, Any]) -> list[dict[str, Any]]:
    found = service.store.list_versions(project["project_id"])
    latest = found[-1].version if found else None
    return [_version_entry(v, latest) for v in found]


# ── health ──────────────────────────────────────────────────────────────────────────────────────────────────
@app.get("/health")
def health() -> dict[str, Any]:
    checks = {"bi_engine": service.superset.health()}
    try:
        checks["warehouse"] = service.tools.gateway.ping()
    except Exception:  # noqa: BLE001
        checks["warehouse"] = False
    return {"status": "ok" if all(checks.values()) else "degraded", "version": __version__, **checks,
            "ai_model": service.parser.name,
            "registry": {"datasets": len(service.registry.datasets), "metrics": len(service.registry.metrics),
                         "templates": len(service.registry.templates)},
            "dbt_semantic_layer": service.dbt_semantic_layer,
            # when the engine's records were last copied to where Superset draws them, and how many — and
            # why not, if the last attempt failed (it is tried again within a minute)
            "shown_in_superset": {**service.view.last, "error": service.view.error},
            # running against versions nobody verified is not a failure, and is not hidden either
            "untested_components": service.compatibility()["untested"]}


@app.get("/compatibility")
def compatibility_matrix(identity: Identity = Depends(reader)) -> Any:
    """The compatibility matrix, with the version of each component as it is running now."""
    return service.compatibility(fresh=True)


# ── registries ──────────────────────────────────────────────────────────────────────────────────────────────
def _context(identity: Identity, project_id: Optional[str] = None, actor: str = "human") -> ToolContext:
    return ToolContext(identity=identity, request_id=str(uuid.uuid4()), ai_model=service.parser.name,
                       project_id=project_id, actor=actor)


@app.get("/datasets")
def datasets(identity: Identity = Depends(reader)) -> Any:
    return service.tools.list_datasets(_context(identity))


@app.get("/datasets/{dataset_id}")
def dataset(dataset_id: str, identity: Identity = Depends(reader)) -> Any:
    ctx = _context(identity)
    return {**service.tools.get_dataset(ctx, dataset_id=dataset_id),
            **service.tools.get_dataset_schema(ctx, dataset_id=dataset_id)}


@app.get("/datasets/{dataset_id}/lineage")
def dataset_lineage(dataset_id: str, identity: Identity = Depends(reader)) -> Any:
    found = service.policy.require_dataset(identity, dataset_id)
    seen: dict[str, Any] = {}

    def walk(model_name: str, unique_id: Optional[str] = None) -> None:
        node = service.store.lineage_by_id(unique_id) if unique_id else service.store.lineage_for(model_name)
        if node is None or node["unique_id"] in seen:
            return
        seen[node["unique_id"]] = {k: node[k] for k in ("name", "resource_type", "environment", "relation",
                                                        "materialized", "path", "tests", "depends_on")}
        for parent in node["depends_on"]:
            walk(parent["name"], parent["unique_id"])

    walk(found.source_model)
    return {"dataset": found.id, "model": found.source_model, "derived_from": found.derived_from,
            "metrics": [m.id for m in service.registry.metrics.values() if service.tools.semantic.valid_on(m, found)[0]],
            "nodes": list(seen.values())}


@app.get("/metrics")
def metrics(certified_only: bool = False, identity: Identity = Depends(reader)) -> Any:
    return service.tools.list_metrics(_context(identity), certified_only=certified_only)


@app.get("/dimensions/{name}")
def dimension(name: str, dataset_id: Optional[str] = None, identity: Identity = Depends(reader)) -> Any:
    return service.tools.get_dimension(_context(identity), dimension=name, dataset_id=dataset_id)


@app.get("/templates")
def templates(identity: Identity = Depends(reader)) -> Any:
    return service.tools.list_dashboard_templates(_context(identity))


@app.get("/templates/{template_id}")
def template(template_id: str, identity: Identity = Depends(reader)) -> Any:
    return service.tools.get_dashboard_template(_context(identity), template_id=template_id)


# ── tools ───────────────────────────────────────────────────────────────────────────────────────────────────
class ToolCall(BaseModel):
    project_id: Optional[str] = None
    arguments: dict[str, Any] = Field(default_factory=dict)


@app.get("/tools")
def tools(identity: Identity = Depends(reader)) -> Any:
    return [{"name": spec.name, "description": spec.description, "needs": spec.capability,
             "arguments": spec.arguments.model_json_schema()} for spec in Toolbox.specs()]


@app.post("/tools/{name}")
def call_tool(name: str, call: ToolCall, identity: Identity = Depends(caller)) -> Any:
    return service.tools.call(name, _context(identity, call.project_id), call.arguments)


# ── generation ──────────────────────────────────────────────────────────────────────────────────────────────
class GenerateRequest(BaseModel):
    # the request in words: `prompt` for the command line, `request` for the Projects page's « New dashboard »
    prompt: str = Field(default="", max_length=4000)
    request: str = Field(default="", max_length=4000)
    # stop at the draft: plan and compose, keep the result as the project's draft, and store no version —
    # the person sees it in the Studio before anything is submitted (ADR 0026, « New dashboard »)
    as_draft: bool = False
    wait: bool = False

    @model_validator(mode="after")
    def _said(self) -> "GenerateRequest":
        if len((self.prompt or self.request).strip()) < 10:
            raise ValueError("a request says what the dashboard is for, in at least ten characters")
        return self

    @property
    def text(self) -> str:
        return (self.prompt or self.request).strip()


def _thread(work: Callable[[], None], name: str) -> threading.Thread:
    """A run's own thread, started in a copy of the request's context: what it records carries the channel
    the request came by, as everything recorded while answering does."""
    context = contextvars.copy_context()
    return threading.Thread(target=context.run, args=(work,), name=name, daemon=True)


def _accepts(function: Callable[..., Any], name: str) -> bool:
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(p.kind is p.VAR_KEYWORD for p in parameters.values())


def _call(function: Callable[..., Any], **offered: Any) -> Any:
    """Call a collaborator with the arguments it names, out of those offered. The engine's modules are built
    by separate hands from one written contract (ADR 0026); this keeps a route working whichever keyword a
    signature settled on, and fails loudly — a TypeError — when one it needs is not offered at all."""
    parameters = inspect.signature(function).parameters
    if any(p.kind is p.VAR_KEYWORD for p in parameters.values()):
        return function(**offered)
    return function(**{name: value for name, value in offered.items() if name in parameters})


@app.post("/projects/generate")
def generate(request: GenerateRequest, response: Response, identity: Identity = Depends(caller)) -> Any:
    service.policy.require(identity, "bi.generate")
    # From Superset a generation always stops at the draft, and never holds the call open: the person reads
    # what was made in the Studio, then submits it. The command line keeps today's behaviour unless it asks.
    from_superset = CHANNEL.get() == "Superset"
    as_draft = request.as_draft or from_superset
    wait = request.wait and not from_superset
    if as_draft and not _accepts(service.pipeline.execute, "as_draft"):
        raise HTTPException(status_code=501, detail=(
            "this engine cannot stop a generation at the draft yet: its pipeline has no as_draft. Nothing "
            "was started"))
    if not service.busy.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="a generation is already running; this kit runs one at a time")
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=str(uuid.uuid4()), user=identity.user,
                    prompt=request.text, ai_model=service.parser.name, steps=new_steps())
    service.store.save_run(run)

    def work() -> None:
        try:
            if as_draft:
                service.pipeline.execute(run, identity, as_draft=True)
            else:
                service.pipeline.execute(run, identity)
        finally:
            service.busy.release()

    if wait:
        work()
        return service.store.get_run(run.id)
    _thread(work, f"run-{run.id}").start()
    response.status_code = 202
    return {"run_id": run.id, "request_id": run.request_id, "status": "running", "as_draft": as_draft}


@app.get("/runs/{run_id}")
def get_run(run_id: str, identity: Identity = Depends(reader)) -> Any:
    run = service.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"no run {run_id}")
    return run


@app.get("/runs")
def list_runs(project_id: Optional[str] = None, identity: Identity = Depends(reader)) -> Any:
    return [{"id": r.id, "project_id": r.project_id, "status": r.status, "quality_gate": r.quality_gate,
             "user": r.user, "version": r.version, "started_at": r.started_at, "ended_at": r.ended_at,
             "error": r.error}
            for r in service.store.list_runs(project_id)]


# ── what a person edited in Superset: validated, and committed as a version ────────────────────────────────
# Superset is where a chart is edited — its own Explore, not a screen of ours. What a person changed there is
# read back in the specification's words (ChartAgent.read_back). `validate` says what would be taken, what
# cannot be, and what a specification has no place for; `commit` takes it and sends the project down the same
# road as a generated one — validation, the BI engine, visual QA, a version, a git commit, a package, review.
def _edited(project: dict[str, Any]) -> dict[str, Any]:
    project_id = project["project_id"]
    if not project.get("spec") or not (project.get("engine") or {}).get("dashboard"):
        raise LifecycleError(f"{project_id} has no dashboard in Superset to read")
    latest = service.store.latest_version(project_id)
    charts = service.tools.superset_changes(project)
    takeable = [c for c in charts if c["changed"] and not c["refused"]]
    refused = [c for c in charts if c["refused"]]
    set_back = [c for c in charts if c["not_carried"]]
    on_dashboard = service.tools.dashboard_differences(project)
    drift = service.lifecycle.drift(latest) if latest else None
    why_not = None
    if latest and latest.status in HELD:
        why_not = (f"{project_id} v{latest.version} is {latest.status}: this kit has one BI engine, so a commit would "
                   "rewrite the promoted dashboard in place")
    elif refused:
        why_not = "Superset holds what cannot be a governed chart — " + "; ".join(
            f"{c['title']} ({c['slot']}): {', '.join(c['refused'])}" for c in refused)
    elif not takeable:
        why_not = ("no chart was changed in Superset in a way a specification carries" + (
            "; what was changed is on the dashboard itself — " + "; ".join(on_dashboard) + " — and a specification "
            "has no place for it: restore the version to put it back" if on_dashboard else
            f"; the dashboard still differs from version {latest.version} ({drift}) by a setting a specification "
            "has no place for: restore the version to put it back" if drift else
            f": Superset shows version {latest.version} as validated" if latest else ""))
    return {"project_id": project_id, "version": latest.version if latest else None,
            "gate": latest.status if latest else (project.get("attempt") or {}).get("status"),
            "dashboard": project["engine"]["dashboard"].get("url"),
            "same_as_validated": drift is None if latest else None, "difference": drift,
            "charts": [{k: c[k] for k in ("slot", "chart_id", "title", "changed", "refused", "not_carried", "in_step")}
                       for c in charts],
            # the dashboard itself, as its editor left it: a commit applies the specification again, and undoes these
            "on_the_dashboard": on_dashboard,
            "would_take": [c["slot"] for c in takeable], "would_set_back": [c["slot"] for c in set_back],
            "can_commit": why_not is None, "why_not": why_not, "_adopted": {c["slot"]: c["adopted"] for c in takeable}}


@app.get("/projects/{project_id}/changes")
def project_changes(project_id: str, identity: Identity = Depends(reader)) -> Any:
    found = _edited(_project(project_id, identity))
    found.pop("_adopted")
    return found


class Commit(BaseModel):
    comment: str = Field(default="", max_length=500)


@app.post("/projects/{project_id}/commit")
def project_commit(project_id: str, body: Commit, response: Response, identity: Identity = Depends(caller)) -> Any:
    try:
        service.policy.require(identity, "bi.generate")
        project = _project(project_id, identity)
        found = _edited(project)
        if not found["can_commit"]:
            raise LifecycleError("nothing was committed: " + found["why_not"])
        spec = DashboardSpec(**project["spec"])
        spec.components = [ComponentSpec(**found["_adopted"][c.slot]) if c.slot in found["_adopted"] else c
                           for c in spec.components]
        if not service.busy.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="a generation is already running; this kit runs one at a time")
    except (LifecycleError, PolicyError, HTTPException) as exc:
        raise _refused(exc, identity.user, "commit:edited_in_superset", project_id)
    taken = {c["slot"]: c["changed"] for c in found["charts"] if c["slot"] in found["would_take"]}
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=str(uuid.uuid4()), user=identity.user, project_id=project_id,
                    prompt=(f"Commit of what was edited in Superset for {project_id} ({', '.join(sorted(taken))})"
                            + (f": {body.comment}" if body.comment else "")),
                    ai_model=service.parser.name, steps=new_steps())
    service.store.save_run(run)
    service.audit.record(action="commit:edited_in_superset", user=identity.user, request_id=run.request_id,
                         actor="human", project_id=project_id, metrics=spec.metrics(),
                         detail={"taken": taken, "comment": body.comment, "from_version": found["version"],
                                 "set_back": {c["slot"]: c["not_carried"] for c in found["charts"] if c["not_carried"]},
                                 "undone_on_the_dashboard": found["on_the_dashboard"]})

    def work() -> None:
        try:
            service.pipeline.execute(run, identity, edited=(project_id, spec))
        finally:
            service.busy.release()

    _thread(work, f"run-{run.id}").start()
    response.status_code = 202
    return {"run_id": run.id, "request_id": run.request_id, "status": "running", "taken": sorted(taken),
            "set_back": found["would_set_back"], "undone_on_the_dashboard": found["on_the_dashboard"]}


# ── the Studio ──────────────────────────────────────────────────────────────────────────────────────────────
# The workspace of the brief's section 47, served to a page inside Superset (studio/addon/sharpsight_bi.py).
# It adds one state to this service: a DRAFT — the specification a person is editing, which is neither the
# committed version nor what Superset holds (§50.2). A draft is kept with its project, carries a token so two
# people cannot overwrite each other silently (§50.3), and becomes a version through the SAME road as every
# other commit: the pipeline, its ten gates, visual QA, git, a package.


def _token(draft: Optional[dict[str, Any]]) -> str:
    """What a save must present to be accepted: a fingerprint of the draft it is a change to."""
    if not draft:
        return "none"
    return hashlib.sha256(json.dumps(draft.get("spec"), sort_keys=True).encode()).hexdigest()[:16]


def _studio_spec(project: dict[str, Any]) -> tuple[DashboardSpec, bool]:
    """What the Studio shows: the draft when there is one, the project's own specification otherwise."""
    draft = project.get("draft")
    if draft:
        return DashboardSpec(**draft["spec"]), True
    return DashboardSpec(**project["spec"]), False


def _filter_options(spec: DashboardSpec, template: Any, identity: Identity) -> list[dict[str, Any]]:
    """The columns a filter may be put on. A filter reaches charts, so it is offered only on a dataset the
    dashboard already uses; the template says which ROLES of column may be filtered on and how many filters
    it allows; the registry says which columns this person may read at all."""
    offered: dict[str, dict[str, Any]] = {}
    for dataset_id in spec.datasets():
        dataset = service.registry.datasets.get(dataset_id)
        if dataset is None or not service.policy.can_read(identity, dataset):
            continue
        readable = service.policy.readable_columns(identity, dataset)
        for name, column in dataset.columns.items():
            if name not in readable or column.role not in template.filters.allowed_roles:
                continue
            entry = offered.setdefault(name, {"column": name, "role": column.role, "label": column.label or name,
                                              "datasets": [], "used": name in spec.filters})
            entry["datasets"].append(dataset.id)
    # a filter that does not reach every chart is a warning at validation, so say it here instead of there
    for entry in offered.values():
        entry["reaches_every_chart"] = len(entry["datasets"]) == len(spec.datasets())
    return sorted(offered.values(), key=lambda entry: (not entry["used"], entry["column"]))


def _security(spec: DashboardSpec, identity: Identity) -> dict[str, Any]:
    datasets = [service.registry.datasets[d] for d in spec.datasets() if d in service.registry.datasets]
    metrics = [service.registry.metrics[m] for m in spec.metrics() if m in service.registry.metrics]
    rules = service.policy.row_rules(datasets, metrics)
    return {"audience": service.policy.audience(datasets, metrics),
            "row_rules": rules,
            "classifications": sorted({m.classification for m in metrics}),
            "uncertified": sorted({m.id for m in metrics if not m.certified}
                                  | {d.id for d in datasets if not d.certified})}


def _sees_the_picture(project: dict[str, Any], identity: Identity) -> bool:
    """Whether this person may be shown the project's tiles. A tile is cut from a render made by the engine's
    service account, which reads every row of every dataset, so it is shown only to someone who would see
    exactly that in Superset: a role in the dashboard's audience, and no row-level rule on any dataset it
    reads. Everyone else opens the real dashboard, which Superset draws under their own rules."""
    spec = DashboardSpec(**project["spec"]) if project.get("spec") else None
    built = (project.get("engine") or {}).get("datasets") or {}
    # what the committed specification reads, and what the dashboard in Superset was last built over
    dataset_ids = set(spec.datasets() if spec else []) | set(built)
    datasets = [service.registry.datasets.get(d) for d in sorted(dataset_ids)]
    if not datasets or None in datasets:
        return False                                  # a dataset the registry does not know is not cleared
    metrics = [service.registry.metrics.get(m) for m in (spec.metrics() if spec else [])]
    if None in metrics:
        return False
    audience = service.policy.audience(datasets, metrics)
    return (any(role in audience for role in identity.roles)
            and all(service.policy.can_read(identity, d) and service.policy.row_policy(identity, d) is None
                    for d in datasets))


def _require_the_picture(project: dict[str, Any], identity: Identity) -> None:
    if not _sees_the_picture(project, identity):
        raise PolicyError(f"{identity.user} may not see these tiles: they are drawn as the engine's service "
                          "account sees the dashboard, every row of it. Superset draws the dashboard itself "
                          f"under {identity.user}'s own access.", "picture_denied")


def _mode(user: str) -> str:
    """The Studio mode this person chose. A preference that cannot be read is the default, never an error:
    a mode decides what is shown, not what is allowed."""
    preferences = getattr(service, "preferences", None)
    try:
        return preferences.get(user)["studio_mode"] if preferences is not None else STUDIO_MODES[0]
    except Exception:  # noqa: BLE001
        return STUDIO_MODES[0]


def _empties(template: Any) -> tuple[dict[str, bool], dict[str, str]]:
    """Per slot, whether the dashboard may go without a chart there — where « Remove chart » is offered — and
    when not, the sentence the save and the commit both give (layout.empty_refusal)."""
    refusals = {slot: layout_rules.empty_refusal(template, slot) for slot in template.slots}
    return ({slot: said is None for slot, said in refusals.items()},
            {slot: said for slot, said in refusals.items() if said})


def _spec_at(project: dict[str, Any], version: str) -> Optional[DashboardSpec]:
    try:
        return service.lifecycle.specification_at(project["project_id"], version)
    except Exception:  # noqa: BLE001 — a version git cannot give back is said to be so, not a crash
        return None


def _what_changed(project: dict[str, Any], template: Any) -> Optional[dict[str, Any]]:
    """What the version under review changes, against the last version that went Live — what its audience
    has seen. When none ever did, against the version before it; when there is none, it is the first."""
    found = service.store.list_versions(project["project_id"])
    if not found:
        return None
    latest, earlier = found[-1], found[:-1]
    went_live = [v for v in earlier if v.status in HELD or any(h.status in HELD for h in v.history)]
    against = (went_live or earlier or [None])[-1]
    if against is None:
        return {"of": latest.version, "against": None, "live": False, "changes": [],
                "said": "the first version of this dashboard: everything is new"}
    before, after = _spec_at(project, against.version), _spec_at(project, latest.version)
    if before is None or after is None:
        return {"of": latest.version, "against": against.version, "live": against in went_live, "changes": None,
                "said": "the repository could not give back both versions, so what changed is not shown"}
    return {"of": latest.version, "against": against.version, "live": against in went_live,
            "changes": spec_diff(before, after, template), "said": None}


def _level_one(spec: DashboardSpec, identity: Identity, of: str) -> dict[str, Any]:
    """Level 1 of the brief's validation (§53.1), without touching Superset: the same answer for a save and
    for an explicit validation, so the Studio has one way to show it."""
    report = service.tools.dashboards.validate(spec, identity)
    return {"of": of, "summary": report.summary(),
            "checks": [c.model_dump(exclude_none=True) for c in report.checks],
            "problems": layout_problems(spec, service.registry.template(spec.dashboard.template))}


def _may(identity: Identity, project: dict[str, Any], latest: Optional[ProjectVersion]) -> dict[str, Optional[str]]:
    """Every act the Studio may show, with the sentence that says why not. A control exists only where its
    reason is None — and the route it calls asks the same question again."""
    draft = project.get("draft")
    edit = _explain(identity, "edit", latest)
    submit = edit
    if submit is None and latest is not None and latest.status in HELD:
        submit = (f"Version {latest.version} is {_step(latest)['step']}: a next version would change what its "
                  "audience sees before anyone approved it, and needs a DEV copy this kit does not build yet.")
    if submit is None and not draft:
        submit = "Nothing to submit: save a change first."
    if submit is None and (draft.get("checked") or {}).get("passed") is False:
        submit = (f"The last save found {draft['checked'].get('failures', 0) + draft['checked'].get('problems', 0)}"
                  " problems: fix them before submitting.")
    restore = _explain(identity, "restore", latest)
    if restore is None and latest is not None and latest.state == "PROD":
        restore = "A dashboard in PROD is not restored in place: a new version is approved and published instead."
    if restore is None and latest is None:
        restore = "There is no version to restore."
    return {"edit": edit, "save": edit, "submit": submit,
            "discard": edit or (None if draft else "There is no draft to discard."),
            "approve_uat": _explain(identity, "approve_uat", latest),
            "approve_prod": _explain(identity, "approve_prod", latest),
            "reject": _explain(identity, "reject", latest),
            "publish": _explain(identity, "publish", latest),
            "restore": restore,
            "export": None if latest is not None and (latest.package or {}).get("file")
            else "This version has no package to export."}


def _publish_targets(identity: Identity, project: dict[str, Any],
                     latest: Optional[ProjectVersion]) -> list[dict[str, Any]]:
    """Where « Publish to … » may take the latest version: PROD in this Superset, then every other Superset
    named in the engine's environment, each with the reason it may not, in words."""
    found = [{"name": "PROD", "kind": "this Superset", "gate": "PROD",
              "why_not": _explain(identity, "publish", latest)}]
    deployer = getattr(service, "deployer", None)
    for name, target in sorted((getattr(service, "targets", None) or {}).items()):
        why = _explain(identity, "deploy", latest)
        if why is None and not target.from_studio:
            why = f"{name} is published to from the command line only."
        if why is None and deployer is not None:
            why = deployer.refusal(latest, target, target.gate)
        found.append({"name": name, "kind": "another Superset", "gate": target.gate, "url": target.where,
                      "why_not": why})
    for entry in found:
        entry["may_publish"] = entry["why_not"] is None
    return found


def _studio_payload(project: dict[str, Any], identity: Identity) -> dict[str, Any]:
    spec, from_draft = _studio_spec(project)
    template = service.registry.template(spec.dashboard.template)
    latest = service.store.latest_version(project["project_id"])
    engine = project.get("engine") or {}
    charts = {slot: chart for slot, chart in (engine.get("charts") or {}).items() if chart.get("id")}
    rows = layout_in_force(spec, template)
    empties, empty_refusals = _empties(template)
    reasons = _may(identity, project, latest)
    draft = project.get("draft")
    governed = []
    for component in spec.components:
        metric = service.registry.metrics.get(component.metric)
        dataset = service.registry.datasets.get(component.dataset or "")
        slot = template.slots.get(component.slot)
        governed.append({
            "slot": component.slot, "type": component.type, "metric": component.metric,
            "dimension": component.dimension, "dataset": component.dataset, "title": component.title,
            "description": component.description, "options": component.options.model_dump(exclude_none=True),
            "section": template.section_of(component.slot),
            "purpose": slot.purpose if slot else None, "accepts": slot.accepts if slot else [],
            "mandatory": bool(slot and slot.mandatory),
            # whether « Remove chart » is offered on it: the same rule the save-time checks apply
            "may_be_empty": empties.get(component.slot, not (slot and slot.mandatory)),
            "chart_id": (charts.get(component.slot) or {}).get("id"),
            # what the governance drawer of the brief's section 19 shows, for this chart
            "governance": {
                "metric_certified": bool(metric and metric.certified),
                "metric_version": metric.version if metric else None,
                "metric_owner": metric.owner if metric else None,
                "metric_definition": metric.documentation if metric else None,
                "dataset_certified": bool(dataset and dataset.certified),
                "dataset_owner": dataset.owner if dataset else None,
                "dataset_domain": dataset.domain if dataset else None,
                "dataset_grain": dataset.grain if dataset else None,
            }})
    return {
        "project": {"project_id": project["project_id"], "title": project.get("title"),
                    "template": spec.dashboard.template, "created_by": project.get("created_by"),
                    "dashboard_title": spec.dashboard.title, "description": spec.dashboard.description,
                    "owner": spec.dashboard.owner,
                    "version": latest.version if latest else None,
                    # the three steps people are shown, its detail line, and the raw gate for Engineer's hover
                    **_step(latest, None, project.get("attempt"),
                            None if latest else ((draft or {}).get("checked") or {}).get("failures")),
                    "environment": latest.state if latest else "DEV",
                    "held": bool(latest and latest.status in HELD),
                    "sha256": (latest.package or {}).get("sha256") if latest else None,
                    "dashboard": (engine.get("dashboard") or {}).get("url"),
                    # what this person may do, each from the rules that judge the click — and why not
                    **{f"may_{act}": reason is None for act, reason in reasons.items()},
                    "why_not": {act: reason for act, reason in reasons.items() if reason}},
        "viewer": {"user": identity.user, "roles": list(identity.roles), "studio_mode": _mode(identity.user)},
        # the template's constraints, which are what the canvas is allowed to rearrange
        "template": {"id": template.id, "version": template.version, "name": template.template.name,
                     "grid": template.grid.model_dump(), "rows": [r.model_dump() for r in template.layout],
                     "slots": {name: body.model_dump() for name, body in template.slots.items()},
                     "sections": [s.model_dump() for s in template.section_list()],
                     "min_slot_width": template.responsive.min_slot_width,
                     "viewports": [v.model_dump() for v in template.responsive.viewports],
                     "filters": template.filters.model_dump(),
                     # the canvas at Fit: the template's own widths and heights, row by row, so a tile is
                     # drawn the size the dashboard will give it
                     "layout_grid": [{"row": row.row, "height": row.height,
                                      "section": layout_rules.section_of_row(template, row.row),
                                      "slots": [{"id": p.id, "width": p.width,
                                                 "purpose": getattr(template.slots.get(p.id), "purpose", None),
                                                 "mandatory": bool(getattr(template.slots.get(p.id), "mandatory",
                                                                           False)),
                                                 "may_be_empty": empties.get(p.id, True)} for p in row.slots]}
                                     for row in template.layout]},
        # the moves the canvas may offer, each one tried against the rules the commit's visual QA holds a
        # layout to (layout.allowed_moves): no width, height or park among them today
        "allowed_moves": layout_rules.allowed_moves(spec, template),
        "may_be_empty": empties, "empty_refusal": empty_refusals,
        # the specification itself: what the workspace edits and sends back as a draft. Everything below is
        # read from it, and is here so the page does not have to derive what the engine already knows.
        "spec": spec.model_dump(exclude_none=True),
        "layout": [r.model_dump() for r in rows],
        "layout_of": layout_source(spec),
        "components": governed,
        "filters": spec.filters,
        "sections": [s.model_dump(exclude_none=True) for s in spec.sections],
        "theme": spec.theme.model_dump(exclude_none=True),
        "editing": "draft" if from_draft else "version",
        "draft": {k: draft.get(k) for k in ("saved_at", "saved_by", "saved_by_history", "contributors", "checked")}
        if draft else None,
        "token": _token(draft),
        "problems": layout_problems(spec, template),
        # none for someone the service account's render would show more than Superset shows them
        "pictures": service.pictures.taken(project["project_id"]) if _sees_the_picture(project, identity) else None,
        # what the draft changes about the committed specification — the brief's review panel (§21)
        "diff": spec_diff(DashboardSpec(**project["spec"]), spec, template) if from_draft else [],
        # what the version under review changes against what its audience last saw: the Review panel
        "what_changed": _what_changed(project, template),
        # the versions this project has, each with its step, its package, its approvals and its history
        "versions": _versions(project),
        # where Publish may take the latest version, and why not
        "publish_targets": _publish_targets(identity, project, latest),
        "ask": service.copilot.examples(spec, template),
        # the component library (§47.3): what may be drawn, where each may go, and what is approved but not
        # installed in this BI engine — a library that offered a visualization the engine cannot draw would
        # be offering a refusal
        "visualizations": [
            {"id": name, "status": body.status, "needs": body.needs,
             "slots": [slot for slot, defined in template.slots.items() if name in defined.accepts],
             "purposes": sorted({template.slots[slot].purpose for slot in template.slots
                                 if name in template.slots[slot].accepts})}
            for name, body in service.registry.visualizations.items()],
        # the filters this dashboard may carry: a column of a dataset it already uses, in a role the
        # template allows, that this person may read (§47.5, « for a dashboard: filters »)
        "filter_options": _filter_options(spec, template, identity),
        # who may open the dashboard this becomes, and the row-level rules that follow it — SharpSight's
        # decision, enforced in Superset when a version is built (§19 « Security »)
        "security": _security(spec, identity),
        # the free slots a chart may be added to, with what each accepts: the gallery of §48.3
        "free_slots": [{"slot": slot, "purpose": template.slots[slot].purpose,
                        "accepts": template.slots[slot].accepts,
                        "mandatory": template.slots[slot].mandatory,
                        "section": template.section_of(slot)}
                       for slot in service.copilot._free(spec, template)],
    }


@app.get("/projects/{project_id}/studio")
def studio(project_id: str, identity: Identity = Depends(factory)) -> Any:
    """Everything the workspace draws, in one call: the project, its step, the template's constraints, the
    layout in force, each chart with its governance, the draft if there is one, the versions, and what this
    person may do. Review material: someone who only reads dashboards is refused (ADR 0026)."""
    project = _project(project_id, identity)
    if not project.get("spec"):
        raise LifecycleError(f"{project_id} has no specification yet: a project starts with a request")
    return _studio_payload(project, identity)


class Draft(BaseModel):
    spec: dict[str, Any]
    # the token the page was given: a save against an older draft is refused, not merged silently
    token: str = Field(default="none", max_length=32)


# how many saves a draft remembers by name; who saved it at all is kept apart, and never forgotten
_SAVES_KEPT = 200


@app.put("/projects/{project_id}/draft")
def save_draft(project_id: str, body: Draft, identity: Identity = Depends(caller)) -> Any:
    """Keep what a person is editing, and check it: the answer carries the level-1 report a validation
    gives, so a save IS the check (ADR 0026). It changes nothing in Superset and commits nothing."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    held = _token(project.get("draft"))
    if body.token != held:
        raise HTTPException(status_code=409, detail=(
            "this draft was saved by someone else since the page was opened: reload it, or compare the two. "
            f"The page has {body.token}, the project has {held}."))
    try:
        spec = DashboardSpec(**body.spec)
    except Exception as exc:  # noqa: BLE001 — a malformed draft is an answer, not a crash
        raise HTTPException(status_code=422, detail=f"this is not a specification: {str(exc)[:500]}") from exc
    template = service.registry.template(spec.dashboard.template)
    if spec.dashboard.id != DashboardSpec(**project["spec"]).dashboard.id:
        raise HTTPException(status_code=422, detail="a draft is a change to this project's dashboard, not another")
    before = project.get("draft") or {}
    # Who saved it, every time: the commit copies them onto the version as its contributors, and none of
    # them may then decide on it (ADR 0026, « nobody who made the version decides on it »).
    history = list(before.get("saved_by_history") or (
        [{"by": before["saved_by"], "at": before.get("saved_at")}] if before.get("saved_by") else []))
    now = utcnow()
    history = (history + [{"by": identity.user, "at": now}])[-_SAVES_KEPT:]
    contributors = sorted(set(before.get("contributors") or []) | {entry["by"] for entry in history})
    validation = _level_one(spec, identity, "draft")
    project["draft"] = {"spec": spec.model_dump(exclude_none=True), "saved_at": now, "saved_by": identity.user,
                        "saved_by_history": history, "contributors": contributors,
                        "checked": {"at": now, **{k: validation["summary"][k] for k in
                                                  ("passed", "checks", "failures", "warnings")},
                                    "problems": len(validation["problems"])}}
    service.store.save_project(project_id, project, utcnow())
    service.audit.record(action="draft:save", user=identity.user, request_id=str(uuid.uuid4()), actor="human",
                         project_id=project_id, metrics=spec.metrics(), validation=validation["summary"],
                         detail={"layout_of": layout_source(spec), "rows": len(spec.layout),
                                 "components": len(spec.components), "problems": len(validation["problems"])})
    return {"token": _token(project["draft"]), "saved_at": now, "saved_by": identity.user,
            "contributors": contributors, "problems": validation["problems"], "layout_of": layout_source(spec),
            "validation": validation}


@app.delete("/projects/{project_id}/draft")
def discard_draft(project_id: str, identity: Identity = Depends(caller)) -> Any:
    """Throw the draft away. The committed version and what Superset holds are untouched — and when a
    refused commit left its specification on the project, the last committed one is put back, so what the
    Studio shows after a discard is the version, not the commit that was refused."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    had = project.pop("draft", None)
    restored = _restore_committed(project)
    if had or restored:
        service.store.save_project(project_id, project, utcnow())
        service.audit.record(action="draft:discard", user=identity.user, request_id=str(uuid.uuid4()),
                             actor="human", project_id=project_id,
                             version=restored, detail={"saved_at": (had or {}).get("saved_at"),
                                                       "restored_specification_of": restored})
    return {"discarded": bool(had), "token": "none", "restored": restored}


def _restore_committed(project: dict[str, Any]) -> Optional[str]:
    """When the project's specification is no longer its latest version's — a commit was refused after the
    pipeline wrote it — put the committed one back, and say which version it is. None when nothing moved."""
    latest = service.store.latest_version(project["project_id"])
    if latest is None or not project.get("spec"):
        return None
    committed = _spec_at(project, latest.version)
    if committed is None:
        return None
    if DashboardSpec(**project["spec"]).model_dump(exclude_none=True) == committed.model_dump(exclude_none=True):
        return None
    project["spec"] = committed.model_dump()
    project["spec_valid"] = True
    return latest.version


@app.post("/projects/{project_id}/draft/validate")
def validate_draft(project_id: str, identity: Identity = Depends(reader)) -> Any:
    """Level 1 of the brief's validation (§53.1), on the draft, without touching Superset: the layout, the
    slots, the visualizations, the metrics, the datasets, this person's clearance for each. A save gives the
    same answer; this stays for the command line and for a draft nobody has saved since."""
    project = _project(project_id, identity)
    spec, from_draft = _studio_spec(project)
    return _level_one(spec, identity, "draft" if from_draft else "version")


@app.post("/projects/{project_id}/draft/commit")
def commit_draft(project_id: str, body: Commit, response: Response, identity: Identity = Depends(caller)) -> Any:
    """Make the draft a version — through the same road as any other commit: the pipeline's ten gates, the
    BI engine, visual QA, git, a package. Nothing here is a shortcut past them. « Submit for review » in the
    Studio: what it ends at, when every gate passes, is In review."""
    try:
        service.policy.require(identity, "bi.generate")
        project = _project(project_id, identity)
        if not project.get("draft"):
            raise LifecycleError(f"{project_id} has no draft to commit")
        spec = DashboardSpec(**project["draft"]["spec"])
        # what this commit is OF: the draft as it is now. One saved while the pipeline runs is newer work, and
        # the commit's end must not throw it away
        committed = (_token(project["draft"]), project["draft"].get("saved_at"))
        template = service.registry.template(spec.dashboard.template)
        placing = layout_problems(spec, template)
        if placing:
            raise LifecycleError("the draft's layout is not one the template allows: " + "; ".join(placing))
        latest = service.store.latest_version(project_id)
        if latest and latest.status in HELD:
            raise LifecycleError(f"{project_id} v{latest.version} is {latest.status}: this kit has one BI engine, so "
                                 "a commit would rewrite the promoted dashboard in place")
        if not service.busy.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="a generation is already running; this kit runs one at a time")
    except (LifecycleError, PolicyError, HTTPException) as exc:
        raise _refused(exc, identity.user, "commit:studio_draft", project_id)
    draft = project["draft"]
    # everyone who saved this draft: lifecycle.store_version keeps them on the version as its contributors,
    # and none of them may then decide on it (ADR 0026)
    contributors = model_defs.contributors_of(draft)
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=str(uuid.uuid4()), user=identity.user, project_id=project_id,
                    prompt=(f"Commit of the Studio draft of {project_id}"
                            + (f": {body.comment}" if body.comment else "")),
                    ai_model=service.parser.name, steps=new_steps())
    service.store.save_run(run)
    service.audit.record(action="commit:studio_draft", user=identity.user, request_id=run.request_id, actor="human",
                         project_id=project_id, metrics=spec.metrics(),
                         detail={"comment": body.comment, "from_version": latest.version if latest else None,
                                 "layout_of": layout_source(spec), "saved_at": draft["saved_at"],
                                 "saved_by": draft["saved_by"], "contributors": contributors})

    def work() -> None:
        try:
            done = service.pipeline.execute(run, identity, edited=(project_id, spec))
            if done.status == "succeeded":
                # the draft became the version: what is left to edit is the version itself — unless a newer
                # draft was saved meanwhile, which is kept, to be committed or thrown away on its own
                body_now = service.store.get_project(project_id) or {}
                held = body_now.get("draft")
                if held is not None and (_token(held), held.get("saved_at")) == committed:
                    body_now.pop("draft")
                    service.store.save_project(project_id, body_now, utcnow())
        finally:
            service.busy.release()

    _thread(work, f"run-{run.id}").start()
    response.status_code = 202
    return {"run_id": run.id, "request_id": run.request_id, "status": "running", "layout_of": layout_source(spec),
            "contributors": contributors}


class ProposeRequest(BaseModel):
    request: str = Field(default="", max_length=500)


class Compose(BaseModel):
    slot: str = Field(max_length=40)
    metric: str = Field(max_length=120)
    type: Optional[str] = Field(default=None, max_length=40)
    dimension: Optional[str] = Field(default=None, max_length=120)
    time_grain: Optional[Literal["P1D", "P1W", "P1M"]] = None

    @field_validator("type", "dimension", "time_grain", mode="before")
    @classmethod
    def _unset(cls, value: Any) -> Any:
        # the Studio's form sends an empty choice as "", which means "not set" — and which a Literal refuses
        return None if value == "" else value


def _proposal(project: dict[str, Any], identity: Identity, make) -> Any:  # noqa: ANN001
    spec, _ = _studio_spec(project)
    template = service.registry.template(spec.dashboard.template)
    proposal = make(spec, template)
    service.audit.record(action="copilot:propose", user=identity.user, request_id=str(uuid.uuid4()),
                         actor="ai", ai_model=proposal.read_by, project_id=project["project_id"],
                         metrics=proposal.touches.get("metrics", []),
                         outcome="refused" if proposal.unresolved and not proposal.changes else "ok",
                         detail={"request": proposal.request, "understood": proposal.understood,
                                 "changes": [c.says for c in proposal.changes],
                                 "unresolved": proposal.unresolved})
    return proposal


@app.post("/projects/{project_id}/propose")
def propose(project_id: str, body: ProposeRequest, identity: Identity = Depends(caller)) -> Any:
    """A request in words, answered with a proposal: what it would change, what it touches, whether it would
    pass validation — and the specification as it would be. Nothing is saved. Applying it is the Studio
    sending that specification back as a draft, through the same route as any other change (§47.6)."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    return _proposal(project, identity,
                     lambda spec, template: service.copilot.propose(body.request, spec, template, identity))


@app.post("/projects/{project_id}/compose")
def compose(project_id: str, body: Compose, identity: Identity = Depends(caller)) -> Any:
    """The same proposal, from the Studio's own form rather than from a sentence: a chart on a free slot.
    « Do not force users to use AI » (§48.3) — the manual path is not a prompt, and is checked the same."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    return _proposal(project, identity, lambda spec, template: service.copilot.compose(
        body.slot, body.metric, body.type, body.dimension, body.time_grain, spec, template, identity))


class Alter(BaseModel):
    slot: str = Field(max_length=40)
    type: Optional[str] = Field(default=None, max_length=40)
    metric: Optional[str] = Field(default=None, max_length=120)
    dimension: Optional[str] = Field(default=None, max_length=120)
    dataset: Optional[str] = Field(default=None, max_length=120)


@app.post("/projects/{project_id}/alter")
def alter(project_id: str, body: Alter, identity: Identity = Depends(caller)) -> Any:
    """A chart changed from the Studio's own controls — a dataset, a kind, a metric, a dimension. The same
    proposal the words and the gallery produce: checked, and never applied by asking."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    return _proposal(project, identity, lambda spec, template: service.copilot.alter(
        body.slot, body.model_dump(exclude={"slot"}), spec, template, identity))


class Deploy(BaseModel):
    target: str = Field(max_length=40)
    gate: Literal["UAT", "PROD"] = "UAT"
    comment: str = Field(default="", max_length=500)


@app.get("/targets")
def deployment_targets(identity: Identity = Depends(reader)) -> Any:
    """Where a version may be deployed from here. A target is a Superset somewhere else, named in this
    service's environment and written down nowhere in the repository."""
    return [{"name": name, "url": target.where, "database": target.database_name,
             "from_studio": target.from_studio, "gate": target.gate}
            for name, target in sorted(service.targets.items())]


@app.get("/projects/{project_id}/deployments")
def deployments(project_id: str, identity: Identity = Depends(reader)) -> Any:
    """Every deployment of this project, most recent last — what went where, when, by whom, and what was
    read back."""
    project = _project(project_id, identity)
    return project.get("deployments") or []


@app.post("/projects/{project_id}/versions/{version}/deploy")
def deploy(project_id: str, version: str, body: Deploy, request: Request,
           identity: Identity = Depends(caller)) -> Any:
    """Take a version to another Superset, and prove it arrived — the command line's way; the Studio's is
    « Publish to <target> », a polled run on the publish route.

    What it deploys is the package that was validated — not a new generation — and it deploys only a version
    ALREADY APPROVED for that gate, by someone other than whoever asked for it. Approving is elsewhere, on
    purpose; this executes an approval that exists, and records what it did. Executing it is the release
    manager's (`bi.publish`); every refusal is on the record with the version and the package it named."""
    record = None
    try:
        service.policy.require(identity, "bi.publish")
        project = _project(project_id, identity)
        target = service.targets.get(body.target)
        if target is None:
            raise LifecycleError(f"no deployment target is called « {body.target} ». "
                                 f"This service knows: {', '.join(sorted(service.targets)) or 'none'}")
        if not target.from_studio and getattr(request.state, "via", "") != "command line":
            raise LifecycleError(f"{body.target} is deployed to from the command line only")
        record = service.store.get_version(project_id, version)
        if record is not None:
            _require(identity, "deploy", record)
        refused = service.deployer.refusal(record, target, body.gate)
        if refused:
            raise LifecycleError(refused)
        if not service.busy.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="a generation is already running; this kit runs one at a time")
    except (LifecycleError, PolicyError, HTTPException) as exc:
        raise _refused(exc, identity.user, f"deployment:{body.target}", project_id, version,
                       ((record.package or {}).get("sha256") if record else None), {"gate": body.gate})
    try:
        return service.deployer.deploy(record, target, body.gate, identity.user, str(uuid.uuid4()),
                                       uuid.uuid4().hex[:12])
    finally:
        service.busy.release()


@app.get("/projects/{project_id}/report")
def last_report(project_id: str, identity: Identity = Depends(factory)) -> Any:
    """The whole of the last version's validation — the brief's levels 2 to 6, which only a run can produce:
    the SQL and the data, the security probes, the render, the picture, the timings (§53). Review material,
    as the Studio is."""
    _project(project_id, identity)
    latest = service.store.latest_version(project_id)
    if latest is None:
        raise HTTPException(status_code=404, detail=f"{project_id} has no version yet")
    return {"version": latest.version, "status": latest.status, **_step(latest),
            "created_at": latest.created_at,
            "created_by": latest.created_by, "validation": latest.validation,
            "dashboard": latest.dashboard, "package": latest.package, "built_with": latest.built_with,
            "history": [h.model_dump() for h in latest.history], "approvals": [a.model_dump() for a in latest.approvals]}


@app.post("/projects/{project_id}/pictures")
def take_pictures(project_id: str, identity: Identity = Depends(caller)) -> Any:
    """Cut this project's tiles out of one picture of its dashboard (aibi/picture.py). Expensive on purpose:
    it is a browser, a page load and every chart's own query — so it is a developer's to ask for, like every
    other thing the Studio changes, and only of a dashboard whose every row they may see. Not while a run
    builds or publishes the same dashboard: the picture would be of something half made."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    _require_the_picture(project, identity)
    engine = project.get("engine") or {}
    dashboard = (engine.get("dashboard") or {}).get("id")
    charts = {slot: chart for slot, chart in (engine.get("charts") or {}).items() if chart.get("id")}
    if not dashboard or not charts:
        raise LifecycleError(f"{project_id} has no dashboard in Superset to photograph")
    busy = getattr(service, "busy", None)
    if busy is not None and not busy.acquire(blocking=False):
        raise HTTPException(status_code=409, detail=(
            "a generation or a publication is running on this BI engine: the tiles are taken after it, so "
            "they show the dashboard as it is, not half made"))
    try:
        return service.pictures.cut(project_id, int(dashboard), charts)
    except PictureError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if busy is not None:
            busy.release()


@app.get("/projects/{project_id}/picture/{slot}")
def picture(project_id: str, slot: str, identity: Identity = Depends(reader)) -> Any:
    """One tile: the chart as the dashboard drew it when the pictures were last taken."""
    _require_the_picture(_project(project_id, identity), identity)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", slot):
        raise HTTPException(status_code=404, detail="no such slot")
    path = service.pictures.tile(project_id, slot)
    if path is None:
        raise HTTPException(status_code=404, detail=f"no picture of {slot} has been taken")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-cache"})


# ── projects and versions ───────────────────────────────────────────────────────────────────────────────────
# What a person may have to do about a project, in the order the Projects page lists « Waiting on you »
_AWAITING = ("approve_uat", "approve_prod", "publish")


@app.get("/projects")
def projects(identity: Identity = Depends(reader)) -> Any:
    found = []
    for body in service.store.list_projects():
        if body.get("tenant") != identity.tenant:
            continue
        latest = service.store.latest_version(body["project_id"])
        attempt = body.get("attempt") or {}
        # the decision this person could take on it now, if any — the same rules that judge the click
        awaiting = next((act for act in _AWAITING if _explain(identity, act, latest) is None), None) \
            if latest is not None else None
        found.append({"project_id": body["project_id"], "title": body.get("title"), "template": body.get("template"),
                      "created_by": body.get("created_by"),
                      # where its latest version stands among the quality gates — and, for a project that
                      # has no version, where its only attempt stopped
                      "version": latest.version if latest else None,
                      "status": latest.status if latest else attempt.get("status"),
                      "environment": latest.state if latest else "DEV",
                      # the three steps people are shown (ADR 0026)
                      **_step(latest, None, attempt),
                      "sha256": (latest.package or {}).get("sha256") if latest else None,
                      "awaiting": awaiting, "waiting_on_you": awaiting is not None,
                      "has_draft": bool(body.get("draft")),
                      # the last generation asked of it, whether or not it produced a version
                      "last_attempt": {k: attempt.get(k) for k in ("run_id", "status", "version", "by", "error")}
                      if attempt else None,
                      "dashboard": (body.get("engine") or {}).get("dashboard", {}).get("url")})
    # « Waiting on you » first; otherwise the order the store keeps
    return sorted(found, key=lambda entry: not entry["waiting_on_you"])


@app.get("/projects/{project_id}")
def project(project_id: str, identity: Identity = Depends(reader)) -> Any:
    body = _project(project_id, identity)
    return {"project": {k: body.get(k) for k in ("project_id", "title", "template", "tenant", "created_by",
                                                 "created_at", "spec", "spec_valid", "engine", "dbt", "attempt")},
            "versions": service.store.list_versions(project_id),
            "git": service.git.projects.log(limit=20, path=project_id)}


@app.get("/projects/{project_id}/versions/{version}")
def version(project_id: str, version: str, identity: Identity = Depends(reader)) -> Any:
    _project(project_id, identity)
    record = service.store.get_version(project_id, version)
    if record is None:
        raise HTTPException(status_code=404, detail=f"{project_id} has no version {version}")
    return record


def _file_at(project_id: str, version: str, path: str) -> bytes:
    done = subprocess.run(["git", "-c", "safe.directory=*", "show", f"{project_id}/v{version}:{project_id}/{path}"],
                          cwd=str(service.git.projects.path), capture_output=True)
    if done.returncode != 0:
        raise HTTPException(status_code=404, detail=f"{path} is not in version {version} of {project_id}")
    return done.stdout


@app.get("/projects/{project_id}/versions/{version}/spec")
def version_spec(project_id: str, version: str, identity: Identity = Depends(reader)) -> Any:
    _project(project_id, identity)
    return service.lifecycle.specification_at(project_id, version)


@app.get("/projects/{project_id}/versions/{version}/validation")
def version_validation(project_id: str, version: str, identity: Identity = Depends(reader)) -> Response:
    _project(project_id, identity)
    return Response(_file_at(project_id, version, "tests/validation_report.json"), media_type="application/json")


@app.get("/projects/{project_id}/versions/{version}/screenshot")
def version_screenshot(project_id: str, version: str, viewport: str = "desktop",
                       identity: Identity = Depends(reader)) -> Response:
    _project(project_id, identity)
    if not viewport.isalnum():
        raise HTTPException(status_code=400, detail="a viewport is one word")
    return Response(_file_at(project_id, version, f"documentation/dashboard-{viewport}.png"), media_type="image/png")


@app.get("/projects/{project_id}/versions/{version}/package")
def version_package(project_id: str, version: str, identity: Identity = Depends(reader)) -> FileResponse:
    _project(project_id, identity)
    record = service.store.get_version(project_id, version)
    path = service.lifecycle.package_path(record) if record else None
    if path is None:
        raise HTTPException(status_code=404, detail="this version has no package")
    return FileResponse(path, media_type="application/zip", filename=path.name)


# ── review ──────────────────────────────────────────────────────────────────────────────────────────────────
class Decision(BaseModel):
    target: Literal["UAT", "PROD"]
    comment: str = ""
    confirm: bool = False


class Rejection(BaseModel):
    comment: str = Field(min_length=3)


class Restore(BaseModel):
    version: str


@app.post("/projects/{project_id}/approve")
def approve(project_id: str, decision: Decision, identity: Identity = Depends(caller)) -> Any:
    """The command line's approval of the latest version (`ai-bi.sh approve`). Approve for PROD stops at
    « approved for PROD »; publishing is another person's (`ai-bi.sh publish`)."""
    _project(project_id, identity)
    try:
        return service.lifecycle.promote(identity, project_id, decision.target, decision.comment, decision.confirm,
                                         str(uuid.uuid4()), channel=CHANNEL.get())
    except (LifecycleError, PolicyError) as exc:
        raise _marked(exc)                      # the lifecycle put the refusal on the record


@app.post("/projects/{project_id}/reject")
def reject(project_id: str, rejection: Rejection, identity: Identity = Depends(caller)) -> Any:
    _project(project_id, identity)
    try:
        return service.lifecycle.reject(identity, project_id, rejection.comment, str(uuid.uuid4()),
                                        channel=CHANNEL.get())
    except (LifecycleError, PolicyError) as exc:
        raise _marked(exc)


@app.post("/projects/{project_id}/discard")
def discard(project_id: str, identity: Identity = Depends(caller)) -> Any:
    _project(project_id, identity)
    if not service.busy.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="a generation is running on this BI engine; try again after it")
    try:
        return service.lifecycle.discard(identity, project_id, str(uuid.uuid4()))
    finally:
        service.busy.release()


@app.post("/projects/{project_id}/restore")
def restore(project_id: str, request: Restore, identity: Identity = Depends(caller)) -> Any:
    """Put the dashboard back as a version specified it. Superset keeps no history; SharpSight does."""
    _project(project_id, identity)
    service.policy.require(identity, "bi.restore")
    latest = service.store.latest_version(project_id)
    if latest and latest.state == "PROD":
        raise LifecycleError("a dashboard in PROD is not restored in place: generate a new version and promote it")
    spec = service.lifecycle.specification_at(project_id, request.version)
    ctx = _context(identity, project_id)
    if not service.busy.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="a generation is running on this BI engine; try again after it")
    try:
        verdict = service.tools.save_dashboard_spec(ctx, spec=spec)
        if not verdict.passed:
            raise LifecycleError("that version's specification is no longer valid: "
                                 + "; ".join(f"{c.name} {c.detail}" for c in verdict.failures))
        applied = service.tools.apply_specification(ctx)
    finally:
        service.busy.release()
    service.audit.record(action="restore", user=identity.user, request_id=ctx.request_id, actor="human",
                         project_id=project_id, detail={"restored_version": request.version},
                         superset_assets=[{"type": "dashboard", "id": applied["dashboard"]["id"], "action": "restored"}])
    return {"project_id": project_id, "restored_version": request.version, "dashboard": applied["dashboard"],
            "drift": service.lifecycle.drift(service.store.get_version(project_id, request.version))}


# ── decisions taken in Superset (ADR 0026) ─────────────────────────────────────────────────────────────────
# Approve for UAT, Approve for PROD, Send back and Publish, each naming the version and the sha256 of its
# package. They are reached by the command line's token and by Superset's DECISION token, never by the
# gateway's. Before anything moves: the version is the latest and its package the one shown (409), the
# engine's rules say this person may (403, with the sentence), the account Superset named is pinned, the
# password is typed again where the act reaches the audience, and no other run holds the engine (409). Those
# refusals are recorded here; past them, the lifecycle judges again and records every outcome itself, with the
# channel, the version, the package and the step-up.
class DecisionBody(BaseModel):
    target: Literal["UAT", "PROD"] = "UAT"
    sha256: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=1000)
    confirm: bool = False
    # the person's password, for Approve for PROD: checked by a fresh sign-in and never kept or recorded
    step_up: str = Field(default="", max_length=256, repr=False)


class SendBackBody(BaseModel):
    sha256: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=1000)


class PublishBody(BaseModel):
    # PROD in this Superset, or the name of another one (GET /targets)
    target: str = Field(default="PROD", max_length=40)
    sha256: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=1000)
    step_up: str = Field(default="", max_length=256, repr=False)


def _admit(request: Request, identity: Identity, project_id: str, version: str, act: str, action: str,
           sha256: str, *, comment: str = "", step_up: Optional[str] = None,
           more: Optional[Callable[[ProjectVersion], None]] = None) -> tuple[dict[str, Any], ProjectVersion, str]:
    """Everything a decision must pass before it moves anything, in that order, each refusal on the record.
    The password is asked last, so that nobody types it for a decision they may not take, and a refusal
    for another reason is not counted against them. `step_up`: the password, when this act asks for it.
    Returns the project, the version and what came of the step-up, with service.busy held."""
    channel = getattr(request.state, "via", None) or CHANNEL.get()
    stepped, record = "not asked", None
    try:
        project = _project(project_id, identity)
        record = service.store.get_version(project_id, version)
        if record is None:
            raise HTTPException(status_code=404, detail=f"{project_id} has no version {version}")
        latest = service.store.latest_version(project_id)
        if latest is not None and latest.version != record.version:
            raise HTTPException(status_code=409, detail=(
                f"this version changed since you opened it: {version} was superseded by {latest.version}, and "
                "only the latest version is decided on. Nothing was decided."))
        held = (record.package or {}).get("sha256")
        if not held:
            raise HTTPException(status_code=409, detail=(
                f"{project_id} {version} cannot be reviewed: no package. Nothing was decided."))
        # From Superset the page must say which package it showed. The command line names the version, and
        # may leave the checksum out: what it decides on is then the version as it stands.
        if (sha256 or channel == "Superset") and not hmac.compare_digest(sha256.strip().lower(), held.lower()):
            raise HTTPException(status_code=409, detail=(
                "this version changed since you opened it: its package is not the one you were shown "
                f"(sha256 {held[:12]}…). Reload it and decide again. Nothing was decided."))
        if act == "reject" and len(comment.strip()) < 3:
            raise LifecycleError("sending a version back needs a comment saying what to change")
        _require(identity, act, record, latest.version if latest else None)
        if more is not None:
            more(record)
        if channel == "Superset":
            _pin(identity, act)
            if step_up is not None:
                stepped = "asked"
                service.stepup.check(identity.user, step_up)
                stepped = "passed"
        if not service.busy.acquire(blocking=False):
            raise HTTPException(status_code=409, detail=(
                "a generation or a publication is running on this BI engine, and decisions are taken one at a "
                "time: try again when it ends. Nothing was decided."))
    except StepUpError as exc:
        stepped = {401: "failed", 429: "locked"}.get(exc.status, "unavailable")
        refused = HTTPException(status_code=exc.status, detail=str(exc))
        raise _refused(refused, identity.user, action, project_id, version, sha256 or None,
                       {"step_up": stepped, "code": exc.code}) from None
    except (HTTPException, PolicyError, LifecycleError, RegistryError) as exc:
        raise _refused(exc, identity.user, action, project_id, version, sha256 or None, {"step_up": stepped})
    return project, record, stepped


@app.post("/projects/{project_id}/versions/{version}/decisions/approve")
def decide_approve(project_id: str, version: str, body: DecisionBody, request: Request,
                   identity: Identity = Depends(caller)) -> Any:
    """Approve for UAT — the version goes on into UAT in the same call, its package verified — or Approve for
    PROD, which needs confirm, a comment and the password, and publishes nothing (ADR 0026)."""
    act = "approve_uat" if body.target == "UAT" else "approve_prod"
    _, record, stepped = _admit(request, identity, project_id, version, act, f"approval:{body.target}",
                                body.sha256, comment=body.comment,
                                step_up=body.step_up if body.target == "PROD" else None)
    try:
        done = service.lifecycle.promote(identity, project_id, body.target, body.comment, body.confirm,
                                         str(uuid.uuid4()), version=version, sha256=record.package["sha256"],
                                         channel=CHANNEL.get(), step_up=stepped)
    except (LifecycleError, PolicyError) as exc:
        raise _marked(exc)                      # the lifecycle recorded it, with the channel and the package
    finally:
        service.busy.release()
    return {"decided": "approved", "target": body.target, **_version_entry(done, done.version)}


@app.post("/projects/{project_id}/versions/{version}/decisions/reject")
def decide_reject(project_id: str, version: str, body: SendBackBody, request: Request,
                  identity: Identity = Depends(caller)) -> Any:
    """Send back, with a comment: In review becomes a Draft again; a Live · UAT version failed UAT."""
    _, record, _ = _admit(request, identity, project_id, version, "reject", "reject", body.sha256,
                          comment=body.comment)
    try:
        done = service.lifecycle.reject(identity, project_id, body.comment.strip(), str(uuid.uuid4()),
                                        version=version, sha256=record.package["sha256"], channel=CHANNEL.get())
    except (LifecycleError, PolicyError) as exc:
        raise _marked(exc)
    finally:
        service.busy.release()
    return {"decided": "sent back", **_version_entry(done, done.version)}


@app.post("/projects/{project_id}/versions/{version}/publish", status_code=202)
def publish(project_id: str, version: str, body: PublishBody, request: Request, response: Response,
            identity: Identity = Depends(caller)) -> Any:
    """Publish to PROD, or to another Superset: a run, answered at once with its id and polled on
    /runs/{id}. One at a time — a second attempt while one runs is refused (409), and both are recorded."""
    name = body.target.strip()
    here = name.upper() == "PROD"
    targets = getattr(service, "targets", None) or {}
    target = None if here else targets.get(name.lower())
    where = "PROD" if here else name.lower()
    action = f"publish:{where}"

    def reachable(record: ProjectVersion) -> None:
        if here:
            return
        if target is None:
            raise LifecycleError(f"No other Superset is called « {name} »; this kit knows "
                                 f"{', '.join(sorted(targets)) or 'none'}.")
        if not target.from_studio and (getattr(request.state, "via", None) or CHANNEL.get()) != "command line":
            raise LifecycleError(f"{target.name} is published to from the command line only.")
        refused = service.deployer.refusal(record, target, target.gate)
        if refused:
            raise LifecycleError(refused)

    _, record, stepped = _admit(request, identity, project_id, version, "publish" if here else "deploy", action,
                                body.sha256, comment=body.comment, step_up=body.step_up, more=reachable)
    request_id, channel = str(uuid.uuid4()), CHANNEL.get()
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=request_id, user=identity.user, project_id=project_id,
                    prompt=f"Publish {project_id} {version} to {where}", ai_model="none", version=version,
                    steps=[StepRecord(number=1, key="publish", title=f"Publish to {where}")])
    try:
        service.store.save_run(run)
        # the run's start, tied to the attempt: the lifecycle or the deployer records how it ended
        service.audit.record(action=action, user=identity.user, request_id=request_id, actor="human",
                             project_id=project_id, version=version, sha256=record.package["sha256"],
                             outcome="accepted", detail={"run_id": run.id, "step_up": stepped,
                                                         "comment": body.comment})
    except Exception:
        service.busy.release()
        raise

    def work() -> None:
        step = run.steps[0]
        step.status, step.started_at = "running", utcnow()
        service.store.save_run(run)
        try:
            if here:
                done = service.lifecycle.publish(identity, project_id, version, record.package["sha256"], "PROD",
                                                 request_id=request_id, channel=channel, step_up=stepped,
                                                 comment=body.comment)
                step.summary = {"status": done.status, **_step(done, done.version)}
                run.quality_gate = done.status
            else:
                made = service.deployer.deploy(record, target, target.gate, identity.user, request_id, run.id)
                step.summary = {"deployment": made.id, "status": made.status, "dashboard": made.dashboard}
                if made.status != "succeeded":
                    raise LifecycleError(made.error or f"the deployment to {target.name} failed")
            run.status, step.status = "succeeded", "done"
        except Exception as exc:  # noqa: BLE001 — a run that fails says why on its record; the trail has it
            run.status, step.status = "failed", "failed"
            run.error = step.error = str(exc)[:600]
        finally:
            run.ended_at = step.ended_at = utcnow()
            service.store.save_run(run)
            service.busy.release()

    try:
        _thread(work, f"run-{run.id}").start()
    except Exception:
        service.busy.release()
        raise
    response.status_code = 202
    return {"run_id": run.id, "request_id": request_id, "status": "running", "version": version, "target": where}


# ── what a person chose for themselves ──────────────────────────────────────────────────────────────────────
class PreferencesBody(BaseModel):
    studio_mode: Literal["analyst", "engineer"]


@app.get("/me/preferences")
def my_preferences(identity: Identity = Depends(reader)) -> Any:
    return {"user": identity.user, **service.preferences.get(identity.user)}


@app.put("/me/preferences")
def set_my_preferences(body: PreferencesBody, identity: Identity = Depends(reader)) -> Any:
    """The Studio's Analyst | Engineer switch. It decides what the page shows; every control that acts is
    still driven by what the engine says this person may do."""
    return {"user": identity.user, **service.preferences.set(identity.user, studio_mode=body.studio_mode)}


# ── the metrics catalogue and lineage, for the Data models page and the Studio (aibi/lineage.py) ───────────
def _lineage_arguments(identity: Identity) -> dict[str, Any]:
    return {"registry": service.registry, "store": service.store, "policy": service.policy, "identity": identity,
            "prod_state_dir": service.settings.dbt_prod_state_dir}


@app.get("/models")
def models(q: Optional[str] = None, identity: Identity = Depends(reader)) -> Any:
    """The metrics catalogue: every metric with its expression, owner and certification, the datasets it is
    valid on that this person may read, each with its dbt model and the real result of its tests. `q`
    searches metric ids, names, synonyms and table names — aigen_* included, labelled as generated."""
    return _call(lineage_of.catalogue, q=q, **_lineage_arguments(identity))


@app.get("/lineage/{kind}/{id}")
def lineage(kind: str, id: str, identity: Identity = Depends(reader)) -> Any:  # noqa: A002 — the route's word
    """Where a number comes from: one chain, for « Where this number comes from » in the Studio, the Data
    screen, and the Data models page. A chart is named <project>:<slot>; a dashboard by its project."""
    if kind in ("dashboard", "chart"):
        _project(id.partition(":")[0], identity)          # another tenant's project is not found, not drawn
    return _call(lineage_of.build, kind=kind, id=id, **_lineage_arguments(identity))


# ── the registry, read again ────────────────────────────────────────────────────────────────────────────────
@app.post("/registry/reload")
def registry_reload(request: Request, identity: Identity = Depends(caller)) -> Any:
    """Read governance/registry again, cross-check it, and put it in force only if it passes — the old one
    stays otherwise, and the error says why. The command line's alone (`ai-bi.sh reload`)."""
    if getattr(request.state, "via", None) != "command line":
        raise HTTPException(status_code=403, detail="the registry is reloaded from the command line only")
    service.policy.require(identity, "access.manage")
    settings = service.settings
    try:
        fresh = Registry(settings.registry_dir, generated_dir=settings.state_dir / "registry" / "datasets",
                         prod_manifest=settings.dbt_prod_state_dir / "manifest.json")
    except (RegistryError, ValueError, OSError) as exc:
        raise _refused(HTTPException(status_code=422, detail=(
            f"the registry was not reloaded: {str(exc)[:1500]}. The one in force is unchanged.")),
            identity.user, "registry:reload")
    if not service.busy.acquire(blocking=False):
        raise _refused(HTTPException(status_code=409, detail=(
            "a generation or a publication is running: the registry is not changed under it. Try again after it.")),
            identity.user, "registry:reload")
    try:
        count = lambda r: {"datasets": len(r.datasets), "metrics": len(r.metrics),  # noqa: E731
                           "templates": len(r.templates)}
        before = count(service.registry)
        # swapped IN PLACE: every part of the engine holds this one object, and each now reads the new one
        service.registry.__dict__.update(fresh.__dict__)
        after = count(service.registry)
    finally:
        service.busy.release()
    service.audit.record(action="registry:reload", user=identity.user, request_id=str(uuid.uuid4()),
                         actor="human", detail={"before": before, "after": after})
    return {"reloaded": True, "before": before, "after": after,
            "note": "lexicon.yaml is read when the engine starts: a change to it needs a restart"}


# ── people ──────────────────────────────────────────────────────────────────────────────────────────────────
@app.post("/people/sync")
def people_sync(identity: Identity = Depends(caller)) -> Any:
    """Give every BI-engine account the SharpSight roles rbac.yaml gives its user — and take back the rest."""
    return service.people.sync(identity, str(uuid.uuid4()))


@app.post("/people/{username}")
def people_create(username: str, identity: Identity = Depends(caller)) -> Any:
    """An account in the BI engine for a person of rbac.yaml who has none. The password is in this answer
    and nowhere else."""
    return service.people.create(identity, username, str(uuid.uuid4()))


# ── audit ───────────────────────────────────────────────────────────────────────────────────────────────────
@app.get("/audit")
def audit(request_id: Optional[str] = None, project_id: Optional[str] = None, action: Optional[str] = None,
          limit: int = 200, identity: Identity = Depends(caller)) -> Any:
    service.policy.require(identity, "audit.read")
    return service.audit.read(request_id=request_id, project_id=project_id, action=action, limit=min(limit, 2000))


@app.get("/audit/verify")
def audit_verify(identity: Identity = Depends(caller)) -> Any:
    service.policy.require(identity, "audit.read")
    return service.audit.verify()


@app.exception_handler(GitError)
async def _git(_, exc: GitError):
    return JSONResponse(status_code=500, content={"error": str(exc)})
