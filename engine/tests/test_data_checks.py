"""The engine's data checks are the 31 tests dbt ran, under dbt's names, and each says what it found.

The checks are plain counts, so an in-memory SQLite database with a schema attached as `bi` runs them unchanged:
these tests need no PostgreSQL. test_mart_sql.py runs the same checks against the real build.
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from aibi import data_checks
from aibi.data_checks import CHECKS, run_checks
from aibi.policy_engine import PolicyError

# The 28 names the dbt-runner recorded for its production build (bi_factory.dbt_tests, environment prod, read
# on 2026-10-24), and the three source tests dbt names with a `source_` prefix and records nowhere else.
DBT_TEST_NAMES = {
    "accepted_range_int_cem__qoe_site_daily_active_users__0",
    "accepted_range_int_cem__qoe_site_daily_qoe_score__5__1",
    "accepted_range_mart_cem_qoe_daily_active_users__0",
    "accepted_range_mart_cem_qoe_daily_degraded_users__0",
    "accepted_range_mart_cem_qoe_daily_qoe_score__5__1",
    "accepted_values_mart_cem_qoe_daily_rat__2G__3G__4G__5G",
    "accepted_values_stg_cem__site_kpi_daily_rat__2G__3G__4G__5G",
    "assert_degraded_not_above_active",
    "not_null_dim_region_region",
    "not_null_dim_region_region_iso",
    "not_null_int_cem__qoe_site_daily_active_users",
    "not_null_int_cem__qoe_site_daily_qoe_score",
    "not_null_mart_cem_qoe_daily_active_users",
    "not_null_mart_cem_qoe_daily_date",
    "not_null_mart_cem_qoe_daily_degraded_users",
    "not_null_mart_cem_qoe_daily_qoe_score",
    "not_null_mart_cem_qoe_daily_rat",
    "not_null_mart_cem_qoe_daily_region",
    "not_null_stg_cem__site_kpi_daily_date",
    "not_null_stg_cem__site_kpi_daily_rat",
    "not_null_stg_cem__site_kpi_daily_region",
    "not_null_stg_cem__site_kpi_daily_site_id",
    "relationships_mart_cem_qoe_daily_region__region__ref_dim_region_",
    "relationships_stg_cem__site_kpi_daily_region__region__ref_dim_region_",
    "unique_combination_int_cem__qoe_site_daily_date__site_id__rat",
    "unique_combination_mart_cem_qoe_daily_date__region__rat",
    "unique_dim_region_region",
    "unique_dim_region_region_iso",
    "source_not_null_cem_landing_site_kpi_daily_kpi_date",
    "source_not_null_cem_landing_site_kpi_daily_site_id",
    "source_not_null_cem_landing_site_kpi_daily_rat",
}


def _warehouse() -> sqlite3.Connection:
    """Two regions, two technologies, two days, one site per region: a build every check passes on."""
    db = sqlite3.connect(":memory:")
    db.execute("attach database ':memory:' as bi")
    db.execute("create table bi.dim_region (region text, region_iso text)")
    db.executemany("insert into bi.dim_region values (?, ?)", [("Oriental", "MA-04"), ("Grand Casablanca", "MA-08")])
    db.execute("create table bi.int_cem__qoe_site_daily (date text, site_id text, site_name text, region text, "
               "rat text, active_users integer, degraded_users integer, avg_throughput_mbps real, "
               "avg_latency_ms real, drop_rate_pct real, qoe_score real)")
    db.execute("create table bi.mart_cem_qoe_daily (date text, region text, rat text, qoe_score real, "
               "active_users integer, degraded_users integer, loaded_at text, region_iso text)")
    for day in ("2026-10-22", "2026-10-23"):
        for region, iso, site in (("Oriental", "MA-04", "ORI-001"), ("Grand Casablanca", "MA-08", "CAS-001")):
            for rat in ("4G", "5G"):
                db.execute("insert into bi.int_cem__qoe_site_daily values (?, ?, ?, ?, ?, 100, 10, 40, 60, 0.9, 4.2)",
                           (day, site, "Site " + site, region, rat))
                db.execute("insert into bi.mart_cem_qoe_daily values (?, ?, ?, 4.2, 100, 10, '2026-10-24', ?)",
                           (day, region, rat, iso))
    return db


def _runner(db: sqlite3.Connection, ran: list[str]):
    def run(sql: str, purpose: str):
        ran.append(purpose)
        value = db.execute(sql).fetchone()[0]
        return SimpleNamespace(scalar=lambda: value)
    return run


def test_the_31_checks_carry_the_dbt_test_names():
    ids = [c.id for c in CHECKS]
    assert len(ids) == 31
    assert len(set(ids)) == 31, "a check name is used twice"
    assert set(ids) == DBT_TEST_NAMES
    kinds = {c.kind for c in CHECKS}
    assert kinds == {"not_null", "unique", "accepted_values", "relationships", "accepted_range",
                     "unique_combination", "singular"}


def test_every_check_passes_on_a_sound_build():
    ran: list[str] = []
    report = run_checks(_runner(_warehouse(), ran))
    assert len(report.checks) == 31 and len(ran) == 31
    assert {c.status for c in report.checks} == {"pass"}, [c.detail for c in report.checks if c.status != "pass"]
    assert all(c.detail for c in report.checks)


def test_one_region_without_a_code_fails_exactly_the_not_null_check_with_a_sentence():
    db = _warehouse()
    db.execute("update bi.dim_region set region_iso = null where region = 'Oriental'")
    report = run_checks(_runner(db, []))
    failed = [c for c in report.checks if c.status == "fail"]
    assert [c.subject for c in failed] == ["not_null_dim_region_region_iso"]
    assert failed[0].detail == "1 row(s) of the region reference have no region_iso"
    assert failed[0].evidence["offending"] == 1


@pytest.mark.parametrize("breakage, expected", [
    ("update bi.mart_cem_qoe_daily set rat = '6G' where rowid = 1",
     {"accepted_values_mart_cem_qoe_daily_rat__2G__3G__4G__5G"}),
    ("update bi.mart_cem_qoe_daily set degraded_users = 500 where rowid = 1",
     {"assert_degraded_not_above_active"}),
    ("update bi.mart_cem_qoe_daily set qoe_score = 5.5 where rowid = 1",
     {"accepted_range_mart_cem_qoe_daily_qoe_score__5__1"}),
    ("update bi.int_cem__qoe_site_daily set region = 'Atlantis' where rowid = 1",
     {"relationships_stg_cem__site_kpi_daily_region__region__ref_dim_region_"}),
    ("insert into bi.mart_cem_qoe_daily select * from bi.mart_cem_qoe_daily where rowid = 1",
     {"unique_combination_mart_cem_qoe_daily_date__region__rat"}),
    ("insert into bi.dim_region values ('Oriental', 'MA-99')", {"unique_dim_region_region"}),
])
def test_each_kind_of_breakage_is_named_by_its_own_check(breakage, expected):
    db = _warehouse()
    db.execute(breakage)
    report = run_checks(_runner(db, []))
    assert {c.subject for c in report.checks if c.status == "fail"} == expected


def test_a_refused_check_is_skipped_with_the_reason_never_passed():
    def refuse(sql, purpose):
        raise PolicyError("the query was refused: bi.dim_region is not a registered dataset", "sql_refused")
    report = run_checks(refuse, dataset_ids=["cem.region"])
    assert len(report.checks) == 4
    assert {c.status for c in report.checks} == {"skipped"}
    assert all("not a registered dataset" in c.detail for c in report.checks)


def test_a_column_above_the_requesters_clearance_is_not_asked_for():
    ran: list[str] = []
    report = run_checks(_runner(_warehouse(), ran), dataset_ids=["cem.region"],
                        readable={"cem.region": ["region"]})
    skipped = {c.subject for c in report.checks if c.status == "skipped"}
    assert skipped == {"not_null_dim_region_region_iso", "unique_dim_region_region_iso"}
    assert len(ran) == 2


def test_a_dashboard_on_the_mart_is_checked_all_the_way_down():
    assert len(data_checks.checks_for(["cem.qoe_daily"])) == 31
    assert {c.dataset for c in data_checks.checks_for(["cem.region"])} == {"cem.region"}
    assert data_checks.checks_for(["roaming.operator_daily"]) == []


def test_the_gateway_accepts_every_check_for_a_cleared_requester(registry, policy):
    relations = data_checks.relations_from(registry)
    assert relations == data_checks.DEFAULT_RELATIONS
    developer = policy.identify("dev.user")
    regional = policy.identify("east.analyst")
    for check in CHECKS:
        sql = check.statement(relations)
        verdict = policy.validate_sql(sql, developer)
        assert verdict.ok, (check.id, verdict.problems)
        # the regional analyst's row policy is applied to what the check counts, and the result still parses
        assert policy.validate_sql(sql, regional).ok
        assert "governed_query" in policy.secure_sql(sql, regional, 2)


def test_a_viewer_cannot_run_them(policy):
    """guest.user holds no CEM dataset: the gateway refuses every check before it reaches the database."""
    guest = policy.identify("guest.user")
    for check in CHECKS:
        assert not policy.validate_sql(check.statement(data_checks.DEFAULT_RELATIONS), guest).ok, check.id


def test_submit_runs_the_checks_through_the_validation_agent(registry, policy):
    """validation_agent.data(), which Submit's full validation calls, ends with the checks of the datasets
    the dashboard reads — here even after the dataset's own schema check failed and stopped its other checks."""
    from aibi.validation_agent import ValidationAgent

    runner = _runner(_warehouse(), [])

    def run_sql(sql: str, purpose: str):
        if purpose.startswith("schema of"):
            raise RuntimeError("column region_iso does not exist")
        return runner(sql, purpose)

    agent = ValidationAgent(registry, policy, sql=SimpleNamespace(shape=lambda dataset, columns: "select 1"),
                            store=None)
    report = agent.data([registry.dataset("cem.qoe_daily")], {}, run_sql)
    names = [c.name for c in report.checks]
    assert names[0] == "schema" and report.checks[0].status == "fail"
    checks = [c for c in report.checks if c.name == "data check"]
    assert len(checks) == 31 and {c.status for c in checks} == {"pass"}
