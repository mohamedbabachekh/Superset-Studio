"""Where a language model plugs in, chosen by configuration and checked by the engine (ADR 0027).

The copilot is a model that returns a PLAN (aibi/plan.py): strict JSON over a closed set of operations, with
the questions it needs answered and what it did not do. The engine decides what happens to that plan — the
net in aibi/copilot.py checks every id against the registry and every change against the template and the
person's clearance — so a model can read more freely than a regular expression without being able to name a
governed thing that does not exist.

WHICH PROVIDER is configuration, `AIBI_LLM_PROVIDER`:

  · `claude`             Anthropic, through the `anthropic` SDK (AIBI_LLM_MODEL, default claude-opus-5-5);
  · `openai`             OpenAI, through the `openai` SDK (AIBI_LLM_MODEL must be named);
  · `azure`              Azure OpenAI (AIBI_AZURE_ENDPOINT, AIBI_AZURE_DEPLOYMENT, AIBI_AZURE_API_VERSION);
  · `openai_compatible`  any server that speaks OpenAI's chat API — vLLM, Ollama, LM Studio on site — at
                         AIBI_LLM_BASE_URL, which it requires: on site, nothing leaves the premises;
  · `none`               nobody is called. The deterministic reader answers, in « limited mode ».

When the provider is down, slow or answers something that is not JSON, the copilot falls back to that same
deterministic reader and says « limited mode »: a person is never left without an answer because a server is.

WHAT A MODEL RECEIVES is the vocabulary card (`vocabulary_card`: the governed metrics, dimensions, grains,
templates, chart types and which slot accepts what), the current specification as the copilot describes it
(chart titles and ids, slots, native filters and their defaults) and the conversation. NEVER a row of data,
and never a credential: the key goes to the SDK's client, not into the prompt, and the tests read the captured
request to hold that.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Optional, Protocol

from .models import Requirement, ViewIntent
from .registry import Registry


class RequirementParser(Protocol):
    #: what the audit log records as « AI model » for every action taken on this parser's reading
    name: str

    def parse(self, prompt: str) -> Requirement: ...


class ProviderNotWired(RuntimeError):
    pass


# ── the governed vocabulary handed to a model, and the net under its answer ─────────────────────────────────

def vocabulary_card(registry: Registry) -> dict[str, Any]:
    """The registry's PUBLIC vocabulary, as a model is allowed to see it: what things are called and what
    they mean, never a credential and never a value from the data. This is the whole of what a model learns
    about the governed world; everything it returns is checked back against it."""
    lexicon = registry.lexicon
    return {
        "metrics": [
            {"id": m.id, "name": m.name, "synonyms": list(m.synonyms),
             "unit": m.unit, "description": " ".join((m.documentation or "").split()),
             "dimensions": list(m.dimensions), "additive": m.additive}
            for m in registry.metrics.values()
        ],
        "templates": [
            {"id": t.id, "name": t.template.name, "aliases": list(t.template.aliases),
             "description": t.template.description,
             "slots": {slot: {"purpose": body.purpose, "accepts": list(body.accepts)}
                       for slot, body in t.slots.items()}}
            for t in registry.templates.values()
        ],
        "intents": {key: body.get("phrases", []) for key, body in lexicon.get("intents", {}).items()},
        "dimensions": {column: phrases for column, phrases in lexicon.get("dimensions", {}).items()},
        "time_grains": {grain: phrases for grain, phrases in lexicon.get("time_grains", {}).items()},
        "chart_types": sorted(kind for kind, v in registry.visualizations.items() if v.status == "available"),
        "brands": sorted(registry.tokens.brands),
    }


def card_sha256(card: dict[str, Any]) -> str:
    """The card's fingerprint, written into every turn's audit record: which vocabulary a model was shown."""
    return hashlib.sha256(json.dumps(card, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


#: the subject a requirement carries when its request named none. It is never made into a project
#: (Copilot.plan_new asks instead): the re-audit saw two French requests land on one « untitled » project.
NO_SUBJECT = "Untitled"


def coerce_requirement(data: dict[str, Any], prompt: str, registry: Registry, *, parser: str) -> Requirement:
    """A model's JSON, read back into a governed `Requirement`. Every id is checked against the registry;
    anything it does not know is dropped and reported in `unresolved`, so the reading can be freer than the
    deterministic planner's without ever being able to INVENT a governed thing."""
    unresolved: list[str] = [str(u) for u in _as_list(data.get("unresolved"))]
    assumptions: list[str] = [str(a) for a in _as_list(data.get("assumptions"))]

    known_dimensions = set(registry.lexicon.get("dimensions", {}))
    known_intents = set(registry.lexicon.get("intents", {}))
    known_grains = set(registry.lexicon.get("time_grains", {}))

    subject = str(data.get("subject") or NO_SUBJECT).strip() or NO_SUBJECT

    template: Optional[str] = None
    named_template = data.get("template")
    if named_template:
        if str(named_template) in registry.templates:
            template = str(named_template)
        else:
            unresolved.append(f"template « {named_template} » is not a registered template")

    metrics: list[str] = []
    for metric in _as_list(data.get("metrics")):
        metric = str(metric)
        if metric in registry.metrics:
            if metric not in metrics:
                metrics.append(metric)
        else:
            unresolved.append(f"metric « {metric} » is not a registered metric")
    if not metrics:
        unresolved.append("no registered metric is named in the request")

    filters: list[str] = []
    for column in _as_list(data.get("filters")):
        column = str(column)
        if column in known_dimensions:
            if column not in filters:
                filters.append(column)
        else:
            unresolved.append(f"filter « {column} » is not a known dimension")

    views: list[ViewIntent] = []
    for raw in _as_list(data.get("views")):
        if not isinstance(raw, dict):
            continue
        intent = str(raw.get("intent") or "").strip()
        phrase = str(raw.get("phrase") or intent).strip()
        if intent not in known_intents:
            unresolved.append(f"« {phrase or intent} » is not a view the engine knows")
            continue
        metric = raw.get("metric")
        metric = str(metric) if metric and str(metric) in registry.metrics else None
        if raw.get("metric") and metric is None:
            unresolved.append(f"metric « {raw.get('metric')} » of view « {phrase} » is not registered")
        dimension = raw.get("dimension")
        dimension = str(dimension) if dimension and str(dimension) in known_dimensions else None
        if raw.get("dimension") and dimension is None:
            unresolved.append(f"dimension « {raw.get('dimension')} » of view « {phrase} » is not a known dimension")
        grain = raw.get("time_grain")
        grain = str(grain) if grain and str(grain) in known_grains else None
        if raw.get("time_grain") and grain is None:
            unresolved.append(f"time grain « {raw.get('time_grain')} » of view « {phrase} » is not a known grain")
        prefer = raw.get("prefer")
        prefer = str(prefer) if prefer else registry.lexicon.get("intents", {}).get(intent, {}).get("prefers")
        views.append(ViewIntent(intent=intent, phrase=phrase or intent, metric=metric,
                                dimension=dimension, time_grain=grain, prefer=prefer))

    brand: Optional[str] = None
    named_brand = data.get("brand")
    if named_brand:
        if str(named_brand) in registry.tokens.brands:
            brand = str(named_brand)
        else:
            unresolved.append(f"brand « {named_brand} » is not a brand of the design tokens")

    # keep the order stable and each complaint once
    unresolved = list(dict.fromkeys(unresolved))
    return Requirement(prompt=prompt, subject=subject, template=template, metrics=metrics, views=views,
                       filters=filters, unresolved=unresolved, assumptions=assumptions, brand=brand,
                       parser=parser)


