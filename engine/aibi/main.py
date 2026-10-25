"""The AI BI service's API — what the SharpSight portal calls.

WHO IS CALLING. In the target architecture the portal authenticates a person with Keycloak and calls this
service on their behalf. That portal is not part of this kit, so the same two facts arrive as headers, through
one of two doors (the `channel` every audit record carries):

    superset   Authorization: Bearer <AIBI_SUPERSET_GATEWAY_TOKEN>    the caller is Superset's extension
               X-SharpSight-Assertion: v1.<payload>.<mac>             the person, signed from their Superset
                                                                      session for this one call (aibi/identity.py)
    cli        Authorization: Bearer <AIBI_API_TOKEN>                 the engine's own command line
               X-SharpSight-User: dev.user                            the person it is acting for

Through Superset, `X-SharpSight-User` is ignored: a header anything holding the token could write is not an
identity (ADR 0027, S2). The command line still names its user — it is the break-glass path, and every call
made through it is on the record as `cli`. The port is published on loopback only and no token is optional.

The interactive documentation page is off: it loads its script from a CDN, and this kit calls nobody.
The machine-readable description is at /openapi.json.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Callable, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, compatibility
from . import identity as assertions
from .audit import CHANNEL, ROUTE, AuditLog
from .config import Settings, get_settings
from .config import deploy_enabled as deploy_enabled_in_environment
from .config import targets as config_targets
from .copilot import Copilot, diff as spec_diff
from .data_gateway import DataGateway
from .deploy import Deployer
from .git_adapter import GitAdapter, GitError
from .layout import problems as layout_problems
from .layout import resolve as layout_in_force
from .layout import source as layout_source
from .lifecycle import Lifecycle, LifecycleError
from .llm import get_parser
from .people import People
from .models import HELD, ComponentSpec, DashboardSpec, Requirement, RunRecord, utcnow
from .picture import PictureError, Pictures
from .pipeline import Pipeline
from .planner import new_steps, slugify
from .policy_engine import Identity, PolicyEngine, PolicyError
from .registry import Registry, RegistryError
from .store import ProjectUnreadable, Store
from .superset_adapter import SupersetAdapter, SupersetError
from .superset_view import SupersetView
from .tools import Toolbox, ToolContext, ToolError
from .visual_qa_agent import VisualQaAgent


class _ReadAhead:
    """The requirement parser, able to read a request BEFORE its run starts.

    A run holds the lock of the project it is about (ProjectLocks, below), and for a generation that project is
    named by the request itself: so the request is read when it arrives, to answer 409 there and then, and the
    pipeline is handed that same reading instead of asking the parser — perhaps a model — a second time,
    and perhaps being answered differently."""

    def __init__(self, parser: Any):
        self.inner = parser
        self._held: dict[str, list[Requirement]] = {}
        self._guard = threading.Lock()

    @property
    def name(self) -> str:
        return self.inner.name

    def __getattr__(self, attribute: str) -> Any:
        return getattr(self.inner, attribute)

    def read_ahead(self, prompt: str) -> Requirement:
        requirement = self.inner.parse(prompt)
        with self._guard:
            self._held.setdefault(prompt, []).append(requirement)
        return requirement

    def forget(self, prompt: str) -> None:
        """A request read ahead that will not run (refused with a 409): its reading is not kept."""
        with self._guard:
            held = self._held.get(prompt)
            if held:
                held.pop()
                if not held:
                    del self._held[prompt]

    def parse(self, prompt: str) -> Requirement:
        with self._guard:
            held = self._held.get(prompt)
            if held:
                requirement = held.pop(0)
                if not held:
                    del self._held[prompt]
                return requirement
        return self.inner.parse(prompt)


class ProjectLocks:
    """One lock per project: what changes a project — a generation, a commit, a discard, a restore, a
    deployment — runs alone ON THAT PROJECT, and does not wait for another project's. One global lock made an
    audit wait 11 to 12 minutes behind 409s that had nothing to do with what it asked (ADR 0027).

    A lock is not waited for: a second change to a busy project is refused with a 409 that names the project
    and what holds it, because the person asking is the one who decides whether to try again."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._holders: dict[str, str] = {}

    def take(self, project_id: str, holder: str) -> None:
        with self._guard:
            lock = self._locks.setdefault(project_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail=(
                f"project {project_id} is busy: {self._holders.get(project_id, 'another change')} is running on "
                "it. Try again when it ends; other projects are not held up by it."))
        self._holders[project_id] = holder

    def release(self, project_id: str) -> None:
        self._holders.pop(project_id, None)
        self._locks[project_id].release()

    def holder(self, project_id: str) -> Optional[str]:
        return self._holders.get(project_id)

    def run(self, project_id: str, holder: str, job: Callable[[], Any]) -> Any:
        """`job`, holding the project's lock for as long as it takes."""
        self.take(project_id, holder)
        try:
            return job()
        finally:
            self.release(project_id)


