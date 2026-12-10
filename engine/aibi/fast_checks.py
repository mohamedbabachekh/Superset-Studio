"""The checks an apply runs before it says « done »: fast, on the charts it just changed, in sentences.

Submit runs the full validation (validation_agent, visual_qa_agent). An apply has three seconds, so it runs only
what can be decided from what it already holds — the query each changed chart sends on its dashboard, the
answer Superset gave, the chart's title and params, the registry — and one small query per dataset for how
fresh its data is, when a relative time filter makes that matter. No screenshot, no browser.

Each check has a name the Studio can key on and ONE sentence a person can act on. A check that has nothing to
look at says « skipped », not « pass »: a pass is a claim, and it is only made about something looked at. The
checks are pure functions of `ChartRun`s, so every one of them is held to account by a fixture of its own
(tests/test_fast_checks.py) without a BI engine.

The seven, and the case each one is for:

  · rows_no_error — each changed chart answers rows and no error, under the dashboard's default filters;
  · title_period_matches_filter — a title that names a period says the period the filter shows (chart 976 of
    the re-audit was titled « today » over a 90-day range);
  · schema_is_bi — a chart reads the governed schema `bi`, never `bi_dev` (the dbt copies) or anything else;
  · data_fresh_for_relative_filter — under « Last 14 days » the newest data is inside those 14 days;
  · topn_nulls_last — a Top-N does not rank an empty value first (PostgreSQL sorts NULL first when descending);
  · labels_not_truncated — a title, or a bar's category, fits the width it is drawn in;
  · duplicate_chart — two charts on the dashboard do not show the same thing.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

PASS, FAIL, WARN, SKIPPED = "pass", "fail", "warn", "skipped"

ORDER = ("rows_no_error", "title_period_matches_filter", "schema_is_bi", "data_fresh_for_relative_filter",
         "topn_nulls_last", "labels_not_truncated", "duplicate_chart")

GOVERNED_SCHEMA = "bi"


@dataclass
class FastCheck:
    name: str
    status: str
    sentence: str
    charts: list[int] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.status != FAIL

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChartRun:
    """One changed chart, as the apply left it: what it is, what it asked, what came back."""
    slot: str
    chart_id: Optional[int]
    title: str
    kind: str                                   # the specification's type: big_number, line, bar, …
    params: dict[str, Any]
    result: dict[str, Any]                      # SupersetAdapter.chart_data's outcome
    dataset: Optional[str] = None               # the registry's dataset id
    schema: Optional[str] = None                # where that dataset physically is
    time_range: Optional[str] = None            # the range the dashboard's time filter gives it, if any
    metric_key: Optional[str] = None
    dimension: Optional[str] = None
    width: Optional[int] = None                 # in twelfths of the grid, when it is on the layout
    row_limit: Optional[int] = None
    signature: tuple = ()                       # what the chart shows, for duplicate_chart

    @property
    def named(self) -> str:
        return f"« {self.title} »" + (f" (#{self.chart_id})" if self.chart_id is not None else "")


# ── periods: what a title says, what a filter shows ───────────────────────────────────────────────────────
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "seven": 7, "fourteen": 14, "thirty": 30, "ninety": 90,
                 "un": 1, "deux": 2, "trois": 3, "sept": 7, "quatorze": 14, "trente": 30, "quatre-vingt-dix": 90}
_UNIT_DAYS = {"day": 1, "days": 1, "jour": 1, "jours": 1, "week": 7, "weeks": 7, "semaine": 7, "semaines": 7,
              "month": 30, "months": 30, "mois": 30, "quarter": 91, "quarters": 91, "trimestre": 91,
              "trimestres": 91, "year": 365, "years": 365, "an": 365, "ans": 365, "année": 365, "années": 365}
_N = r"(\d+|" + "|".join(sorted(map(re.escape, _NUMBER_WORDS), key=len, reverse=True)) + r")"
_U = r"(" + "|".join(sorted(map(re.escape, _UNIT_DAYS), key=len, reverse=True)) + r")"
_TITLE_PERIODS: list[tuple[re.Pattern[str], Any]] = [
    (re.compile(r"\b(today|aujourd'hui|aujourd’hui|du jour)\b", re.I), 1),
    (re.compile(r"\b(yesterday|hier)\b", re.I), 1),
    (re.compile(rf"\b(?:last|past|previous)\s+{_N}\s+{_U}\b", re.I), "n_unit"),
    (re.compile(rf"\b{_N}\s+(?:derniers|dernières|last)\s+{_U}\b", re.I), "n_unit"),
    (re.compile(rf"\b(?:les\s+)?{_N}\s+{_U}\s+(?:derniers|dernières)\b", re.I), "n_unit"),
    (re.compile(rf"\b(?:last|past|previous|this|current)\s+{_U}\b", re.I), "unit"),
    (re.compile(rf"\b(?:ce|cette|le|la)\s+(?:dernier|dernière\s+)?{_U}(?:\s+(?:dernier|dernière|en cours))?\b", re.I),
     "unit_fr"),
]


def title_days(title: str) -> Optional[int]:
    """How many days a title says it covers, when it names a period at all. « weekly trend » names a grain,
    not a period, and is not read as one."""
    for pattern, how in _TITLE_PERIODS:
        found = pattern.search(title or "")
        if not found:
            continue
        if isinstance(how, int):
            return how
        groups = [g for g in found.groups() if g]
        if how == "n_unit":
            amount, unit = groups[0], groups[-1]
            count = int(amount) if amount.isdigit() else _NUMBER_WORDS[amount.lower()]
            return count * _UNIT_DAYS[unit.lower()]
        return _UNIT_DAYS[groups[-1].lower()]
    return None


_DATEADD = re.compile(r"DATEADD\(\s*DATETIME\(\s*[\"']([^\"']+)[\"']\s*\)\s*,\s*(-?\d+)\s*,\s*(\w+)\s*\)", re.I)
_LAST_N = re.compile(rf"^\s*(?:last|previous)\s+{_N}\s+{_U}\s*$", re.I)
_SINGLE = {"last day": 1, "yesterday": 1, "today": 1, "last week": 7, "last month": 30, "last quarter": 91,
           "last year": 365, "previous calendar week": 7, "previous calendar month": 30,
           "previous calendar year": 365, "current day": 1, "current week": 7, "current month": 30,
           "current quarter": 91, "current year": 365}


def _instant(text: str, today: date) -> Optional[date]:
    text = text.strip().strip('"').strip("'")
    lowered = text.lower()
    if lowered in ("today", "now", ""):
        return today
    if lowered == "tomorrow":
        return today + timedelta(days=1)
    if lowered == "yesterday":
        return today - timedelta(days=1)
    found = _DATEADD.search(text)
    if found:
        base = _instant(found.group(1), today) or today
        amount, unit = int(found.group(2)), found.group(3).lower().rstrip("s")
        return base + timedelta(days=amount * _UNIT_DAYS.get(unit, 1))
    try:
        return datetime.fromisoformat(text[:19]).date()
    except ValueError:
        return None


def filter_days(time_range: Optional[str], today: date) -> Optional[int]:
    """How many days a Superset time range covers; None for « No filter » or a range not read here."""
    if not time_range or time_range.strip().lower() == "no filter":
        return None
    lowered = time_range.strip().lower()
    if lowered in _SINGLE:
        return _SINGLE[lowered]
    found = _LAST_N.match(time_range)
    if found:
        amount, unit = found.group(1), found.group(2)
        count = int(amount) if amount.isdigit() else _NUMBER_WORDS[amount.lower()]
        return count * _UNIT_DAYS[unit.lower()]
    if " : " in time_range:
        start, end = (_instant(part, today) for part in time_range.split(" : ", 1))
        if start is not None and end is not None:
            return max((end - start).days, 1)
    return None


def window_start(time_range: Optional[str], today: date) -> Optional[date]:
    """The first day a RELATIVE range shows; None for an absolute range or no filter, whose freshness is
    not a question the person asked."""
    if not time_range or not re.search(r"today|now|last|previous|current|yesterday", time_range, re.I):
        return None
    if " : " in time_range:
        return _instant(time_range.split(" : ", 1)[0], today)
    days = filter_days(time_range, today)
    return today - timedelta(days=days) if days else None


def _as_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        # Superset answers a temporal column as milliseconds since the epoch
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date()
    try:
        return datetime.fromisoformat(str(value)[:19]).date()
    except ValueError:
        return None


# ── the checks ─────────────────────────────────────────────────────────────────────────────────────────────
def rows_no_error(runs: list[ChartRun]) -> FastCheck:
    bad: list[str] = []
    ids: list[int] = []
    for run in runs:
        result = run.result or {}
        if result.get("error") or (result.get("http_status") not in (None, 200)):
            bad.append(f"{run.named} answered an error: {str(result.get('error') or result.get('http_status'))[:160]}")
        elif not result.get("rowcount") and not result.get("data"):
            bad.append(f"{run.named} returned no rows under the dashboard's default filters")
        else:
            continue
        if run.chart_id is not None:
            ids.append(run.chart_id)
    if not runs:
        return FastCheck("rows_no_error", SKIPPED, "No chart changed, so no chart was queried.")
    if bad:
        return FastCheck("rows_no_error", FAIL, "; ".join(bad) + ".", ids)
    return FastCheck("rows_no_error", PASS, f"{len(runs)} changed chart(s) returned rows, with no error.")


def title_period_matches_filter(runs: list[ChartRun], today: date) -> FastCheck:
    bad, ids, looked = [], [], 0
    for run in runs:
        said = title_days(run.title)
        if said is None:
            continue
        looked += 1
        shown = filter_days(run.time_range, today)
        if shown is None:
            bad.append(f"{run.named} names a period of {said} day(s) and its filter shows "
                       f"{'every date' if not run.time_range or run.time_range.lower() == 'no filter' else run.time_range}")
        elif shown != said and not (said == 1 and shown <= 2):
            bad.append(f"{run.named} names a period of {said} day(s) and its filter shows {shown} "
                       f"(« {run.time_range} »)")
        else:
            continue
        if run.chart_id is not None:
            ids.append(run.chart_id)
    if bad:
        return FastCheck("title_period_matches_filter", FAIL,
                         "; ".join(bad) + ": the title or the filter has to change.", ids)
    if not looked:
        return FastCheck("title_period_matches_filter", SKIPPED, "No changed chart names a period in its title.")
    return FastCheck("title_period_matches_filter", PASS,
                     f"{looked} title(s) name a period, and each matches its time filter.")


_FROM = re.compile(r"\b(?:FROM|JOIN)\s+\"?([A-Za-z_][\w$]*)\"?\s*\.\s*\"?[A-Za-z_]", re.I)


def schema_is_bi(runs: list[ChartRun]) -> FastCheck:
    bad, ids = [], []
    for run in runs:
        schemas = {s.lower() for s in _FROM.findall(str((run.result or {}).get("query") or ""))}
        if run.schema:
            schemas.add(run.schema.lower())
        others = sorted(schemas - {GOVERNED_SCHEMA})
        if others:
            bad.append(f"{run.named} reads {', '.join(others)}")
            if run.chart_id is not None:
                ids.append(run.chart_id)
    if not runs:
        return FastCheck("schema_is_bi", SKIPPED, "No chart changed.")
    if bad:
        return FastCheck("schema_is_bi", FAIL,
                         "; ".join(bad) + f": a chart reads the governed schema « {GOVERNED_SCHEMA} » and nothing else.",
                         ids)
    return FastCheck("schema_is_bi", PASS, f"Every changed chart reads the governed schema « {GOVERNED_SCHEMA} ».")


def data_fresh_for_relative_filter(runs: list[ChartRun], latest: dict[str, Any], today: date) -> FastCheck:
    bad, ids, looked = [], [], 0
    for run in runs:
        start = window_start(run.time_range, today)
        newest = _as_date(latest.get(run.dataset or ""))
        if start is None or run.dataset not in latest:
            continue
        looked += 1
        if newest is None:
            bad.append(f"{run.named} filters on « {run.time_range} » and its dataset holds no dated row")
        elif newest < start:
            bad.append(f"{run.named} filters on « {run.time_range} » (from {start.isoformat()}) and the newest data "
                       f"is from {newest.isoformat()}, {(today - newest).days} days ago: the chart is empty or "
                       "shows nothing recent")
        else:
            continue
        if run.chart_id is not None:
            ids.append(run.chart_id)
    if bad:
        return FastCheck("data_fresh_for_relative_filter", FAIL, "; ".join(bad) + ".", ids)
    if not looked:
        return FastCheck("data_fresh_for_relative_filter", SKIPPED,
                         "No changed chart is under a relative time filter.")
    return FastCheck("data_fresh_for_relative_filter", PASS,
                     f"{looked} chart(s) under a relative time filter have data inside their window.")


def topn_nulls_last(runs: list[ChartRun]) -> FastCheck:
    bad, ids, looked = [], [], 0
    for run in runs:
        if run.kind not in ("bar", "table") or not run.row_limit:
            continue
        looked += 1
        rows = (run.result or {}).get("data") or []
        empty = [(not isinstance(r, dict)) or r.get(run.metric_key) is None
                 or (run.dimension is not None and r.get(run.dimension) is None) for r in rows]
        if any(e and any(not later for later in empty[i + 1:]) for i, e in enumerate(empty)):
            first = next(i for i, e in enumerate(empty) if e)
            bad.append(f"{run.named} ranks an empty value at position {first + 1} of its Top {run.row_limit}")
            if run.chart_id is not None:
                ids.append(run.chart_id)
    if bad:
        return FastCheck("topn_nulls_last", FAIL,
                         "; ".join(bad) + ": a ranking lists empty values last, or leaves them out.", ids)
    if not looked:
        return FastCheck("topn_nulls_last", SKIPPED, "No changed chart is a Top-N.")
    return FastCheck("topn_nulls_last", PASS, f"{looked} Top-N chart(s) rank their empty values last.")


# A card is about 100 pixels per twelfth of a 1200-pixel grid, and a title is drawn at about 8 pixels a
# character in the template's heading token (14 px, measured on the CEM overview). The card's padding and its
# menu take about 40 pixels. A horizontal bar gives its category labels about a third of the card.
PX_PER_COLUMN, PX_PER_CHAR, CARD_CHROME_PX = 100, 8, 40


def labels_not_truncated(runs: list[ChartRun]) -> FastCheck:
    bad, ids, looked = [], [], 0
    for run in runs:
        if not run.width:
            continue
        looked += 1
        room = (run.width * PX_PER_COLUMN - CARD_CHROME_PX) // PX_PER_CHAR
        why = None
        if len(run.title) > room:
            why = f"its title is {len(run.title)} characters and {run.width} columns hold about {room}"
        elif run.kind == "bar" and run.params.get("orientation") == "horizontal" and run.dimension:
            labels = [str(r.get(run.dimension) or "") for r in (run.result or {}).get("data") or [] if isinstance(r, dict)]
            longest = max(labels, key=len, default="")
            if len(longest) > max(room // 3, 12):
                why = f"its category « {longest} » is longer than the about {max(room // 3, 12)} characters its axis shows"
        if why:
            bad.append(f"{run.named}: {why}")
            if run.chart_id is not None:
                ids.append(run.chart_id)
    if bad:
        return FastCheck("labels_not_truncated", FAIL,
                         "; ".join(bad) + ": a shorter title or a wider card shows it whole.", ids)
    if not looked:
        return FastCheck("labels_not_truncated", SKIPPED, "No changed chart is on the layout.")
    return FastCheck("labels_not_truncated", PASS, f"{looked} changed chart(s) show their labels whole.")


def duplicate_chart(charts: list[ChartRun]) -> FastCheck:
    """Over EVERY chart on the dashboard, not only the changed ones: a duplicate is made of two."""
    by_shape: dict[tuple, list[ChartRun]] = {}
    by_title: dict[str, list[ChartRun]] = {}
    for run in charts:
        if run.signature:
            by_shape.setdefault(run.signature, []).append(run)
        by_title.setdefault(run.title.strip().lower(), []).append(run)
    bad, ids = [], []
    told: set[str] = set()
    for group in [g for g in by_shape.values() if len(g) > 1]:
        bad.append(" and ".join(r.named for r in group) + " show the same thing")
        ids += [r.chart_id for r in group if r.chart_id is not None]
        told |= {r.slot for r in group}
    for group in [g for g in by_title.values() if len(g) > 1]:
        # two charts already named as the same thing are not named a second time for their title
        if {r.slot for r in group} <= told:
            continue
        bad.append(" and ".join(r.named for r in group) + " carry the same title")
        ids += [r.chart_id for r in group if r.chart_id is not None]
    if bad:
        return FastCheck("duplicate_chart", FAIL, "; ".join(bad) + ": one of them can go, or show something else.",
                         sorted(set(ids)))
    return FastCheck("duplicate_chart", PASS, f"The {len(charts)} chart(s) on the dashboard each show something different.")


def run_all(changed: list[ChartRun], every: list[ChartRun], latest: Optional[dict[str, Any]] = None,
            today: Optional[date] = None) -> list[FastCheck]:
    """The seven checks, in their fixed order. `changed` is what this apply touched; `every` is every chart the
    dashboard now draws (for duplicates); `latest` is the newest date of each dataset, by registry id."""
    today = today or datetime.now(timezone.utc).date()
    return [rows_no_error(changed), title_period_matches_filter(changed, today), schema_is_bi(changed),
            data_fresh_for_relative_filter(changed, latest or {}, today), topn_nulls_last(changed),
            labels_not_truncated(changed), duplicate_chart(every)]