# ── what the model is told ──────────────────────────────────────────────────────────────────────────────────

PLAN_SYSTEM = """\
You are the copilot of a governed business-intelligence dashboard. You read a person's request (in French or \
English) and return ONLY a JSON object, the plan. You invent nothing: you use only the ids of the governed \
vocabulary below, and only the operations listed here. The engine checks and executes your plan; anything \
outside it is refused as a whole.

The plan: {"ops": [...], "questions": [string], "not_done": [string], "answer": string or null}

Operations (each op is an object with exactly these keys; a key in [] may be omitted):
  {"op": "create_dashboard", "requirement": {"subject", "template", "metrics", "views", "filters", "brand", \
"unresolved"}}  — only when the user message has "dashboard": null. views are {intent, phrase, metric, \
dimension, time_grain, prefer}. subject is a short noun phrase of what the dashboard is about, or null when the \
request does not say.
  {"op": "add", "metric", ["purpose"], ["slot"], ["chart_type"], ["dimension"], ["grain"]}  — a chart on a free slot
  {"op": "replace", "slot", ["metric"], ["chart_type"], ["dimension"], ["grain"]}
  {"op": "change_metric", "slot", "metric"}
  {"op": "change_dimension", "slot", "dimension"}
  {"op": "change_chart_type", "slot", ["chart_type"], ["number_format": "compact" | "default"]}
  {"op": "change_grain", "slot", "grain"}            — grain is P1D, P1W or P1M
  {"op": "top_n", "slot", "n"}
  {"op": "sort", "slot", "order": "asc" | "desc"}
  {"op": "set_time_range", "time_range"}             — e.g. "Last week", "Last 30 days"
  {"op": "remove", "slot", ["mode": "hide" | "drop"]}
  {"op": "rename", "slot", "title"}
  {"op": "move", "slot", ["direction": "up" | "down" | "left" | "right"], ["resize": "wider" | "narrower" | \
"taller" | "shorter"]}
  {"op": "regenerate", "scope": "chart" | "section" | "dashboard", ["slot"], ["section"], ["grain"]}
  {"op": "explain", ["metric"], ["slot"]}            — a question about a metric or a chart; put the answer in "answer"

A slot is a slot id of the current dashboard (or a free slot for "add"). Metrics, dimensions, grains and \
chart types are ids of the vocabulary.

When the request names something the vocabulary does not hold (a metric, a dimension, a grain, a chart), do \
NOT pick a near id: write a question naming the word the person used and the governed id that comes closest \
(« Churn is not a governed metric: use Degraded Rate? »). When you do only part of the request, list the rest \
in "not_done". Never write SQL. Return the JSON object and nothing else — no prose, no code fence.

GOVERNED VOCABULARY:
"""