class RunQueue:
    """How many runs go at once. A run past that waits its turn — first come, first served — and says its
    place: each one drives the BI engine and a browser, and the kit shares the machine with the platform."""

    def __init__(self, capacity: int = 2):
        self.capacity = capacity
        self._turn = threading.Condition()
        self._running: set[str] = set()
        self._waiting: list[str] = []

    def enter(self, run_id: str) -> Optional[int]:
        """None when the run may start now; otherwise its place in the queue, from 1."""
        with self._turn:
            if not self._waiting and len(self._running) < self.capacity:
                self._running.add(run_id)
                return None
            self._waiting.append(run_id)
            return len(self._waiting)

    def wait(self, run_id: str) -> None:
        with self._turn:
            while run_id in self._waiting:
                if self._waiting[0] == run_id and len(self._running) < self.capacity:
                    self._waiting.pop(0)
                    self._running.add(run_id)
                    break
                self._turn.wait()

    def leave(self, run_id: str) -> None:
        with self._turn:
            self._running.discard(run_id)
            if run_id in self._waiting:
                self._waiting.remove(run_id)
            self._turn.notify_all()

    def place(self, run_id: str) -> Optional[int]:
        with self._turn:
            return self._waiting.index(run_id) + 1 if run_id in self._waiting else None


# Kept by the module, not by the service: every route that changes a project goes through them, and so does a
# test that gives this module a stand-in service.
PROJECT_LOCKS = ProjectLocks()
RUNS = RunQueue()


class Service:
    def __init__(self, settings: Settings):
        self.settings = settings
        state = settings.state_dir
        self.registry = Registry(settings.registry_dir, generated_dir=state / "registry" / "datasets")
        self.policy = PolicyEngine(self.registry)
        self.audit = AuditLog(state / "audit", settings.secrets())
        self.store = Store(state / "control-plane.sqlite")
        self.git = GitAdapter(state)
        self.superset = SupersetAdapter(settings.superset_url, settings.superset_user, settings.superset_password)
        self.tools = Toolbox(
            registry=self.registry, policy=self.policy, gateway=DataGateway(settings.reader_dsn, self.policy),
            git=self.git, superset=self.superset, store=self.store, audit=self.audit,
            visual=VisualQaAgent(settings.superset_url, settings.superset_user, settings.superset_password,
                                 self.registry.policies,
                                 {kind: v.engine_type for kind, v in self.registry.visualizations.items()}),
            state_dir=state, bi_database_name=settings.superset_database_name,
            bi_database_uri=settings.superset_database_uri, superset_public_url=settings.superset_public_url)
        self.lifecycle = Lifecycle(self.tools, settings.exports_dir)
        # the Studio's tiles: one picture of the dashboard, cut per slot (aibi/picture.py)
        self.pictures = Pictures(self.tools.visual, state)
        # the Studio's copilot: a request in words, answered with a proposal and never with a change
        self.copilot = Copilot(self.registry, self.policy, self.tools.dashboards)
        # taking a version to another Superset — the « run » environment — and proving it arrived
        self.deployer = Deployer(self.store, self.audit, self.lifecycle, self.policy, self.registry)
        self.targets = config_targets()
        self.people = People(self.registry, self.policy, self.superset, self.audit, settings.superset_user)
        self.parser = _ReadAhead(get_parser(settings.llm_provider, self.registry, model=settings.llm_model,
                                            api_key=settings.llm_api_key, base_url=settings.llm_base_url))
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
        RUNS.capacity = settings.parallel_runs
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
        self.git.projects.ensure()
        self.audit.record(action="service:start", user="system", request_id="-", actor="system",
                          ai_model=self.parser.name,
                          detail={"version": __version__,
                                  "untested_components": self.compatibility(fresh=True)["untested"],
                                  "deploy_enabled": self.settings.deploy_enabled,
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


_log = logging.getLogger("aibi.main")


def _channel(request: Request) -> Optional[str]:
    return getattr(request.state, "channel", None)


def _route(request: Request) -> str:
    return f"{request.method} {request.url.path}"


def _refusal(request: Request, exc: Exception, status: int, reason: str, code: Optional[str] = None) -> None:
    """Every refusal on the record (ADR 0027, S7): a 401, a 403, a policy's or a lifecycle's — who asked, through
    which door, for what, and why not. One that is on the record already (the lifecycle writes its own) is not
    written twice. The trail failing must not turn a refusal into a 500: it is logged, and the refusal stands."""
    if getattr(exc, "audited", False):
        return
    audit = getattr(service, "audit", None)
    if audit is None:
        return
    state = request.state
    claimed = {k: v for k, v in (("claimed_user", getattr(state, "claimed", None)),) if v}
    try:
        audit.record(action="access:refused", user=getattr(state, "user", None) or "anonymous",
                     request_id=str(uuid.uuid4()), actor="human", outcome="refused",
                     project_id=(request.scope.get("path_params") or {}).get("project_id"),
                     channel=_channel(request) or "unknown", route=_route(request),
                     detail={"status": status, "reason": reason[:600], "code": code, **claimed})
    except Exception:  # noqa: BLE001
        _log.exception("a refusal could not be written to the audit trail")


@app.exception_handler(PolicyError)
async def _policy(request: Request, exc: PolicyError):
    _refusal(request, exc, 403, str(exc), exc.code)
    return JSONResponse(status_code=403, content={"error": str(exc), "code": exc.code})


@app.exception_handler(RegistryError)
async def _registry(_, exc: RegistryError):
    return JSONResponse(status_code=404, content={"error": str(exc)})


@app.exception_handler(LifecycleError)
async def _lifecycle(request: Request, exc: LifecycleError):
    _refusal(request, exc, 409, str(exc), "lifecycle")
    return JSONResponse(status_code=409, content={"error": str(exc)})


@app.exception_handler(StarletteHTTPException)
async def _http(request: Request, exc: StarletteHTTPException):
    # who is not believed (401) and who may not (403) are refusals like any other; the rest answer as FastAPI does
    if exc.status_code in (401, 403):
        _refusal(request, exc, exc.status_code, str(exc.detail), getattr(exc, "code", None))
    return await http_exception_handler(request, exc)


@app.exception_handler(ProjectUnreadable)
async def _unreadable(_, exc: ProjectUnreadable):
    # the project's stored body is broken: said as such, and not as the engine failing
    return JSONResponse(status_code=409, content={"error": str(exc), "code": "project_unreadable"})


@app.exception_handler(ToolError)
async def _tool(_, exc: ToolError):
    return JSONResponse(status_code=400, content={"error": str(exc)})


@app.exception_handler(SupersetError)
async def _superset(_, exc: SupersetError):
    return JSONResponse(status_code=502, content={"error": f"the BI engine answered: {exc}"})


# What SUPERSET may ask. The extension's backend runs inside Superset and carries, for the person signed in
# there, a token of its own and an assertion signed for that person and that call (aibi/identity.py). With it
# the engine answers these calls and refuses every other. Approving and requesting changes are here since ADR
# 0027: the person is now proven rather than named, the decision is bound to the version and the package they
# were shown, and who may approve what — someone other than the requester, by default — is the engine's rule,
# not the extension's. Restoring, discarding, the people and the audit trail are not.
#
# The package is NOT here (S1): it is cut from the service account's render and holds every row's dashboard,
# and Superset's token is no way to it. On the command line it is behind the same rule the tiles obey.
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
    # what a run found, last time: the levels of validation only a run can produce
    ("GET", "/projects/{project_id}/report"), ("GET", "/datasets/{dataset_id}/lineage"),
    # the review card's two decisions, each naming the version and the package's sha256 it was shown (S4)
    ("POST", "/projects/{project_id}/approve"), ("POST", "/projects/{project_id}/reject"),
    # the explorer's governed lists (the brief's section 7): read-only, and filtered to this person
    ("GET", "/datasets"), ("GET", "/metrics"), ("GET", "/templates"),
    # one governed dataset, for the Studio's data-modelling screen: its registry metadata and its COLUMNS —
    # what each is called, its type, its role, its classification, whether this person may read it. Never a
    # row of it: the engine can sample a dataset and the Studio is given no way to ask (ADR 0013)
    ("GET", "/datasets/{dataset_id}"),
})


