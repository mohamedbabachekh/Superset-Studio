"""Look at the Studio without Superset: a stand-in for the extension's API, and the workspace on top of it.

    python studio/web/preview.py                          # http://127.0.0.1:8099/  — open it and use it
    python studio/web/preview.py --shot out.png           # Analyst, Engineer, Review and Publish, photographed
    python studio/web/preview.py --check                  # drive it, and hold it to what it promises
    python studio/web/preview.py --keys studio.json       # the payload's keys against a real /studio answer

    http://127.0.0.1:8099/?role=reviewer                  # lead.reviewer: the Review panel
    http://127.0.0.1:8099/?role=release_manager           # release.manager: the Publish panel
    http://127.0.0.1:8099/?role=reader                    # cem.analyst: refused, in a sentence
    …&gate=UAT  &mode=engineer  &review=1  &lang=fr       # where the version stands, the mode, the panel, French

Why this exists. The workspace is drawn by studio/web/studio.js, which asks the extension's API inside Superset.
Starting Superset to see whether a tile is the right width is a minute; this is a second, and it answers the
same question for everything that does not depend on real data: the three steps, the two modes, the role
panels, the canvas at the template's widths, the moves the engine serves, what is said when something is
refused. --shot and --check need Playwright (the kit's engine image carries it and a browser).

What it is NOT: a test of the engine. It serves a payload of the same SHAPE as aibi/main.py's `/studio`, by
hand, and `--keys` holds that shape to a payload the real engine wrote. The rules themselves — who may decide,
which gate a decision moves, the four-eyes sentences — are the engine's and are tested in engine/tests
(test_review_flow.py, test_studio_review_payload.py, test_studio_layout.py, test_studio_draft.py); the
stand-in only copies their sentences so that the page shows what it would show. The whole thing is run for
real by `bash ai-bi.sh demo` and tools/e2e.sh against this kit's Superset.

A ?role= in the page's address starts the stand-in again for that person, the way a sign-in would: the role
is kept in a cookie, and every call of the page is answered for it. The body of a decision never names anyone,
as in the real API (ADR 0026): who decides is the cookie here and Superset's session there.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
# what the page is made of — the same names studio/addon/sharpsight_bi.py serves inside Superset
FILES = ("studio.js", "view.js", "state.js", "api.js", "ui.js", "review.js", "studio.css", "review.css")
BASE = "/extensions/sharpsight/bi"
PROJECT = "cem-qoe"
# the password the stand-in's step-up accepts. The real one is checked by a fresh sign-in to Superset and
# never kept (aibi/stepup.py); here it only has to be a password that is not the empty one
PASSWORD = "preview"
NOW = "2026-10-24T10:00:00+00:00"

TEMPLATE = {
    "id": "executive", "version": "1.2", "name": "Executive overview",
    "grid": {"columns": 12, "row_unit_px": 8},
    "rows": [
        {"row": "kpis", "height": 16, "slots": [{"id": "kpi_1", "width": 3}, {"id": "kpi_2", "width": 3},
                                                {"id": "kpi_3", "width": 3}, {"id": "kpi_4", "width": 3}]},
        {"row": "trend", "height": 44, "slots": [{"id": "trend_1", "width": 8},
                                                 {"id": "distribution_1", "width": 4}]},
        {"row": "breakdown", "height": 52, "slots": [{"id": "ranking_1", "width": 6}, {"id": "map_1", "width": 6}]},
    ],
    "slots": {
        "kpi_1": {"purpose": "kpi", "accepts": ["big_number"], "mandatory": True},
        "kpi_2": {"purpose": "kpi", "accepts": ["big_number"], "mandatory": False},
        "kpi_3": {"purpose": "kpi", "accepts": ["big_number"], "mandatory": False},
        "kpi_4": {"purpose": "kpi", "accepts": ["big_number"], "mandatory": False},
        "trend_1": {"purpose": "trend", "accepts": ["line", "area"], "mandatory": True},
        "distribution_1": {"purpose": "distribution", "accepts": ["histogram", "pie"], "mandatory": False},
        "ranking_1": {"purpose": "ranking", "accepts": ["bar", "table"], "mandatory": False},
        "map_1": {"purpose": "geo", "accepts": ["map", "table"], "mandatory": False},
    },
    "sections": [{"id": "headline", "title": "Executive KPIs", "description": "", "rows": ["kpis"]},
                 {"id": "evolution", "title": "Trend and distribution", "description": "", "rows": ["trend"]},
                 {"id": "breakdown", "title": "Where it stands", "description": "", "rows": ["breakdown"]}],
    "min_slot_width": {"kpi": 2, "chart": 4},
    "viewports": [{"name": "desktop", "width": 1440}, {"name": "laptop", "width": 1180}],
    "filters": {"max": 5, "allowed_roles": ["time", "dimension"], "orientation": "horizontal"},
}
METRICS = {
    "cem.qoe_score": {"name": "QoE Score", "certified": True, "owner": "CEM", "aggregation": "weighted_average",
                      "expression": "SUM(qoe_score * active_users) / NULLIF(SUM(active_users), 0)",
                      "documentation": "Quality of experience on a 1 to 5 scale, weighted by the active users."},
    "cem.active_users": {"name": "Active users", "certified": True, "owner": "CEM", "aggregation": "sum",
                         "expression": "SUM(active_users)", "documentation": "Users seen on the network."},
    "cem.degraded_users": {"name": "Degraded users", "certified": True, "owner": "CEM", "aggregation": "sum",
                           "expression": "SUM(degraded_users)", "documentation": "Users below the QoE floor."},
    "cem.degraded_rate": {"name": "Degraded rate", "certified": False, "owner": "CEM", "aggregation": "ratio",
                          "expression": "SUM(degraded_users) / NULLIF(SUM(active_users), 0)",
                          "documentation": "Degraded users over active users — not certified yet."},
}
CHARTS = [
    ("kpi_1", "big_number", "cem.qoe_score", None, "QoE Score"),
    ("kpi_2", "big_number", "cem.active_users", None, "Active users"),
    ("kpi_3", "big_number", "cem.degraded_users", None, "Degraded users"),
    ("kpi_4", "big_number", "cem.degraded_rate", None, "Degraded rate"),
    ("trend_1", "line", "cem.qoe_score", "date", "QoE Score, daily trend"),
    ("distribution_1", "histogram", "cem.qoe_score", None, "QoE Score, distribution"),
    ("ranking_1", "bar", "cem.qoe_score", "region", "Top regions by QoE"),
    # map_1 is left free on purpose: « + Add a chart here » is what a free slot is drawn as
]
SPEC = {
    "dashboard": {"id": "cem-qoe-overview", "template": "executive", "title": "CEM QoE Overview",
                  "description": "Headline QoE, how it moves, where it stands.", "owner": "cem-team",
                  "version": "1.1.0"},
    "filters": ["date", "region", "rat"],
    "components": [{"slot": slot, "type": kind, "metric": metric, "dataset": "cem.qoe_daily", "title": title,
                    "options": {}, **({"dimension": dimension} if dimension else {})}
                   for slot, kind, metric, dimension, title in CHARTS],
    "sections": [{"id": s["id"], "filters": [], "parked": [], "visibility": "visible"} for s in TEMPLATE["sections"]],
    "layout": [], "theme": {},
}
# version 1.0.0, as git would give it back: no distribution yet, and the first KPI had a shorter title
FIRST = copy.deepcopy(SPEC)
FIRST["components"] = [c for c in FIRST["components"] if c["slot"] != "distribution_1"]
FIRST["components"][0]["title"] = "QoE"
FIRST["dashboard"]["version"] = "1.0.0"

# who the page may be opened as: the kit's four accounts, with the capabilities rbac.yaml gives their roles
ROLES = {
    "developer": {"user": "dev.user", "roles": ["bi_developer"], "can": {"bi.generate"}},
    "reviewer": {"user": "lead.reviewer", "roles": ["bi_reviewer", "auditor"],
                 "can": {"bi.approve_uat", "bi.approve_prod", "bi.reject"}},
    "release_manager": {"user": "release.manager", "roles": ["bi_release_manager", "auditor"],
                        "can": {"bi.publish", "bi.reject", "bi.restore"}},
    "reader": {"user": "cem.analyst", "roles": ["cem_analyst"], "can": set()},
}
# where the latest version stands when the page is opened as each of them, so that each panel has a decision
FIRST_GATE = {"developer": "READY_FOR_REVIEW", "reviewer": "READY_FOR_REVIEW",
              "release_manager": "APPROVED_FOR_PROD", "reader": "READY_FOR_REVIEW"}

# ── the three steps, as models.py maps them (STEP, step) ────────────────────────────────────────────────────
STEP = {"DRAFT": "Draft", "AI_GENERATED": "Draft", "VALIDATING": "Draft", "VALIDATION_FAILED": "Draft",
        "UAT_FAILED": "Draft", "READY_FOR_REVIEW": "In review", "APPROVED_FOR_UAT": "Live · UAT",
        "UAT": "Live · UAT", "APPROVED_FOR_PROD": "Live · UAT", "PROD": "Live · PROD"}
HELD = ("APPROVED_FOR_UAT", "UAT", "APPROVED_FOR_PROD", "PROD")
# the rules in force, as every approval record carries them (ADR 0026: four-eyes cannot be switched off)
POLICY = {"four_eyes_for_prod": True, "requester_and_contributors_never_decide": True,
          "publisher_is_not_the_prod_approver": True, "prod_reads_only_governed_data": True,
          "governed_schemas": ["bi"], "overrides_ignored": []}

# what the stand-in holds: the person, the versions and their specifications, the draft, what was asked of it
state: dict = {}
preferences: dict[str, str] = {}
lock = threading.Lock()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def token(draft) -> str:
    """What a save must present to be accepted, as main.py::_token computes it."""
    if not draft:
        return "none"
    return hashlib.sha256(json.dumps(draft["spec"], sort_keys=True).encode()).hexdigest()[:16]


def change(status: str, by: str, note: str, at: str = NOW) -> dict:
    return {"status": status, "at": at, "by": by, "note": note}


def made(number: str, spec: dict, status: str = "READY_FOR_REVIEW", contributors=()) -> dict:
    """A version as the store keeps it: its gate, its package, its approvals and its history."""
    history = [change("DRAFT", "dev.user", "requested"),
               change("AI_GENERATED", "sharpsight-ai", "specification cem-qoe-overview: template executive"),
               change("VALIDATING", "sharpsight-ai", "the specification, then the dashboard built from it"),
               change("READY_FOR_REVIEW", "sharpsight-ai",
                      "160 checks, none failed, 0 warning(s); requested by dev.user")]
    return {"version": number, "status": status, "created_by": "dev.user", "created_at": NOW,
            "title": spec["dashboard"]["title"], "git_commit": sha(number)[:40], "spec": copy.deepcopy(spec),
            "package": {"file": f"cem-qoe-{number}.ssbi", "sha256": sha(f"cem-qoe-{number}"), "packaged_at": NOW},
            "contributors": list(contributors), "approvals": [], "history": history,
            "validation": {"passed": True, "checks": 160, "failures": 0, "warnings": 0}}


def approval(target: str, decision: str, by: str, record: dict, comment: str = "") -> dict:
    return {"target": target, "decision": decision, "by": by, "at": NOW, "comment": comment,
            "sha256": record["package"]["sha256"], "policy": dict(POLICY)}


def reset(role: str = "developer", gate: str | None = None, targets: bool = False) -> None:
    """Start again as this person, with the latest version at this gate — what a fresh sign-in sees."""
    role = role if role in ROLES else "developer"
    gate = gate if gate in STEP else FIRST_GATE[role]
    older, latest = made("1.0.0", FIRST), made("1.1.0", SPEC, contributors=["dev.user"])
    # the way a version got where it stands, so that its history, its approvals and its detail line say so
    if gate in ("APPROVED_FOR_UAT", "UAT", "APPROVED_FOR_PROD", "PROD", "UAT_FAILED"):
        latest["approvals"].append(approval("UAT", "approved", "lead.reviewer", latest, "the numbers match"))
        latest["history"] += [change("APPROVED_FOR_UAT", "lead.reviewer", "approved for UAT"),
                              change("UAT", "system", "package verified; in UAT")]
    if gate in ("APPROVED_FOR_PROD", "PROD"):
        latest["approvals"].append(approval("PROD", "approved", "lead.reviewer", latest, "tested in UAT"))
        latest["history"].append(change("APPROVED_FOR_PROD", "lead.reviewer", "approved for PROD"))
    if gate == "PROD":
        latest["approvals"].append(approval("PROD", "published", "release.manager", latest))
        latest["history"].append(change("PROD", "release.manager", "published"))
    if gate in ("DRAFT", "UAT_FAILED"):
        latest["approvals"].append(approval("UAT", "rejected", "lead.reviewer", latest, "the trend is daily"))
        latest["history"].append(change(gate, "lead.reviewer", "the trend is daily"))
    if gate not in ("APPROVED_FOR_UAT", "UAT", "APPROVED_FOR_PROD", "PROD", "UAT_FAILED", "DRAFT"):
        latest["history"] = [h for h in latest["history"] if list(STEP).index(h["status"]) <= list(STEP).index(gate)]
    latest["status"] = gate
    state.clear()
    state.update({"role": role, "versions": [older, latest], "draft": None, "spec": copy.deepcopy(SPEC),
                  "runs": {}, "busy": None, "step_up_failures": 0, "targets": targets,
                  # what the page sent, in order: what --check holds the page to
                  "saves": [], "commits": [], "decisions": [], "preferences_put": []})


def who() -> dict:
    return ROLES[state["role"]]


def latest() -> dict | None:
    return state["versions"][-1] if state["versions"] else None


def step(record: dict | None, latest_number: str | None = None, problems: int | None = None) -> dict:
    """step, step_detail and gate, as models.py::step writes them."""
    gate = record["status"] if record else "DRAFT"
    if record and gate == "READY_FOR_REVIEW" and latest_number and latest_number != record["version"]:
        return {"step": f"Superseded by {latest_number}",
                "step_detail": f"Version {latest_number} replaced it in review",
                "gate": gate}
    shown, detail = STEP.get(gate, "Draft"), ""
    if shown == "Draft":
        refused = next((a for a in reversed(record["approvals"]) if a["decision"] == "rejected"),
                       None) if record else None
        if gate in ("AI_GENERATED", "VALIDATING"):
            detail = "Checking…"
        elif problems:
            detail = f"Checks found {problems} problem{'s' if problems != 1 else ''}"
        elif refused:
            detail = f"Sent back by {refused['by']}" + (f": {refused['comment']}" if refused["comment"] else "")
    elif shown == "In review":
        detail = "Waiting for a reviewer"
    elif gate == "APPROVED_FOR_PROD":
        by = next((a["by"] for a in reversed(record["approvals"])
                   if a["target"] == "PROD" and a["decision"] == "approved"), None)
        detail = f"approved for PROD by {by or 'a reviewer'}, waiting to be published"
    return {"step": shown, "step_detail": detail, "gate": gate}


# ── who may do what: the sentences policy_engine.explain and main.py::_may write ────────────────────────────
NEEDS = {"approve_uat": "READY_FOR_REVIEW", "approve_prod": "UAT", "publish": "APPROVED_FOR_PROD"}
DECIDES = {"approve_uat": "bi.approve_uat", "approve_prod": "bi.approve_prod", "reject": "bi.reject",
           "publish": "bi.publish"}


def explain(action: str, record: dict | None) -> str | None:
    """The sentence the engine would refuse this act with, or None when it would take it."""
    user, can = who()["user"], who()["can"]
    if action in DECIDES:
        if record is None:
            return "There is no version to decide on."
        what = {"approve_uat": "approve it for UAT", "approve_prod": "approve it for PROD", "publish": "publish it"}
        if action != "reject" and user in {record["created_by"], *record["contributors"]}:
            return (f"{user} submitted version {record['version']}: a second person, who did not make it, must "
                    f"{what[action]}")
        if DECIDES[action] not in can:
            return f"{user} may not do this (it needs {DECIDES[action]})"
        if action == "reject":
            if record["status"] not in ("READY_FOR_REVIEW", "APPROVED_FOR_UAT", "UAT", "APPROVED_FOR_PROD"):
                return f"{PROJECT} {record['version']} is {record['status']}; there is nothing to send back"
            return None
        if record["status"] != NEEDS[action]:
            return f"{PROJECT} {record['version']} is {record['status']}; to {what[action]} it needs {NEEDS[action]}"
        if action == "publish" and any(a["by"] == user and a["target"] == "PROD" and a["decision"] == "approved"
                                       for a in record["approvals"]):
            return f"{user} approved version {record['version']} for PROD: another person must publish it"
        return None
    needs = {"edit": "bi.generate", "restore": "bi.restore"}[action]
    return None if needs in can else f"{user} may not do this (it needs {needs})"


def reasons() -> dict[str, str | None]:
    record, draft = latest(), state["draft"]
    edit = explain("edit", record)
    submit = edit
    if submit is None and record and record["status"] in HELD:
        submit = (f"Version {record['version']} is {step(record)['step']}: a next version would change what its "
                  "audience sees before anyone approved it, and needs a DEV copy this kit does not build yet.")
    if submit is None and not draft:
        submit = "Nothing to submit: save a change first."
    if submit is None and (draft.get("checked") or {}).get("passed") is False:
        checked = draft["checked"]
        submit = (f"The last save found {checked['failures'] + checked['problems']} problems: fix them before "
                  "submitting.")
    restore = explain("restore", record)
    if restore is None and record and record["status"] == "PROD":
        restore = "A dashboard in PROD is not restored in place: a new version is approved and published instead."
    return {"edit": edit, "save": edit, "submit": submit,
            "discard": edit or (None if draft else "There is no draft to discard."),
            "approve_uat": explain("approve_uat", record), "approve_prod": explain("approve_prod", record),
            "reject": explain("reject", record), "publish": explain("publish", record), "restore": restore,
            "export": None if record and record["package"].get("file") else "This version has no package to export."}


# ── reading a specification as the engine does ──────────────────────────────────────────────────────────────
def section_of(slot: str) -> str:
    row = next(r["row"] for r in TEMPLATE["rows"] if any(p["id"] == slot for p in r["slots"]))
    return next(s["id"] for s in TEMPLATE["sections"] if row in s["rows"])


def materialise(spec: dict) -> list[dict]:
    """The rows in force: the specification's own layout, or the template's with the slots that hold a chart."""
    if spec.get("layout"):
        return copy.deepcopy(spec["layout"])
    held = {c["slot"] for c in spec["components"]}
    rows = [{"row": r["row"], "height": r["height"], "slots": [dict(p) for p in r["slots"] if p["id"] in held]}
            for r in TEMPLATE["rows"]]
    return [r for r in rows if r["slots"]]


def allowed_moves(spec: dict) -> list[dict]:
    """The moves layout.allowed_moves serves: row order and order within a row, each with its sentence, and
    « reset » when the layout is not the template's. No width, height or park: visual QA refuses them."""
    rows, moves = materialise(spec), []
    for at, row in enumerate(rows):
        ids = [p["id"] for p in row["slots"]]
        if at > 0:
            moves.append({"move": "order_rows", "row": row["row"], "direction": "up", "slots": ids,
                          "says": f"Move row {row['row']} above row {rows[at - 1]['row']}"})
        if at < len(rows) - 1:
            moves.append({"move": "order_rows", "row": row["row"], "direction": "down", "slots": ids,
                          "says": f"Move row {row['row']} below row {rows[at + 1]['row']}"})
        for n, slot in enumerate(ids):
            if n < len(ids) - 1:
                moves.append({"move": "order_in_row", "row": row["row"], "direction": "right", "slot": slot,
                              "slots": [slot], "says": f"Move {slot} right of {ids[n + 1]}"})
            if n > 0:
                moves.append({"move": "order_in_row", "row": row["row"], "direction": "left", "slot": slot,
                              "slots": [slot], "says": f"Move {slot} left of {ids[n - 1]}"})
    if spec.get("layout") and spec["layout"] != materialise({**spec, "layout": []}):
        moves.append({"move": "reset_layout", "says": "Put back template executive's own layout"})
    return moves