def plan_messages(card: dict[str, Any], request: str, spec_view: Optional[dict[str, Any]],
                  conversation: list[dict[str, Any]]) -> tuple[str, str]:
    """(system, user): everything a model is sent, and nothing else. The conversation is reduced to who said
    what, in words — a turn's attachments, specifications or previews do not travel."""
    said = []
    for turn in conversation or []:
        if not isinstance(turn, dict):
            continue
        role = "assistant" if str(turn.get("role") or turn.get("who") or "") in ("assistant", "studio", "copilot") \
            else "user"
        text = turn.get("content") if isinstance(turn.get("content"), str) else turn.get("text")
        if isinstance(text, str) and text.strip():
            said.append({"role": role, "content": text.strip()[:2000]})
    system = PLAN_SYSTEM + json.dumps(card, ensure_ascii=False)
    user = json.dumps({"dashboard": spec_view, "conversation": said[-12:], "request": request},
                      ensure_ascii=False)
    return system, user


def _extract_json(text: str) -> dict[str, Any]:
    """The model is asked for a bare JSON object; be forgiving if it wraps it in a fence or a sentence, and
    clear about the one failure that is the model's and not ours."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1] if "```" in text[3:] else text.strip("`")
        if text.lstrip().startswith("json"):
            text = text.lstrip()[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ProviderNotWired("the model did not return a JSON object")
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ProviderNotWired(f"the model's answer is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProviderNotWired("the model returned JSON that is not an object")
    return parsed


# ── the providers ───────────────────────────────────────────────────────────────────────────────────────────

class _ModelPlanner:
    """What every provider shares: the card and the request go out, a JSON plan comes back. A provider
    supplies `_client` and `_complete`; the governance is not here at all, it is the copilot's net.

    A planner is also the pipeline's `RequirementParser` (`parse`), so a generation started from the command
    line reads its request with the same model as the Studio's « New dashboard »."""
    provider = ""
    mode = "model"
    sdk = ""
    default_model = ""

    def __init__(self, registry: Optional[Registry] = None, *, model: str = "", api_key: str = "",
                 base_url: str = "", client: Any = None, timeout: float = 30.0) -> None:
        self.registry = registry
        self.model = model or self.default_model
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self._given_client = client

    @property
    def model_id(self) -> str:
        return self.model

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model_id}"

    def _import(self) -> Any:
        try:
            return __import__(self.sdk)
        except ImportError as exc:
            raise ProviderNotWired(
                f"AIBI_LLM_PROVIDER={self.provider} needs the {self.sdk} SDK: `pip install {self.sdk}`."
            ) from exc

    def _client(self) -> Any:  # pragma: no cover — each provider builds its own
        raise NotImplementedError

    def _complete(self, system: str, user: str) -> str:  # pragma: no cover — each provider calls its own
        raise NotImplementedError

    def complete_plan(self, request: str, *, card: dict[str, Any], spec_view: Optional[dict[str, Any]],
                      conversation: list[dict[str, Any]]) -> dict[str, Any]:
        system, user = plan_messages(card, request, spec_view, conversation)
        return _extract_json(self._complete(system, user))

    def parse(self, prompt: str) -> Requirement:
        if self.registry is None:
            raise ProviderNotWired("this planner was built without the registry it reads requests against")
        data = self.complete_plan(prompt, card=vocabulary_card(self.registry), spec_view=None, conversation=[])
        create = next((op for op in _as_list(data.get("ops"))
                       if isinstance(op, dict) and op.get("op") == "create_dashboard"), None)
        raw = (create or {}).get("requirement") or {}
        raw = dict(raw) if isinstance(raw, dict) else {}
        raw["unresolved"] = [*_as_list(raw.get("unresolved")), *_as_list(data.get("questions"))]
        return coerce_requirement(raw, prompt, self.registry, parser=self.name)


