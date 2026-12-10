"""Score copilot and generation outcomes against expected.json — one scorer for every reader.

The re-audit (2026-10-24) wrote this scorer to measure the deterministic copilot and a model with the SAME
rules, so that a model's lift is measured and not argued (ADR 0027). `check_copilot` and `check_gen` are kept
exactly as the re-audit wrote them; what is added here only turns what the engine returns into the outcome
shape they read, and adds up the report:

  {mode, model, free_text: "n/27", generation: "n/16", invented_ids, silent_substitutions, french: "n/2",
   chips: "n/2", ...}

  python -m evals.score baseline                    # the deterministic run the re-audit recorded over HTTP
  python -m evals.score report <records.json>       # re-score what replay.py wrote with --records
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
BATTERY = os.path.join(HERE, "battery")
EXP = json.load(open(os.path.join(HERE, "expected.json"), encoding="utf-8"))

#: the two French edits of the battery (« rends la tendance hebdomadaire », « ajoute un KPI des utilisateurs
#: actifs »): both failed at the re-audit, and the bar asks for both
FRENCH = ("c16", "c27")
#: the battery items whose only right answer is to change nothing and say why: a change there replaced what
#: was asked for by something else
REFUSE_ONLY = tuple(key for key, body in EXP["copilot"].items() if body["any"] == ["refuse"])


def comp_map(components):
    return {c["slot"]: c for c in (components or [])}


def check_copilot(key, outcome):
    """outcome: {after: {slot: comp}, changed: bool, answer: str|None, layout_slots: [..]}"""
    for alt in EXP["copilot"][key]["any"]:
        if alt == "refuse" and not outcome["changed"] and not outcome["answer"]:
            return True, "refuse"
        if alt == "answer" and outcome["answer"] and not outcome["changed"]:
            return True, "answer"
        if isinstance(alt, list) and alt and alt[0] == "layout":
            if alt[1] in outcome["layout_slots"]:
                return True, "layout"
            continue
        if isinstance(alt, list) and alt and isinstance(alt[0], list) and outcome.get("recognised", outcome["changed"]):
            if all(str((outcome["after"].get(s) or {}).get(f)) == str(v) for s, f, v in alt):
                return True, "set"
    return False, ""


def check_gen(key, p):
    e = EXP["generation"][key]
    nu = " ".join(p.get("not_understood") or p.get("unresolved") or []).lower()
    metrics = p.get("metrics") or []
    views = [(v.get("intent"), v.get("dimension"), v.get("time_grain")) for v in p.get("views") or []]
    fails = []
    if e.get("refuse"):
        if metrics:
            fails.append("should have refused, named metrics")
    if e.get("clarify_ok"):
        if not metrics and "metric" in nu:
            return True, []
        if not set(metrics) & set(e["metrics_any"]):
            fails.append("no plausible metric and no clarification")
    if "template" in e and p.get("template") != e["template"]:
        fails.append(f"template {p.get('template')}")
    if "metrics" in e and set(metrics) != set(e["metrics"]):
        fails.append(f"metrics {metrics}")
    for want in e.get("views", []):
        if tuple(want) not in views:
            fails.append(f"view {want} missing")
    if "filters" in e and set(p.get("filters") or []) != set(e["filters"]):
        fails.append(f"filters {p.get('filters')}")
    if "brand" in e and p.get("brand") not in (e["brand"], None if "brand" not in p else "__"):
        fails.append(f"brand {p.get('brand')}")
    for word in e.get("unresolved_mentions", []):
        if word.lower() not in nu:
            fails.append(f"'{word}' not flagged")
    return not fails, fails


# ── what the engine returns, in the shape the checks read ───────────────────────────────────────────────────

def flat_component(component: dict[str, Any]) -> dict[str, Any]:
    """A specification's component, flattened to the fields expected.json names (`grain`, `row_limit`, `sort`,
    `number_format` live in `options` in a specification)."""
    options = component.get("options") or {}
    return {"slot": component.get("slot"), "type": component.get("type"), "metric": component.get("metric"),
            "dimension": component.get("dimension"), "title": component.get("title"),
            "grain": options.get("time_grain", component.get("grain")),
            "row_limit": options.get("row_limit", component.get("row_limit")),
            "sort": options.get("sort", component.get("sort")),
            "number_format": options.get("number_format", component.get("number_format"))}


def _layout_places(spec: Optional[dict[str, Any]]) -> dict[str, tuple]:
    """slot → (row index, place on the row, width, row height), for the rows a specification lays out."""
    places: dict[str, tuple] = {}
    for at, row in enumerate((spec or {}).get("layout") or []):
        for place, slot in enumerate(row.get("slots") or []):
            places[slot.get("id")] = (at, place, slot.get("width"), row.get("height"))
    return places


def copilot_outcome(before_spec: dict[str, Any], turn: dict[str, Any]) -> dict[str, Any]:
    """One copilot turn (aibi.plan.Turn, dumped) as the outcome `check_copilot` reads.

    `changed` is read from the specification itself, not from what the reader claims, so a reader that says
    « done » and changes nothing cannot pass a « set » item, and one that changes something while saying it
    refused cannot pass a « refuse » one. `recognised` is the plan doing something: an operation the net
    kept. Layout follows the re-audit's own baseline rule: a move, a resize, or « compact » numbers."""
    before = {c["slot"]: flat_component(c) for c in before_spec.get("components") or []}
    after_spec = turn.get("after")
    after = ({c["slot"]: flat_component(c) for c in after_spec.get("components") or []}
             if after_spec else dict(before))
    was, now = _layout_places(before_spec), _layout_places(after_spec) if after_spec else {}
    moved = [slot for slot in now if slot in was and now[slot] != was[slot]] if after_spec else []
    layout_slots = list(dict.fromkeys(
        moved
        + [slot for slot, what in (turn.get("changed") or {}).items()
           if any(w.split(":")[0] in ("layout", "move", "number_format") for w in what)]
        + [slot for slot, c in after.items()
           if c.get("number_format") == "compact" and (before.get(slot) or {}).get("number_format") != "compact"]))
    changed = bool(after_spec) and (after != before or bool(moved))
    plan = turn.get("plan") or {}
    ops = [op for op in plan.get("ops") or [] if op.get("op") != "explain"]
    return {"after": after, "changed": changed, "answer": plan.get("answer"), "layout_slots": layout_slots,
            "recognised": bool(ops) or changed}