def problems(spec: dict) -> list[str]:
    """What layout.problems finds: a mandatory slot without a chart, a layout naming a chart that is gone."""
    held = {c["slot"] for c in spec["components"]}
    found = [f"{slot} is mandatory in template executive: it cannot be left without a chart"
             for slot, body in TEMPLATE["slots"].items() if body["mandatory"] and slot not in held]
    for row in spec.get("layout") or []:
        found += [f"the layout places {p['id']}, which holds no chart" for p in row["slots"] if p["id"] not in held]
    return found


def level_one(spec: dict) -> dict:
    """The level-1 report a save answers with (main.py::_level_one), from a few of its real checks."""
    checks = []
    for one in spec["components"]:
        metric = METRICS.get(one.get("metric") or "")
        checks.append({"category": "specification", "name": "metric is registered", "subject": one["slot"],
                       "status": "pass" if metric else "fail",
                       **({} if metric else {"detail": f"{one.get('metric')} is not in the registry"})})
        if metric and not metric["certified"]:
            checks.append({"category": "specification", "name": "metric is certified", "status": "warn",
                           "subject": f"{one['slot']} ({one['type']})",
                           "detail": f"{one['metric']} is not certified"})
    checks.append({"category": "specification", "name": "layout is the template's, or a change of it the "
                   "template allows", "status": "pass", "subject": f"{len(materialise(spec))} rows"})
    failures = [c for c in checks if c["status"] == "fail"]
    by: dict = {}
    for c in checks:
        by.setdefault(c["category"], {"pass": 0, "warn": 0, "fail": 0, "skipped": 0})[c["status"]] += 1
    return {"of": "draft", "checks": checks, "problems": problems(spec),
            "summary": {"passed": not failures, "checks": len(checks), "failures": len(failures),
                        "warnings": sum(c["status"] == "warn" for c in checks), "by_category": by}}


def diff(before: dict, after: dict) -> list[str]:
    """What one specification changes about another, in the review panel's words (copilot.diff)."""
    said = []
    was, now = {c["slot"]: c for c in before["components"]}, {c["slot"]: c for c in after["components"]}
    for slot in now.keys() - was.keys():
        said.append(f"+ {slot}: a {now[slot]['type']} of {now[slot].get('metric')} on {slot}")
    for slot in was.keys() - now.keys():
        said.append(f"- {slot}: taken off the dashboard")
    for slot in sorted(now.keys() & was.keys()):
        for name in ("title", "description", "metric", "type", "dimension", "dataset"):
            if was[slot].get(name) != now[slot].get(name):
                said.append(f"~ {slot}: {name} {was[slot].get(name) or '—'} → {now[slot].get(name) or '—'}")
        for name in sorted(set(was[slot].get("options", {})) | set(now[slot].get("options", {}))):
            a, b = was[slot].get("options", {}).get(name), now[slot].get("options", {}).get(name)
            if a != b:
                said.append(f"~ {slot}: {name} {a or '—'} → {b or '—'}")
    if before.get("filters") != after.get("filters"):
        said.append(f"~ the filters: {', '.join(before.get('filters') or []) or '—'} → "
                    f"{', '.join(after.get('filters') or []) or '—'}")
    if (before.get("layout") or []) != (after.get("layout") or []):
        said.append("~ the layout: " + ", ".join(r["row"] for r in materialise(after)))
    return sorted(said)


def version_entry(record: dict, latest_number: str | None) -> dict:
    """A version as main.py::_version_entry writes it."""
    package = record["package"] or {}
    superseded = (latest_number if record["status"] == "READY_FOR_REVIEW" and latest_number
                  and latest_number != record["version"] else None)
    where = "PROD" if record["status"] == "PROD" else "UAT" if record["status"] in HELD else "DEV"
    return {"version": record["version"], "status": record["status"], "state": where,
            **step(record, latest_number), "created_at": record["created_at"], "created_by": record["created_by"],
            "title": record["title"], "git_commit": record["git_commit"], "package": package.get("file"),
            "sha256": package.get("sha256"), "packaged_at": package.get("packaged_at"),
            "superseded_by": superseded, "approvals": copy.deepcopy(record["approvals"]),
            "history": copy.deepcopy(record["history"]), "contributors": list(record["contributors"]),
            "validation": dict(record["validation"])}


def what_changed() -> dict | None:
    """Against the last version its audience saw, or the one before when none went Live (main.py)."""
    found = state["versions"]
    if not found:
        return None
    last, earlier = found[-1], found[:-1]
    went_live = [v for v in earlier if v["status"] in HELD or any(h["status"] in HELD for h in v["history"])]
    against = (went_live or earlier or [None])[-1]
    if against is None:
        return {"of": last["version"], "against": None, "live": False, "changes": [],
                "said": "the first version of this dashboard: everything is new"}
    return {"of": last["version"], "against": against["version"], "live": against in went_live,
            "changes": diff(against["spec"], last["spec"]), "said": None}


