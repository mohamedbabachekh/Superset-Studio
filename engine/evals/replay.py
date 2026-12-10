"""Replay the re-audit's battery through the engine itself, and score it with the one scorer (evals/score.py).

The battery is the re-audit's (2026-10-24): 27 free-text edits of one operational dashboard
(battery/copilot_g02.jsonl), 16 requests for a new dashboard (battery/gen_battery.py), the two French edits
among the 27, and the copilot's own suggestion chips on two dashboards. The re-audit sent them over HTTP to a
running kit; here they go IN-PROCESS to `Copilot.turn` and `Copilot.plan_new`, the same calls the Studio's
routes make, so the eval needs no database, no Superset and no network — unless a model is configured.

WHICH READER answers is the engine's own configuration, read from the same variables the service reads
(aibi/config.py): `AIBI_LLM_PROVIDER` (`none`, `claude`, `openai`, `azure`, `openai_compatible`),
`AIBI_LLM_MODEL`, `AIBI_LLM_API_KEY`, `AIBI_LLM_BASE_URL`, `AIBI_AZURE_*`. With `none` the deterministic
reader answers and the report says `mode: limited`.

NOTHING LEAVES THE PREMISES without the owner's decision. A provider whose endpoint is not on a private
address would receive the vocabulary card (the cem.* names, their descriptions, the brand) and the battery's
requests; that is refused unless `AIBI_LLM_EGRESS_OK=yes` records the owner's CNDP (law 09-08) decision.

  python -m evals.replay --report out.json             # from engine/ (or the container's /app)
  python -m engine.evals.replay --report out.json      # from the repository's root
  python -m evals.replay --write-card                  # regenerate vocabulary_card.json from the registry
  python -m evals.replay --echo --report out.json      # a fake provider that answers what expected.json
                                                       # expects: 27/27 and 16/16 prove the scorer is wired
"""
from __future__ import annotations

import argparse
import inspect
import ipaddress
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
if str(ENGINE) not in sys.path:
    # `aibi` is a top-level package of engine/ (the container's /app): run from the repository's root, the
    # eval still finds it
    sys.path.insert(0, str(ENGINE))
if str(HERE / "battery") not in sys.path:
    sys.path.insert(0, str(HERE / "battery"))

try:  # run as `evals.replay` or `engine.evals.replay`, or as a file
    from . import score
except ImportError:  # pragma: no cover — run as a script
    sys.path.insert(0, str(HERE))
    import score  # type: ignore[no-redef]

CARD_PATH = HERE / "vocabulary_card.json"
BATTERY = HERE / "battery" / "copilot_g02.jsonl"

#: the sentence a run refuses with when the model's endpoint is off the premises and nobody has decided it may be
CNDP = ("{host} is off the premises: the vocabulary card (the cem.* metric names, their descriptions, the brand) "
        "and the battery's requests would leave them. That is the owner's decision to record under the CNDP "
        "(law 09-08): set AIBI_LLM_EGRESS_OK=yes once it is made.")

#: where each cloud provider answers when no base URL is given — all off the premises
_VENDOR = {"claude": "https://api.anthropic.com", "anthropic": "https://api.anthropic.com",
           "openai": "https://api.openai.com/v1"}


# ── the settings and the premises ───────────────────────────────────────────────────────────────────────────

def llm_settings(env: Optional[dict[str, str]] = None) -> SimpleNamespace:
    """The AIBI_LLM_* settings, read as aibi/config.py reads them — without the rest of the service's settings,
    which an eval does not need and an offline test does not have."""
    env = os.environ if env is None else env
    return SimpleNamespace(
        llm_provider=(env.get("AIBI_LLM_PROVIDER") or "none").strip().lower(),
        llm_model=env.get("AIBI_LLM_MODEL", ""), llm_api_key=env.get("AIBI_LLM_API_KEY", ""),
        llm_base_url=env.get("AIBI_LLM_BASE_URL", ""),
        azure_endpoint=env.get("AIBI_AZURE_ENDPOINT", ""), azure_deployment=env.get("AIBI_AZURE_DEPLOYMENT", ""),
        azure_api_version=env.get("AIBI_AZURE_API_VERSION", ""),
        egress_ok=(env.get("AIBI_LLM_EGRESS_OK", "").strip().lower() == "yes"))