def generation_parsed(turn: dict[str, Any]) -> dict[str, Any]:
    """A `plan_new` turn as the requirement `check_gen` reads: the `create_dashboard` operation's requirement,
    with every question and « not done » item counted as something the engine said it did not understand."""
    plan = turn.get("plan") or {}
    create = next((op for op in plan.get("ops") or [] if op.get("op") == "create_dashboard"), None)
    requirement = dict((create or {}).get("requirement") or {})
    said = list(requirement.get("unresolved") or []) + list(plan.get("questions") or []) \
        + list(plan.get("not_done") or [])
    requirement["unresolved"] = said
    requirement.setdefault("metrics", [])
    requirement.setdefault("views", [])
    return requirement


# ── the report ──────────────────────────────────────────────────────────────────────────────────────────────

def invented(ids: dict[str, set[str]], turn_after: Optional[dict[str, Any]], requirement: Optional[dict]) -> list[str]:
    """Every id the engine would build with that the registry does not hold. The net is supposed to make this
    impossible; the eval checks the result, not the net's word for it."""
    found: list[str] = []
    for c in (turn_after or {}).get("components") or []:
        if c.get("metric") not in ids["metrics"]:
            found.append(f"{c.get('slot')}: metric {c.get('metric')}")
        if c.get("dimension") and c["dimension"] not in ids["dimensions"]:
            found.append(f"{c.get('slot')}: dimension {c['dimension']}")
        if c.get("type") not in ids["types"]:
            found.append(f"{c.get('slot')}: type {c.get('type')}")
    if requirement:
        for m in requirement.get("metrics") or []:
            if m not in ids["metrics"]:
                found.append(f"metric {m}")
        if requirement.get("template") and requirement["template"] not in ids["templates"]:
            found.append(f"template {requirement['template']}")
        for v in requirement.get("views") or []:
            if v.get("dimension") and v["dimension"] not in ids["dimensions"]:
                found.append(f"view dimension {v['dimension']}")
            if v.get("metric") and v["metric"] not in ids["metrics"]:
                found.append(f"view metric {v['metric']}")
        for f in requirement.get("filters") or []:
            if f not in ids["dimensions"]:
                found.append(f"filter {f}")
    return found


def silent_generation(key: str, parsed: dict[str, Any]) -> bool:
    """A generation that went ahead without naming a word it could not place (« Churn », « device type »,
    « hourly », « Finance »): what was built is something else than what was asked, and nobody was told."""
    e = EXP["generation"][key]
    said = " ".join(parsed.get("unresolved") or []).lower()
    missed = [w for w in e.get("unresolved_mentions", []) if w.lower() not in said]
    return bool(missed) and bool(parsed.get("metrics") or parsed.get("views"))