def payload() -> dict:
    """The /studio answer, key for key the shape of main.py::_studio_payload."""
    draft = state["draft"]
    spec = copy.deepcopy(draft["spec"] if draft else state["spec"])
    record, why = latest(), reasons()
    number = record["version"] if record else None
    empties = {slot: not body["mandatory"] for slot, body in TEMPLATE["slots"].items()}
    refusals = {slot: f"{slot} is mandatory in template executive: it cannot be left without a chart"
                for slot, body in TEMPLATE["slots"].items() if body["mandatory"]}
    held = {c["slot"] for c in spec["components"]}
    template = copy.deepcopy(TEMPLATE)
    template["layout_grid"] = [{"row": r["row"], "height": r["height"], "section": section_of(r["slots"][0]["id"]),
                                "slots": [{"id": p["id"], "width": p["width"],
                                           "purpose": TEMPLATE["slots"][p["id"]]["purpose"],
                                           "mandatory": TEMPLATE["slots"][p["id"]]["mandatory"],
                                           "may_be_empty": empties[p["id"]]} for p in r["slots"]]}
                               for r in TEMPLATE["rows"]]
    targets = [{"name": "PROD", "kind": "this Superset", "gate": "PROD", "why_not": why["publish"]}]
    if state["targets"]:
        # another Superset, when the preview is asked for one (?targets=1): the deploy gate rule of deploy.py
        far = explain("publish", record) if record and record["status"] != "PROD" else None
        if far and "needs APPROVED_FOR_PROD" in far:
            far = None if record["status"] in HELD else f"{PROJECT} {record['version']} has not passed UAT"
        targets.append({"name": "run", "kind": "another Superset", "gate": "UAT", "url": "https://bi.example.com",
                        "why_not": far})
    for entry in targets:
        entry["may_publish"] = entry["why_not"] is None
    return {
        "project": {"project_id": PROJECT, "title": "CEM QoE", "template": "executive", "created_by": "dev.user",
                    "dashboard_title": spec["dashboard"]["title"], "description": spec["dashboard"]["description"],
                    "owner": spec["dashboard"].get("owner"), "version": number,
                    **step(record, None, None if record else ((draft or {}).get("checked") or {}).get("failures")),
                    "environment": version_entry(record, number)["state"] if record else "DEV",
                    "held": bool(record and record["status"] in HELD),
                    "sha256": record["package"]["sha256"] if record else None,
                    # Preview opens the DEV dashboard in this tab: here, the stand-in below
                    "dashboard": "/dashboard",
                    **{f"may_{act}": said is None for act, said in why.items()},
                    "why_not": {act: said for act, said in why.items() if said}},
        "viewer": {"user": who()["user"], "roles": list(who()["roles"]),
                   "studio_mode": preferences.get(who()["user"], "analyst")},
        "template": template,
        "allowed_moves": allowed_moves(spec),
        "may_be_empty": empties, "empty_refusal": refusals,
        "spec": spec,
        "layout": materialise(spec),
        "layout_of": "specification" if spec.get("layout") else "template",
        "components": [{
            "slot": c["slot"], "type": c["type"], "metric": c.get("metric"), "dimension": c.get("dimension"),
            "dataset": c.get("dataset"), "title": c.get("title"), "description": c.get("description"),
            "options": c.get("options", {}), "section": section_of(c["slot"]),
            "purpose": TEMPLATE["slots"][c["slot"]]["purpose"], "accepts": TEMPLATE["slots"][c["slot"]]["accepts"],
            "mandatory": TEMPLATE["slots"][c["slot"]]["mandatory"], "may_be_empty": empties[c["slot"]],
            "chart_id": 100 + list(TEMPLATE["slots"]).index(c["slot"]),
            "governance": {"metric_certified": METRICS.get(c.get("metric") or "", {}).get("certified", False),
                           "metric_version": "1.0", "metric_owner": "CEM",
                           "metric_definition": METRICS.get(c.get("metric") or "", {}).get("documentation"),
                           "dataset_certified": True, "dataset_owner": "CEM", "dataset_domain": "cem",
                           "dataset_grain": ["date", "region", "rat"]},
        } for c in spec["components"]],
        "filters": spec["filters"], "sections": spec["sections"], "theme": spec.get("theme", {}),
        "editing": "draft" if draft else "version",
        "draft": {k: draft[k] for k in ("saved_at", "saved_by", "saved_by_history", "contributors", "checked")}
        if draft else None,
        "token": token(draft),
        "problems": problems(spec),
        "pictures": {"taken_at": NOW, "dashboard": 7, "width": 1440, "load_ms": 4200, "missing": [],
                     "console_errors": [],
                     "slots": {c["slot"]: {"chart_id": 100 + n, "width": 300, "height": 200, "drawn": True,
                                           "error": None} for n, c in enumerate(spec["components"])}},
        "diff": diff(state["spec"], spec) if draft else [],
        "what_changed": what_changed(),
        "versions": [version_entry(v, number) for v in state["versions"]],
        "publish_targets": targets,
        # only what this stand-in's copilot acts on: a chip it would answer « Not understood » to is not offered
        "ask": ASKS,
        "visualizations": [
            {"id": kind, "status": "available", "needs": {"metric": True},
             "slots": [s for s, b in TEMPLATE["slots"].items() if kind in b["accepts"]],
             "purposes": sorted({b["purpose"] for b in TEMPLATE["slots"].values() if kind in b["accepts"]})}
            for kind in ("big_number", "line", "area", "bar", "histogram", "pie", "table", "map")]
        + [{"id": "TelecomQoEChart", "status": "approved_not_installed", "needs": {"metric": True},
            "slots": [], "purposes": []}],
        "filter_options": [
            {"column": "date", "role": "time", "label": "Date", "datasets": ["cem.qoe_daily"], "used": True,
             "reaches_every_chart": True},
            {"column": "region", "role": "dimension", "label": "Region", "datasets": ["cem.qoe_daily"],
             "used": True, "reaches_every_chart": True},
            {"column": "rat", "role": "dimension", "label": "RAT", "datasets": ["cem.qoe_daily"],
             "used": True, "reaches_every_chart": True},
            {"column": "site", "role": "dimension", "label": "Site", "datasets": ["cem.qoe_site_daily"],
             "used": False, "reaches_every_chart": False}],
        "security": {"audience": ["bi_developer", "bi_release_manager", "bi_reviewer", "cem_analyst"],
                     "row_rules": [{"role": "cem_regional_analyst", "dataset": "cem.qoe_daily",
                                    "clause": "region in ('Oriental')"}],
                     "classifications": ["internal"],
                     "uncertified": sorted(m for m, body in METRICS.items() if not body["certified"])},
        "free_slots": [{"slot": slot, "purpose": body["purpose"], "accepts": body["accepts"],
                        "mandatory": body["mandatory"], "section": section_of(slot)}
                       for slot, body in TEMPLATE["slots"].items() if slot not in held],
    }


# ── the copilot: a proposal of the engine's own shape, never a change ───────────────────────────────────────
ASKS = ["make the trend weekly", "show only the top 5 regions", "what is the QoE Score?"]


def current() -> dict:
    return copy.deepcopy((state["draft"] or {}).get("spec") or state["spec"])


def proposed(asked: str, spec: dict, changes: list[dict], touches: dict, **more) -> dict:
    return {"request": asked, "read_by": "none (deterministic copilot)", "understood": True,
            "plan": "; ".join(c["says"] for c in changes), "summary": "; ".join(c["says"] for c in changes),
            "changes": changes, "spec": spec, "touches": touches,
            "validation": {"passed": True, "checks": 42, "failures": [], "warnings": []},
            "problems": [], "unresolved": [], "answer": None, "examples": [], "inline": {}, **more}


def proposal(body: dict) -> dict:
    """The engine's reading of a request is tested against the real registry (test_studio_copilot.py); what
    is held here is that the workspace shows a proposal, applies it by hand, and refuses in words."""
    spec = current()
    asked = str(body.get("request") or "").strip()
    if "weekly" in asked:
        for one in spec["components"]:
            if one["slot"] == "trend_1":
                one["options"] = {**one.get("options", {}), "time_grain": "P1W"}
        return proposed(asked, spec, [{"kind": "option", "slot": "trend_1",
                                       "says": "QoE Score, daily trend is read by week (P1D → P1W)"}],
                        {"metrics": ["cem.qoe_score"], "datasets": ["cem.qoe_daily"], "slots": ["trend_1"]})
    if "top 5" in asked:
        for one in spec["components"]:
            if one["slot"] == "ranking_1":
                one["options"] = {**one.get("options", {}), "row_limit": 5}
        return proposed(asked, spec, [{"kind": "option", "slot": "ranking_1",
                                       "says": "Top regions by QoE shows the top 5 rows"}],
                        {"metrics": ["cem.qoe_score"], "datasets": ["cem.qoe_daily"], "slots": ["ranking_1"]})
    if asked.lower().startswith("what is"):
        return {"request": asked, "read_by": "none (deterministic copilot)", "understood": True, "plan": "",
                "summary": "an answer, and nothing proposed", "touches": {}, "validation": {}, "problems": [],
                "unresolved": [], "examples": [], "inline": {},
                "answer": f"QoE Score: {METRICS['cem.qoe_score']['documentation']} "
                          f"({METRICS['cem.qoe_score']['expression']}), certified, owned by CEM."}
    # « Not understood »: no `changes` and no `spec` keys at all, as copilot.Proposal sends a refusal
    return {"request": asked, "read_by": "none (deterministic copilot)", "understood": False, "plan": "",
            "summary": "nothing is proposed", "touches": {}, "validation": {}, "problems": [], "answer": None,
            "inline": {}, "examples": ASKS[:2],
            "unresolved": [f"« {asked} » was not recognised: this copilot is deterministic — no language model "
                           "has been chosen for this kit — so it understands a short list."]}


def composed(body: dict) -> dict:
    """« Add a chart here »: the chart the gallery or the empty slot asked for, placed on its slot."""
    spec, slot, metric = current(), body.get("slot"), body.get("metric")
    if slot not in TEMPLATE["slots"] or any(c["slot"] == slot for c in spec["components"]):
        return {"request": f"add {metric} on {slot}", "read_by": "the Studio's own form", "understood": False,
                "plan": "", "summary": "nothing is proposed", "touches": {}, "validation": {}, "problems": [],
                "answer": None, "inline": {}, "examples": [], "unresolved": [f"{slot} is not a free slot"]}
    kind = body.get("type") or TEMPLATE["slots"][slot]["accepts"][0]
    spec["components"].append({"slot": slot, "type": kind, "metric": metric, "dataset": "cem.qoe_daily",
                               "options": {}, **({"dimension": "region"} if kind in ("map", "table", "bar") else {})})
    # a layout the specification carries gets the template's own place for the slot (layout.py refuses a
    # chart with no place on it)
    for template_row in TEMPLATE["rows"]:
        place = next((p for p in template_row["slots"] if p["id"] == slot), None)
        row = next((r for r in spec.get("layout") or [] if r["row"] == template_row["row"]), None)
        if place and row:
            row["slots"].append(dict(place))
    name = METRICS.get(metric, {}).get("name", metric)
    return {**proposed(f"add {metric} on {slot}", spec,
                       [{"kind": "add", "slot": slot, "says": f"a {kind} of {name} on {slot}"}],
                       {"metrics": [metric], "datasets": ["cem.qoe_daily"], "slots": [slot]}),
            "read_by": "the Studio's own form"}


def altered(body: dict) -> dict:
    """An inspector field changed (Engineer): the proposal, with what each field would become under it."""
    spec, slot = current(), body.get("slot")
    asked = {k: v for k, v in body.items() if k != "slot" and v}
    cleared = [k for k, v in body.items() if k == "dimension" and v == ""]
    inline, changes = {}, []
    for one in spec["components"]:
        if one["slot"] != slot:
            continue
        for name, value in [*asked.items(), *[(name, None) for name in cleared]]:
            before = one.get(name)
            if value is None:
                one.pop(name, None)
            else:
                one[name] = value
            says = f"{name}: {before or '—'} → {value or 'none'}"
            inline[name] = {"before": before, "after": value, "accepted": True, "says": says}
            changes.append({"kind": "option", "slot": slot, "says": f"{slot} {says}", "field": name})
    return {**proposed(f"change {slot}", spec, changes, {"metrics": [], "datasets": [], "slots": [slot]},
                       inline=inline), "read_by": "the Studio's own controls"}