# Where a version may go, where it has been, and taking it there — never approving it to go. Parked with
# deployment itself (ADR 0027: one Superset in v1): Superset's token is allowed them only when
# AIBI_DEPLOY_ENABLED is on, and with it off the routes answer 404 to everyone.
DEPLOY_MAY = frozenset({
    ("GET", "/targets"), ("GET", "/projects/{project_id}/deployments"),
    ("POST", "/projects/{project_id}/versions/{version}/deploy"),
})


def deploy_enabled() -> bool:
    """The running service's setting; read from the environment when there is no service (a test, a check)."""
    settings = getattr(service, "settings", None)
    found = getattr(settings, "deploy_enabled", None)
    return deploy_enabled_in_environment() if found is None else bool(found)


def _deploy_parked() -> None:
    if not deploy_enabled():
        raise HTTPException(status_code=404, detail=(
            "deploying a version to another Superset is not part of v1 (ADR 0027): there is one Superset. "
            "AIBI_DEPLOY_ENABLED=true turns it back on."))


def superset_may(method: str, route: str) -> bool:
    pair = (method.upper(), route)
    return pair in SUPERSET_MAY or (pair in DEPLOY_MAY and deploy_enabled())


def _same(presented: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(presented.encode(), expected.encode())


# Polled every few seconds by whoever started a run; reading it says nothing a record would need, and a line
# per poll would bury the calls that do
_CLI_UNRECORDED = frozenset({("GET", "/runs/{run_id}")})


async def caller(request: Request, authorization: str = Header(default=""),
                 x_sharpsight_user: str = Header(default=""),
                 x_sharpsight_assertion: str = Header(default="")) -> Identity:
    """Who is asking, and through which door. Async on purpose: it runs in the request's own context, so the
    channel and the route it sets there are read by every audit record the request writes, wherever from."""
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    template = getattr(request.scope.get("route"), "path", "")
    ROUTE.set(_route(request))
    if _same(token, service.settings.api_token):
        request.state.via, request.state.channel = "command line", "cli"
        CHANNEL.set("cli")
        request.state.user = x_sharpsight_user or None
        identity = service.policy.identify(x_sharpsight_user)
        # The break-glass path: whoever holds this token names any user, so every call is on the record
        audit = getattr(service, "audit", None)
        if audit is not None and (request.method, template) not in _CLI_UNRECORDED:
            audit.record(action="cli:call", user=identity.user, request_id=str(uuid.uuid4()), actor="human",
                         project_id=request.path_params.get("project_id"), channel="cli", route=_route(request))
        return identity
    if _same(token, service.settings.superset_gateway_token):
        request.state.via, request.state.channel = "Superset", "superset"
        CHANNEL.set("superset")
        try:
            user = assertions.verify(x_sharpsight_assertion, getattr(service.settings, "assertion_key", ""),
                                     request.method, request.url.path)
        except assertions.AssertionInvalid as exc:
            request.state.claimed = exc.claimed or x_sharpsight_user or None
            raise HTTPException(status_code=401, detail=(
                f"a call through Superset is believed for the person its assertion proves, and this one proves "
                f"nobody: {exc}")) from None
        request.state.user = user
        if not superset_may(request.method, template):
            raise HTTPException(status_code=403, detail=(
                "this token is Superset's: with it the engine answers for the projects, the Studio, a validation, "
                "a commit, a run and a decision on the version shown, and for nothing else — this is asked from "
                "the command line"))
        return service.policy.identify(user)
    raise HTTPException(status_code=401, detail="this API is called by the SharpSight gateway, with its token")


def reader(identity: Identity = Depends(caller)) -> Identity:
    service.policy.require(identity, "bi.read")
    return identity


def _project(project_id: str, identity: Identity) -> dict[str, Any]:
    body = service.store.get_project(project_id)
    if body is None or body.get("tenant") != identity.tenant:
        raise HTTPException(status_code=404, detail=f"no BI project {project_id}")
    return body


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
            # projects whose stored record cannot be read: left out of every list, and counted here
            "unreadable_projects": _unreadable_projects(),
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


@app.get("/templates")
def templates(identity: Identity = Depends(reader)) -> Any:
    return service.tools.list_dashboard_templates(_context(identity))


# One dimension, one template, the tool list and calling a tool by name were routes nothing called (ADR 0027):
# the last ran any tool, as anyone the command line named. The tools stay, reached through the pipeline.


# ── generation ──────────────────────────────────────────────────────────────────────────────────────────────
class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=10, max_length=4000)
    wait: bool = False


