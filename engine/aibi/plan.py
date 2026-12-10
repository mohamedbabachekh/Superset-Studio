"""The copilot's plan: a closed set of operations, and nothing a model can add to it.

A model (aibi/llm.py) or the deterministic reader (aibi/planner.py) turns a request into a `Plan`; the copilot's
net (aibi/copilot.py) checks every operation against the registry, the template and the person's clearance, and
executes the ones that hold. This file is only the SHAPE of that plan, and it is strict on purpose (ADR 0027):

  · every model forbids unknown keys, and an operation whose `op` is not one of the fifteen below makes the
    whole plan invalid — a plan is refused as a whole rather than half-read, because a model that invents an
    operation has not understood the request, and the half it got right is a guess too;
  · the ids an operation carries (a metric, a dimension, a grain, a chart type, a slot) are plain strings here,
    NOT literals: an id the registry does not hold must reach the net, which drops it and asks about it by
    name, instead of failing validation and losing the word the person used;
  · there is no field for SQL, a script, a dataset or a row-level rule. What a plan cannot say, a model cannot
    make the engine do.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .models import DashboardSpec, Requirement


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateDashboard(_Op):
    """A new dashboard. Only `Copilot.plan_new` executes it, and only with a subject: a request that does not
    say what the dashboard is about is answered with a question, never with a shared « untitled » project."""
    op: Literal["create_dashboard"]
    requirement: Requirement


class Add(_Op):
    """A chart on a free slot. `purpose` says which kind of slot (kpi, trend, ranking, distribution, geo,
    detail); `slot` names one when the plan knows which."""
    op: Literal["add"]
    metric: str
    purpose: Optional[str] = None
    slot: Optional[str] = None
    chart_type: Optional[str] = None
    dimension: Optional[str] = None
    grain: Optional[str] = None


class Replace(_Op):
    """Another chart on a slot that holds one: what it measures and how it is drawn, at once. The slot keeps
    its chart id, so Superset updates the chart in place."""
    op: Literal["replace"]
    slot: str
    metric: Optional[str] = None
    chart_type: Optional[str] = None
    dimension: Optional[str] = None
    grain: Optional[str] = None


class ChangeMetric(_Op):
    op: Literal["change_metric"]
    slot: str
    metric: str


class ChangeDimension(_Op):
    op: Literal["change_dimension"]
    slot: str
    dimension: str


class ChangeChartType(_Op):
    """How a chart is drawn: its type, and the one other knob of its drawing a person names in words, the
    number format (« compact »)."""
    op: Literal["change_chart_type"]
    slot: str
    chart_type: Optional[str] = None
    number_format: Optional[Literal["compact", "default"]] = None


class ChangeGrain(_Op):
    op: Literal["change_grain"]
    slot: str
    grain: str


class TopN(_Op):
    op: Literal["top_n"]
    slot: str
    n: int = Field(ge=1, le=1000)


class Sort(_Op):
    op: Literal["sort"]
    slot: str
    order: Literal["asc", "desc"]


class SetTimeRange(_Op):
    """The period the dashboard opens on, in Superset's own words (« Last week », « Last 30 days »)."""
    op: Literal["set_time_range"]
    time_range: str = Field(max_length=80)


class Remove(_Op):
    """A chart off the dashboard. `hide` keeps its Superset chart for an undo; `drop` lets it go. Neither parks
    it in a visible section, which validation refuses (the re-audit's « remove the distribution »)."""
    op: Literal["remove"]
    slot: str
    mode: Literal["hide", "drop"] = "drop"


class Rename(_Op):
    """A chart's title: the specification's `title`, which is Superset's `slice_name`, written with the chart's
    params in the same update."""
    op: Literal["rename"]
    slot: str
    title: str = Field(min_length=1, max_length=80)