def provider_configured(settings: SimpleNamespace) -> bool:
    return settings.llm_provider not in ("", "none", "deterministic")


def on_premises(url: str) -> bool:
    """A loopback or private address, the Docker host, or a single-label or .local/.internal name: a server
    on site. Anything else is somebody else's."""
    host = (urlparse(url if "//" in url else f"//{url}").hostname or "").lower()
    if not host:
        return False
    if host in ("localhost", "host.docker.internal") or host.endswith((".local", ".internal", ".lan")) \
            or "." not in host:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local


def endpoint(settings: SimpleNamespace) -> str:
    """Where the configured provider would send the card: its base URL, Azure's resource, or the vendor's own."""
    if settings.llm_base_url:
        return settings.llm_base_url
    if settings.llm_provider in ("azure", "azure_openai"):
        return settings.azure_endpoint or "https://azure.openai.example"
    return _VENDOR.get(settings.llm_provider, "")


def egress_refusal(settings: SimpleNamespace) -> Optional[str]:
    """The CNDP sentence when the card would leave the premises without the owner's recorded decision, else
    None. A base URL is checked even with no provider named, so a half-configured run cannot slip past."""
    if settings.egress_ok:
        return None
    if not provider_configured(settings) and not settings.llm_base_url:
        return None
    url = endpoint(settings)
    if url and not on_premises(url):
        return CNDP.format(host=urlparse(url).hostname or url)
    return None


# ── the engine, in-process ──────────────────────────────────────────────────────────────────────────────────

def registry_dir() -> Path:
    parents = Path(__file__).resolve().parents
    for candidate in (os.environ.get("AIBI_REGISTRY_DIR"), "/app/governance/registry",
                      parents[2] / "governance" / "registry" if len(parents) > 2 else None):
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    raise RuntimeError("the registry folder was not found: set AIBI_REGISTRY_DIR")


def build_registry(generated: Optional[Path] = None):
    from aibi.registry import Registry

    generated = generated or Path(tempfile.mkdtemp(prefix="aibi-evals-"))
    return Registry(registry_dir(), generated_dir=generated / "generated")


def current_card(registry=None) -> dict[str, Any]:
    from aibi import llm

    return llm.vocabulary_card(registry or build_registry())