def _launch(run: RunRecord, job: Callable[[], Any], locked: Optional[str], wait: bool = False) -> Optional[int]:
    """Start `job` as the run's own thread, in its turn (RUNS), and release the lock of the project `locked`
    when it ends — the caller took that lock. Returns the run's place when it has to wait, None otherwise."""
    def work() -> None:
        try:
            RUNS.wait(run.id)
            job()
        finally:
            RUNS.leave(run.id)
            if locked:
                PROJECT_LOCKS.release(locked)

    try:
        place = RUNS.enter(run.id)
        if wait:
            work()
            return None
        threading.Thread(target=work, name=f"run-{run.id}", daemon=True).start()
        return place
    except BaseException:
        # nothing will run, so nothing may stay held: neither its turn nor the project
        if not wait:
            RUNS.leave(run.id)
            if locked:
                PROJECT_LOCKS.release(locked)
        raise


def _started(run: RunRecord, place: Optional[int], **more: Any) -> dict[str, Any]:
    return {"run_id": run.id, "request_id": run.request_id, "status": "running", "project_id": run.project_id,
            **({"queued": True, "place": place} if place else {}), **more}


def _target_of(prompt: str) -> Optional[str]:
    """The project a generation request is about, read the way the pipeline reads it (slugify(subject)).
    None when the request cannot be read: the pipeline reads it again, and its run says why it could not."""
    read = getattr(service.parser, "read_ahead", service.parser.parse)
    try:
        return slugify(read(prompt).subject)
    except Exception:  # noqa: BLE001 — a request that cannot be read is the run's to report, not this route's
        return None


@app.post("/projects/generate")
def generate(request: GenerateRequest, response: Response, identity: Identity = Depends(caller)) -> Any:
    service.policy.require(identity, "bi.generate")
    target = _target_of(request.prompt)
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=str(uuid.uuid4()), user=identity.user,
                    project_id=target, prompt=request.prompt, ai_model=service.parser.name, steps=new_steps())
    if target:
        try:
            PROJECT_LOCKS.take(target, f"run {run.id} by {identity.user}")
        except HTTPException:
            getattr(service.parser, "forget", lambda prompt: None)(request.prompt)
            raise
    try:
        service.store.save_run(run)
    except BaseException:
        if target:
            PROJECT_LOCKS.release(target)
        raise
    place = _launch(run, lambda: service.pipeline.execute(run, identity), target, wait=request.wait)
    if request.wait:
        return service.store.get_run(run.id)
    response.status_code = 202
    return _started(run, place)


@app.get("/runs/{run_id}")
def get_run(run_id: str, identity: Identity = Depends(reader)) -> Any:
    run = service.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"no run {run_id}")
    place = RUNS.place(run_id)
    # a run waiting its turn is still `running` to whoever polls it; it also says where it stands
    return {**run.model_dump(), "queued": True, "place": place} if place else run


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
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    found = _edited(project)
    if not found["can_commit"]:
        raise LifecycleError("nothing was committed: " + found["why_not"])
    spec = DashboardSpec(**project["spec"])
    spec.components = [ComponentSpec(**found["_adopted"][c.slot]) if c.slot in found["_adopted"] else c
                       for c in spec.components]
    taken = {c["slot"]: c["changed"] for c in found["charts"] if c["slot"] in found["would_take"]}
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=str(uuid.uuid4()), user=identity.user, project_id=project_id,
                    prompt=(f"Commit of what was edited in Superset for {project_id} ({', '.join(sorted(taken))})"
                            + (f": {body.comment}" if body.comment else "")),
                    ai_model=service.parser.name, steps=new_steps())
    PROJECT_LOCKS.take(project_id, f"run {run.id} by {identity.user}")
    try:
        service.store.save_run(run)
        service.audit.record(action="commit:edited_in_superset", user=identity.user, request_id=run.request_id,
                             actor="human", project_id=project_id, metrics=spec.metrics(),
                             detail={"taken": taken, "comment": body.comment, "from_version": found["version"],
                                     "set_back": {c["slot"]: c["not_carried"] for c in found["charts"]
                                                  if c["not_carried"]},
                                     "undone_on_the_dashboard": found["on_the_dashboard"]})
    except BaseException:
        PROJECT_LOCKS.release(project_id)
        raise
    place = _launch(run, lambda: service.pipeline.execute(run, identity, edited=(project_id, spec)), project_id)
    response.status_code = 202
    return _started(run, place, taken=sorted(taken), set_back=found["would_set_back"],
                    undone_on_the_dashboard=found["on_the_dashboard"])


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