class Move(_Op):
    """Where a chart sits, within what aibi/layout.py allows: a row up or down, a place left or right on its
    row, wider or narrower, a row taller or shorter."""
    op: Literal["move"]
    slot: str
    direction: Optional[Literal["up", "down", "left", "right"]] = None
    resize: Optional[Literal["wider", "narrower", "taller", "shorter"]] = None


class Regenerate(_Op):
    """Draw again from the registry: one chart, a section or the whole dashboard, with an optional grain. A
    slot that survives keeps its chart id."""
    op: Literal["regenerate"]
    scope: Literal["chart", "section", "dashboard"]
    slot: Optional[str] = None
    section: Optional[str] = None
    grain: Optional[str] = None


class Explain(_Op):
    """A question about a metric or a chart, answered from the registry. It changes nothing."""
    op: Literal["explain"]
    metric: Optional[str] = None
    slot: Optional[str] = None


Op = Annotated[Union[CreateDashboard, Add, Replace, ChangeMetric, ChangeDimension, ChangeChartType, ChangeGrain,
                     TopN, Sort, SetTimeRange, Remove, Rename, Move, Regenerate, Explain],
               Field(discriminator="op")]

#: the closed set, as the model's instructions and the tests name it
OPERATIONS: tuple[str, ...] = ("create_dashboard", "add", "replace", "change_metric", "change_dimension",
                               "change_chart_type", "change_grain", "top_n", "sort", "set_time_range", "remove",
                               "rename", "move", "regenerate", "explain")


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ops: list[Op] = Field(default_factory=list)
    #: what the person is asked back — an unknown term, with the governed thing to use instead
    questions: list[str] = Field(default_factory=list)
    #: what the request asked for and the plan does not do; Apply stays off until the person accepts it
    not_done: list[str] = Field(default_factory=list)
    answer: Optional[str] = None
    #: who read the request: a model, or the deterministic reader in limited mode. Set by the engine, never
    #: taken from a model's answer
    mode: Literal["model", "limited"] = "model"


class PlanRejected(ValueError):
    """A plan that is not a plan: an operation outside the closed set, a key nobody defined, a wrong shape."""


def read_plan(data: Any) -> Plan:
    """A model's JSON, read as a plan or refused as a whole. Whatever `mode` it claims is ignored."""
    if not isinstance(data, dict):
        raise PlanRejected("the plan is not a JSON object")
    data = {key: value for key, value in data.items() if key != "mode"}
    for op in data.get("ops") or []:
        name = op.get("op") if isinstance(op, dict) else None
        if name not in OPERATIONS:
            raise PlanRejected(f"« {name} » is not one of the copilot's operations ({', '.join(OPERATIONS)})")
    try:
        return Plan.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first.get("loc", ()))
        raise PlanRejected(f"the plan does not hold: {where}: {first.get('msg')}") from exc


class ModelInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model_id: str
    mode: Literal["model", "limited"]


class Turn(BaseModel):
    """One turn of the copilot: the plan as the net left it, the specification it would produce, and what the
    person reads before Apply."""
    model_config = ConfigDict(extra="forbid")

    request: str = ""
    plan: Plan
    #: the specification after the plan; None when nothing would change (a question, an answer, a refusal)
    after: Optional[DashboardSpec] = None
    #: what changes, in chart titles
    diff: list[str] = Field(default_factory=list)
    #: what the checks will say, in a sentence, before anything is applied
    expected_checks: str = ""
    model: ModelInfo
    #: sha256 of the vocabulary card the model was given, for the audit
    card_sha256: str
    #: slot → what changed on it (« title », « metric », « removed:hide », …): what an in-place apply updates
    changed: dict[str, list[str]] = Field(default_factory=dict)
    validation: dict[str, Any] = Field(default_factory=dict)

    @property
    def applicable(self) -> bool:
        """Apply is offered only for a change that validates and leaves nothing unsaid: a plan with « not
        done » items waits for the person to accept that list."""
        return self.after is not None and bool(self.validation.get("passed", False))