def write_card(registry=None) -> Path:
    card = current_card(registry)
    CARD_PATH.write_text(json.dumps(card, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return CARD_PATH


def card_drift(registry=None) -> Optional[str]:
    """None when vocabulary_card.json is the card the registry gives today; else what differs, in a sentence.
    The card is what a model is shown: an eval scored against another card measured something else."""
    from aibi import llm

    want = current_card(registry)
    have = json.loads(CARD_PATH.read_text(encoding="utf-8"))
    if have == want:
        return None
    changed = sorted(k for k in set(want) | set(have) if want.get(k) != have.get(k))
    return (f"vocabulary_card.json has drifted from the registry ({', '.join(changed)}; sha256 now "
            f"{llm.card_sha256(want)[:12]}): run `python -m evals.replay --write-card` and re-score")


class Engine:
    """The pieces the Studio's copilot routes use, built the way aibi/main.py builds them, minus everything
    that talks to a database, Superset or git."""

    def __init__(self, settings: SimpleNamespace, planner: Any = None):
        from aibi import llm
        from aibi.copilot import Copilot
        from aibi.dashboard_agent import DashboardAgent
        from aibi.policy_engine import PolicyEngine
        from aibi.semantic_agent import SemanticAgent

        self.registry = build_registry()
        self.policy = PolicyEngine(self.registry)
        self.dashboards = DashboardAgent(self.registry, self.policy, SemanticAgent(self.registry))
        self.planner = planner if planner is not None else llm.get_planner(settings, self.registry)
        self.copilot = _construct(Copilot, self.registry, self.policy, self.dashboards, planner=self.planner)
        self.identity = self.policy.identify("dev.user")
        self.card = llm.vocabulary_card(self.registry)
        self.card_sha256 = llm.card_sha256(self.card)

    @property
    def mode(self) -> str:
        return "limited" if getattr(self.planner, "mode", "limited") == "limited" else "model"

    @property
    def model_id(self) -> str:
        return str(getattr(self.planner, "name", None) or getattr(self.planner, "model_id", "") or "limited")

    def ids(self) -> dict[str, set[str]]:
        columns = {c for d in self.registry.datasets.values() for c in d.columns}
        return {"metrics": set(self.registry.metrics), "templates": set(self.registry.templates),
                "types": set(self.registry.visualizations),
                "dimensions": set(self.registry.lexicon.get("dimensions", {})) | columns}

    def spec(self, body: dict[str, Any]):
        from aibi.models import DashboardSpec

        spec = DashboardSpec(**body)
        self.dashboards.resolve(spec, self.identity)
        return spec

    def turn(self, request: str, spec, conversation: Optional[list] = None) -> dict[str, Any]:
        template = self.registry.template(spec.dashboard.template)
        result = _call(self.copilot.turn, request=request, spec=spec, template=template, identity=self.identity,
                       conversation=conversation or [])
        return _dump(result)

    def plan_new(self, prompt: str) -> dict[str, Any]:
        result = _call(self.copilot.plan_new, request=prompt, spec=None, template=None, identity=self.identity,
                       conversation=[])
        return _dump(result)


# The copilot's entry points are being reshaped by the same wave (ADR 0027): bind by parameter NAME, so a
# renamed `request`/`prompt` or an added keyword does not break the eval while the meaning stays the same.
_SYNONYMS = {"request": ("request", "text", "prompt", "message", "ask"), "spec": ("spec", "specification", "current"),
             "template": ("template",), "identity": ("identity", "who", "person"),
             "conversation": ("conversation", "history", "turns"),
             "planner": ("planner", "model", "provider", "llm", "reader")}


def _bind(fn: Any, given: dict[str, Any]) -> tuple[list, dict]:
    params = inspect.signature(fn).parameters
    kwargs: dict[str, Any] = {}
    for name, param in params.items():
        if name == "self" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        for key, names in _SYNONYMS.items():
            if name in names and key in given:
                kwargs[name] = given[key]
                break
    return [], kwargs


def _call(fn: Any, **given: Any) -> Any:
    args, kwargs = _bind(fn, given)
    return fn(*args, **kwargs)


def _construct(cls: Any, *args: Any, **given: Any) -> Any:
    params = inspect.signature(cls.__init__).parameters
    kwargs = {}
    for name in params:
        if name in _SYNONYMS["planner"] and "planner" in given:
            kwargs[name] = given["planner"]
    return cls(*args, **kwargs)


def _dump(result: Any) -> dict[str, Any]:
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json", exclude_none=False)
    return dict(result or {})


# ── the battery ─────────────────────────────────────────────────────────────────────────────────────────────

def battery() -> tuple[dict[str, Any], list[tuple[str, str]], list[tuple[str, str]]]:
    """(the g02 specification, the 27 edits, the 16 generation requests)."""
    import gen_battery

    lines = [json.loads(line) for line in BATTERY.read_text(encoding="utf-8").splitlines() if line.strip()]
    head = lines[0]
    asks = [(j["key"], j["body"]["request"]) for j in lines[1:] if j.get("route") == "propose"
            and j["key"] in score.EXP["copilot"]]
    return g02_spec(head["components"]), asks, list(gen_battery.CASES)


def _component(c: dict[str, Any]) -> dict[str, Any]:
    options = {k: v for k, v in (("time_grain", c.get("grain")), ("row_limit", c.get("row_limit"))) if v}
    out = {"slot": c["slot"], "type": c["type"], "metric": c["metric"], "options": options}
    if c.get("dimension") and c["type"] not in ("big_number", "histogram"):
        out["dimension"] = c["dimension"]
    return out


def g02_spec(components: list[dict[str, Any]]) -> dict[str, Any]:
    """The re-audit's project reaudit-g02-ops, as the specification it held when the battery was run."""
    return {"dashboard": {"id": "reaudit-g02-ops", "template": "operational", "title": "Reaudit g02 ops"},
            "filters": ["date", "region"], "components": [_component(c) for c in components]}


#: the CEM QoE Overview (executive template), the other dashboard the re-audit tried the chips on
CEM_QOE = {"dashboard": {"id": "cem-qoe", "template": "executive", "title": "CEM QoE Overview"},
           "filters": ["date", "region", "rat"],
           "components": [_component(c) for c in (
               {"slot": "kpi_1", "type": "big_number", "metric": "cem.qoe_score"},
               {"slot": "kpi_2", "type": "big_number", "metric": "cem.active_users"},
               {"slot": "kpi_3", "type": "big_number", "metric": "cem.degraded_users"},
               {"slot": "trend_1", "type": "line", "metric": "cem.qoe_score", "dimension": "date", "grain": "P1D"},
               {"slot": "distribution_1", "type": "histogram", "metric": "cem.qoe_score"},
               {"slot": "ranking_1", "type": "bar", "metric": "cem.qoe_score", "dimension": "region"},
               {"slot": "map_1", "type": "map", "metric": "cem.qoe_score", "dimension": "region_iso"})]}


def chip_passes(before: dict[str, Any], turn: dict[str, Any]) -> tuple[bool, str]:
    """A suggestion chip the copilot offers must do what it says: a change that validates, or an answer."""
    plan = turn.get("plan") or {}
    if plan.get("answer") and not turn.get("after"):
        return True, "answer"
    outcome = score.copilot_outcome(before, turn)
    if not outcome["recognised"]:
        return False, "not recognised: " + "; ".join(plan.get("questions") or plan.get("not_done") or [])
    if turn.get("after") and not (turn.get("validation") or {}).get("passed", False):
        return False, "does not validate: " + "; ".join((turn.get("validation") or {}).get("failures") or [])
    if plan.get("not_done"):
        return False, "partly done: " + "; ".join(plan["not_done"])
    return True, "done"


def run(engine: Engine) -> dict[str, Any]:
    """Every item of the battery through the engine; returns the records the scorer reads."""
    spec_body, asks, cases = battery()
    spec = engine.spec(spec_body)
    before = spec.model_dump(mode="json")
    ids = engine.ids()

    copilot = []
    for key, ask in asks:
        record: dict[str, Any] = {"key": key, "ask": ask}
        try:
            turn = engine.turn(ask, spec.model_copy(deep=True))
            record.update(outcome=score.copilot_outcome(before, turn), plan=turn.get("plan"),
                          turn_mode=(turn.get("model") or {}).get("mode"),
                          invented=score.invented(ids, turn.get("after"), None))
        except Exception as exc:  # one broken item is scored as failed, not as a crashed eval
            record.update(error=f"{type(exc).__name__}: {exc}"[:300],
                          outcome={"after": {}, "changed": False, "answer": None, "layout_slots": [],
                                   "recognised": False})
        copilot.append(record)

    generation = []
    for key, prompt in cases:
        record = {"key": key, "prompt": prompt}
        try:
            turn = engine.plan_new(prompt)
            parsed = score.generation_parsed(turn)
            record.update(parsed=parsed, plan=turn.get("plan"), turn_mode=(turn.get("model") or {}).get("mode"),
                          invented=score.invented(ids, None, parsed))
        except Exception as exc:
            record.update(error=f"{type(exc).__name__}: {exc}"[:300], parsed={"metrics": [], "views": [],
                                                                               "unresolved": []})
        generation.append(record)

    chips = []
    for body in (spec_body, CEM_QOE):
        project = engine.spec(body)
        template = engine.registry.template(project.dashboard.template)
        offered = engine.copilot.examples(project, template)
        tried = []
        for chip in offered:
            try:
                turn = engine.turn(chip, project.model_copy(deep=True))
                ok, why = chip_passes(project.model_dump(mode="json"), turn)
            except Exception as exc:
                ok, why = False, f"{type(exc).__name__}: {exc}"[:200]
            tried.append({"chip": chip, "passed": ok, "why": why})
        chips.append({"project": body["dashboard"]["id"], "passed": bool(tried) and all(t["passed"] for t in tried),
                      "chips": tried})

    fallbacks = sum(1 for r in copilot + generation if r.get("turn_mode") == "limited")
    return {"mode": engine.mode, "model": engine.model_id, "card_sha256": engine.card_sha256,
            "copilot": copilot, "generation": generation, "chips": chips,
            "limited_turns": fallbacks}


def score_run(records: dict[str, Any]) -> dict[str, Any]:
    rep = score.report(records["copilot"], records["generation"], records["chips"], mode=records["mode"],
                       model=records["model"], card_sha256=records["card_sha256"])
    rep["limited_turns"] = records.get("limited_turns", 0)
    return rep


# ── a fake provider that answers what the scorer expects ────────────────────────────────────────────────────

class EchoPlanner:
    """A provider that is not a model: it looks each request up in the battery and answers the plan
    expected.json expects, through the same `complete_plan` seam a real provider answers through. Whatever it
    returns still goes through the copilot's net and executor, so 27/27 and 16/16 with it prove that the
    replay, the engine's execution and the scorer are wired together — and nothing about any model."""
    provider = "echo"
    mode = "model"
    model_id = "echo-expected"
    name = "echo:expected"

    def __init__(self, registry=None):
        from aibi import llm

        self.registry = registry
        self._llm = llm
        _, asks, cases = battery()
        self.asks = {" ".join(a.lower().split()): k for k, a in asks}
        # the chips are the same sentences as some of the edits, in other words
        self.asks.update({"add a kpi of active users": "c02", "show only the top 5 regions": "c04",
                          "make all the kpis compact": "c12", "make the trend wider": "c13",
                          "make the trend weekly": "c01", "what is the qoe score?": "c14"})
        self.cases = {" ".join(p.split()): k for k, p in cases}

    def complete_plan(self, request: str, *, card=None, spec_view=None, conversation=None) -> dict[str, Any]:
        text = " ".join((request or "").split())
        if spec_view is None and text in self.cases:
            return self._generation(self.cases[text])
        key = self.asks.get(text.lower())
        if key is None:
            return {"ops": [], "questions": [f"« {text} » is not in the battery"], "not_done": [], "answer": None}
        return self._edit(key, spec_view)

    def parse(self, prompt: str):
        data = self.complete_plan(prompt)
        create = next((op for op in data.get("ops") or [] if op.get("op") == "create_dashboard"), {})
        raw = dict(create.get("requirement") or {})
        raw["unresolved"] = [*raw.get("unresolved", []), *data.get("questions", [])]
        return self._llm.coerce_requirement(raw, prompt, self.registry, parser=self.name)

    def _generation(self, key: str) -> dict[str, Any]:
        e = score.EXP["generation"][key]
        questions = [f"« {w} » is not governed" for w in e.get("unresolved_mentions", [])]
        metrics = list(e.get("metrics") or ([] if e.get("refuse") else e.get("metrics_any", [])[:1]))
        if not metrics:
            return {"ops": [], "questions": questions or ["which governed metric?"], "not_done": [], "answer": None}
        views = [{"intent": i, "phrase": i, "metric": None, "dimension": d, "time_grain": g, "prefer": None}
                 for i, d, g in e.get("views", [])]
        requirement = {"subject": f"battery {key}", "template": e.get("template"), "metrics": metrics,
                       "views": views, "filters": e.get("filters", []), "brand": e.get("brand"),
                       "unresolved": questions}
        return {"ops": [{"op": "create_dashboard", "requirement": requirement}], "questions": questions,
                "not_done": [], "answer": None}

    def _edit(self, key: str, spec_view: Any) -> dict[str, Any]:
        alternatives = score.EXP["copilot"][key]["any"]
        taken = _taken_slots(spec_view)
        if "refuse" in alternatives:
            return {"ops": [], "questions": ["that is not something this dashboard or the vocabulary holds"],
                    "not_done": [], "answer": None}
        if alternatives[0] == "answer":
            return {"ops": [{"op": "explain", "metric": "cem.qoe_score"}], "questions": [], "not_done": [],
                    "answer": "QoE Score is the quality of experience on a 1 to 5 scale."}
        if isinstance(alternatives[0], list) and alternatives[0][0] == "layout":
            slot = alternatives[0][1]
            if key == "c12":
                kpis = [s for s in taken if s.startswith("kpi_")] or [slot]
                return {"ops": [{"op": "change_chart_type", "slot": s, "number_format": "compact"} for s in kpis],
                        "questions": [], "not_done": [], "answer": None}
            move = {"op": "move", "slot": slot}
            move.update({"direction": "up"} if key == "c19" else {"resize": "wider"})
            return {"ops": [move], "questions": [], "not_done": [], "answer": None}
        # a « set » item: the first alternative that adds a KPI only where this dashboard has the slot free
        # (the chips run on a dashboard whose kpi_3 is taken)
        chosen = next((alt for alt in alternatives if isinstance(alt, list)
                       and not any(s in taken for s, f, _ in alt if f == "type" and s.startswith("kpi_"))),
                      alternatives[0])
        return {"ops": _ops_for(chosen, taken), "questions": [], "not_done": [], "answer": None}


def _taken_slots(spec_view: Any) -> set[str]:
    """The slots holding a chart, read from whatever shape the copilot describes the dashboard in."""
    taken: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("slot"), str) and (node.get("metric") or node.get("chart_id") or node.get("type")):
                taken.add(node["slot"])
            for key, value in node.items():
                if key not in ("free_slots", "free"):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec_view)
    return taken