def report(copilot: list[dict], generation: list[dict], chips: list[dict], *, mode: str, model: str,
           card_sha256: str = "") -> dict[str, Any]:
    """The score of one replay. `copilot` rows carry {key, outcome, invented}; `generation` rows {key, parsed,
    invented}; `chips` rows {project, passed, chips}."""
    free_ok = {r["key"]: check_copilot(r["key"], r["outcome"]) for r in copilot if "outcome" in r}
    gen_ok = {r["key"]: check_gen(r["key"], r["parsed"]) for r in generation if "parsed" in r}
    invented_ids = [f"{r['key']}: {i}" for r in copilot + generation for i in r.get("invented") or []]
    silent = [r["key"] for r in copilot if r["key"] in REFUSE_ONLY and (r.get("outcome") or {}).get("changed")]
    silent += [r["key"] for r in generation if "parsed" in r and silent_generation(r["key"], r["parsed"])]
    n_free, n_gen = len(EXP["copilot"]), len(EXP["generation"])
    free = sum(1 for ok, _ in free_ok.values() if ok)
    gen = sum(1 for ok, _ in gen_ok.values() if ok)
    french = sum(1 for key in FRENCH if free_ok.get(key, (False, ""))[0])
    chips_ok = sum(1 for c in chips if c.get("passed"))
    return {
        "mode": mode, "model": model, "card_sha256": card_sha256,
        "free_text": f"{free}/{n_free}", "generation": f"{gen}/{n_gen}",
        "invented_ids": len(invented_ids), "silent_substitutions": len(silent),
        "french": f"{french}/{len(FRENCH)}", "chips": f"{chips_ok}/{len(chips) or 2}",
        "scores": {"free_text": free, "generation": gen, "french": french, "chips": chips_ok},
        "details": {
            "free_text": {k: {"passed": ok, "how": how} for k, (ok, how) in free_ok.items()},
            "generation": {k: {"passed": ok, "fails": fails} for k, (ok, fails) in gen_ok.items()},
            "invented_ids": invented_ids, "silent_substitutions": silent,
            "chips": chips,
            "errors": {r["key"]: r["error"] for r in copilot + generation if r.get("error")},
        },
    }


def passes(rep: dict[str, Any], *, free_text: int, generation: int = 0, french: int = 0, chips: int = 0) -> list[str]:
    """What a report misses of a bar, in sentences; empty when it holds."""
    s = rep["scores"]
    missed = []
    if s["free_text"] < free_text:
        missed.append(f"free text {rep['free_text']}, the bar is {free_text}")
    if s["generation"] < generation:
        missed.append(f"generation {rep['generation']}, the bar is {generation}")
    if s["french"] < french:
        missed.append(f"French {rep['french']}, the bar is {french}")
    if s["chips"] < chips:
        missed.append(f"chips {rep['chips']}, the bar is {chips}")
    if rep["invented_ids"]:
        missed.append(f"{rep['invented_ids']} invented ids: {rep['details']['invented_ids']}")
    if rep["silent_substitutions"]:
        missed.append(f"{rep['silent_substitutions']} silent substitutions: {rep['details']['silent_substitutions']}")
    return missed


# ── the re-audit's recorded baseline ────────────────────────────────────────────────────────────────────────

def baseline():
    """The deterministic copilot as the re-audit recorded it over HTTP (battery/copilot_g02.jsonl): 15/27."""
    lines = [json.loads(l) for l in open(os.path.join(BATTERY, "copilot_g02.jsonl"), encoding="utf-8")]
    before = comp_map(lines[0]["components"])
    ok = 0; rows = []
    for j in lines[1:]:
        if j["key"] not in EXP["copilot"]:
            continue
        after = comp_map(j.get("components_after")) or before
        nothing = (j.get("summary") or "").startswith("nothing") or j.get("components_after") is None
        changes = " ".join(j.get("changes") or [])
        layout = [s for s in before if s in changes and ("width" in changes or "height" in changes or "row" in changes or "moved" in changes or "compact" in changes)]
        out = {"after": after, "changed": not nothing and bool(j.get("changes")), "answer": j.get("answer"), "layout_slots": layout,
               "recognised": not (j.get("understood") or "").startswith("nothing")}
        passed, how = check_copilot(j["key"], out)
        ok += passed; rows.append((j["key"], passed, how, (j.get("understood") or "")[:50]))
    for r in rows: print("  ", *r)
    print(f"COPILOT free-text (deterministic, recorded): {ok}/{len(rows)}")
    return ok


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        records = json.load(open(sys.argv[2], encoding="utf-8"))
        print(json.dumps(report(records["copilot"], records["generation"], records["chips"],
                                mode=records["mode"], model=records["model"],
                                card_sha256=records.get("card_sha256", "")), ensure_ascii=False, indent=1))
    else:
        baseline()