# ── lineage: the one call « Where this number comes from » and the Data screen read (aibi/lineage.py) ───────
def tests(*named: tuple[str, str]) -> dict:
    items = [{"name": name, "status": status} for name, status in named]
    failed = sum(i["status"] == "fail" for i in items)
    return {"status": "fail" if failed else "pass", "total": len(items), "passed": len(items) - failed,
            "failed": failed, "warned": 0, "not_run": 0, "items": items}


# dbt's own graph, as the prod build left it. One test fails on purpose: a status the page shows must be the
# one dbt recorded, never a « pass » written by hand (view.js once drew every test as passed)
MODELS = [
    {"kind": "model", "id": "mart_cem_qoe_daily", "label": "mart_cem_qoe_daily", "known": True,
     "unique_id": "model.sharpsight_bi.mart_cem_qoe_daily", "environment": "prod", "relation": "bi.mart_cem_qoe_daily",
     "certified": True, "status": "success", "path": "models/marts/cem/mart_cem_qoe_daily.sql",
     "description": "Quality of experience per day, region and radio access technology.",
     "docs": "#!/model/model.sharpsight_bi.mart_cem_qoe_daily",
     "parents": ["model.sharpsight_bi.int_cem__qoe_site_daily"],
     "tests": tests(("not_null_mart_cem_qoe_daily_date", "pass"),
                    ("unique_combination_mart_cem_qoe_daily_date__region__rat", "pass"))},
    {"kind": "model", "id": "int_cem__qoe_site_daily", "label": "int_cem__qoe_site_daily", "known": True,
     "unique_id": "model.sharpsight_bi.int_cem__qoe_site_daily", "environment": "prod",
     "relation": "bi.int_cem__qoe_site_daily", "certified": False, "status": "success",
     "path": "models/intermediate/cem/int_cem__qoe_site_daily.sql",
     "description": "Quality of experience per day, site and radio access technology.",
     "docs": "#!/model/model.sharpsight_bi.int_cem__qoe_site_daily",
     "parents": ["model.sharpsight_bi.stg_cem__site_kpi_daily"],
     "tests": tests(("not_null_int_cem__qoe_site_daily_qoe_score", "pass"),
                    ("accepted_range_int_cem__qoe_site_daily_qoe_score__5__1", "fail"))},
    {"kind": "source", "id": "cem_landing.site_kpi_daily", "label": "cem_landing.site_kpi_daily", "known": True,
     "unique_id": "source.sharpsight_bi.cem_landing.site_kpi_daily", "environment": "prod",
     "relation": "cem_landing.site_kpi_daily", "certified": None,
     "description": "One row per day, site and radio access technology.",
     "docs": "#!/source/source.sharpsight_bi.cem_landing.site_kpi_daily", "parents": [],
     "tests": tests(("source_not_null_cem_landing_site_kpi_daily_kpi_date", "pass"))},
]
DATASET_NODE = {"kind": "dataset", "id": "cem.qoe_daily", "label": "CEM QoE Daily", "certified": True,
                "environment": "prod", "relation": "bi.mart_cem_qoe_daily", "owner": "CEM",
                "model": "mart_cem_qoe_daily", "generated_for": None}
WHERE = "/sharpsight/data-models/?model=mart_cem_qoe_daily"


def lineage(kind: str, ident: str) -> dict | None:
    if kind == "chart":
        slot = ident.partition(":")[2]
        one = next((c for c in current()["components"] if c["slot"] == slot), None)
        if one is None:
            return None
        metric = METRICS.get(one.get("metric") or "", {})
        chain = [{"kind": "dashboard", "id": PROJECT, "label": "CEM QoE", "url": "/dashboard",
                  "status": (latest() or {}).get("status"), "version": (latest() or {}).get("version")},
                 {"kind": "chart", "id": slot, "label": one.get("title") or slot, "type": one["type"]},
                 {"kind": "metric", "id": one.get("metric"), "label": metric.get("name"),
                  "certified": metric.get("certified"), "owner": metric.get("owner"), "version": "1.0",
                  "expression": metric.get("expression"), "aggregation": metric.get("aggregation"),
                  "documentation": metric.get("documentation"), "file": f"metrics/{one.get('metric')}.yaml"},
                 DATASET_NODE, MODELS[0]]
        return {"kind": "chart", "id": ident, "chain": chain, "upstream": MODELS[1:], "sources": MODELS[2:],
                "nodes": chain + MODELS[1:], "edges": [], "governed": True, "flags": [],
                "model": "mart_cem_qoe_daily", "data_models_url": WHERE}
    if kind == "dataset":
        return {"kind": "dataset", "id": ident, "dataset": {**DATASET_NODE, "id": ident}, "model": "mart_cem_qoe_daily",
                "upstream": MODELS[1:], "metrics": sorted(METRICS), "dashboards": [], "chain": None,
                "nodes": [{**DATASET_NODE, "id": ident}, *MODELS], "edges": [], "data_models_url": WHERE}
    if kind == "dashboard":
        return {"kind": "dashboard", "id": ident, "charts": [], "flags": []}
    return None


DATASETS = [
    {"id": "cem.qoe_daily", "name": "CEM QoE Daily", "certified": True, "owner": "CEM", "domain": "cem",
     "kind": "fact", "grain": ["event_date", "region", "rat"], "relation": "bi.mart_cem_qoe_daily",
     "description": "Daily QoE aggregated by region and technology, with active and degraded users."},
    {"id": "cem.region", "name": "Regions", "certified": True, "owner": "Reference data", "domain": "cem",
     "kind": "dimension", "grain": ["region_id"], "relation": "bi.dim_region",
     "description": "The regions, as the network names them."},
    {"id": "cem.qoe_site_daily", "name": "QoE by site", "certified": False, "owner": "CEM", "domain": "cem",
     "kind": "fact", "grain": ["event_date", "site"], "relation": "bi.int_cem__qoe_site_daily",
     "description": "QoE per site — not certified yet."},
]
COLUMNS = {
    "event_date": {"type": "date", "role": "time", "classification": "internal", "physical_type": "date",
                   "readable": True},
    "region_id": {"type": "string", "role": "dimension", "classification": "internal",
                  "physical_type": "varchar", "readable": True},
    "technology": {"type": "string", "role": "dimension", "classification": "internal",
                   "physical_type": "varchar", "readable": True},
    "active_users": {"type": "integer", "role": "measure", "classification": "internal",
                     "physical_type": "bigint", "readable": True},
    "avg_qoe_score": {"type": "number", "role": "measure", "classification": "internal",
                      "physical_type": "numeric", "readable": True},
    "msisdn_hash": {"type": "string", "role": "identifier", "classification": "restricted",
                    "physical_type": "varchar", "readable": False},
}


# ── the tiles: a chart in place of a chart's photograph ─────────────────────────────────────────────────────
def tile(slot: str) -> bytes:
    """The real tiles are cut out of a picture of the real dashboard, which Superset drew (aibi/picture.py).
    There is no Superset here, so these are drawn — as SVG, from the standard library — to LOOK like what
    Superset draws, because a canvas of flat rectangles says nothing about whether the workspace reads well.
    Nothing about them is data: every number below is invented."""
    kind, colour = STAND_IN.get(slot, ("line", "#0972BC"))
    if kind == "big_number":
        label, value, delta, up = BIG.get(slot, ("", "0", "", True))
        spark = " ".join(f"{6 + n * 13},{44 - v * 0.3:.0f}" for n, v in enumerate(SPARK))
        body = f"""
          <text x="6" y="18" font-size="11" fill="#8A94A6">{label}</text>
          <text x="6" y="46" font-size="30" font-weight="700" fill="#1F2430">{value}</text>
          <text x="6" y="64" font-size="11" fill="{'#37A15E' if up else '#D64545'}">
            {'↑' if up else '↓'} {delta}</text>
          <polyline points="{spark}" fill="none" stroke="{colour}" stroke-width="2"
            transform="translate(118, 14)" opacity=".85"/>"""
        return _svg(220, 80, body)
    if kind == "line":
        points = " ".join(f"{10 + n * 17},{86 - v * 0.62:.0f}" for n, v in enumerate(TREND))
        body = f"""
          {_grid(300, 110)}
          <polygon points="10,96 {points} {10 + (len(TREND) - 1) * 17},96" fill="{colour}" opacity=".12"/>
          <polyline points="{points}" fill="none" stroke="{colour}" stroke-width="2.4"/>
          <text x="10" y="107" font-size="8" fill="#8A94A6">Jan 1</text>
          <text x="265" y="107" font-size="8" fill="#8A94A6">Jan 31</text>"""
        return _svg(300, 112, body)
    if kind == "histogram":
        bars = "".join(
            f'<rect x="{14 + n * 22}" y="{92 - v * 0.8:.0f}" width="15" height="{v * 0.8:.0f}" rx="2"'
            f' fill="{colour}" opacity="{0.45 + n * 0.06:.2f}"/>' for n, v in enumerate(SPREAD))
        return _svg(200, 112, _grid(200, 110) + bars)
    if kind == "bar":
        rows = "".join(
            f'<text x="4" y="{20 + n * 22}" font-size="9" fill="#5B6472">{name}</text>'
            f'<rect x="66" y="{11 + n * 22}" width="{v * 1.7:.0f}" height="11" rx="3" fill="{colour}"'
            f' opacity="{0.95 - n * 0.13:.2f}"/>' for n, (name, v) in enumerate(REGIONS))
        return _svg(240, 118, rows)
    return _svg(200, 110, f'<rect x="8" y="8" width="184" height="94" rx="6" fill="{colour}" opacity=".2"/>')


def _svg(width: int, height: int, body: str) -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}"'
            f' height="{height}" font-family="Inter, sans-serif">{body}</svg>').encode()


def _grid(width: int, height: int) -> str:
    return "".join(f'<line x1="8" y1="{y}" x2="{width - 8}" y2="{y}" stroke="#F0F2F5"/>'
                   for y in range(20, height - 10, 22))


STAND_IN = {"kpi_1": ("big_number", "#0972BC"), "kpi_2": ("big_number", "#26ABA8"),
            "kpi_3": ("big_number", "#F2B72D"), "kpi_4": ("big_number", "#37A15E"),
            "trend_1": ("line", "#0972BC"), "distribution_1": ("histogram", "#26ABA8"),
            "ranking_1": ("bar", "#0972BC"), "map_1": ("table", "#5B6472")}
BIG = {"kpi_1": ("QoE Score", "92.4", "3.2% vs last month", True),
       "kpi_2": ("Active users", "1.24M", "12.6% vs last month", True),
       "kpi_3": ("Degraded users", "56.2K", "8.4% vs last month", False),
       "kpi_4": ("Degraded rate", "4.5%", "0.3 pt vs last month", False)}
SPARK = [38, 44, 41, 52, 48, 60, 57, 66]
TREND = [52, 61, 58, 70, 66, 74, 71, 80, 77, 85, 82, 90, 87, 94, 91, 99, 96]
SPREAD = [18, 34, 58, 86, 104, 92, 61, 37]
REGIONS = [("Rabat", 94), ("Casablanca", 91), ("Tanger", 88), ("Fès", 85), ("Agadir", 81)]

