-- The warehouse side of the AI BI engine: four roles, three schemas, a landed CEM extract and the governed mart.
--
-- Run by the `aibi-db-init` service on EVERY start, as the kit's database owner, and idempotent — the kit's own
-- kit/initdb/ scripts run only when PostgreSQL creates its data directory, which a kit installed last week already did.
--
--   role                 may                                       used by
--   bi_builder           create in `bi`, read `cem_landing`        this file, which builds the mart as that role
--   aibi_records_writer  create in `bi_factory` ONLY               the AI BI service: its own records (projects,
--                                                                  gates, audit), copied there for Superset
--   bi_reader            read `bi`, write nothing                  the data gateway, and Superset's BI connection
--   bi_records_reader    read `bi_factory`, write nothing          Superset's SECOND connection, closed to SQL Lab:
--                                                                  the dashboard over the engine's records
--
-- The AI service never holds bi_builder's password or the owner's: what it can damage is the copy of its own
-- records that Superset draws (the records themselves are in its volume, not here). That copy holds the audit
-- trail: the role every BI chart reads through cannot see it.
--
-- The governed mart was built by dbt until ADR 0027; it is now mart_cem_qoe_daily.sql, included below. The role
-- dbt's development builds ran as, and the schema of drafts they wrote, are retired here once, on the first
-- start after the change: what that role owned (the engine's records in bi_factory) passes to the records
-- writer, and the drafts are dropped.
\set ON_ERROR_STOP on

-- A password left unset would otherwise stop the file at a syntax error that names neither the variable nor
-- where it comes from.
\if :{?records_writer_pw}
\else
do $$ begin raise exception 'records_writer_pw is not set: aibi-db-init passes it to psql with -v, from the records writer''s password in .env'; end $$;
\endif

select 'create role bi_builder login'          where not exists (select from pg_roles where rolname = 'bi_builder')          \gexec
select 'create role aibi_records_writer login' where not exists (select from pg_roles where rolname = 'aibi_records_writer') \gexec
select 'create role bi_reader login'           where not exists (select from pg_roles where rolname = 'bi_reader')           \gexec
select 'create role bi_records_reader login'   where not exists (select from pg_roles where rolname = 'bi_records_reader')   \gexec

alter role bi_builder          password :'builder_pw';
alter role aibi_records_writer password :'records_writer_pw';
alter role bi_reader           password :'reader_pw';
alter role bi_records_reader   password :'records_pw';

-- Read-only in the role itself, not only in the code that uses it: a session that forgets to ask still cannot write.
alter role bi_reader set default_transaction_read_only = on;
alter role bi_reader set statement_timeout = '30s';
alter role bi_records_reader set default_transaction_read_only = on;
alter role bi_records_reader set statement_timeout = '30s';
alter role aibi_records_writer set statement_timeout = '120s';

-- ── the retired dbt role, once ─────────────────────────────────────────────────────────────────────────────
-- REASSIGN moves what it owned, the bi_factory schema and its tables, to the records writer, so the engine's
-- records survive the change. DROP OWNED then takes back the grants it held and its default privileges, without
-- which PostgreSQL refuses to drop the role.
select exists (select from pg_roles where rolname = 'aibi_dbt_dev') as retire_dbt_role \gset
\if :retire_dbt_role
reassign owned by aibi_dbt_dev to aibi_records_writer;
drop owned by aibi_dbt_dev;
drop role aibi_dbt_dev;
\endif
drop schema if exists bi_dev cascade;

create schema if not exists cem_landing;
create schema if not exists bi         authorization bi_builder;
create schema if not exists bi_factory authorization aibi_records_writer;

comment on schema bi_factory  is 'the AI BI engine''s own records, copied here so that Superset can draw them — rewritten whole';
comment on schema cem_landing is 'the CEM extract as landed — synthetic in this kit, a real extract''s with a real cluster';
comment on schema bi          is 'the governed relations — built by mart_cem_qoe_daily.sql, as bi_builder, at every start';

grant usage on schema cem_landing to bi_builder;
grant usage on schema bi          to bi_reader;
grant usage on schema bi_factory  to bi_records_reader;

grant select on all tables in schema bi         to bi_reader;
grant select on all tables in schema bi_factory to bi_records_reader;
alter default privileges for role bi_builder          in schema bi         grant select on tables to bi_reader;
alter default privileges for role aibi_records_writer in schema bi_factory grant select on tables to bi_records_reader;
-- an install that ran the first version of this file gave bi_reader the engine's records too: taken back
revoke all on schema bi_factory from bi_reader;
revoke all on all tables in schema bi_factory from bi_reader;
alter default privileges for role aibi_records_writer in schema bi_factory revoke select on tables from bi_reader;

-- ── the landed extract ─────────────────────────────────────────────────────────────────────────────────────
-- SYNTHETIC. Sixteen regions, four sites each, four technologies, ninety days ending yesterday. Every value
-- is a pure function of (site, technology, day), so two installs draw the same dashboard and a test can
-- assert a number. The table is refilled whole, in one transaction, exactly as tools/draft/cem_to_mart.py would
-- replace an extract — a chart never reads it half-written.
--
-- The lines from « landing:begin » to « landing:end » are pure SQL: engine/tests/test_mart_sql.py runs them in a
-- throwaway database to build the mart from the same 23,040 rows.
-- landing:begin
create table if not exists cem_landing.site_kpi_daily (
    kpi_date            date           not null,
    site_id             text           not null,
    site_name           text           not null,
    region_name         text           not null,
    rat                 text           not null,
    active_users        bigint         not null,
    degraded_users      bigint         not null,
    avg_throughput_mbps numeric(10, 2) not null,
    avg_latency_ms      numeric(10, 2) not null,
    drop_rate_pct       numeric(6, 3)  not null,
    landed_at           timestamptz    not null default now()
);
grant select on cem_landing.site_kpi_daily to bi_builder;

begin;
truncate cem_landing.site_kpi_daily;

insert into cem_landing.site_kpi_daily
    (kpi_date, site_id, site_name, region_name, rat, active_users, degraded_users,
     avg_throughput_mbps, avg_latency_ms, drop_rate_pct)
with regions (region_name, code, population, quality) as (
    -- population: relative size of the customer base · quality: how good the network is there, 0 to 1
    values
        ('Tanger - Tétouan',                     'TNG', 0.62, 0.80),
        ('Gharb - Chrarda - Béni Hssen',         'GHB', 0.38, 0.71),
        ('Taza - Al Hoceima - Taounate',         'TAZ', 0.33, 0.64),
        ('Oriental',                             'ORI', 0.40, 0.69),
        ('Fès - Boulemane',                      'FES', 0.42, 0.76),
        ('Meknès - Tafilalet',                   'MEK', 0.44, 0.72),
        ('Rabat - Salé - Zemmour - Zaer',        'RBT', 0.70, 0.86),
        ('Grand Casablanca',                     'CAS', 1.00, 0.88),
        ('Chaouia - Ouardigha',                  'CHA', 0.34, 0.70),
        ('Doukkala - Abda',                      'DKA', 0.36, 0.68),
        ('Marrakech - Tensift - Al Haouz',       'MRK', 0.66, 0.78),
        ('Tadla - Azilal',                       'TAD', 0.27, 0.63),
        ('Souss - Massa - Draâ',                 'SMD', 0.58, 0.74),
        ('Guelmim - Es-Semara',                  'GLM', 0.12, 0.60),
        ('Laâyoune - Boujdour - Sakia El Hamra', 'LAY', 0.10, 0.62),
        ('Oued el Dahab',                        'OED', 0.05, 0.58)
),
sites as (
    select r.region_name, r.population, r.quality,
           r.code || '-' || lpad(n::text, 3, '0')      as site_id,
           'Site ' || r.code || ' ' || lpad(n::text, 3, '0') as site_name
    from regions r
    cross join generate_series(1, 4) as n
),
rats (rat, user_share, throughput_target, latency_base, drop_base) as (
    values
        ('2G', 0.04,   0.3, 230.0, 2.6),
        ('3G', 0.18,   6.0, 150.0, 1.7),
        ('4G', 0.60,  40.0,  65.0, 0.9),
        ('5G', 0.18, 150.0,  28.0, 0.5)
),
days as (
    select d::date as kpi_date
    from generate_series(current_date - 90, current_date - 1, interval '1 day') as d
),
draws as (
    select d.kpi_date, s.site_id, s.site_name, s.region_name, s.population, s.quality,
           t.rat, t.user_share, t.throughput_target, t.latency_base, t.drop_base,
           -- three repeatable draws in [0, 1)
           (abs(hashtext(s.site_id || t.rat || d.kpi_date::text || 'u')) % 10000) / 10000.0 as u1,
           (abs(hashtext(s.site_id || t.rat || d.kpi_date::text || 'q')) % 10000) / 10000.0 as u2,
           (abs(hashtext(s.site_id || t.rat || d.kpi_date::text || 'd')) % 10000) / 10000.0 as u3,
           -- a week has a shape, and the network improves slowly over the quarter
           1.0 + 0.07 * sin(2 * pi() * extract(dow from d.kpi_date) / 7.0)          as weekly,
           1.0 + 0.05 * (d.kpi_date - (current_date - 90)) / 90.0                   as drift
    from days d
    cross join sites s
    cross join rats t
),
kpis as (
    select *,
           greatest(0.35, least(0.98, quality * drift * (0.94 + 0.12 * u2)))        as q,
           round(60000 * population * user_share * weekly * (0.85 + 0.30 * u1))     as users
    from draws
)
select kpi_date, site_id, site_name, region_name, rat,
       users::bigint,
       round(users * greatest(0.01, least(0.60, 0.46 - 0.44 * q + 0.06 * u3)))::bigint,
       round((throughput_target * (0.25 + 0.75 * q) * (0.92 + 0.16 * u3))::numeric, 2),
       round((latency_base * (1.75 - q) * (0.92 + 0.16 * u1))::numeric, 2),
       round((drop_base * (1.80 - q) * (0.85 + 0.30 * u2))::numeric, 3)
from kpis;

commit;

-- landing:end
analyze cem_landing.site_kpi_daily;

select 'cem_landing.site_kpi_daily: ' || count(*) || ' rows, ' || min(kpi_date) || ' → ' || max(kpi_date)
from cem_landing.site_kpi_daily;

-- ── the governed mart ──────────────────────────────────────────────────────────────────────────────────────
-- Built as bi_builder, so that it owns what it builds, as it did under dbt, and its default privileges give
-- bi_reader the new tables. The grant after it covers a table an older install built as another role.
set role bi_builder;
\ir mart_cem_qoe_daily.sql
reset role;
grant select on all tables in schema bi to bi_reader;

select 'bi.mart_cem_qoe_daily: ' || count(*) || ' rows, ' || count(distinct region) || ' regions, '
       || count(*) filter (where region_iso is null) || ' without a region code'
from bi.mart_cem_qoe_daily;
