"""From a sentence to a plan.

Two things live here: the reading of a request into a `Requirement`, and the list of steps every generation
goes through. The reading below is deterministic — a governed vocabulary (governance/registry/lexicon.yaml) matched
against the request, longest phrase first — because the choice of a language model is still open. It is
narrower than a model would be and it never invents: what it does not recognise it REPORTS in
`Requirement.unresolved`, and the run says so rather than guessing.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from .models import Requirement, StepRecord, TemplateDef, ViewIntent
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


class DeterministicParser:
    name = "none (deterministic planner)"

    _SUBJECT = re.compile(r"\b(?:create|build|make|generate|design)\s+(?:an?|the)\s+(.+?)\s+dashboard\b", re.I)
    _TEMPLATE = re.compile(r"\b(?:using|use|with|on|from)\s+the\s+([\w\- ]+?)\s+template\b", re.I)
    _SHOW = re.compile(r"^\s*(?:and\s+)?(?:show|display|include|plot|visuali[sz]e|present)\b[:\s]*(.*)$", re.I | re.S)

    def __init__(self, registry: Registry):
        self.registry = registry
        lexicon = registry.lexicon
        self._intents = [(phrase, intent) for intent, body in lexicon.get("intents", {}).items()
                         for phrase in body.get("phrases", [])]
        self._dimensions = [(phrase, column) for column, phrases in lexicon.get("dimensions", {}).items()
                            for phrase in phrases]
        self._grains = [(phrase, grain) for grain, phrases in lexicon.get("time_grains", {}).items()
                        for phrase in phrases]
        self._metrics = [(phrase, metric.id) for metric in registry.metrics.values()
                         for phrase in [metric.name, *metric.synonyms]]
        self._templates = [(phrase.replace("-", " "), template.id) for template in registry.templates.values()
                           for phrase in {template.id, template.template.name, *template.template.aliases}]

    def _template(self, named: str) -> Optional[TemplateDef]:
        """The template a request names. Its id, its name or an alias, exactly — or, failing that, what the
        phrase ENDS with: in « the CEM Executive template » the template is Executive, and CEM says whose
        dashboard it is. A name that only appears earlier in the phrase is not taken for the template."""
        try:
            return self.registry.template(named)
        except RegistryError:
            pass
        phrase = " ".join(named.lower().split())
        ending = [key for _, end, key in match_vocabulary(phrase, self._templates) if end == len(phrase)]
        return self.registry.templates[ending[0]] if ending else None

    def parse(self, prompt: str) -> Requirement:
        text = " ".join(prompt.split())
        unresolved: list[str] = []
        assumptions: list[str] = []

        subject_match = self._SUBJECT.search(text)
        subject = subject_match.group(1).strip() if subject_match else "Untitled"

        template: Optional[str] = None
        template_match = self._TEMPLATE.search(text)
        if template_match:
            named = template_match.group(1).strip()
            found = self._template(named)
            if found is None:
                unresolved.append(f"template « {named} » is not a registered template")
            else:
                template = found.id
                known = {found.id, found.template.name.lower(), *(a.lower() for a in found.template.aliases)}
                if named.lower() not in known:
                    assumptions.append(f"template « {named} » read as {found.template.name} ({found.id})")

        metrics = list(dict.fromkeys(key for _, _, key in match_vocabulary(text, self._metrics)))
        if not metrics:
            unresolved.append("no registered metric is named in the request")

        views: list[ViewIntent] = []
        filters: list[str] = []
        listed: list[str] = []
        bare: list[str] = []
        for sentence in re.split(r"(?<=[.;!?])\s+|\n+", text):
            clause = sentence.strip().rstrip(".;!?")
            if not clause:
                continue
            if re.search(r"\bfilters?\b", clause, re.I):
                for _, _, column in match_vocabulary(clause, self._dimensions):
                    if column not in filters:
                        filters.append(column)
                continue
            show = self._SHOW.match(clause)
            if show:
                listed += re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", show.group(1))
            elif match_vocabulary(clause, self._intents):
                bare.append(clause)
        # A short request that names its one view without « show » (« map of QoE by region », « carte de la QoE
        # par région ») is read as that view. Only when no clause says « show »: a request that lists its views
        # is read by its list, and its other sentences are not taken for views.
        for item in listed or bare:
            item = item.strip()
            if not item:
                continue
            intents = match_vocabulary(item, self._intents)
            if not intents:
                unresolved.append(f"« {item} » is not a view the planner knows")
                continue
            dimensions = [key for _, _, key in match_vocabulary(item, self._dimensions)]
            item_metrics = [key for _, _, key in match_vocabulary(item, self._metrics)]
            grains = [key for _, _, key in match_vocabulary(item, self._grains)]
            intent = intents[0][2]
            views.append(ViewIntent(
                intent=intent, phrase=item,
                metric=item_metrics[0] if item_metrics else None,
                # « daily » names a grain for a trend, not a dimension to break it down by
                dimension=next((d for d in dimensions if not (intent == "trend" and d == "date")), None),
                time_grain=grains[0] if grains else None,
                prefer=self.registry.lexicon.get("intents", {}).get(intent, {}).get("prefers"),
            ))

        # whose colours: only when the request says so, in words the lexicon lists
        lowered = " ".join(text.lower().replace("’", "'").split())
        brand = next((name for name, phrases in self.registry.lexicon.get("brands", {}).items()
                      if any(str(phrase).lower() in lowered for phrase in phrases)), None)
        if brand is not None and brand not in self.registry.tokens.brands:
            unresolved.append(f"brand « {brand} » is not a brand of the design tokens")
            brand = None
        return Requirement(prompt=prompt, subject=subject, template=template, metrics=metrics, views=views,
                           filters=filters, unresolved=unresolved, assumptions=assumptions, brand=brand,
                           parser=self.name)