# Superset's own dashboard, as Preview opens it in the same tab: enough to see that it went there
DASHBOARD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>CEM QoE Overview</title></head>
<body style="font: 13px Inter, sans-serif; padding: 16px"><h2 id="dev-dashboard">CEM QoE Overview · DEV</h2>
<p>Superset draws the dashboard here. This page is the preview's stand-in for it.</p></body></html>
"""

PAGE = """<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><title>SharpSight Studio — preview</title>
<link rel="stylesheet" href="/studio.css"><link rel="stylesheet" href="/review.css">
<style>body {{ margin: 0; background: #F5F6F9; }} #bar {{ height: 40px; box-sizing: border-box; background: #0972BC;
color: #fff; padding: 11px 20px; font: 13px Inter, sans-serif; }}</style></head>
<body><div id="bar">Superset's own top bar stands here · signed in as {user} · this page is studio/web/preview.py,
 not Superset</div>
<main id="sharpsight-studio" data-project="{project}" data-user="{user}" data-locale="{lang}" data-review="{review}"
 data-csrf="preview"></main>
<script type="application/json" id="sharpsight-links">{links}</script>
<script type="module" src="/studio.js"></script></body></html>
"""
LINKS = [{"name": "Projects", "href": "/sharpsight/projects/"},
         {"name": "Data models", "href": "/sharpsight/data-models/"}]


class Refused(Exception):
    """A refusal, said as the engine would say it: a status and a sentence."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# ── the decisions: bound to the version and its package, the person read from the session ───────────────────
DECISION_KEYS = {"target", "sha256", "comment", "confirm", "step_up"}


def admit(version: str, body: dict, act: str, step_up: bool) -> dict:
    """Everything a decision must pass before it moves anything, in main.py::_admit's order: the body's own
    keys, the version being the latest, the package being the one shown, who may, then the password."""
    extra = set(body) - DECISION_KEYS
    if extra:
        # the real body models take no other field, and none of these may name who decides
        raise Refused(422, f"a decision carries only {', '.join(sorted(DECISION_KEYS))}, "
                           f"not {', '.join(sorted(extra))}")
    record = next((v for v in state["versions"] if v["version"] == version), None)
    if record is None:
        raise Refused(404, f"{PROJECT} has no version {version}")
    last = latest()
    if last["version"] != version:
        raise Refused(409, f"this version changed since you opened it: {version} was superseded by "
                           f"{last['version']}, and only the latest version is decided on. Nothing was decided.")
    if str(body.get("sha256") or "").lower() != record["package"]["sha256"]:
        raise Refused(409, "this version changed since you opened it: its package is not the one you were shown "
                           f"(sha256 {record['package']['sha256'][:12]}…). Reload it and decide again. "
                           "Nothing was decided.")
    if act == "reject" and len(str(body.get("comment") or "").strip()) < 3:
        raise Refused(409, "sending a version back needs a comment saying what to change")
    said = explain(act, record)
    if said:
        raise Refused(409 if "needs" in said and "it needs bi." not in said else 403, said)
    if act == "approve_prod" and (body.get("confirm") is not True or not str(body.get("comment") or "").strip()):
        raise Refused(409, "approving for PROD needs your confirmation and a comment")
    if step_up:
        if state["step_up_failures"] >= 5:
            raise Refused(429, "five wrong passwords in fifteen minutes: try again later. Nothing was decided.")
        if body.get("step_up") != PASSWORD:
            state["step_up_failures"] += 1
            raise Refused(401, "that is not your Superset password. Nothing was decided.")
        state["step_up_failures"] = 0
    if state["busy"]:
        raise Refused(409, "a generation or a publication is running on this BI engine, and decisions are taken "
                           "one at a time: try again when it ends. Nothing was decided.")
    return record


def decide(version: str, act: str, body: dict) -> tuple[int, dict]:
    user = who()["user"]
    state["decisions"].append({"act": act, "version": version, "body": copy.deepcopy(body)})
    if act == "publish":
        target = str(body.get("target") or "PROD")
        record = admit(version, body, "publish", True)
        if target != "PROD" and not state["targets"]:
            raise Refused(409, f"No other Superset is called « {target} »; this kit knows none.")
        run = {"id": uuid.uuid4().hex[:12], "status": "running", "version": version, "polled": 0, "target": target,
               "user": user, "error": None,
               "steps": [{"number": 1, "key": "publish", "title": f"Publish to {target}", "status": "running"}]}
        state["runs"][run["id"]] = run
        state["busy"] = run["id"]
        return 202, {"run_id": run["id"], "request_id": run["id"], "status": "running", "version": version,
                     "target": target}
    if act == "reject":
        record = admit(version, body, "reject", False)
        record["approvals"].append(approval("UAT" if record["status"] == "READY_FOR_REVIEW" else "PROD", "rejected",
                                            user, record, str(body.get("comment")).strip()))
        record["status"] = "DRAFT" if record["status"] == "READY_FOR_REVIEW" else "UAT_FAILED"
        record["history"].append(change(record["status"], user, str(body.get("comment")).strip()))
        return 200, {"decided": "sent back", **version_entry(record, record["version"])}
    target = body.get("target") if body.get("target") in ("UAT", "PROD") else "UAT"
    act = "approve_uat" if target == "UAT" else "approve_prod"
    record = admit(version, body, act, target == "PROD")
    record["approvals"].append(approval(target, "approved", user, record, str(body.get("comment") or "")))
    if target == "UAT":
        # UAT goes on at once, inside the approval: one Superset, so UAT is a gate in place (ADR 0017)
        record["history"] += [change("APPROVED_FOR_UAT", user, "approved for UAT"),
                              change("UAT", "system", "package verified; in UAT")]
        record["status"] = "UAT"
    else:
        record["history"].append(change("APPROVED_FOR_PROD", user, "approved for PROD"))
        record["status"] = "APPROVED_FOR_PROD"
    return 200, {"decided": "approved", "target": target, **version_entry(record, record["version"])}


def read_run(run_id: str) -> dict | None:
    """A run, as GET /runs/{id} answers it. A publication is seen running once, then it ends: the page must
    follow it, not assume it."""
    run = state["runs"].get(run_id)
    if run is None:
        return None
    run["polled"] += 1
    if run["status"] == "running" and run["polled"] > 1:
        record = next(v for v in state["versions"] if v["version"] == run["version"])
        if run.get("kind") != "commit" and run["target"] == "PROD":
            record["approvals"].append(approval("PROD", "published", run["user"], record))
            record["history"].append(change("PROD", run["user"], "published: package verified, marks applied, "
                                                                 "who gets in probed"))
            record["status"] = "PROD"
        run["status"], run["steps"][0]["status"] = "succeeded", "done"
        run["steps"][0]["summary"] = {"status": record["status"], **step(record, record["version"])}
        state["busy"] = None
    return {k: v for k, v in run.items() if k not in ("polled",)}


def commit(body: dict) -> dict:
    """Submit for review: the draft becomes the next version, In review, with everyone who saved it."""
    draft = state["draft"]
    if not draft:
        raise Refused(409, "Nothing to submit: save a change first.")
    if not draft["checked"]["passed"]:
        raise Refused(409, "the last save's checks failed: the version is not marked ready")
    if explain("edit", latest()):
        raise Refused(403, explain("edit", latest()))
    state["commits"].append(copy.deepcopy(body))
    major, minor, _ = (int(n) for n in latest()["version"].split("."))
    number = f"{major}.{minor + 1}.0"
    spec = copy.deepcopy(draft["spec"])
    spec["dashboard"]["version"] = number
    record = made(number, spec, contributors=draft["contributors"])
    if body.get("comment"):
        record["history"][-1]["note"] += f" — « {body['comment']} »"
    state["versions"].append(record)
    state["spec"], state["draft"] = spec, None
    run = {"id": uuid.uuid4().hex[:12], "kind": "commit", "status": "running", "version": number, "polled": 1,
           "target": None, "user": who()["user"], "error": None,
           "steps": [{"number": 1, "key": "commit", "title": "Check, commit and package", "status": "running"}]}
    state["runs"][run["id"]] = run
    return {"run_id": run["id"], "status": "running"}


def save(body: dict) -> dict:
    """PUT draft: the token, then the draft kept with who saved it, and the level-1 report it answers with."""
    if explain("edit", latest()):
        raise Refused(403, explain("edit", latest()))
    if body.get("token") != token(state["draft"]):
        raise Refused(409, "this draft was saved by someone else since the page was opened: reload it, or compare "
                           f"the two. The page has {body.get('token')}, the project has {token(state['draft'])}.")
    spec = body.get("spec") or {}
    if not isinstance(spec.get("components"), list) or "dashboard" not in spec:
        raise Refused(422, "this is not a specification")
    state["saves"].append(copy.deepcopy(body))
    before = state["draft"] or {}
    user = who()["user"]
    history = list(before.get("saved_by_history") or []) + [{"by": user, "at": NOW}]
    contributors = sorted(set(before.get("contributors") or []) | {one["by"] for one in history})
    report = level_one(spec)
    state["draft"] = {"spec": copy.deepcopy(spec), "saved_at": NOW, "saved_by": user, "saved_by_history": history,
                      "contributors": contributors,
                      "checked": {"at": NOW, **{k: report["summary"][k] for k in
                                                ("passed", "checks", "failures", "warnings")},
                                  "problems": len(report["problems"])}}
    return {"token": token(state["draft"]), "saved_at": NOW, "saved_by": user, "contributors": contributors,
            "problems": report["problems"], "layout_of": "specification" if spec.get("layout") else "template",
            "validation": report}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: ANN002 — quiet; the point is the page, not the log
        pass

    def _send(self, code: int, body: bytes, kind: str, cookie: str | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, body) -> None:  # noqa: ANN001
        # the extension's API answers { result } and refuses with { message }, as studio/web/api.js reads it
        said = {"message": body} if code >= 400 else {"result": body}
        self._send(code, json.dumps(said).encode(), "application/json")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            return {}

    def _as(self) -> None:
        """The person the page was opened as: the cookie a ?role= set, as Superset's session would be."""
        cookie = self.headers.get("Cookie") or ""
        role = next((part.split("=", 1)[1] for part in cookie.split("; ") if part.startswith("preview_role=")), None)
        if role in ROLES and role != state.get("role"):
            reset(role)

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path, query = parts.path, {k: v[-1] for k, v in parse_qs(parts.query).items()}
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path in ("/", "/index.html"):
            with lock:
                if "role" in query or "gate" in query or "targets" in query:
                    reset(query.get("role", state.get("role", "developer")), query.get("gate"),
                          query.get("targets") == "1")
                if query.get("mode") in ("analyst", "engineer"):
                    preferences[who()["user"]] = query["mode"]
            page = PAGE.format(lang="fr" if query.get("lang") == "fr" else "en", user=who()["user"], project=PROJECT,
                               review="1" if query.get("review") == "1" else "0",
                               links=json.dumps(LINKS).replace("<", "\\u003c"))
            return self._send(200, page.encode(), "text/html; charset=utf-8",
                              cookie=f"preview_role={state['role']}; Path=/; SameSite=Strict")
        if path == "/dashboard":
            return self._send(200, DASHBOARD.encode(), "text/html; charset=utf-8")
        if path.lstrip("/") in FILES:
            kind = "text/javascript" if path.endswith(".js") else "text/css"
            return self._send(200, (HERE / path.lstrip("/")).read_bytes(), f"{kind}; charset=utf-8")
        if not path.startswith(BASE):
            return self._json(404, "the preview has no answer for that")
        route = unquote(path[len(BASE):])
        with lock:
            self._as()
            try:
                return self._get(route)
            except Refused as refused:
                return self._json(refused.status, str(refused))

    def _get(self, route: str) -> None:
        user = who()["user"]
        if route == "/me/preferences":
            return self._json(200, {"user": user, "studio_mode": preferences.get(user, "analyst")})
        if route.startswith("/runs/"):
            run = read_run(route.rsplit("/", 1)[-1])
            return self._json(200, run) if run else self._json(404, "no such run")
        if route.startswith("/lineage/"):
            kind, _, ident = route[len("/lineage/"):].partition("/")
            found = lineage(kind, ident)
            return self._json(200, found) if found else self._json(404, f"nothing is known of {kind} {ident}")
        if route == "/datasets":
            return self._json(200, DATASETS)
        if route.startswith("/datasets/") and route.endswith("/lineage"):
            # the older call, for a page that does not know /lineage yet
            return self._json(200, {"dataset": route.split("/")[2], "model": "mart_cem_qoe_daily",
                                    "metrics": sorted(METRICS), "nodes": [
                                        {"name": m["id"], "resource_type": m["kind"], "relation": m["relation"],
                                         "tests": m["tests"]["items"], "path": m.get("path")} for m in MODELS]})
        if route.startswith("/datasets/"):
            found = next((one for one in DATASETS if one["id"] == route.split("/")[2]), DATASETS[0])
            return self._json(200, {**found, "columns": COLUMNS})
        if route == "/metrics":
            return self._json(200, [{"id": m, **{k: body[k] for k in ("name", "certified", "owner", "expression")},
                                     "documentation": body["documentation"], "dimensions": ["region", "rat"]}
                                    for m, body in METRICS.items()])
        if route == "/models":
            return self._json(200, [{"id": m, **body, "datasets": [DATASET_NODE]} for m, body in METRICS.items()])
        if route == "/targets":
            return self._json(200, [{"name": "run", "url": "https://bi.example.com", "gate": "UAT",
                                     "from_studio": True}] if state["targets"] else [])
        if not route.startswith(f"/projects/{PROJECT}/"):
            return self._json(404, f"no BI project {route.split('/')[2] if route.count('/') > 1 else route}")
        rest = route[len(f"/projects/{PROJECT}"):]
        if not who()["can"]:
            # GET studio and GET report need a factory capability (ADR 0026, « Reading »)
            raise Refused(403, f"{user} reads dashboards and the Data models page: the Studio, its versions and "
                               "their reports are for those who make a dashboard or decide on one")
        if rest == "/studio":
            return self._json(200, payload())
        if rest.startswith("/picture/"):
            return self._send(200, tile(rest.rsplit("/", 1)[-1]), "image/svg+xml; charset=utf-8")
        if rest == "/deployments":
            return self._json(200, [])
        if rest == "/report":
            record = latest()
            return self._json(200, {
                "version": record["version"], "status": record["status"], "created_at": record["created_at"],
                "created_by": record["created_by"], "dashboard": {"id": 7},
                "package": {"file": record["package"]["file"], "sha256": record["package"]["sha256"]},
                "validation": {"checks": [
                    {"category": "data", "name": "every chart's query succeeds", "status": "pass",
                     "subject": "7 charts", "detail": ""},
                    {"category": "security", "name": "a reader sees only its rows", "status": "pass",
                     "subject": "probe account", "detail": ""},
                    {"category": "visual", "name": "no label is clipped", "status": "warn",
                     "subject": "ranking_1", "detail": "« Casablanca-Settat » is cut by 3 px"},
                    {"category": "performance", "name": "the dashboard loads under 10 s", "status": "pass",
                     "subject": "4.2 s", "detail": ""}]}})
        if rest.startswith("/versions/") and rest.endswith("/package"):
            return self._send(200, b"PK\x05\x06" + b"\0" * 18, "application/zip")
        if rest == "/changes":
            return self._json(200, {"same_as_validated": True, "charts": [], "why_not": None,
                                    "on_the_dashboard": [], "would_take": []})
        return self._json(404, "the preview has no answer for that")

    def _write(self, method: str) -> None:
        route = unquote(urlsplit(self.path).path)
        if not route.startswith(BASE):
            return self._json(404, "the preview has no answer for that")
        route, body = route[len(BASE):], self._body()
        if self.headers.get("X-CSRFToken") != "preview":
            # the extension's API is csrf_exempt = False: a write without Superset's token is refused
            return self._json(400, "The CSRF token is missing.")
        with lock:
            self._as()
            try:
                return self._route(method, route, body)
            except Refused as refused:
                return self._json(refused.status, str(refused))

    def _route(self, method: str, route: str, body: dict) -> None:
        if route == "/me/preferences" and method == "PUT":
            mode = body.get("studio_mode")
            if mode not in ("analyst", "engineer"):
                raise Refused(422, "studio_mode is analyst or engineer")
            state["preferences_put"].append(copy.deepcopy(body))
            preferences[who()["user"]] = mode
            return self._json(200, {"user": who()["user"], "studio_mode": mode})
        rest = route[len(f"/projects/{PROJECT}"):] if route.startswith(f"/projects/{PROJECT}/") else None
        if rest is None:
            return self._json(404, "the preview has no answer for that")
        if method == "PUT" and rest == "/draft":
            return self._json(200, save(body))
        if method == "DELETE" and rest == "/draft":
            had, state["draft"] = state["draft"], None
            return self._json(200, {"discarded": bool(had), "token": "none", "restored": None})
        if method != "POST":
            return self._json(405, "not this way")
        if rest == "/draft/commit":
            return self._json(202, commit(body))
        if rest == "/pictures":
            return self._json(200, payload()["pictures"])
        if rest in ("/propose", "/compose", "/alter"):
            return self._json(200, {"/propose": proposal, "/compose": composed, "/alter": altered}[rest](body))
        if rest.startswith("/versions/"):
            _, _, version, *what = rest.split("/")
            act = {("decisions", "approve"): "approve", ("decisions", "reject"): "reject",
                   ("publish",): "publish"}.get(tuple(what))
            if act:
                code, said = decide(version, act, body)
                return self._json(code, said)
        return self._json(404, "the preview has no answer for that")

    def do_PUT(self) -> None:  # noqa: N802
        self._write("PUT")

    def do_POST(self) -> None:  # noqa: N802
        self._write("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._write("DELETE")


# ── the payload's shape, against one the real engine wrote ──────────────────────────────────────────────────
# Where a dictionary is keyed by the data rather than by the shape — a slot, a refused act, a field of the
# specification, what a visualization needs — its keys are not compared: they say which project it is.
KEYED_BY_DATA = {"spec", "project.why_not", "may_be_empty", "empty_refusal", "template.slots", "pictures.slots",
                 "components[].options", "visualizations[].needs", "draft.checked", "versions[].approvals[].policy"}


def _merge(items: list) -> object:
    """Every element of a list, read as one: the union of the keys of its dictionaries, each value merged the
    same way, so that a key one element has and another lacks is still compared."""
    dicts = [one for one in items if isinstance(one, dict)]
    if not dicts:
        lists = [one for one in items if isinstance(one, list)]
        return [x for one in lists for x in one] if lists else next((one for one in items if one is not None), None)
    keys = {k for one in dicts for k in one}
    return {k: _merge([one[k] for one in dicts if k in one]) for k in keys}


def shape(real: object, mine: object, where: str = "") -> list[str]:
    """Where the stand-in's payload and the real one differ in their keys, as sentences. Values are not
    compared, nor is a null against a dictionary (a draft that exists in one and not the other)."""
    if where in KEYED_BY_DATA:
        return []
    if isinstance(real, dict) and isinstance(mine, dict):
        said = []
        lacks, adds = sorted(set(real) - set(mine)), sorted(set(mine) - set(real))
        if lacks:
            said.append(f"{where or 'the payload'}: the preview lacks {', '.join(lacks)}")
        if adds:
            said.append(f"{where or 'the payload'}: the preview adds {', '.join(adds)}, which the engine does not send")
        for key in sorted(set(real) & set(mine)):
            said += shape(real[key], mine[key], f"{where}.{key}" if where else key)
        return said
    if isinstance(real, list) and isinstance(mine, list):
        return shape(_merge(real), _merge(mine), f"{where}[]")
    if real is not None and mine is not None and isinstance(real, (dict, list)) != isinstance(mine, (dict, list)):
        return [f"{where}: the engine sends a {type(real).__name__}, the preview a {type(mine).__name__}"]
    return []


def keys_against(path: str) -> list[str]:
    """The payload as each person would be served it, against the real payload saved in `path` (a /studio
    answer, bare or as { result })."""
    real = json.loads(Path(path).read_text(encoding="utf-8"))
    real = real.get("result", real) if isinstance(real, dict) else real
    said = []
    for role in ("developer", "reviewer", "release_manager"):
        reset(role)
        said += [f"as {ROLES[role]['user']}: {one}" for one in shape(real, payload())]
    reset("developer")
    return said


def main() -> int:
    parsed = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parsed.add_argument("--port", type=int, default=8099)
    parsed.add_argument("--shot", help="photograph Analyst, Engineer, Review and Publish: out.png becomes "
                                       "out-analyst.png, out-engineer.png, out-reviewer.png, out-release_manager.png")
    parsed.add_argument("--check", action="store_true",
                        help="drive the workspace in a browser and hold it to what it promises")
    parsed.add_argument("--keys", help="a real /studio payload (JSON): its keys are compared with the stand-in's")
    parsed.add_argument("--width", type=int, default=1600)
    # a browser of another build than this Playwright's own, when the machine has one (the kit's engine image
    # carries its own; a developer's machine may not)
    parsed.add_argument("--browser", default=None, help="the chromium executable to use, if not the default")
    arguments = parsed.parse_args()
    # ✓ and ✗ are printed: a Windows console's own code page has neither
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    reset("developer")
    failed = False
    if arguments.keys:
        found = keys_against(arguments.keys)
        print(f"the payload's keys against {arguments.keys}:", "the same" if not found else "")
        for one in found:
            print(f"  ✗ {one}")
        failed = bool(found)
        if not arguments.shot and not arguments.check:
            return 1 if failed else 0
    server = ThreadingHTTPServer(("127.0.0.1", arguments.port), Handler)
    if not arguments.shot and not arguments.check:
        print(f"the Studio, with a stand-in engine: http://127.0.0.1:{arguments.port}/ "
              f"(?role=reviewer, ?role=release_manager, ?role=reader)")
        server.serve_forever()
        return 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    from playwright.sync_api import sync_playwright

    address = f"http://127.0.0.1:{arguments.port}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--no-sandbox"], executable_path=arguments.browser)
        if arguments.shot:
            failed = shots(browser, address, arguments.shot, arguments.width) or failed
        if arguments.check:
            failed = check_all(browser, address, arguments.width) or failed
        browser.close()
    return 1 if failed else 0


def opened(browser, address: str, width: int, height: int = 1100):  # noqa: ANN001, ANN201 — Playwright objects
    """A fresh page — its own cookies and storage, as another browser — that records every console error,
    page error and browser dialog. The Studio asks nothing through window.prompt or confirm any more (ADR
    0026): a dialog opened is a promise broken, so it is answered and written down."""
    context = browser.new_context(viewport={"width": width, "height": height}, base_url=address,
                                  accept_downloads=True)
    page = context.new_page()
    page.problems = []
    # a refusal the check asks for (a wrong password, a stale version, a reader) is logged by the browser as a
    # failed resource; a 404 is not among them, so a file the page asks for and nobody serves still counts
    page.on("console", lambda m: page.problems.append(f"console: {m.text}") if m.type == "error"
            and not any(f"status of {code}" in m.text for code in (401, 403, 409, 422, 429)) else None)
    page.on("pageerror", lambda e: page.problems.append(f"page error: {e}"))
    page.on("dialog", lambda d: (page.problems.append(f"a browser dialog: {d.type} « {d.message} »"), d.dismiss()))
    return page


def shots(browser, address: str, out: str, width: int) -> bool:  # noqa: ANN001
    """Analyst, Engineer, the Review panel and the Publish panel, each a photograph and each without an error."""
    target = Path(out)
    failed = False
    for name, query, ready in [
            ("analyst", "/?role=developer&mode=analyst", ".ss-tile"),
            ("engineer", "/?role=developer&mode=engineer", ".ss-screens"),
            ("reviewer", "/?role=reviewer&mode=analyst", '[data-pane="review"] [data-decision="approve-uat"]'),
            ("release_manager", "/?role=release_manager&mode=analyst",
             '[data-pane="review"] [data-decision="publish-PROD"]')]:
        page = opened(browser, address, width)
        page.goto(address + query, wait_until="networkidle")
        try:
            page.wait_for_selector(ready, timeout=10000)
        except Exception as exc:  # noqa: BLE001 — what did not come is said, and the photograph still taken
            page.problems.append(f"{ready} never appeared: {str(exc).splitlines()[0]}")
        page.wait_for_timeout(400)
        path = target.with_name(f"{target.stem}-{name}{target.suffix or '.png'}")
        page.screenshot(path=str(path), full_page=True)
        tiles = page.eval_on_selector_all(".ss-tile", "nodes => nodes.map(n => n.dataset.slot)")
        print(f"{name}: {path} · {len(tiles)} tiles · errors: {'; '.join(page.problems) or 'none'}")
        failed = failed or bool(page.problems)
        page.context.close()
    return failed


# ── the promises ────────────────────────────────────────────────────────────────────────────────────────────
class Promises:
    """Each promise is said, and kept or broken: `--check` fails if one is broken."""

    def __init__(self) -> None:
        self.broken: list[str] = []

    def __call__(self, what: str, kept: bool, seen: object = None) -> bool:
        if kept:
            print(f"  ✓ {what}")
        else:
            # what was found instead, when the promise says what it looked at
            print(f"  ✗ {what}")
            if seen is not None:
                print(f"      found: {seen!r}")
            self.broken.append(what)
        return kept


def until(condition, seconds: float = 8.0) -> bool:  # noqa: ANN001
    """Wait for something the stand-in or the page will do in its own time — an autosave, a polled run.
    The server's lock is not held while it waits: a condition that asks the page something would otherwise
    wait on a page that waits on the server."""
    import time

    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        if condition():
            return True
        time.sleep(0.1)
    return bool(condition())


def text(page, selector: str) -> str:  # noqa: ANN001
    found = page.query_selector(selector)
    return found.inner_text() if found else ""


def count(page, selector: str) -> int:  # noqa: ANN001
    return page.eval_on_selector_all(selector, "n => n.length")


def land(page, address: str, query: str) -> None:  # noqa: ANN001
    """Open the page as someone, then take the ?role= off the address: going back to it, or reloading it,
    is then the same person's page again and not a fresh sign-in that would start the stand-in over."""
    page.goto(address + query, wait_until="networkidle")
    page.evaluate("() => history.replaceState(null, '', '/')")


def check_all(browser, address: str, width: int) -> bool:  # noqa: ANN001
    expect = Promises()
    problems: list[str] = []
    for name, run in [("Analyst, as dev.user", analyst), ("Engineer, as dev.user", engineer),
                      ("Review, as lead.reviewer", reviewer), ("Publish, as release.manager", release_manager),
                      ("Reading, as cem.analyst", reader)]:
        print(name)
        page = opened(browser, address, width)
        try:
            run(page, address, expect)
        except Exception as exc:  # noqa: BLE001 — a promise that could not even be tried is a broken one
            expect(f"{name}: the check ran to its end ({str(exc).splitlines()[0]})", False)
        problems += [f"{name}: {one}" for one in page.problems]
        page.context.close()
    print("console and page errors:", "; ".join(problems) if problems else "none")
    print(f"{len(expect.broken)} promise(s) broken" if expect.broken else "every promise kept")
    return bool(expect.broken or problems)


def analyst(page, address: str, expect: Promises) -> None:  # noqa: ANN001
    land(page, address, "/?role=developer&mode=analyst")
    page.wait_for_selector(".ss-tile")
    expect("the Studio opens in Analyst, the default",
           page.get_attribute("#sharpsight-studio", "data-mode") == "analyst"
           and page.get_attribute(".ss-modeswitch", "aria-checked") == "false")
    bar = text(page, ".ss-bar")
    expect("the header shows the step and its detail line, never the raw gate",
           text(page, ".ss-bar .ss-step") == "In review" and "Waiting for a reviewer" in bar
           and "READY_FOR_REVIEW" not in bar and page.get_attribute(".ss-bar .ss-step", "title") is None)
    rows = page.evaluate("() => [...document.querySelectorAll('.ss-row')].map(r => r.dataset.row + ': ' + "
                         "[...r.children].map(n => (n.dataset.slot || '·') + ' ' + n.style.getPropertyValue('--w'))"
                         ".join(', '))")
    expect("the canvas is drawn at Fit, at the template's own widths, an empty slot where nothing is",
           rows == ["kpis: kpi_1 3, kpi_2 3, kpi_3 3, kpi_4 3", "trend: trend_1 8, distribution_1 4",
                    "breakdown: ranking_1 6, map_1 6"]
           and "+ Add a chart here" in text(page, '.ss-empty[data-slot="map_1"]'))
    titles = page.eval_on_selector_all(".ss-tile header strong", "ns => ns.map(n => n.textContent)")
    expect("a tile shows its title, never its slot id",
           titles[:2] == ["QoE Score", "Active users"] and not any(t in TEMPLATE["slots"] for t in titles))
    expect("no width, height or park is offered, nor a row move, nor « Validate »",
           count(page, ".ss-grip, .ss-handle, .ss-rowbar, [title^='Wider'], [title^='Narrower']") == 0
           and "Validat" not in page.inner_text("#sharpsight-studio"))
    expect("Submit for review is there, and says in words why it cannot be sent yet",
           page.is_disabled('[data-command="submit"]')
           and text(page, "#submit-why") == "Nothing to submit: save a change first.")

    # ── the inspector: Title, Description, and where the number comes from ────────────────────────────────
    page.click('.ss-tile[data-slot="kpi_1"]')
    page.wait_for_selector(".ss-chain li")
    kinds = page.eval_on_selector_all(".ss-where .ss-chain li", "ns => ns.map(n => n.dataset.kind)")
    expect("selecting a chart gives one inspector: its title, its description, and no data fields",
           count(page, "#ss-in-title") == 1 and count(page, "#ss-in-desc") == 1 and count(page, "#ss-in-metric") == 0)
    expect("« Where this number comes from » is the chain metric → dataset → dbt model → … → source",
           kinds == ["metric", "dataset", "model", "model", "source"]
           and "SUM(qoe_score" in text(page, ".ss-where"))
    expect("with each model's test result as dbt recorded it, a failure included",
           page.eval_on_selector_all(".ss-where .ss-test", "ns => ns.map(n => n.dataset.status)")
           == ["pass", "fail", "pass"])
    link = page.query_selector('.ss-where a[data-command="data-models"]')
    expect("and « Open in Data models » opens that page at the model, in the same tab",
           link is not None and link.get_attribute("href") == WHERE and link.get_attribute("target") is None)

    # ── a save is the check: Save, then « Saved · checks passed », and the layout only when it moved ──────
    page.fill("#ss-in-title", "QoE score today")
    page.dispatch_event("#ss-in-title", "change")
    expect("an edit saves itself, and the save answers with its checks",
           until(lambda: bool(state["saves"]))
           and until(lambda: "checks passed" in text(page, '[data-command="save"]')))
    sent = state["saves"][-1]["spec"] if state["saves"] else {}
    expect("a title edit does not send a layout drawn from the canvas",
           sent.get("layout") in (None, []) and next((c.get("title") for c in sent.get("components", [])
                                                      if c["slot"] == "kpi_1"), None) == "QoE score today")
    expect("once saved and checked, Submit for review is offered",
           until(lambda: not page.is_disabled('[data-command="submit"]'), 5))

    # ── Remove chart, only where the slot may be empty, and Undo in the toast ─────────────────────────────
    page.click('.ss-tile[data-slot="trend_1"]')
    expect("a mandatory chart offers no « Remove chart »", count(page, '[data-command="remove"]') == 0)
    page.click('.ss-tile[data-slot="kpi_2"]')
    page.click('[data-command="remove"]')
    gone = count(page, '.ss-tile[data-slot="kpi_2"]') == 0 and count(page, '.ss-empty[data-slot="kpi_2"]') == 1
    page.click('.ss-toast button:has-text("Undo")')
    expect("« Remove chart » takes it off, and Undo in the toast puts it back",
           gone and count(page, '.ss-tile[data-slot="kpi_2"]') == 1)

    # ── the copilot: chips it recognises, Apply only on a proposal, « Not understood » with examples ──────
    page.keyboard.press("Escape")
    expect("the copilot offers only the requests it acts on",
           page.eval_on_selector_all(".ss-copilot .ss-chip", "ns => ns.map(n => n.textContent)") == ASKS)
    page.click('.ss-copilot .ss-chip:has-text("make the trend weekly")')
    page.wait_for_selector('.ss-copilot .ss-proposal [data-command="apply"]')
    expect("a request is answered with a proposal, and nothing changes until it is applied",
           "P1W" in text(page, ".ss-copilot .ss-proposal")
           and all((c.get("options") or {}).get("time_grain") is None
                   for c in (state["draft"] or {}).get("spec", {}).get("components", [])))
    page.click('.ss-copilot [data-command="apply"]')
    expect("applying it changes the draft, which is saved and checked like any edit",
           until(lambda: any((c.get("options") or {}).get("time_grain") == "P1W"
                             for c in (state["draft"] or {}).get("spec", {}).get("components", []))))
    page.fill("#ss-ask", "paint everything purple")
    page.press("#ss-ask", "Enter")
    page.wait_for_selector('.ss-proposal[data-kind="refused"]')
    expect("a request it does not understand is headed « Not understood », with two examples and no Apply",
           text(page, '.ss-proposal[data-kind="refused"] h4') == "Not understood"
           and count(page, '.ss-proposal[data-kind="refused"] .ss-chip') == 2
           and count(page, '.ss-copilot [data-command="apply"]') == 0)
    page.click('.ss-proposal[data-kind="refused"] button:has-text("Dismiss")')

    # ── « + Add a chart here »: pick a metric, the engine proposes, « Add to dashboard » ──────────────────
    page.click('.ss-empty[data-slot="map_1"]')
    page.select_option("#ss-in-add", "cem.active_users")
    page.wait_for_selector('.ss-inspector button:has-text("Add to dashboard")')
    page.click('.ss-inspector button:has-text("Add to dashboard")')
    expect("an empty slot takes a chart in two choices", until(lambda: count(page, '.ss-tile[data-slot="map_1"]') == 1))

    # ── the palette and the ⋯ menu ─────────────────────────────────────────────────────────────────────────
    page.keyboard.press("Escape")
    page.keyboard.press("Control+k")
    page.wait_for_selector(".ss-palette")
    listed = page.eval_on_selector_all(".ss-palette-row span:nth-child(2)", "ns => ns.map(n => n.textContent)")
    expect("the Analyst palette is Save, Submit for review, Preview, Undo and Switch to Engineer, and nothing else",
           len(listed) == 5 and listed[0].startswith("Save") and listed[1:] ==
           ["Submit for review", "Preview", "Undo", "Switch to Engineer"], listed)
    page.keyboard.press("Escape")
    page.click('[data-command="more"]')
    menu = text(page, ".ss-menu")
    expect("the ⋯ menu holds Discard draft and Keyboard shortcuts",
           "Discard draft" in menu and "Keyboard shortcuts" in menu)
    page.click('.ss-menu button:has-text("Discard draft")')
    page.wait_for_selector(".ss-modal")
    expect("Discard draft asks first, in a sheet that names what is kept",
           "Kept: version 1.1.0" in text(page, ".ss-modal")
           and "nothing in Superset changes" in text(page, ".ss-modal"))
    page.click('.ss-modal [data-sheet="cancel"]')
    expect("and cancelling it keeps the draft", until(lambda: state["draft"] is not None, 1))

    # ── Preview: the DEV dashboard, in this tab ────────────────────────────────────────────────────────────
    until(lambda: text(page, '[data-command="save"]').startswith("Saved"), 5)
    page.click('[data-command="preview"]')
    page.wait_for_selector("#dev-dashboard")
    expect("Preview opens the DEV dashboard in the same tab", page.url.endswith("/dashboard"))
    page.go_back(wait_until="networkidle")
    page.wait_for_selector(".ss-tile")

    # ── Submit for review: one sheet, what changed, a note, and the version is In review ──────────────────
    page.click('[data-command="submit"]')
    page.wait_for_selector(".ss-modal .ss-sheet")
    items = text(page, ".ss-modal .ss-sheet-items")
    expect("Submit for review shows what changed and takes a note — no browser prompt",
           "kpi_1: title" in items and "map_1" in items and count(page, '.ss-modal textarea[name="note"]') == 1)
    page.fill('.ss-modal textarea[name="note"]', "weekly trend, a map of active users")
    page.click('.ss-modal [data-sheet="confirm"]')
    expect("it commits once, with the note, and the draft becomes version 1.2.0",
           until(lambda: len(state["commits"]) == 1 and latest()["version"] == "1.2.0", 4)
           and state["commits"][0].get("comment") == "weekly trend, a map of active users")
    expect("which is In review, with everyone who saved it kept on it",
           until(lambda: text(page, ".ss-bar .ss-faint") == "v1.2.0", 12)
           and text(page, ".ss-bar .ss-step") == "In review"
           and latest()["contributors"] == ["dev.user"])

    # ── ?review=1 for the person who made it: the reasons, and no button ──────────────────────────────────
    page.goto(address + "/?review=1", wait_until="networkidle")
    page.wait_for_selector('[data-pane="review"] .ssr-decide')
    said = page.eval_on_selector_all('[data-pane="review"] [data-why]', "ns => ns.map(n => n.textContent)")
    expect("?review=1 opens the Review panel at once; the maker is shown why, not a button",
           count(page, '[data-pane="review"] button[data-decision]') == 0
           and "dev.user submitted version 1.2.0: a second person, who did not make it, must approve it for UAT"
           in said, said)


def engineer(page, address: str, expect: Promises) -> None:  # noqa: ANN001
    land(page, address, "/?role=developer&mode=analyst")
    page.wait_for_selector(".ss-tile")
    page.click(".ss-modeswitch")
    expect("the switch turns to Engineer, and the engine is told",
           until(lambda: state["preferences_put"] == [{"studio_mode": "engineer"}], 4)
           and page.get_attribute("#sharpsight-studio", "data-mode") == "engineer")
    page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
    page.reload(wait_until="networkidle")
    page.wait_for_selector(".ss-tile")
    expect("and the mode follows the person: the engine's copy, not this browser's",
           page.get_attribute("#sharpsight-studio", "data-mode") == "engineer")
    expect("the raw gate is Engineer's, on hover",
           page.get_attribute(".ss-bar .ss-step", "title") == "Gate: READY_FOR_REVIEW")
    expect("Engineer adds the Data and Versions screens and the Filters, Interactions, Parameters tabs",
           page.eval_on_selector_all(".ss-screens button", "ns => ns.map(n => n.textContent)")
           == ["Builder", "Data", "Versions"]
           and page.eval_on_selector_all(".ss-areas button", "ns => ns.map(n => n.textContent)")
           == ["Design", "Filters", "Interactions", "Parameters"])

    # ── the data fields: applied in place, the proposal under the field ───────────────────────────────────
    page.click('.ss-tile[data-slot="kpi_2"]')
    page.select_option("#ss-in-metric", "cem.degraded_users")
    page.wait_for_selector(".ss-datafields .ss-proposal")
    expect("a data field asks for a proposal, shown under the field, and changes nothing yet",
           "degraded_users" in text(page, ".ss-datafields .ss-inline") and not state["saves"])
    page.click('.ss-datafields button:has-text("Dismiss")')

    # ── only the moves the engine serves ───────────────────────────────────────────────────────────────────
    bars = page.eval_on_selector_all(".ss-rowblock", "ns => ns.map(n => [...n.querySelectorAll('.ss-rowbar button')]"
                                     ".map(b => b.textContent.slice(0, 1)).join(''))")
    expect("each row offers the order moves allowed_moves serves, and no width or height",
           bars == ["↓", "↑↓", "↑"] and count(page, ".ss-grip, .ss-handle, [title^='Wider']") == 0)
    page.locator(".ss-rowblock").first.locator(".ss-rowbar button").click()
    expect("a row move is saved, and that save sends the layout",
           until(lambda: bool(state["saves"]) and [r["row"] for r in state["saves"][-1]["spec"].get("layout") or []]
                 == ["trend", "kpis", "breakdown"]))
    until(lambda: not page.is_disabled('[data-command="reset"]'), 3)
    page.click('[data-command="reset"]')
    expect("Reset layout to the template sends no layout at all",
           until(lambda: len(state["saves"]) >= 2 and not state["saves"][-1]["spec"].get("layout"))
           and page.eval_on_selector_all(".ss-row", "ns => ns.map(n => n.dataset.row)")
           == ["kpis", "trend", "breakdown"])

    # ── the left pane, recounted after every apply ─────────────────────────────────────────────────────────
    page.click('.ss-left .ss-tabs button:has-text("Outline")')
    free = page.eval_on_selector(".ss-left .ss-tree h3 span:last-child", "n => n.textContent")
    expect("the outline counts the free slots from the canvas", free == str(8 - count(page, ".ss-tile")))
    page.click('.ss-areas button:has-text("Filters")')
    expect("the Filters tab is the dashboard's filters, with the template's limit",
           "3 of 5" in text(page, ".ss-middle"))
    page.click('.ss-areas button:has-text("Design")')

    # ── the Data screen: the columns, the chain, the tests as dbt recorded them, the metrics ──────────────
    page.click('.ss-screens button:has-text("Data")')
    page.wait_for_selector(".ss-table")
    expect("the Data screen lists the columns, never a row", "msisdn_hash" in text(page, ".ss-table")
           and "no sample is shown" in text(page, '[data-screen="model"]'))
    page.click('.ss-tabs-in button:has-text("Lineage")')
    page.wait_for_selector('[data-screen="model"] .ss-chain li')
    expect("its lineage is drawn as one chain, down to the source",
           page.eval_on_selector_all('[data-screen="model"] .ss-chain li', "ns => ns.map(n => n.dataset.kind)")
           == ["dataset", "model", "model", "source"])
    page.click('.ss-tabs-in button:has-text("Tests")')
    statuses = page.eval_on_selector_all('[data-screen="model"] .ss-checks li', "ns => ns.map(n => n.dataset.status)")
    expect("the tests carry the status dbt recorded, not a « pass » written by hand",
           len(statuses) == 5 and statuses.count("fail") == 1)
    page.click('.ss-tabs-in button:has-text("Metrics")')
    expect("the metrics show their expression, their owner and their certification",
           "SUM(active_users)" in text(page, '[data-screen="model"]')
           and "not certified" in text(page, '[data-screen="model"]'))

    # ── the Versions screen ────────────────────────────────────────────────────────────────────────────────
    page.click('.ss-screens button:has-text("Versions")')
    page.wait_for_selector('.ss-versions li[data-version="1.0.0"]')
    exported = page.get_attribute('.ss-versions li[data-version="1.1.0"] [data-command="export"]', "href") or ""
    expect("each version has its step — an older one in review reads Superseded — and its Export",
           text(page, '.ss-versions li[data-version="1.0.0"] .ss-step') == "Superseded"
           and exported.endswith("/versions/1.1.0/package"))
    expect("Publish says plainly that no other Superset is configured, rather than a dead button",
           "No other Superset is configured for this kit." in text(page, '[data-screen="release"]')
           and count(page, '[data-command^="publish-"]') == 0)
    expect("and the last run's report is read, its warnings listed",
           until(lambda: "no label is clipped" in text(page, '[data-screen="release"]'), 4))
    page.click('.ss-screens button:has-text("Builder")')
    page.click(".ss-modeswitch")
    until(lambda: preferences.get("dev.user") == "analyst", 3)


# the decisions a panel offers, by name: its buttons, never the approvals listed under them
OFFERED = "ns => ns.map(n => n.dataset.decision)"


def open_sheet(page, decision: str) -> None:  # noqa: ANN001
    page.click(f'[data-pane="review"] button[data-decision="{decision}"]')
    page.wait_for_selector(".ss-modal .ssr-sheet")


def reviewer(page, address: str, expect: Promises) -> None:  # noqa: ANN001
    page.goto(address + "/?role=reviewer&mode=analyst", wait_until="networkidle")
    page.wait_for_selector('[data-pane="review"] .ssr-decide')
    expect("someone who may not edit sees no editing control, and one sentence saying why",
           count(page, '[data-command="save"], [data-command="submit"], #ss-in-title, .ss-copilot, .ss-empty') == 0
           and count(page, ".ss-readonly") == 1 and "it needs bi.generate" in text(page, ".ss-readonly"))
    expect("a reviewer is shown the Review panel at once, in place of the copilot",
           page.eval_on_selector_all('[data-pane="review"] button[data-decision]', OFFERED)
           == ["approve-uat", "reject"])
    panel = text(page, '[data-pane="review"]')
    expect("with what changed against 1.0.0, the checks, who submitted, and the package's sha256",
           "+ distribution_1" in panel and "160 checks, none failed." in panel and "dev.user" in panel
           and latest()["package"]["sha256"] in panel)

    open_sheet(page, "approve-uat")
    page.fill('.ss-modal textarea[name="comment"]', "the numbers match the warehouse")
    page.click('.ss-modal [data-sheet="confirm"]')
    page.wait_for_selector('.ssr-status[data-kind="good"]')
    sent = state["decisions"][-1]
    expect("Approve for UAT puts it in UAT in the same call, and says so",
           "Live · UAT" in text(page, ".ssr-status") and latest()["status"] == "UAT")
    expect("its body is {target, sha256, comment} and names nobody",
           set(sent["body"]) == {"target", "sha256", "comment"} and sent["body"]["target"] == "UAT")
    page.click('.ss-modal [data-sheet="cancel"]')
    page.wait_for_selector('[data-pane="review"] [data-decision="approve-prod"]')
    expect("the page is drawn again from the engine: Live · UAT, and now Approve for PROD",
           text(page, ".ss-bar .ss-step") == "Live · UAT")

    open_sheet(page, "approve-prod")
    page.click('.ss-modal [data-sheet="confirm"]')
    expect("Approve for PROD asks for a comment, a confirmation and the password before sending anything",
           "required" in text(page, ".ssr-status") and len(state["decisions"]) == 1)
    page.fill('.ss-modal textarea[name="comment"]', "tested in UAT with the CEM team")
    page.check('.ss-modal input[name="confirm"]')
    page.fill('.ss-modal input[name="step_up"]', "not my password")
    page.click('.ss-modal [data-sheet="confirm"]')
    page.wait_for_selector('.ssr-status[data-kind="bad"] .ssr-said:has-text("not your Superset password")')
    expect("a wrong password is refused in the sheet, which stays open with the field emptied",
           page.input_value('.ss-modal input[name="step_up"]') == "" and latest()["status"] == "UAT")
    page.fill('.ss-modal input[name="step_up"]', PASSWORD)
    page.click('.ss-modal [data-sheet="confirm"]')
    page.wait_for_selector('.ssr-status[data-kind="good"]')
    body = state["decisions"][-1]["body"]
    users = {one["user"] for one in ROLES.values()}
    expect("the approve body holds {target, sha256, comment, confirm, step_up} and nothing naming a user",
           set(body) == DECISION_KEYS and body["confirm"] is True and body["target"] == "PROD"
           and not any(str(value) in users for value in body.values())
           and all(set(one["body"]) <= DECISION_KEYS for one in state["decisions"]))
    page.click('.ss-modal [data-sheet="cancel"]')
    expect("it is approved for PROD and waits to be published — nothing was published",
           until(lambda: "approved for PROD by lead.reviewer, waiting to be published" in text(page, ".ss-bar"), 4)
           and latest()["status"] == "APPROVED_FOR_PROD")

    # ── a decision is bound to what was opened: a newer version in between is a 409, said in words ────────
    page.goto(address + "/?role=reviewer", wait_until="networkidle")
    page.wait_for_selector('[data-pane="review"] [data-decision="reject"]')
    with lock:
        state["versions"].append(made("1.2.0", SPEC))
    open_sheet(page, "reject")
    page.fill('.ss-modal textarea[name="comment"]', "the map reads a dev schema")
    page.click('.ss-modal [data-sheet="confirm"]')
    page.wait_for_selector('.ssr-status[data-kind="bad"]')
    expect("a version that changed since it was opened is refused: « This version changed since you opened it »",
           "This version changed since you opened it. Reload." in text(page, ".ssr-status")
           and count(page, '.ss-modal [data-sheet="reload"]') == 1
           and state["versions"][1]["status"] == "READY_FOR_REVIEW")


def release_manager(page, address: str, expect: Promises) -> None:  # noqa: ANN001
    page.goto(address + "/?role=release_manager&mode=analyst", wait_until="networkidle")
    page.wait_for_selector('[data-pane="review"] .ssr-decide')
    expect("a release manager is offered Publish to PROD and Send back — never an approval",
           page.eval_on_selector_all('[data-pane="review"] button[data-decision]', OFFERED)
           == ["publish-PROD", "reject"])
    expect("with the approval it rests on and the sha256 it publishes",
           "Approved for PROD by lead.reviewer" in text(page, '[data-pane="review"] [data-rests]')
           and latest()["package"]["sha256"] in text(page, '[data-pane="review"]'))
    open_sheet(page, "publish-PROD")
    expect("the Publish sheet asks the password, and only that",
           page.eval_on_selector_all(".ss-modal .ssr-sheet [name]", "ns => ns.map(n => n.name)") == ["step_up"])
    page.fill('.ss-modal input[name="step_up"]', PASSWORD)
    page.click('.ss-modal [data-sheet="confirm"]')
    page.wait_for_selector('.ssr-status[data-kind="good"]', timeout=15000)
    body = state["decisions"][-1]["body"]
    expect("publishing is a run, followed to its end: Live · PROD",
           "Published to PROD. Version 1.1.0 is now Live · PROD." in text(page, ".ssr-status")
           and latest()["status"] == "PROD")
    expect("and its body is {target, sha256, step_up}", set(body) == {"target", "sha256", "step_up"})
    page.click('.ss-modal [data-sheet="cancel"]')
    expect("the page says Live · PROD", until(lambda: text(page, ".ss-bar .ss-step") == "Live · PROD", 4))


def reader(page, address: str, expect: Promises) -> None:  # noqa: ANN001
    page.goto(address + "/?role=reader", wait_until="networkidle")
    page.wait_for_selector("#sharpsight-studio .ss-callout")
    expect("someone who only reads dashboards is told why in a sentence, and is shown no review material",
           "reads dashboards and the Data models page" in text(page, "#sharpsight-studio")
           and count(page, ".ss-tile, [data-pane='review']") == 0)


if __name__ == "__main__":
    sys.exit(main())