def _require_the_picture(project: dict[str, Any], identity: Identity, what: str = "these tiles") -> None:
    """The tile rule, for everything cut from the service account's render: the tiles, the version's
    screenshot and its package (ADR 0027, S1) — on every channel. The refusal is audited by the handler."""
    if not _sees_the_picture(project, identity):
        raise PolicyError(f"{identity.user} may not see {what}: they are drawn as the engine's service "
                          "account sees the dashboard, every row of it. Superset draws the dashboard itself "
                          f"under {identity.user}'s own access.", "picture_denied")


def _read(identity: Identity, what: str, project_id: Optional[str] = None, **detail: Any) -> None:
    """A sensitive read on the record (S7): a package, a screenshot, a tile, the audit trail, everything the
    Studio is shown. The channel and the route come from the request (main.caller). A stand-in service
    without a trail (a test) records nothing."""
    audit = getattr(service, "audit", None)
    if audit is not None:
        audit.record(action=f"read:{what}", user=identity.user, request_id=str(uuid.uuid4()), actor="human",
                     project_id=project_id, detail=detail)


def _studio_payload(project: dict[str, Any], identity: Identity) -> dict[str, Any]:
    spec, from_draft = _studio_spec(project)
    template = service.registry.template(spec.dashboard.template)
    latest = service.store.latest_version(project["project_id"])
    engine = project.get("engine") or {}
    charts = {slot: chart for slot, chart in (engine.get("charts") or {}).items() if chart.get("id")}
    rows = layout_in_force(spec, template)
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
                    "gate": latest.status if latest else (project.get("attempt") or {}).get("status"),
                    "environment": latest.state if latest else "DEV",
                    "held": bool(latest and latest.status in HELD),
                    "dashboard": (engine.get("dashboard") or {}).get("url"),
                    "may_edit": "bi.generate" in identity.capabilities},
        # the template's constraints, which are what the canvas is allowed to rearrange
        "template": {"id": template.id, "version": template.version, "name": template.template.name,
                     "grid": template.grid.model_dump(), "rows": [r.model_dump() for r in template.layout],
                     "slots": {name: body.model_dump() for name, body in template.slots.items()},
                     "sections": [s.model_dump() for s in template.section_list()],
                     "min_slot_width": template.responsive.min_slot_width,
                     "viewports": [v.model_dump() for v in template.responsive.viewports],
                     "filters": template.filters.model_dump()},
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
        "draft": {k: project["draft"][k] for k in ("saved_at", "saved_by")} if project.get("draft") else None,
        "token": _token(project.get("draft")),
        "problems": layout_problems(spec, template),
        # none for someone the service account's render would show more than Superset shows them
        "pictures": service.pictures.taken(project["project_id"]) if _sees_the_picture(project, identity) else None,
        # what the draft changes about the committed specification — the brief's review panel (§21)
        "diff": spec_diff(DashboardSpec(**project["spec"]), spec, template) if from_draft else [],
        # the versions this project has, and where each stands: the release panel (§22). Promotion is not
        # here and is not meant to be: PROD needs a second person, on the command line.
        "versions": [{"version": v.version, "status": v.status, "state": v.state, "created_at": v.created_at,
                      "created_by": v.created_by, "title": v.title,
                      # the package's file name, as lifecycle.build_package records it (`file`)
                      "git_commit": v.git_commit, "package": (v.package or {}).get("file"),
                      # what a decision on this version names, with the version (S4): the review card sends it
                      "sha256": (v.package or {}).get("sha256"),
                      "validation": (v.validation or {}).get("summary") or {}}
                     for v in service.store.list_versions(project["project_id"])],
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
def studio(project_id: str, identity: Identity = Depends(reader)) -> Any:
    """Everything the workspace draws, in one call: the project, its gate, the template's constraints, the
    layout in force, each chart with its governance, the draft if there is one, and when the tiles were cut."""
    project = _project(project_id, identity)
    if not project.get("spec"):
        raise LifecycleError(f"{project_id} has no specification yet: a project starts with a request")
    payload = _studio_payload(project, identity)
    _read(identity, "studio", project_id, editing=payload["editing"], pictures=payload["pictures"] is not None)
    return payload


class Draft(BaseModel):
    spec: dict[str, Any]
    # the token the page was given: a save against an older draft is refused, not merged silently
    token: str = Field(default="none", max_length=32)


