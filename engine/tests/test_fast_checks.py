"""The fast checks an apply runs: one failing fixture per check, each making exactly that check fail with a
sentence, and one clean fixture that passes them all. No BI engine: a check reads what an apply already holds.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from aibi.fast_checks import ORDER, ChartRun, filter_days, run_all, title_days

TODAY = date(2026, 10, 25)


def _ok(rows):
    return {"http_status": 200, "error": None, "rowcount": len(rows), "data": rows,
            "query": "SELECT region, AVG(qoe_score) AS cem__qoe_score FROM bi.mart_cem_qoe_daily GROUP BY region"}


KPI = ChartRun(slot="kpi_1", chart_id=11, title="Active Users", kind="big_number", params={},
               result=_ok([{"cem__active_users": 50}]), dataset="cem.qoe_daily", schema="bi",
               time_range="Last week", metric_key="cem__active_users", width=3,
               signature=("big_number", "cem.active_users", None, "cem.qoe_daily"))
RANKING = ChartRun(slot="ranking_1", chart_id=12, title="Top 5 · QoE Score by region", kind="bar",
                   params={"orientation": "horizontal"},
                   result=_ok([{"region": "Oriental", "cem__qoe_score": 4.2},
                               {"region": "Souss-Massa", "cem__qoe_score": 4.1}]),
                   dataset="cem.qoe_daily", schema="bi", time_range="Last week", metric_key="cem__qoe_score",
                   dimension="region", width=6, row_limit=5,
                   signature=("bar", "cem.qoe_score", "region", "cem.qoe_daily"))
TODAYS = ChartRun(slot="kpi_2", chart_id=13, title="Degraded users today", kind="big_number", params={},
                  result=_ok([{"cem__degraded_users": 7}]), dataset="cem.qoe_daily", schema="bi",
                  time_range="today : tomorrow", metric_key="cem__degraded_users", width=3,
                  signature=("big_number", "cem.degraded_users", None, "cem.qoe_daily"))
CLEAN = [KPI, RANKING, TODAYS]
FRESH = {"cem.qoe_daily": "2026-10-25"}


def _statuses(changed, every=None, latest=None):
    checks = run_all(changed, every if every is not None else changed, latest if latest is not None else FRESH, TODAY)
    assert [c.name for c in checks] == list(ORDER)
    assert all(c.sentence for c in checks)
    return {c.name: c for c in checks}


def test_a_clean_apply_passes_every_check():
    checks = _statuses(CLEAN)
    assert {name: c.status for name, c in checks.items()} == {name: "pass" for name in ORDER}


@pytest.mark.parametrize("name, changed, every, latest, says", [
    ("rows_no_error", [replace(KPI, result={**_ok([]), "rowcount": 0})], None, None, "returned no rows"),
    # chart 976 of the re-audit: « today » in the title, ninety days in the filter
    ("title_period_matches_filter",
     [replace(TODAYS, time_range='DATEADD(DATETIME("today"), -90, day) : today')], None, None,
     "names a period of 1 day(s) and its filter shows 90"),
    ("schema_is_bi", [replace(RANKING, schema="bi_dev",
                              result={**RANKING.result, "query": "SELECT 1 FROM bi_dev.aigen_qoe GROUP BY 1"})],
     None, None, "reads bi_dev"),
    ("data_fresh_for_relative_filter", [replace(KPI, time_range="Last 14 days")], None,
     {"cem.qoe_daily": "2026-09-27"}, "newest data is from 2026-09-27, 28 days ago"),
    ("topn_nulls_last", [replace(RANKING, result=_ok([{"region": None, "cem__qoe_score": None},
                                                      {"region": "Oriental", "cem__qoe_score": 4.2}]))],
     None, None, "ranks an empty value at position 1"),
    ("duplicate_chart", [KPI], [KPI, replace(KPI, slot="kpi_3", chart_id=14)], None, "show the same thing"),
    ("labels_not_truncated", [replace(KPI, title="Active users, the whole network, every region, every RAT")],
     None, None, "hold about"),
])
def test_each_failing_fixture_fails_exactly_its_own_check(name, changed, every, latest, says):
    checks = _statuses(changed, every, latest)
    failed = [n for n, c in checks.items() if c.status == "fail"]
    assert failed == [name], {n: c.sentence for n, c in checks.items()}
    assert says in checks[name].sentence
    assert checks[name].charts                                   # the chart is named by its id


def test_an_error_is_said_with_what_superset_answered():
    checks = _statuses([replace(KPI, result={"http_status": 400, "error": "column « churn » does not exist",
                                              "rowcount": 0, "data": []})])
    assert checks["rows_no_error"].status == "fail" and "churn" in checks["rows_no_error"].sentence


def test_nothing_to_look_at_is_skipped_not_passed():
    checks = _statuses([replace(KPI, time_range=None, width=None)], [KPI])
    assert checks["title_period_matches_filter"].status == "skipped"
    assert checks["data_fresh_for_relative_filter"].status == "skipped"
    assert checks["topn_nulls_last"].status == "skipped" and checks["labels_not_truncated"].status == "skipped"


@pytest.mark.parametrize("title, days", [
    ("Degraded users today", 1), ("Utilisateurs actifs aujourd'hui", 1), ("QoE, last 7 days", 7),
    ("QoE des 30 derniers jours", 30), ("QoE Score, weekly trend", None), ("Top 5 · QoE Score by region", None),
    ("QoE this month", 30)])
def test_a_title_says_a_period_or_none(title, days):
    assert title_days(title) == days


@pytest.mark.parametrize("time_range, days", [
    ("Last week", 7), ("Last 14 days", 14), ('DATEADD(DATETIME("today"), -90, day) : today', 90),
    ("today : tomorrow", 1), ("No filter", None), (None, None), ("2026-07-01 : 2026-10-01", 92)])
def test_a_filter_covers_so_many_days(time_range, days):
    assert filter_days(time_range, TODAY) == days
