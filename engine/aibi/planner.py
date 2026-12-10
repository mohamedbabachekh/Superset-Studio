"""From a sentence to a plan, without a model.

Three things live here: the list of steps every generation goes through; the deterministic reading of a
whole-dashboard request into a `Requirement`; and the deterministic reading of an EDIT into the copilot's
`Plan` (aibi/plan.py). The two readings are the copilot's fallback (ADR 0027): they answer when no model is
configured (`AIBI_LLM_PROVIDER=none`) or when the configured one is down, under the same contract as a model,
labelled « limited mode ».

Both match a governed vocabulary (governance/registry/lexicon.yaml, in English and in French) against the
request, longest phrase first. They are narrower than a model and they never invent: a word for something the
registry does not govern (« churn », « device type », « hourly ») is carried into the plan AS THAT WORD, so the
copilot's net asks about it by name instead of quietly drawing something else.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from .models import DashboardSpec, Requirement, StepRecord, TemplateDef, ViewIntent
from .plan import (Add, ChangeChartType, ChangeDimension, ChangeGrain, ChangeMetric, Explain, Move, Plan, Regenerate,
                   Remove, Rename, Replace, SetTimeRange, Sort, TopN)
from .registry import Registry, RegistryError

# The generation, step by step, as a run reports it. What a request needs is planned straight on the governed
# datasets: there is no transformation step, so a component no governed dataset can serve is left out and
# said, never built for. A check that fails ends the run with its sentence; nothing fixes and re-renders on
# its own (ADR 0027).
PLAN: list[tuple[str, str]] = [
    ("parse_requirement", "Parse the requirement"),
    ("find_datasets", "Find certified datasets"),
    ("find_metrics", "Find certified metrics"),
    ("identify_missing_data", "Identify missing data"),
    ("generate_specification", "Generate the dashboard specification"),
    ("validate_specification", "Validate the specification"),
    ("create_superset_assets", "Create Superset datasets, charts and dashboard"),
    ("set_dashboard_owners", "Make the requester the dashboard's owner"),
    ("retrieve_dashboard_data", "Retrieve the dashboard's data"),
    ("validate_query_results", "Validate the query results"),
    ("render_screenshot", "Render a screenshot"),
    ("visual_qa", "Run visual QA"),
    ("store_version", "Store the final version"),
    ("git_commit", "Create the Git commit"),
    ("mark_ready_for_review", "Mark READY_FOR_REVIEW"),
]


def new_steps() -> list[StepRecord]:
    return [StepRecord(number=i + 1, key=key, title=title) for i, (key, title) in enumerate(PLAN)]


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "dashboard"


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in phrase.lower().split()]
    return re.compile(r"(?<![\w])" + r"[\s\-]+".join(words) + r"(?![\w])")


def match_vocabulary(text: str, vocabulary: Iterable[tuple[str, str]]) -> list[tuple[int, int, str]]:
    """(start, end, key) for every phrase found in `text`, the LONGEST phrase winning where two overlap —
    so « degraded users » is one metric and does not also count as a mention of « users »."""
    lowered = text.lower()
    taken = [False] * len(lowered)
    found: list[tuple[int, int, str]] = []
    for phrase, key in sorted(vocabulary, key=lambda item: len(item[0]), reverse=True):
        for match in _phrase_pattern(phrase).finditer(lowered):
            start, end = match.span()
            if any(taken[start:end]):
                continue
            for i in range(start, end):
                taken[i] = True
            found.append((start, end, key))
    return sorted(found)


