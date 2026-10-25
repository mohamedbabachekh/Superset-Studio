"""The governed mart, built by engine/sql/mart_cem_qoe_daily.sql as bootstrap.sql builds it, in a throwaway database.

The build needs a PostgreSQL in which it may create a database: AIBI_TEST_PG_ADMIN_DSN names one, for example
`postgresql://devkit:<password>@devkit-db:5432/devkit` from inside the kit. Without it these tests are skipped and
say why; the checks on bootstrap.sql's text below them run everywhere.

The database is created for the test and dropped after it, so the kit's own `bi` schema is never touched, and
no role is created or changed: roles belong to the whole cluster, and bootstrap.sql's role section is not run.
"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

import pytest

from aibi import data_checks

SQL_DIR = Path(__file__).resolve().parents[1] / "sql"
BOOTSTRAP = SQL_DIR / "bootstrap.sql"
MART = SQL_DIR / "mart_cem_qoe_daily.sql"


def _landing_sql() -> str:
    """bootstrap.sql's landed extract, between its two markers. Its grant names a role of the kit's, which a
    throwaway database on another cluster may not have, and grants are not what is tested here."""
    text = BOOTSTRAP.read_text(encoding="utf-8")
    block = text.split("-- landing:begin", 1)[1].split("-- landing:end", 1)[0]
    return "\n".join(line for line in block.splitlines() if not line.lstrip().lower().startswith("grant "))


@pytest.fixture(scope="module")
def warehouse():
    dsn = os.environ.get("AIBI_TEST_PG_ADMIN_DSN")
    if not dsn:
        pytest.skip("no disposable PostgreSQL: set AIBI_TEST_PG_ADMIN_DSN to a role that may CREATE DATABASE")
    psycopg2 = pytest.importorskip("psycopg2")
    try:
        admin = psycopg2.connect(dsn, connect_timeout=5)
    except psycopg2.Error as exc:
        pytest.skip(f"the PostgreSQL named by AIBI_TEST_PG_ADMIN_DSN is not reachable: {str(exc).strip()[:160]}")
    admin.autocommit = True
    name = "aibi_mart_test_" + uuid.uuid4().hex[:10]
    with admin.cursor() as cursor:
        cursor.execute(f"create database {name}")
    parts = urlsplit(dsn)
    db = psycopg2.connect(urlunsplit(parts._replace(path="/" + name)), connect_timeout=5)
    db.autocommit = True
    try:
        with db.cursor() as cursor:
            cursor.execute("create schema cem_landing; create schema bi;")
            cursor.execute(_landing_sql())
            cursor.execute(MART.read_text(encoding="utf-8"))
        yield db
    finally:
        db.close()
        with admin.cursor() as cursor:
            cursor.execute(f"drop database if exists {name}")
        admin.close()


def _one(db, sql: str):
    with db.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()


def test_the_mart_has_the_dbt_builds_rows_and_a_region_code_on_every_one(warehouse):
    assert _one(warehouse, "select count(*) from cem_landing.site_kpi_daily")[0] == 23040
    # dbt grouped the site rows by (day, region, technology): the same keys, so the same 5,760 rows
    keys = _one(warehouse, "select count(*) from (select distinct kpi_date, region_name, upper(rat) "
                           "from cem_landing.site_kpi_daily) k")[0]
    rows, regions, coded, codes, unique_keys = _one(
        warehouse, "select count(*), count(distinct region), count(region_iso), count(distinct region_iso), "
                   "count(distinct (date, region, rat)) from bi.mart_cem_qoe_daily")
    assert keys == 5760
    assert rows == keys == unique_keys
    assert regions == 16 and codes == 16
    assert coded == rows, "a row of the mart has no region_iso"


def test_the_mart_keeps_the_columns_charts_read_and_adds_region_iso_last(warehouse):
    with warehouse.cursor() as cursor:
        cursor.execute("select column_name, data_type from information_schema.columns "
                       "where table_schema = 'bi' and table_name = 'mart_cem_qoe_daily' order by ordinal_position")
        columns = cursor.fetchall()
    assert columns == [("date", "date"), ("region", "text"), ("rat", "text"), ("qoe_score", "numeric"),
                       ("active_users", "bigint"), ("degraded_users", "bigint"),
                       ("loaded_at", "timestamp with time zone"), ("region_iso", "text")]


def test_the_score_is_the_user_weighted_site_score(warehouse):
    """One row recomputed from the site level by hand: the mart's score is sum(score × users) / sum(users)."""
    built, by_hand = _one(warehouse, """
        select m.qoe_score,
               round(sum(s.qoe_score * s.active_users) / sum(s.active_users), 3)
        from bi.mart_cem_qoe_daily m
        join bi.int_cem__qoe_site_daily s on s.date = m.date and s.region = m.region and s.rat = m.rat
        where m.region = 'Grand Casablanca' and m.rat = '4G' and m.date = (select max(date) from bi.mart_cem_qoe_daily)
        group by m.qoe_score""")
    assert built == by_hand
    low, high = _one(warehouse, "select min(qoe_score), max(qoe_score) from bi.mart_cem_qoe_daily")
    assert 1 <= low <= high <= 5


def test_the_build_runs_again_and_leaves_nothing_half_built(warehouse):
    with warehouse.cursor() as cursor:
        cursor.execute(MART.read_text(encoding="utf-8"))
    assert _one(warehouse, "select count(*) from bi.mart_cem_qoe_daily")[0] == 5760
    assert _one(warehouse, "select count(*) from bi.dim_region")[0] == 16
    leftovers = _one(warehouse, "select count(*) from pg_tables where schemaname = 'bi' and tablename like '%__next'")
    assert leftovers[0] == 0


def test_every_data_check_passes_on_the_build(warehouse):
    def run(sql: str, purpose: str):
        value = _one(warehouse, sql)[0]
        return SimpleNamespace(scalar=lambda: value)

    report = data_checks.run_checks(run)
    assert len(report.checks) == 31
    assert {c.status for c in report.checks} == {"pass"}, [(c.subject, c.detail) for c in report.checks
                                                           if c.status != "pass"]


# ── bootstrap.sql's text: no database needed ─────────────────────────────────────────────────────────────────
def test_bootstrap_includes_the_mart_as_bi_builder():
    text = BOOTSTRAP.read_text(encoding="utf-8")
    assert re.search(r"set role bi_builder;\s*\n\\ir mart_cem_qoe_daily\.sql\s*\nreset role;", text)


def test_bootstrap_names_the_retired_dbt_role_and_schema_only_to_drop_them():
    lines = [line.strip() for line in BOOTSTRAP.read_text(encoding="utf-8").splitlines()
             if re.search(r"bi_dev|aibi_dbt_dev", line, re.I)]
    allowed = (r"select exists \(select from pg_roles where rolname = 'aibi_dbt_dev'\) as retire_dbt_role \\gset",
               r"reassign owned by aibi_dbt_dev to aibi_records_writer;",
               r"drop owned by aibi_dbt_dev;", r"drop role aibi_dbt_dev;", r"drop schema if exists bi_dev cascade;")
    assert lines and all(any(re.fullmatch(a, line) for a in allowed) for line in lines), lines


def test_bootstrap_gives_the_records_writer_its_password_and_the_records():
    text = BOOTSTRAP.read_text(encoding="utf-8")
    assert "alter role aibi_records_writer password :'records_writer_pw';" in text
    assert "create schema if not exists bi_factory authorization aibi_records_writer;" in text
    assert ("alter default privileges for role aibi_records_writer in schema bi_factory "
            "grant select on tables to bi_records_reader;") in text