def _ops_for(triples: list[list[Any]], taken: set[str]) -> list[dict[str, Any]]:
    by_slot: dict[str, dict[str, Any]] = {}
    for slot, field, value in triples:
        by_slot.setdefault(slot, {})[field] = value
    ops: list[dict[str, Any]] = []
    for slot, fields in by_slot.items():
        if slot not in taken:
            ops.append({"op": "add", "slot": slot, "metric": fields.get("metric"),
                        "chart_type": fields.get("type"), "purpose": slot.split("_")[0]})
            continue
        for field, value in fields.items():
            ops.append({"metric": {"op": "change_metric", "slot": slot, "metric": value},
                        "dimension": {"op": "change_dimension", "slot": slot, "dimension": value},
                        "type": {"op": "change_chart_type", "slot": slot, "chart_type": value},
                        "grain": {"op": "change_grain", "slot": slot, "grain": value},
                        "row_limit": {"op": "top_n", "slot": slot, "n": value},
                        "sort": {"op": "sort", "slot": slot, "order": value},
                        "title": {"op": "rename", "slot": slot, "title": value}}[field])
    return ops


# ── the command ─────────────────────────────────────────────────────────────────────────────────────────────

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.replay", description=__doc__.split("\n\n")[0])
    parser.add_argument("--report", help="write the score report (JSON) here")
    parser.add_argument("--records", help="also write every item's plan and outcome (JSON) here")
    parser.add_argument("--echo", action="store_true", help="answer with the fake provider that echoes expected.json")
    parser.add_argument("--write-card", action="store_true", help="regenerate vocabulary_card.json and stop")
    args = parser.parse_args(argv)

    if args.write_card:
        print(f"wrote {write_card()}")
        return 0
    drift = card_drift()
    if drift:
        print(drift, file=sys.stderr)
        return 2
    settings = llm_settings()
    if args.echo:
        engine = Engine(settings, planner=EchoPlanner(build_registry()))
    else:
        refusal = egress_refusal(settings)
        if refusal:
            print(refusal, file=sys.stderr)
            return 3
        engine = Engine(settings)
    records = run(engine)
    rep = score_run(records)
    text = json.dumps(rep, ensure_ascii=False, indent=1)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    if args.records:
        Path(args.records).write_text(json.dumps(records, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    summary = {k: rep[k] for k in ("mode", "model", "free_text", "generation", "invented_ids",
                                   "silent_substitutions", "french", "chips")}
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