@app.put("/projects/{project_id}/draft")
def save_draft(project_id: str, body: Draft, identity: Identity = Depends(caller)) -> Any:
    """Keep what a person is editing. It changes nothing in Superset and commits nothing."""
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
    project["draft"] = {"spec": spec.model_dump(exclude_none=True), "saved_at": utcnow(), "saved_by": identity.user}
    service.store.save_project(project_id, project, utcnow())
    service.audit.record(action="draft:save", user=identity.user, request_id=str(uuid.uuid4()), actor="human",
                         project_id=project_id, metrics=spec.metrics(),
                         detail={"layout_of": layout_source(spec), "rows": len(spec.layout),
                                 "components": len(spec.components)})
    return {"token": _token(project["draft"]), "saved_at": project["draft"]["saved_at"],
            "problems": layout_problems(spec, template), "layout_of": layout_source(spec)}


@app.delete("/projects/{project_id}/draft")
def discard_draft(project_id: str, identity: Identity = Depends(caller)) -> Any:
    """Throw the draft away. The committed version and what Superset holds are untouched."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    had = project.pop("draft", None)
    if had:
        service.store.save_project(project_id, project, utcnow())
        service.audit.record(action="draft:discard", user=identity.user, request_id=str(uuid.uuid4()),
                             actor="human", project_id=project_id, detail={"saved_at": had.get("saved_at")})
    return {"discarded": bool(had), "token": "none"}


@app.post("/projects/{project_id}/draft/validate")
def validate_draft(project_id: str, identity: Identity = Depends(reader)) -> Any:
    """Level 1 of the brief's validation (§53.1), on the draft, without touching Superset: the layout, the
    slots, the visualizations, the metrics, the datasets, this person's clearance for each."""
    project = _project(project_id, identity)
    spec, from_draft = _studio_spec(project)
    report = service.tools.dashboards.validate(spec, identity)
    return {"of": "draft" if from_draft else "version", "summary": report.summary(),
            "checks": [c.model_dump(exclude_none=True) for c in report.checks],
            "problems": layout_problems(spec, service.registry.template(spec.dashboard.template))}


@app.post("/projects/{project_id}/draft/commit")
def commit_draft(project_id: str, body: Commit, response: Response, identity: Identity = Depends(caller)) -> Any:
    """Make the draft a version — through the same road as any other commit: the pipeline's ten gates, the
    BI engine, visual QA, git, a package. Nothing here is a shortcut past them."""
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
        raise LifecycleError(f"{project_id} v{latest.version} is {latest.status}: this kit has one BI engine, so a "
                             "commit would rewrite the promoted dashboard in place")
    run = RunRecord(id=uuid.uuid4().hex[:12], request_id=str(uuid.uuid4()), user=identity.user, project_id=project_id,
                    prompt=(f"Commit of the Studio draft of {project_id}"
                            + (f": {body.comment}" if body.comment else "")),
                    ai_model=service.parser.name, steps=new_steps())
    PROJECT_LOCKS.take(project_id, f"run {run.id} by {identity.user}")
    try:
        service.store.save_run(run)
        service.audit.record(action="commit:studio_draft", user=identity.user, request_id=run.request_id,
                             actor="human", project_id=project_id, metrics=spec.metrics(),
                             detail={"comment": body.comment, "from_version": latest.version if latest else None,
                                     "layout_of": layout_source(spec), "saved_at": project["draft"]["saved_at"],
                                     "saved_by": project["draft"]["saved_by"]})
    except BaseException:
        PROJECT_LOCKS.release(project_id)
        raise

    def work() -> None:
        done = service.pipeline.execute(run, identity, edited=(project_id, spec))
        if done.status == "succeeded":
            # the draft became the version: what is left to edit is the version itself — unless a newer
            # draft was saved meanwhile, which is kept, to be committed or thrown away on its own
            body_now = service.store.get_project(project_id) or {}
            held = body_now.get("draft")
            if held is not None and (_token(held), held.get("saved_at")) == committed:
                body_now.pop("draft")
                service.store.save_project(project_id, body_now, utcnow())

    place = _launch(run, work, project_id)
    response.status_code = 202
    return _started(run, place, layout_of=layout_source(spec))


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


@app.get("/targets", dependencies=[Depends(_deploy_parked)])
def deployment_targets(identity: Identity = Depends(reader)) -> Any:
    """Where a version may be deployed from here. A target is a Superset somewhere else, named in this
    service's environment and written down nowhere in the repository."""
    return [{"name": name, "url": target.where, "database": target.database_name,
             "from_studio": target.from_studio, "gate": target.gate}
            for name, target in sorted(service.targets.items())]


@app.get("/projects/{project_id}/deployments", dependencies=[Depends(_deploy_parked)])
def deployments(project_id: str, identity: Identity = Depends(reader)) -> Any:
    """Every deployment of this project, most recent last — what went where, when, by whom, and what was
    read back."""
    project = _project(project_id, identity)
    return project.get("deployments") or []


