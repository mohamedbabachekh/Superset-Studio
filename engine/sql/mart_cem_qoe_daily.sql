-- The governed CEM layer in schema `bi`, built in plain SQL: the region reference, the staging and site-level
-- views, and the certified mart with the region's ISO code joined in.
--
-- This replaced the dbt project (ADR 0027). The SQL is dbt's own models and seed, kept column for column, so
-- the datasets Superset already holds keep their names and columns; the mart gains `region_iso` at the end, so
-- that a map is drawn from the certified mart and never again from a per-project copy of it.
--
-- bootstrap.sql includes this file on every start, as bi_builder, after the landed extract is refilled. It is
-- plain SQL with no psql command in it, so that engine/tests/test_mart_sql.py can run it against a throwaway
-- database. It is idempotent: each table is built under a second name, then put in place of the old one in a
-- single transaction, so a chart reads either the old table or the new one, never a half-built one.
--
-- The checks dbt ran on these relations are engine/aibi/data_checks.py, run on Submit.

-- ── the region reference (dbt seed dim_region) ─────────────────────────────────────────────────────────────
-- Sixteen regions in the division Superset 6.1's Morocco map is drawn with, codes MA-01 to MA-16, read out of
-- the image's own geometry. Today's twelve-region codes would join perfectly and draw an empty map.
drop table if exists bi.dim_region__next;
create table bi.dim_region__next (region text, region_iso text);
insert into bi.dim_region__next (region, region_iso) values
    ('Tanger - Tétouan',                     'MA-01'),
    ('Gharb - Chrarda - Béni Hssen',         'MA-02'),
    ('Taza - Al Hoceima - Taounate',         'MA-03'),
    ('Oriental',                             'MA-04'),
    ('Fès - Boulemane',                      'MA-05'),
    ('Meknès - Tafilalet',                   'MA-06'),
    ('Rabat - Salé - Zemmour - Zaer',        'MA-07'),
    ('Grand Casablanca',                     'MA-08'),
    ('Chaouia - Ouardigha',                  'MA-09'),
    ('Doukkala - Abda',                      'MA-10'),
    ('Marrakech - Tensift - Al Haouz',       'MA-11'),
    ('Tadla - Azilal',                       'MA-12'),
    ('Souss - Massa - Draâ',                 'MA-13'),
    ('Guelmim - Es-Semara',                  'MA-14'),
    ('Laâyoune - Boujdour - Sakia El Hamra', 'MA-15'),
    ('Oued el Dahab',                        'MA-16');

begin;
drop table if exists bi.dim_region;
alter table bi.dim_region__next rename to dim_region;
commit;

-- ── staging and site level (dbt views stg_cem__site_kpi_daily, int_cem__qoe_site_daily) ─────────────────────
-- Views, as dbt made them: they hold no rows of their own, so there is nothing to swap. `create or replace`
-- keeps the views Superset's dataset cem.qoe_site_daily already reads.
create or replace view bi.stg_cem__site_kpi_daily as
select
    kpi_date::date                      as date,
    site_id,
    site_name,
    region_name                         as region,
    upper(rat)                          as rat,
    active_users::bigint                as active_users,
    degraded_users::bigint              as degraded_users,
    avg_throughput_mbps::numeric(10, 2) as avg_throughput_mbps,
    avg_latency_ms::numeric(10, 2)      as avg_latency_ms,
    drop_rate_pct::numeric(6, 3)        as drop_rate_pct,
    landed_at
from cem_landing.site_kpi_daily
where kpi_date is not null;

-- The QoE score, 1 to 5, from the three KPIs a subscriber feels, computed once at the grain it is measured.
-- Throughput counts for half and is judged against what the technology can deliver (6 Mbit/s is excellent on
-- 3G and poor on 4G); latency counts for 30 %, drops for 20 %. This is the formula dbt's macro cem_qoe_score
-- held, written out once, here, so that no other relation carries a copy of it.
create or replace view bi.int_cem__qoe_site_daily as
select
    date,
    site_id,
    site_name,
    region,
    rat,
    active_users,
    degraded_users,
    avg_throughput_mbps,
    avg_latency_ms,
    drop_rate_pct,
    round(
        greatest(1.0, least(5.0,
            1.0 + 4.0 * (
                  0.50 * least(avg_throughput_mbps / (case rat
                                                         when '5G' then 150.0
                                                         when '4G' then 40.0
                                                         when '3G' then 6.0
                                                         else 0.3
                                                      end), 1.0)
                + 0.30 * (1.0 - least(avg_latency_ms / 300.0, 1.0))
                + 0.20 * (1.0 - least(drop_rate_pct / 5.0, 1.0))
            )
        ))::numeric,
        3
    ) as qoe_score
from bi.stg_cem__site_kpi_daily;

-- ── the certified mart (dbt model mart_cem_qoe_daily, dataset cem.qoe_daily) ───────────────────────────────
-- Day, region, technology. Sites are gone; what is left is safe to put on a dashboard. The score is weighted by
-- users here and stays weightable afterwards: a chart recomputes sum(qoe_score * active_users) /
-- sum(active_users) over whatever it groups by (metric cem.qoe_score).
--
-- The region code is a LEFT join: a region missing from the reference keeps its rows, with no code, and the
-- data check relationships_mart_cem_qoe_daily_region__region__ref_dim_region_ names it at Submit, rather than
-- its rows vanishing from every chart without a word.
drop table if exists bi.mart_cem_qoe_daily__next;
create table bi.mart_cem_qoe_daily__next as
select
    m.date,
    m.region,
    m.rat,
    m.qoe_score,
    m.active_users,
    m.degraded_users,
    m.loaded_at,
    r.region_iso
from (
    select
        date,
        region,
        rat,
        round(sum(qoe_score * active_users) / nullif(sum(active_users), 0), 3)::numeric(5, 3) as qoe_score,
        sum(active_users)::bigint   as active_users,
        sum(degraded_users)::bigint as degraded_users,
        current_timestamp           as loaded_at
    from bi.int_cem__qoe_site_daily
    group by date, region, rat
) m
left join bi.dim_region r on r.region = m.region;

begin;
drop table if exists bi.mart_cem_qoe_daily;
alter table bi.mart_cem_qoe_daily__next rename to mart_cem_qoe_daily;
commit;

analyze bi.dim_region;
analyze bi.mart_cem_qoe_daily;