class ClaudePlanner(_ModelPlanner):
    """Anthropic's Claude. The key is AIBI_LLM_API_KEY or, failing that, ANTHROPIC_API_KEY."""
    provider = "claude"
    sdk = "anthropic"
    default_model = "claude-opus-5-5"

    def _client(self) -> Any:
        if self._given_client is not None:
            return self._given_client
        anthropic = self._import()
        key = self.api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise ProviderNotWired("AIBI_LLM_PROVIDER=claude needs a key: set AIBI_LLM_API_KEY or ANTHROPIC_API_KEY.")
        kwargs: dict[str, Any] = {"api_key": key, "timeout": self.timeout}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        return anthropic.Anthropic(**kwargs)

    def _complete(self, system: str, user: str) -> str:
        message = self._client().messages.create(
            model=self.model, max_tokens=2048, system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(getattr(block, "text", "") for block in message.content
                       if getattr(block, "type", "text") == "text")


class OpenAIPlanner(_ModelPlanner):
    """OpenAI. The key is AIBI_LLM_API_KEY or OPENAI_API_KEY; the model must be named, since this kit chooses
    none for anyone."""
    provider = "openai"
    sdk = "openai"
    #: OpenAI's JSON mode; a compatible server may not have it, so the subclass below does not ask for it
    json_mode = True

    def _client(self) -> Any:
        if self._given_client is not None:
            return self._given_client
        openai = self._import()
        key = self.api_key or os.environ.get("OPENAI_API_KEY", "")
        if not key:
            raise ProviderNotWired("AIBI_LLM_PROVIDER=openai needs a key: set AIBI_LLM_API_KEY or OPENAI_API_KEY.")
        kwargs: dict[str, Any] = {"api_key": key, "timeout": self.timeout}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        return openai.OpenAI(**kwargs)

    def _complete(self, system: str, user: str) -> str:
        kwargs: dict[str, Any] = {
            "model": self.model, "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        completion = self._client().chat.completions.create(**kwargs)
        return completion.choices[0].message.content or ""


class OpenAICompatiblePlanner(OpenAIPlanner):
    """Any server that speaks OpenAI's chat API, at AIBI_LLM_BASE_URL — the on-site choice. A local server
    usually wants no key, so none is required; the plan is read without JSON mode, which not every server has."""
    provider = "openai_compatible"
    json_mode = False

    def _client(self) -> Any:
        if self._given_client is not None:
            return self._given_client
        if not self.base_url:
            raise ProviderNotWired("AIBI_LLM_PROVIDER=openai_compatible needs AIBI_LLM_BASE_URL.")
        openai = self._import()
        return openai.OpenAI(api_key=self.api_key or "not-needed", base_url=self.base_url, timeout=self.timeout)


class AzurePlanner(OpenAIPlanner):
    """Azure OpenAI: a resource (AIBI_AZURE_ENDPOINT), a deployment of a model on it (AIBI_AZURE_DEPLOYMENT,
    which is what a request names as its model) and the API version (AIBI_AZURE_API_VERSION)."""
    provider = "azure"

    def __init__(self, registry: Optional[Registry] = None, *, endpoint: str = "", deployment: str = "",
                 api_version: str = "", **kwargs: Any) -> None:
        super().__init__(registry, **kwargs)
        self.endpoint = endpoint
        self.deployment = deployment or self.model
        self.api_version = api_version or "2024-10-21"
        self.model = self.deployment

    def _client(self) -> Any:
        if self._given_client is not None:
            return self._given_client
        if not self.endpoint:
            raise ProviderNotWired("AIBI_LLM_PROVIDER=azure needs AIBI_AZURE_ENDPOINT.")
        openai = self._import()
        key = self.api_key or os.environ.get("AZURE_OPENAI_API_KEY", "")
        if not key:
            raise ProviderNotWired("AIBI_LLM_PROVIDER=azure needs a key: set AIBI_LLM_API_KEY or AZURE_OPENAI_API_KEY.")
        return openai.AzureOpenAI(api_key=key, azure_endpoint=self.endpoint, api_version=self.api_version,
                                  timeout=self.timeout)


# the names this file had before the plan, kept for whoever imports them
ClaudeParser = ClaudePlanner
OpenAIParser = OpenAIPlanner
_ModelParser = _ModelPlanner

_ALIASES = {"claude": "claude", "anthropic": "claude", "openai": "openai", "azure": "azure",
            "azure_openai": "azure", "openai_compatible": "openai_compatible", "openai-compatible": "openai_compatible",
            "compatible": "openai_compatible", "local": "openai_compatible"}
_CLASSES: dict[str, type[_ModelPlanner]] = {"claude": ClaudePlanner, "openai": OpenAIPlanner,
                                           "azure": AzurePlanner, "openai_compatible": OpenAICompatiblePlanner}


def _build(provider: str, registry: Optional[Registry], *, model: str, api_key: str, base_url: str,
           azure_endpoint: str, azure_deployment: str, azure_api_version: str, client: Any = None) -> Any:
    provider = (provider or "none").strip().lower()
    if provider in ("", "none", "deterministic", "limited"):
        from .planner import LimitedPlanner

        return LimitedPlanner(registry)
    canonical = _ALIASES.get(provider)
    if canonical is None:
        raise ProviderNotWired(
            f"AIBI_LLM_PROVIDER={provider}: unknown provider. Use `none` (the deterministic reader), `claude`, "
            "`openai`, `azure` or `openai_compatible`."
        )
    if canonical == "azure":
        if not (azure_deployment or model):
            raise ProviderNotWired("AIBI_LLM_PROVIDER=azure needs a deployment: set AIBI_AZURE_DEPLOYMENT.")
        return AzurePlanner(registry, model=model, api_key=api_key, endpoint=azure_endpoint,
                            deployment=azure_deployment, api_version=azure_api_version, client=client)
    if canonical == "openai_compatible" and not base_url:
        raise ProviderNotWired("AIBI_LLM_PROVIDER=openai_compatible needs AIBI_LLM_BASE_URL.")
    chosen = model or _CLASSES[canonical].default_model
    if not chosen:
        raise ProviderNotWired(f"AIBI_LLM_PROVIDER={provider} needs a model: set AIBI_LLM_MODEL.")
    return _CLASSES[canonical](registry, model=chosen, api_key=api_key, base_url=base_url, client=client)


def get_planner(settings: Any, registry: Optional[Registry] = None, *, client: Any = None) -> Any:
    """The copilot's planner, as the settings choose it: a model planner, or — for `none` — the deterministic
    reader (aibi/planner.py's LimitedPlanner). A provider named with a setting missing is refused here, when
    the service starts, rather than at the first request."""
    return _build(getattr(settings, "llm_provider", "none"), registry,
                  model=getattr(settings, "llm_model", ""), api_key=getattr(settings, "llm_api_key", ""),
                  base_url=getattr(settings, "llm_base_url", ""),
                  azure_endpoint=getattr(settings, "azure_endpoint", ""),
                  azure_deployment=getattr(settings, "azure_deployment", ""),
                  azure_api_version=getattr(settings, "azure_api_version", ""), client=client)


def get_parser(provider: str, registry: Registry, *, model: str = "", api_key: str = "", base_url: str = "",
               azure_endpoint: Optional[str] = None, azure_deployment: Optional[str] = None,
               azure_api_version: Optional[str] = None) -> RequirementParser:
    """The pipeline's requirement parser: the same choice as `get_planner`, for a whole-dashboard request.
    For `none` it is the deterministic planner itself."""
    built = _build(provider, registry, model=model, api_key=api_key, base_url=base_url,
                   azure_endpoint=os.environ.get("AIBI_AZURE_ENDPOINT", "") if azure_endpoint is None else azure_endpoint,
                   azure_deployment=(os.environ.get("AIBI_AZURE_DEPLOYMENT", "") if azure_deployment is None
                                     else azure_deployment),
                   azure_api_version=(os.environ.get("AIBI_AZURE_API_VERSION", "") if azure_api_version is None
                                      else azure_api_version))
    if getattr(built, "mode", "") == "limited":
        from .planner import DeterministicParser

        return DeterministicParser(registry)
    return built