@app.post("/projects/{project_id}/versions/{version}/deploy", dependencies=[Depends(_deploy_parked)])
def deploy(project_id: str, version: str, body: Deploy, request: Request,
           identity: Identity = Depends(caller)) -> Any:
    """Take a version to another Superset, and prove it arrived.

    What it deploys is the package that was validated — not a new generation — and it deploys only a version
    ALREADY APPROVED for that gate, by someone other than whoever asked for it. Approving is elsewhere, on
    purpose; this executes an approval that exists, and records what it did."""
    service.policy.require(identity, "bi.generate")
    _project(project_id, identity)
    target = service.targets.get(body.target)
    if target is None:
        raise LifecycleError(f"no deployment target is called « {body.target} ». "
                             f"This service knows: {', '.join(sorted(service.targets)) or 'none'}")
    if not target.from_studio and getattr(request.state, "via", "") != "command line":
        raise LifecycleError(f"{body.target} is deployed to from the command line only")
    record = service.store.get_version(project_id, version)
    refused = service.deployer.refusal(record, target, body.gate)
    if refused:
        raise LifecycleError(refused)
    return PROJECT_LOCKS.run(project_id, f"a deployment by {identity.user}", lambda: service.deployer.deploy(
        record, target, body.gate, identity.user, str(uuid.uuid4()), uuid.uuid4().hex[:12]))


@app.get("/projects/{project_id}/report")
def last_report(project_id: str, identity: Identity = Depends(reader)) -> Any:
    """The whole of the last version's validation — the brief's levels 2 to 6, which only a run can produce:
    the SQL and the data, the security probes, the render, the picture, the timings (§53)."""
    project = _project(project_id, identity)
    latest = service.store.latest_version(project_id)
    if latest is None:
        raise HTTPException(status_code=404, detail=f"{project_id} has no version yet")
    return {"version": latest.version, "status": latest.status, "created_at": latest.created_at,
            "created_by": latest.created_by, "validation": latest.validation,
            "dashboard": latest.dashboard, "package": latest.package, "built_with": latest.built_with,
            "history": [h.model_dump() for h in latest.history], "approvals": [a.model_dump() for a in latest.approvals]}


@app.post("/projects/{project_id}/pictures")
def take_pictures(project_id: str, identity: Identity = Depends(caller)) -> Any:
    """Cut this project's tiles out of one picture of its dashboard (aibi/picture.py). Expensive on purpose:
    it is a browser, a page load and every chart's own query — so it is a developer's to ask for, like every
    other thing the Studio changes, and only of a dashboard whose every row they may see."""
    service.policy.require(identity, "bi.generate")
    project = _project(project_id, identity)
    _require_the_picture(project, identity)
    engine = project.get("engine") or {}
    dashboard = (engine.get("dashboard") or {}).get("id")
    charts = {slot: chart for slot, chart in (engine.get("charts") or {}).items() if chart.get("id")}
    if not dashboard or not charts:
        raise LifecycleError(f"{project_id} has no dashboard in Superset to photograph")
    try:
        return service.pictures.cut(project_id, int(dashboard), charts)
    except PictureError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/projects/{project_id}/picture/{slot}")
def picture(project_id: str, slot: str, identity: Identity = Depends(reader)) -> Any:
    """One tile: the chart as the dashboard drew it when the pictures were last taken."""
    _require_the_picture(_project(project_id, identity), identity)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", slot):
        raise HTTPException(status_code=404, detail="no such slot")
    path = service.pictures.tile(project_id, slot)
    if path is None:
        raise HTTPException(status_code=404, detail=f"no picture of {slot} has been taken")
    _read(identity, "tile", project_id, slot=slot)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-cache"})


# ── projects and versions ───────────────────────────────────────────────────────────────────────────────────
def _listed(body: dict[str, Any]) -> dict[str, Any]:
    latest = service.store.latest_version(body["project_id"])
    attempt = body.get("attempt") or {}
    return {"project_id": body["project_id"], "title": body.get("title"), "template": body.get("template"),
            "created_by": body.get("created_by"),
            # where its latest version stands among the quality gates — and, for a project that
            # has no version, where its only attempt stopped
            "version": latest.version if latest else None,
            "status": latest.status if latest else attempt.get("status"),
            "environment": latest.state if latest else "DEV",
            # the last generation asked of it, whether or not it produced a version
            "last_attempt": {k: attempt.get(k) for k in ("run_id", "status", "version", "by", "error")}
            if attempt else None,
            "dashboard": ((body.get("engine") or {}).get("dashboard") or {}).get("url")}


def _readable_projects(tenant: Optional[str]) -> list[dict[str, Any]]:
    """Each project as the list shows it, each read on its own: one whose record is broken is left out, logged
    and counted (/health), and the others are listed. One stored field this version did not know once made
    this a 500, and the SQL Lab panel and the records copy went down with it."""
    found = []
    for body in service.store.list_projects():
        if tenant is not None and body.get("tenant") != tenant:
            continue
        project_id = str(body.get("project_id"))
        try:
            found.append(_listed(body))
        except Exception as exc:  # noqa: BLE001 — whatever is wrong with one record, the list still answers
            service.store.mark_unreadable(project_id, f"{type(exc).__name__}: {str(exc)[:300]}")
            continue
        service.store.unreadable.pop(project_id, None)
    return found


