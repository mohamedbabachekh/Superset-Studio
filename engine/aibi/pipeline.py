"""A request, carried through its steps to a version awaiting review — or stopped, saying where.

The steps are `planner.PLAN`, in its order, and a run records each one: when it started, what it found, why
it was skipped. A step that fails stops the run there. Nothing after a failure is attempted, and a version is
only ever written by a run that reached the end with a validation that passed — there is no « generated but
not quite valid » VERSION for a reviewer to find. Nor does the engine fix what a check found and try again
on its own (ADR 0027): a failed check ends the run with its sentence, for the person to act on.

What a request needs is planned straight on the governed datasets. There is no transformation step: a map
reads `region_iso` from the QoE mart itself, and a component no governed dataset can serve is drawn another
way its slot accepts, or left out and said.

Beside the steps run the quality gates (section 31): DRAFT → AI_GENERATED → VALIDATING → READY_FOR_REVIEW, or
VALIDATION_FAILED. They are kept on the project as its last attempt — so a run stopped at a gate leaves its
record there, with what stopped it, even though it leaves no version.

Everything that touches data, git or the BI engine goes through the tool layer. The decisions between
the tools are the agents'.
"""
from __future__ import annotations

import unicodedata
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from .audit import AuditLog
from .dashboard_agent import Draft
from .dataset_agent import Candidate, DatasetAgent, Gap
from .lifecycle import Lifecycle
from .llm import RequirementParser
from .models import (HELD, Attempt, DashboardSpec, ProjectVersion, Requirement, RunRecord, StepRecord,
                     ValidationReport, utcnow)
from .planner import PLAN, slugify
from .policy_engine import Identity, PolicyError
from .store import Store
from .tools import Toolbox, ToolContext


class PipelineError(Exception):
    pass


class ValidationFailed(PipelineError):
    """What was generated did not pass a check. The project is left at VALIDATION_FAILED."""


def project_slug(subject: str) -> str:
    """A project's id, from the subject of its request: the subject's letters without their accents, so that
    « QoE par région » is `qoe-par-region` and not `qoe-par-r-gion`."""
    plain = unicodedata.normalize("NFKD", subject).encode("ascii", "ignore").decode("ascii")
    return slugify(plain)


# every step a run goes through, by key, in order
STEPS: tuple[str, ...] = tuple(key for key, _ in PLAN)
# the steps during which the project is VALIDATING: whatever stops a run there is a failed validation
VALIDATION_STEPS = ("validate_specification", "create_superset_assets", "retrieve_dashboard_data",
                    "validate_query_results", "render_screenshot", "visual_qa")
ENGINE = "sharpsight-ai"


class _Gates:
    """The run's way through the quality gates, written on the project as its last attempt."""

    def __init__(self, run: RunRecord, ctx: ToolContext, tools: Toolbox):
        self.run, self.ctx, self.tools = run, ctx, tools
        self.attempt = Attempt(run_id=run.id, request_id=run.request_id, by=ctx.identity.user)
        self.project_id: Optional[str] = None
        self.attempt.move("DRAFT", by=ctx.identity.user, note="requested")
        run.quality_gate = "DRAFT"

    def _save(self) -> None:
        body = self.tools.store.get_project(self.project_id) if self.project_id else None
        if body is not None:
            body["attempt"] = self.attempt.model_dump()
            self.tools.save_project(body)

    def open(self, project_id: str) -> None:
        """From here on the attempt is the project's own; it replaces the one before it."""
        self.project_id = project_id
        self._save()

    def move(self, status: str, note: str = "") -> None:
        self.attempt.move(status, by=ENGINE, note=note)
        self.run.quality_gate = status
        self._save()
        self.tools.audit.record(action=f"gate:{status}", user=self.ctx.identity.user, request_id=self.ctx.request_id,
                                actor="ai", ai_model=self.ctx.ai_model, project_id=self.project_id,
                                outcome="error" if status == "VALIDATION_FAILED" else "ok",
                                detail={"note": note, "run_id": self.run.id})

    def fail(self, validating: bool, error: str) -> None:
        self.attempt.error = error
        if validating:
            self.move("VALIDATION_FAILED", error[:400])
        elif self.attempt.status != "DRAFT":
            self.move("DRAFT", "validated, and not stored: " + error[:400])
        else:
            self._save()

    def follow(self, record: ProjectVersion) -> None:
        """The version now carries the gates; the attempt says which version it became."""
        self.attempt.status, self.attempt.history = record.status, list(record.history)
        self.attempt.version = record.version
        self.run.quality_gate = record.status
        self._save()


class _Steps:
    def __init__(self, run: RunRecord, store: Store):
        self.run = run
        self.store = store
        self._by_key = {s.key: s for s in run.steps}

    @contextmanager
    def step(self, key: str) -> Iterator[StepRecord]:
        record = self._by_key[key]
        record.status, record.started_at = "running", utcnow()
        self.store.save_run(self.run)
        try:
            yield record
        except Exception as exc:
            record.status, record.error, record.ended_at = "failed", str(exc)[:1500], utcnow()
            self.store.save_run(self.run)
            raise
        record.status, record.ended_at = "done", utcnow()
        self.store.save_run(self.run)

    def skip(self, key: str, reason: str) -> None:
        record = self._by_key[key]
        record.status, record.summary = "skipped", {"reason": reason}
        self.store.save_run(self.run)


class Pipeline:
    def __init__(self, tools: Toolbox, lifecycle: Lifecycle, parser: RequirementParser):
        self.tools = tools
        self.lifecycle = lifecycle
        self.parser = parser
        self.registry = tools.registry
        self.store: Store = tools.store
        self.audit: AuditLog = tools.audit
        self.datasets = DatasetAgent(tools.registry, tools.semantic)

    def execute(self, run: RunRecord, identity: Identity,
                edited: Optional[tuple[str, DashboardSpec]] = None, *, as_draft: bool = False,
                submit: Optional[str] = None) -> RunRecord:
        """`edited`: a project, and its own specification with what a person edited in Superset taken into
        it (a commit). The run then starts from that specification instead of reading a sentence — and goes
        through everything else: validation, the BI engine, visual QA, a version, a commit, a package.

        `as_draft`: the v1 generation (ADR 0027). The run stops at the draft — built in Superset, owned by the
        requester, its data retrieved — and leaves the full checks, the screenshot, the version and the package
        to Submit. It also stops, instead of noting it and going on, on a term the registry does not hold: an
        unknown term is a question for the person, never something quietly drawn as something else.

        `submit`: a project id. The run takes that project's draft, as Superset holds it, through the full
        checks to a version In review — without applying the specification again, so that what a person edited
        by hand in Superset is checked and listed rather than set back."""
        ctx = ToolContext(identity=identity, request_id=run.request_id, ai_model=run.ai_model)
        self.audit.record(action="request", user=identity.user, request_id=run.request_id, actor="human",
                          ai_model=run.ai_model, detail={"prompt": run.prompt, "run_id": run.id,
                                                         **({"as_draft": True} if as_draft else {}),
                                                         **({"submit": submit} if submit else {})})
        notes: list[str] = []
        gates = _Gates(run, ctx, self.tools)
        try:
            self.tools.policy.require(identity, "bi.generate")
            if submit is not None:
                self._submit(run, ctx, _Steps(run, self.store), notes, gates, submit)
            elif edited is None:
                self._run(run, ctx, _Steps(run, self.store), notes, gates, as_draft=as_draft)
            else:
                self._run_edited(run, ctx, _Steps(run, self.store), notes, gates, *edited)
            run.status = "succeeded"
        except Exception as exc:  # noqa: BLE001 — whatever stopped it, the run must say so
            run.status, run.error = "failed", f"{type(exc).__name__}: {str(exc)[:1500]}"
            # A draft is the person's own work in progress: a draft run or a submission that stops leaves it as
            # it is, for them to change. Only a run that would have made a version puts the last one back.
            aftermath = None if (as_draft or submit is not None) else self._put_back(run, ctx)
            if aftermath:
                run.error += f" — {aftermath}"
            stopped_at = next((s.key for s in run.steps if s.status == "failed"), None)
            gates.fail(isinstance(exc, ValidationFailed) or stopped_at in VALIDATION_STEPS, run.error)
            self.audit.record(action="run:failed", user=identity.user, request_id=run.request_id, actor="ai",
                              ai_model=run.ai_model, project_id=run.project_id,
                              outcome="refused" if isinstance(exc, PolicyError) else "error",
                              detail={"error": run.error, "run_id": run.id, "step": stopped_at,
                                      "quality_gate": run.quality_gate})
        run.ended_at = utcnow()
        self.store.save_run(run)
        return run

    def _put_back(self, run: RunRecord, ctx: ToolContext) -> Optional[str]:
        """A run that failed AFTER it changed the BI engine must not leave a reviewed dashboard altered: the
        latest version's specification is re-applied from git. Returns what to tell the requester."""
        touched = next((s for s in run.steps if s.key == "create_superset_assets"), None)
        touched = touched is not None and touched.status != "pending"
        if not touched or not ctx.project_id:
            return None
        latest = self.store.latest_version(ctx.project_id)
        if latest is None:
            return "the dashboard in the BI engine holds this failed attempt, as an unpublished draft"
        try:
            spec = self.lifecycle.specification_at(ctx.project_id, latest.version)
            if not self.tools.save_dashboard_spec(ctx, spec=spec).passed:
                raise PipelineError("its specification is no longer valid")
            self.tools.apply_specification(ctx)
            drift = self.lifecycle.drift(latest)
        except Exception as exc:  # noqa: BLE001
            return (f"the dashboard in the BI engine holds this failed attempt and could NOT be put back as "
                    f"version {latest.version}: {str(exc)[:300]}")
        self.audit.record(action="restore", user=ctx.identity.user, request_id=ctx.request_id, actor="ai",
                          ai_model=ctx.ai_model, project_id=ctx.project_id,
                          detail={"restored_version": latest.version, "reason": "the run failed", "drift": drift})
        return (f"the dashboard was put back as version {latest.version}" +
                ("" if drift is None else f", but {drift}"))

    # ── the steps ────────────────────────────────────────────────────────────────────────────────────────────
    def _run(self, run: RunRecord, ctx: ToolContext, steps: _Steps, notes: list[str], gates: _Gates,
             as_draft: bool = False) -> None:
        tools, registry = self.tools, self.registry
        identity = ctx.identity

        with steps.step("parse_requirement") as step:
            requirement = self.parser.parse(run.prompt)
            if as_draft and requirement.unresolved:
                # the re-audit's « Churn », « device type », « hourly »: drawn as something else and nobody told
                raise PipelineError("the request names what the registry does not hold, and nothing was built: "
                                    + "; ".join(requirement.unresolved))
            notes.extend(requirement.unresolved)
            notes.extend(requirement.assumptions)
            if requirement.template is None:
                notes.append("no registered template was named: the executive template is used")
            template = registry.template(requirement.template or "executive")
            project_id = project_slug(requirement.subject)
            run.project_id = ctx.project_id = project_id
            project = self.store.get_project(project_id) or {
                "project_id": project_id, "tenant": identity.tenant, "created_by": identity.user,
                "created_at": utcnow()}
            if project["tenant"] != identity.tenant:
                raise PolicyError(f"{identity.user} has no access to BI project {project_id}", "tenant")
            latest = self.store.latest_version(project_id)
            if latest and latest.status in HELD:
                way_out = ("ask under another subject, or have it rejected in review first" if latest.status == "UAT"
                           else "ask under another subject")
                raise PipelineError(
                    f"BI project {project_id} v{latest.version} is {latest.status}. This kit has ONE BI engine, "
                    f"so regenerating it would rewrite the promoted dashboard in place; {way_out}.")
            project.update(title=requirement.subject, template=template.id, spec_valid=False)
            tools.save_project(project)
            gates.open(project_id)
            step.summary = {"project_id": project_id, "subject": requirement.subject, "template": template.id,
                            "metrics": requirement.metrics, "views": [v.model_dump() for v in requirement.views],
                            "filters": requirement.filters, "not_understood": requirement.unresolved,
                            "assumed": requirement.assumptions, "read_by": requirement.parser}
            if not requirement.metrics:
                raise PipelineError("the request names no registered metric, and the engine does not invent one")

        with steps.step("find_datasets") as step:
            permitted = [registry.dataset(d["id"]) for d in tools.list_datasets(ctx)]
            wanted = [registry.metrics[m] for m in requirement.metrics if m in registry.metrics]
            candidates = self.datasets.discover(requirement, permitted, wanted, project_id)
            if not candidates:
                raise PipelineError(f"no dataset {identity.user} may read matches « {requirement.subject} »")
            for candidate in candidates[:3]:
                tools.get_dataset_schema(ctx, dataset_id=candidate.dataset.id)
            step.summary = {"readable_by_requester": len(permitted),
                            "candidates": [c.describe() for c in candidates]}

        with steps.step("find_metrics") as step:
            metrics, metric_notes = tools.semantic.find_metrics(requirement)
            notes.extend(metric_notes)
            for metric in metrics:
                tools.get_metric(ctx, metric_id=metric.id)
            step.summary = {"metrics": [{"id": m.id, "certified": m.certified, "version": m.version,
                                         "owner": m.owner} for m in metrics], "notes": metric_notes}
            if not metrics:
                raise PipelineError("none of the requested metrics is registered")

        with steps.step("identify_missing_data") as step:
            drafts, draft_notes = tools.dashboards.draft(requirement, template, metrics)
            notes.extend(draft_notes)
            gaps: list[tuple[Draft, Gap]] = []
            for draft in list(drafts):
                if not self._resolve(draft, candidates, gaps):
                    drafts.remove(draft)
                    notes.append(f"« {draft.phrase or draft.slot} » left out: {draft.metric.name} is not valid on "
                                 "any dataset the requester may read")
            # Nothing is built to close a gap: the component is drawn as the next type its slot accepts that a
            # governed dataset can serve, or it is left out, and either way the run says so.
            for draft, gap in gaps:
                alternative = tools.dashboards.fallback(draft, template)
                if alternative is not None and self._resolve(alternative, candidates, []) and alternative.dataset:
                    drafts[drafts.index(draft)] = alternative
                    notes.append(f"« {draft.phrase or draft.slot} » is drawn as a {alternative.type}: {gap.reason}")
                else:
                    drafts.remove(draft)
                    notes.append(f"« {draft.phrase or draft.slot} » left out: {gap.reason}, and no governed "
                                 "dataset can supply it")
            step.summary = {"components": [{"slot": d.slot, "type": d.type, "metric": d.metric.id,
                                            "dataset": d.dataset} for d in drafts],
                            "missing": [gap.describe() | {"slot": draft.slot} for draft, gap in gaps]}

        with steps.step("generate_specification") as step:
            spec, spec_notes = tools.dashboards.specify(project_id, requirement, template, drafts,
                                                        version=self.lifecycle.next_version(project_id))
            notes.extend(spec_notes)
            step.summary = {"specification": spec.model_dump(exclude_none=True), "notes": spec_notes}
        gates.move("AI_GENERATED", f"specification {spec.dashboard.id} v{spec.dashboard.version}: "
                                   f"{len(spec.components)} components on template {template.id}")

        self._build(run, ctx, steps, notes, gates, project_id=project_id, requirement=requirement,
                    template=template, metrics=metrics, spec=spec, as_draft=as_draft)

    # ── a specification a person changed by editing in Superset ──────────────────────────────────────────────
    def _run_edited(self, run: RunRecord, ctx: ToolContext, steps: _Steps, notes: list[str], gates: _Gates,
                    project_id: str, spec: DashboardSpec) -> None:
        """A commit of what was edited in Superset: there is no sentence to read and nothing to discover — the
        project has its specification, and a person changed charts of it in Superset's own Explore — so finding
        datasets, metrics and what is missing has nothing to do. From the specification on it is the same
        road, checks and gates included: the specification is applied again, so what Superset holds afterwards
        is its governed form."""
        tools, registry, identity = self.tools, self.registry, ctx.identity
        with steps.step("parse_requirement") as step:
            project = self.store.get_project(project_id)
            if project is None or project["tenant"] != identity.tenant:
                raise PolicyError(f"{identity.user} has no access to BI project {project_id}", "tenant")
            run.project_id = ctx.project_id = project_id
            template = registry.template(spec.dashboard.template)
            latest = self.store.latest_version(project_id)
            if latest and latest.status in HELD:
                raise PipelineError(f"BI project {project_id} v{latest.version} is {latest.status}. This kit has ONE "
                                    "BI engine, so committing to it would rewrite the promoted dashboard in place.")
            gates.open(project_id)
            requirement = Requirement(prompt=run.prompt, subject=project.get("title") or spec.dashboard.title,
                                      template=template.id, metrics=spec.metrics(), filters=spec.filters,
                                      parser="Superset (edited by a person)")
            step.summary = {"project_id": project_id, "template": template.id, "metrics": requirement.metrics,
                            "read_by": requirement.parser, "reason": "edited in Superset: there is no sentence to read"}
        for key in ("find_datasets", "find_metrics", "identify_missing_data"):
            steps.skip(key, "the project has its specification; what was edited in Superset was taken into it")
        metrics = [registry.metrics[m] for m in spec.metrics() if m in registry.metrics]
        with steps.step("generate_specification") as step:
            spec.dashboard.version = self.lifecycle.next_version(project_id)
            step.summary = {"specification": spec.model_dump(exclude_none=True), "edited_by": identity.user}
        self._build(run, ctx, steps, notes, gates, project_id=project_id, requirement=requirement,
                    template=template, metrics=metrics, spec=spec)

    # ── from the specification to a version awaiting review ──────────────────────────────────────────────────
    def _build(self, run: RunRecord, ctx: ToolContext, steps: _Steps, notes: list[str], gates: _Gates, *,
               project_id: str, requirement: Requirement, template: Any, metrics: list[Any],
               spec: DashboardSpec, as_draft: bool = False) -> None:
        tools = self.tools
        gates.move("VALIDATING", "the specification, then the dashboard built from it")
        with steps.step("validate_specification") as step:
            verdict = tools.save_dashboard_spec(ctx, spec=spec)
            step.summary = verdict.summary()
            if not verdict.passed:
                raise ValidationFailed("the specification is not valid, so the BI engine was not called: "
                                       + "; ".join(f"{c.name} ({c.subject}) {c.detail}".strip() for c in verdict.failures))

        with steps.step("create_superset_assets") as step:
            applied = tools.apply_specification(ctx)
            step.summary = {"dashboard": applied["dashboard"], "datasets": applied["datasets"],
                            "charts": {slot: {"id": c["id"], "name": c["name"], "engine_type": c["engine_type"]}
                                       for slot, c in applied["charts"].items()},
                            "filters": applied["filters"], "template": f"{template.id}@{template.version}"}

        with steps.step("set_dashboard_owners") as step:
            # the requester owns their draft: without it Superset answers them 404 on the dashboard they asked for
            owners = tools.set_superset_owners(ctx)
            step.summary = {"dashboard": owners["dashboard"], "owners": owners["owners"],
                            "read_back": owners["owner_ids"]}

        with steps.step("retrieve_dashboard_data") as step:
            retrieved = tools.get_dashboard_data(ctx)
            step.summary = {"components": {slot: {"rows": o["rowcount"], "ms": o["duration_ms"], "error": o["error"]}
                                           for slot, o in retrieved["components"].items()},
                            "filter_probes": len(retrieved["filter_probes"])}

        if as_draft:
            self._stop_at_draft(steps, gates, project_id, spec, requirement, notes, ctx)
            return
        self._review(run, ctx, steps, notes, gates, requirement=requirement)

    def _stop_at_draft(self, steps: _Steps, gates: _Gates, project_id: str, spec: DashboardSpec,
                       requirement: Requirement, notes: list[str], ctx: ToolContext) -> None:
        """The generation ends here, as the requester's draft: Superset holds it, they own it and open it, and
        Submit runs the rest. The specification is kept as the project's draft too, which is what the
        copilot's turns change and Undo goes back through; the reading of the request and its notes are kept
        for the version Submit will make."""
        for key in ("validate_query_results", "render_screenshot", "visual_qa", "store_version", "git_commit",
                    "mark_ready_for_review"):
            steps.skip(key, "a draft: Submit runs the full checks, the screenshot and the package")
        body = self.store.get_project(project_id) or {}
        body["draft"] = {"spec": spec.model_dump(exclude_none=True), "saved_at": utcnow(),
                         "saved_by": ctx.identity.user, "applied": True}
        body["requirement"] = requirement.model_dump()
        body["notes"] = list(notes)
        self.tools.save_project(body)
        gates.move("DRAFT", "the requester's draft, built in Superset: Submit runs the full checks")

    # ── a draft, submitted: the full checks, a version, In review ────────────────────────────────────────────
    def _submit(self, run: RunRecord, ctx: ToolContext, steps: _Steps, notes: list[str], gates: _Gates,
                project_id: str) -> None:
        """The draft as Superset holds it is checked in full and becomes a version In review. Nothing is
        applied again: the draft was applied, change by change, and a hand edit made in Superset since is
        checked and listed here, not undone."""
        tools = self.tools
        project = self.store.get_project(project_id)
        if project is None or project.get("tenant") != ctx.identity.tenant:
            raise PolicyError(f"{ctx.identity.user} has no access to BI project {project_id}", "tenant")
        run.project_id = ctx.project_id = project_id
        if not project.get("spec") or not (project.get("engine") or {}).get("dashboard"):
            raise PipelineError(f"{project_id} has no draft in Superset to submit")
        latest = self.store.latest_version(project_id)
        if latest is not None and latest.status in HELD and not project.get("live"):
            raise PipelineError(f"{project_id} v{latest.version} is Live and nothing has been changed since: a "
                                "change made with the copilot opens a draft of the next version first")
        if latest is not None and latest.status == "READY_FOR_REVIEW":
            raise PipelineError(f"{project_id} v{latest.version} is already In review: it is approved or sent "
                                "back before another version is submitted")
        # the draft, as the copilot's last apply (or the generation) left it in Superset
        spec = DashboardSpec(**((project.get("draft") or {}).get("spec") or project["spec"]))
        spec.dashboard.version = self.lifecycle.next_version(project_id)
        requirement = Requirement(**project["requirement"]) if project.get("requirement") else Requirement(
            prompt=run.prompt, subject=project.get("title") or spec.dashboard.title,
            template=spec.dashboard.template, metrics=spec.metrics(), filters=spec.filters, parser="Studio (draft)")
        notes.extend(project.get("notes") or [])
        for key in ("parse_requirement", "find_datasets", "find_metrics", "identify_missing_data",
                    "generate_specification", "create_superset_assets", "set_dashboard_owners"):
            steps.skip(key, "submitted: the draft is already built in Superset, and is checked as it is there")
        gates.open(project_id)
        gates.move("VALIDATING", "submitted: the full checks, on the draft as Superset holds it")
        with steps.step("validate_specification") as step:
            verdict = tools.save_dashboard_spec(ctx, spec=spec)
            step.summary = verdict.summary()
            if not verdict.passed:
                raise ValidationFailed("the specification is not valid: " + "; ".join(
                    f"{c.name} ({c.subject}) {c.detail}".strip() for c in verdict.failures))
        with steps.step("retrieve_dashboard_data") as step:
            retrieved = tools.get_dashboard_data(ctx)
            step.summary = {"components": {slot: {"rows": o["rowcount"], "ms": o["duration_ms"], "error": o["error"]}
                                           for slot, o in retrieved["components"].items()},
                            "filter_probes": len(retrieved["filter_probes"])}
        self._review(run, ctx, steps, notes, gates, requirement=requirement, submitted=True)

    def _review(self, run: RunRecord, ctx: ToolContext, steps: _Steps, notes: list[str], gates: _Gates, *,
                requirement: Requirement, submitted: bool = False) -> None:
        """From the data retrieved to a version awaiting review: the validation (data checks included), the
        checks Submit adds, the screenshot and visual QA, then the version, its commit and its package."""
        tools = self.tools
        with steps.step("validate_query_results") as step:
            report = tools.validate_dashboard(ctx, visual=False)
            step.summary = self._verdict(report)
            if submitted:
                found = tools.check_before_review(ctx)
                report.extend(found["report"])
                step.summary = {**self._verdict(report), "hand_edits": found["hand_edits"]}
                # each failure is a sentence the person acts on; all of them are said, not the first one only
                failed = [c.detail or f"{c.category} · {c.name} · {c.subject}" for c in report.failures]
                if failed:
                    raise ValidationFailed("Submit found what keeps this draft out of review: " + " | ".join(failed))

        with steps.step("render_screenshot") as step:
            renders = tools.render_dashboard_screenshot(ctx)
            step.summary = {"renders": [r.describe() for r in renders]}

        with steps.step("visual_qa") as step:
            report = tools.validate_dashboard(ctx, visual=True)
            step.summary = self._verdict(report)
            if not report.passed:
                # a failed check ends the run with its sentence: nothing is changed and re-rendered on its own
                raise ValidationFailed("validation failed: " + "; ".join(
                    f"{c.category} · {c.name} · {c.subject}: {c.detail}" for c in report.failures[:6]))

        with steps.step("store_version") as step:
            record = self.lifecycle.store_version(ctx, requirement.model_dump(), report, notes=notes,
                                                  history=gates.attempt.history)
            project_id = record.project_id
            step.summary = {"version": record.version, "superset_asset_version": record.superset_asset_version,
                            "dataset_versions": record.dataset_versions, "metric_versions": record.metric_versions,
                            "template_version": record.template_version, "notes": notes}

        with steps.step("git_commit") as step:
            record = self.lifecycle.commit_version(ctx, record)
            step.summary = {"git_commit": record.git_commit, "tag": f"{project_id}/v{record.version}",
                            "repository": "bi-projects"}

        with steps.step("mark_ready_for_review") as step:
            record = self.lifecycle.mark_ready(ctx, record)
            run.version = record.version
            gates.follow(record)
            # what a reviewer approves, and what UAT and PROD will each check again: one file, cut now
            package = tools.create_deployment_package(ctx)
            step.summary = {"project_id": project_id, "version": record.version, "status": record.status,
                            "environment": record.state, "dashboard": record.dashboard.get("url"),
                            "package": package.get("exported_to") or package["file"], "sha256": package["sha256"]}

    def _resolve(self, draft: Draft, candidates: list[Candidate], gaps: list[tuple[Draft, Gap]]) -> bool:
        """Give the draft its dataset, or record what is missing. False when the metric is valid nowhere."""
        dataset, gap = self.datasets.resolve(draft.need(), candidates)
        if dataset is not None:
            draft.dataset = dataset.id
            draft.dimension = draft.column or (dataset.columns_with_role(draft.role)[0] if draft.role else None)
            return True
        if gap is not None:
            gaps.append((draft, gap))
            return True
        return False

    @staticmethod
    def _verdict(report: ValidationReport) -> dict[str, Any]:
        return {**report.summary(),
                "failed": [{"category": c.category, "check": c.name, "subject": c.subject, "detail": c.detail}
                           for c in report.failures],
                "warned": [{"category": c.category, "check": c.name, "subject": c.subject, "detail": c.detail}
                           for c in report.warnings]}