def _unreadable_projects() -> dict[str, Any]:
    try:
        _readable_projects(None)
    except Exception as exc:  # noqa: BLE001 — the store itself: /health says so rather than failing
        return {"count": None, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    broken = dict(service.store.unreadable)
    return {"count": len(broken), "projects": broken}


@app.get("/projects")
def projects(identity: Identity = Depends(reader)) -> Any:
    return _readable_projects(identity.tenant)


@app.get("/projects/{project_id}")
def project(project_id: str, identity: Identity = Depends(reader)) -> Any:
    body = _project(project_id, identity)
    return {"project": {k: body.get(k) for k in ("project_id", "title", "template", "tenant", "created_by",
                                                 "created_at", "spec", "spec_valid", "engine", "attempt")},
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


# A version's specification and its validation report had routes nothing called (ADR 0027); both are in the
# version's package and its git history, and GET /projects/{id}/report says what the last validation found.


@app.get("/projects/{project_id}/versions/{version}/screenshot")
def version_screenshot(project_id: str, version: str, viewport: str = "desktop",
                       identity: Identity = Depends(reader)) -> Response:
    """The picture visual QA took of a version — the service account's render, so behind the tile rule (S1)."""
    _require_the_picture(_project(project_id, identity), identity, "this version's screenshot")
    if not viewport.isalnum():
        raise HTTPException(status_code=400, detail="a viewport is one word")
    found = _file_at(project_id, version, f"documentation/dashboard-{viewport}.png")
    _read(identity, "screenshot", project_id, version=version, viewport=viewport, bytes=len(found))
    return Response(found, media_type="image/png")


@app.get("/projects/{project_id}/versions/{version}/package")
def version_package(project_id: str, version: str, identity: Identity = Depends(reader)) -> FileResponse:
    """The immutable package a version was cut as. It holds the screenshots of the service account's render,
    every row of it, so it is behind the tile rule on every channel (ADR 0027, S1): guest.user and east.analyst
    once downloaded a 418,398-byte package showing all 16 regions."""
    _require_the_picture(_project(project_id, identity), identity, "this version's package")
    record = service.store.get_version(project_id, version)
    path = service.lifecycle.package_path(record) if record else None
    if path is None:
        raise HTTPException(status_code=404, detail="this version has no package")
    _read(identity, "package", project_id, version=version, file=path.name,
          sha256=(record.package or {}).get("sha256"))
    return FileResponse(path, media_type="application/zip", filename=path.name)


# ── review ──────────────────────────────────────────────────────────────────────────────────────────────────
# Approve and Request changes, from the Studio's review card or the command line. Each names what the person
# was shown — the version and the sha256 of its package — and is refused (409) when that is no longer the
# latest version and its package (S4). Each runs under the project's lock (S5): two decisions on one project
# are never taken at once, and the second is told so. Who may approve — by default someone other than whoever
# asked for the dashboard — is policies.yaml's rule, held by the policy engine.
class DecisionBody(BaseModel):
    version: str = Field(min_length=1, max_length=40)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    comment: str = Field(default="", max_length=1000)


def _approval_target(project_id: str, channel: Optional[str]) -> str:
    """The gate an approval of the latest version is for, read from where it stands rather than asked for.
    In review, it is the review's approval. A version already in UAT goes on to PROD only by the command
    line (the break-glass path, v1 having one Superset): from the Studio, approving it again is refused as a
    decision already taken, never read as a second, bigger one."""
    latest = service.store.latest_version(project_id)
    if channel == "cli" and latest is not None and latest.status in ("UAT", "APPROVED_FOR_PROD"):
        return "PROD"
    return "UAT"


@app.post("/projects/{project_id}/approve")
def approve(project_id: str, body: DecisionBody, request: Request, identity: Identity = Depends(caller)) -> Any:
    _project(project_id, identity)
    channel = _channel(request)

    def decide() -> Any:
        target = _approval_target(project_id, channel)
        return service.lifecycle.promote(identity, project_id, target, body.comment, True, str(uuid.uuid4()),
                                         version=body.version, sha256=body.sha256, channel=channel)

    return PROJECT_LOCKS.run(project_id, f"an approval by {identity.user}", decide)


@app.post("/projects/{project_id}/reject")
def reject(project_id: str, body: DecisionBody, request: Request, identity: Identity = Depends(caller)) -> Any:
    _project(project_id, identity)
    if len(body.comment.strip()) < 3:
        raise LifecycleError("requesting changes needs a comment saying what to change. Nothing was decided.")
    channel = _channel(request)
    return PROJECT_LOCKS.run(project_id, f"a request for changes by {identity.user}",
                             lambda: service.lifecycle.reject(identity, project_id, body.comment.strip(),
                                                              str(uuid.uuid4()), version=body.version,
                                                              sha256=body.sha256, channel=channel))


@app.post("/projects/{project_id}/discard")
def discard(project_id: str, identity: Identity = Depends(caller)) -> Any:
    _project(project_id, identity)
    return PROJECT_LOCKS.run(project_id, f"a discard by {identity.user}",
                             lambda: service.lifecycle.discard(identity, project_id, str(uuid.uuid4())))


# Restoring a version in place had no caller (ADR 0027). Undo in the Studio re-applies the previous
# specification; the lifecycle keeps `specification_at` for it.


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
    found = service.audit.read(request_id=request_id, project_id=project_id, action=action, limit=min(limit, 2000))
    # reading the trail is itself on it (S7), with what was asked — written after, so it is not in its own answer
    _read(identity, "audit", project_id, request_id=request_id, action=action, records=len(found))
    return found


@app.get("/audit/verify")
def audit_verify(identity: Identity = Depends(caller)) -> Any:
    service.policy.require(identity, "audit.read")
    return service.audit.verify()


@app.exception_handler(GitError)
async def _git(_, exc: GitError):
    return JSONResponse(status_code=500, content={"error": str(exc)})
