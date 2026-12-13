-- « Santé et usage de la plateforme » (superset-srv, 2026-12-05): usage, data freshness, query times / timeouts and
-- inventory, beside the error views of health-views.sql (run that file first).
--
-- Two kinds of objects, all in schema `health` (read by the superset_health login, which reads nothing else):
--   · tables filled by health-sync.py every 10 minutes (cron on the host):
--       refresh_dashboard / refresh_request  the refresher's state, copied from Redis (only Redis has it)
--       query_daily                          every chart query (ChartDataRestApi.data in `logs`) summed per day,
--                                            dashboard, chart, dataset and user — `logs` is 5 GB, the views must
--                                            not scan it
--       dashboard_open                       one row per dashboard opened (DashboardRestApi.get: one per page load,
--                                            the SharpSight platform's included — its pages send no browser events)
--       sync_state                           when each part was last copied
--   · views on top, one per tab of the dashboard (platform_*).
-- Times are shown in Moroccan time (logs and Redis are in UTC). Re-runnable: tables are kept, views re-created.
begin;

create table if not exists health.refresh_dashboard (
  dashboard_id int primary key, title text, schedule text, source text, requests int, cached int,
  data_from timestamptz, next_at timestamptz, failed int, error text);
create table if not exists health.refresh_request (
  fp text primary key, dashboard_id int, slice_id int, dataset_id int, daily boolean,
  seen_at timestamptz, read_at timestamptz, failed_at timestamptz, fails int, error text);
create table if not exists health.query_daily (
  day date not null, dashboard_id int, slice_id int, dataset_id int, user_id int,
  n int not null, n_cached int not null, total_ms bigint, max_ms int, p50_ms int, p95_ms int,
  n_10s int not null, n_60s int not null, n_300s int not null);
create index if not exists query_daily_day on health.query_daily (day);
create table if not exists health.dashboard_open (log_id int primary key, dttm timestamp not null, dashboard_id int, user_id int);
create index if not exists dashboard_open_dttm on health.dashboard_open (dttm);
create table if not exists health.sync_state (part text primary key, at timestamptz, info text);
-- one sample of the machine per sync (health-sync.py): /proc of the host, the Superset container's cgroup,
-- Redis and Postgres sizes; 90 days kept
create table if not exists health.server_sample (
  at timestamptz primary key, cores int, load1 real, load5 real, load15 real, cpu_pct real,
  cpu_busy bigint, cpu_total bigint, mem_total bigint, mem_avail bigint, disk_total bigint, disk_avail bigint,
  psi_cpu real, psi_mem real, psi_io real, superset_mem bigint, superset_mem_max bigint, redis_mem bigint,
  pg_size bigint, pg_conns int, logs_size bigint);

drop view if exists health.platform_kpi, health.platform_dashboard, health.platform_open, health.platform_query,
                    health.platform_slow_chart, health.platform_refresh, health.platform_connection,
                    health.platform_user, health.platform_created cascade;

-- the error views of health-views.sql read 90 days of browser events (~3 s): kept as snapshots, refreshed by
-- health-sync.py, so the views below and the SharpSight page read a finished result
drop materialized view if exists health.dashboard_status_m, health.chart_status_m cascade;
create materialized view health.chart_status_m as select * from health.chart_status;
create materialized view health.dashboard_status_m as select * from health.dashboard_status;
-- one row per chart / per dashboard: the unique keys let health-sync.py refresh them CONCURRENTLY, so the page is
-- never locked out while a snapshot is rebuilt (2026-12-12, « deadlock detected » → 500 on the Santé page)
create unique index chart_status_m_key on health.chart_status_m (chart_id);
create unique index dashboard_status_m_key on health.dashboard_status_m (dashboard_id);
grant select on health.chart_status_m, health.dashboard_status_m to superset_health;

-- UTC (logs) → Moroccan time
create or replace function health.local(t timestamp) returns timestamp language sql immutable as
$$ select (t at time zone 'UTC') at time zone 'Africa/Casablanca' $$;
create or replace function health.local(t timestamptz) returns timestamp language sql immutable as
$$ select t at time zone 'Africa/Casablanca' $$;
create or replace function health.now_local() returns timestamp language sql stable as
$$ select now() at time zone 'Africa/Casablanca' $$;

-- who sent a request: the SharpSight platform signs in with its reader accounts, the refresher with its own
create or replace function health.channel(u text) returns text language sql immutable as
$$ select case when u is null then 'Inconnu'
               when u like 'sharpsight%reader' then 'Plateforme SharpSight'
               when u = 'devkit-refresh' then 'Rafraîchissement automatique'
               else 'Superset (direct)' end $$;

create or replace function health.dash_link(id int, slug text, title text) returns text language sql immutable as
$$ select case when id is null then '' else health.link('/superset/dashboard/' || coalesce(slug, id::text) || '/', coalesce(title, '#' || id)) end $$;
create or replace function health.chart_link(id int, title text) returns text language sql immutable as
$$ select case when id is null then '' else health.link('/explore/?slice_id=' || id, coalesce(title, '#' || id)) end $$;

-- a refresher error in words
create or replace function health.refresh_error_kind(e text) returns text language sql immutable as
$$ select case when e is null or e = '' then ''
               when e ~* 'timed? ?out|timeout|délai' then 'Délai dépassé (> 5 min)'
               when e ~ 'ORA-' then 'Oracle : ' || substring(e from 'ORA-[0-9]+')
               when e ~* '403|forbidden|access' then 'Accès refusé'
               when e ~* 'connection|connexion|refused' then 'Connexion impossible'
               else 'Autre' end $$;

-- ── one row per dashboard: usage, freshness, query times, health ──
create view health.platform_dashboard as
with src as (
  select dsl.dashboard_id, string_agg(distinct db.database_name, ', ') as connection,
         count(distinct dsl.slice_id) as charts
    from dashboard_slices dsl
    join slices s on s.id = dsl.slice_id
    left join tables t on t.id = s.datasource_id and s.datasource_type = 'table'
    left join dbs db on db.id = t.database_id
   group by dsl.dashboard_id
), op as (
  select o.dashboard_id,
         count(*) filter (where o.dttm > health.now_local() - interval '7 days') as opens_7d,
         count(*) filter (where o.dttm > health.now_local() - interval '30 days') as opens_30d,
         count(*) filter (where o.dttm > health.now_local() - interval '30 days'
                            and health.channel(u.username) = 'Plateforme SharpSight') as platform_opens_30d,
         count(distinct o.user_id) filter (where o.dttm > health.now_local() - interval '30 days'
                                             and health.channel(u.username) = 'Superset (direct)') as users_30d,
         max(o.dttm) as last_opened_at
    from health.dashboard_open o left join ab_user u on u.id = o.user_id
   group by o.dashboard_id
), lastby as (
  select distinct on (o.dashboard_id) o.dashboard_id, u.username
    from health.dashboard_open o left join ab_user u on u.id = o.user_id
   order by o.dashboard_id, o.dttm desc
), q as (   -- what readers waited for (the refresher's own queries apart)
  select qd.dashboard_id, sum(qd.n) as n, sum(qd.n_cached) as n_cached,
         round(sum(qd.total_ms)::numeric / nullif(sum(qd.n), 0) / 1000, 1) as avg_s,
         round(max(qd.p95_ms)::numeric / 1000, 1) as p95_s
    from health.query_daily qd left join ab_user u on u.id = qd.user_id
   where qd.day > current_date - 30 and coalesce(u.username, '') <> 'devkit-refresh'
   group by qd.dashboard_id
), qa as (  -- every query, the refresher's included: what the sources were made to do
  select qd.dashboard_id, round(max(qd.max_ms)::numeric / 1000, 1) as max_s,
         sum(qd.n_60s) as slow_30d, sum(qd.n_300s) as timeouts_30d
    from health.query_daily qd where qd.day > current_date - 30 group by qd.dashboard_id
), rf as (
  select dashboard_id, count(*) filter (where failed_at is not null and (read_at is null or failed_at > read_at)) as failing
    from health.refresh_request group by dashboard_id
)
select d.id as dashboard_id, d.dashboard_title as dashboard,
       health.dash_link(d.id, d.slug, d.dashboard_title) as dashboard_link,
       case when d.published then 'Publié' else 'Brouillon' end as published,
       (select string_agg(u.username, ', ' order by u.username) from dashboard_user du join ab_user u on u.id = du.user_id
         where du.dashboard_id = d.id) as owners,
       coalesce(src.connection, '') as connection, coalesce(src.charts, 0) as charts,
       coalesce(op.opens_7d, 0) as opens_7d, coalesce(op.opens_30d, 0) as opens_30d,
       coalesce(op.platform_opens_30d, 0) as platform_opens_30d, coalesce(op.users_30d, 0) as users_30d,
       op.last_opened_at, lastby.username as last_opened_by,
       case when rd.dashboard_id is null then '⚪ Jamais rafraîchi'
            when coalesce(rf.failing, 0) > 0 then '🔴 Requêtes en échec'
            when rd.next_at < now() - interval '1 hour' then '🟠 En retard'
            else '🟢 À jour' end as refresh_state,
       -- the refresher writes the schedule in words since 2026-12-12 (« Chaque lundi à 13:00 (Oracle/CEM) »); the
       -- older English text (« at 07:00 », « every 1 h ») is still read
       case when rd.schedule !~ '^(at|every) ' then rd.schedule
            when rd.source = 'daily' then 'Chaque jour ' || replace(rd.schedule, 'at ', 'à ') || ' (Oracle)'
            when rd.source = 'tag' then replace(replace(rd.schedule, 'every', 'toutes les'), 'at ', 'chaque jour à ') || ' (tag)'
            when rd.schedule is not null then replace(rd.schedule, 'every', 'toutes les')
            else '' end as schedule,
       health.local(rd.data_from) as last_refresh_at, health.local(rd.next_at) as next_refresh_at,
       case when rd.dashboard_id is null then '' else rd.cached || ' / ' || rd.requests end as refresh_cached,
       coalesce(rf.failing, 0) as refresh_failing, coalesce(rd.error, '') as refresh_error,
       coalesce(q.n, 0) as queries_30d,
       case when q.n > 0 then round(100.0 * q.n_cached / q.n) end as cache_pct,
       q.avg_s, q.p95_s, qa.max_s, coalesce(qa.slow_30d, 0) as slow_30d, coalesce(qa.timeouts_30d, 0) as timeouts_30d,
       coalesce(hs.state, '') as health_state, coalesce(hs.errors_7d, 0) as errors_7d, coalesce(hs.summary, '') as health_summary,
       health.local(d.changed_on) as changed_on, health.local(d.created_on) as created_on
  from dashboards d
  left join src on src.dashboard_id = d.id
  left join op on op.dashboard_id = d.id
  left join lastby on lastby.dashboard_id = d.id
  left join q on q.dashboard_id = d.id
  left join qa on qa.dashboard_id = d.id
  left join rf on rf.dashboard_id = d.id
  left join health.refresh_dashboard rd on rd.dashboard_id = d.id
  left join health.dashboard_status_m hs on hs.dashboard_id = d.id;

-- ── every dashboard opened ──
create view health.platform_open as
select o.dttm, o.dttm::date as day, o.dashboard_id, coalesce(d.dashboard_title, '(supprimé) #' || o.dashboard_id) as dashboard,
       health.dash_link(d.id, d.slug, d.dashboard_title) as dashboard_link,
       coalesce(u.username, '?') as user_name, health.channel(u.username) as channel,
       to_char(o.dttm, 'HH24') || ' h' as hour,
       extract(isodow from o.dttm)::int || ' ' || (array['Lun','Mar','Mer','Jeu','Ven','Sam','Dim'])[extract(isodow from o.dttm)::int] as weekday,
       (o.dttm > health.now_local() - interval '7 days') as in_7d,
       (o.dttm > health.now_local() - interval '30 days') as in_30d
  from health.dashboard_open o
  left join dashboards d on d.id = o.dashboard_id
  left join ab_user u on u.id = o.user_id;

-- ── chart queries per day ──
create view health.platform_query as
select qd.day::timestamp as day, qd.dashboard_id, coalesce(d.dashboard_title, '') as dashboard,
       health.dash_link(d.id, d.slug, d.dashboard_title) as dashboard_link,
       qd.slice_id as chart_id, coalesce(s.slice_name, '') as chart, health.chart_link(s.id, s.slice_name) as chart_link,
       coalesce(t.table_name, '') as dataset, coalesce(db.database_name, '') as connection,
       coalesce(u.username, '?') as user_name, health.channel(u.username) as channel,
       qd.n, qd.n_cached, round(qd.total_ms::numeric / 1000, 1) as total_s, round(qd.max_ms::numeric / 1000, 1) as max_s,
       round(qd.p95_ms::numeric / 1000, 1) as p95_s, qd.n_10s, qd.n_60s, qd.n_300s,
       (qd.day > current_date - 7) as in_7d
  from health.query_daily qd
  left join dashboards d on d.id = qd.dashboard_id
  left join slices s on s.id = qd.slice_id
  left join tables t on t.id = coalesce(qd.dataset_id, case when s.datasource_type = 'table' then s.datasource_id end)
  left join dbs db on db.id = t.database_id
  left join ab_user u on u.id = qd.user_id;

-- ── the slowest charts (30 days, every channel) ──
create view health.platform_slow_chart as
with a as (
  select qd.slice_id, sum(qd.n) as n, round(sum(qd.total_ms)::numeric / nullif(sum(qd.n), 0) / 1000, 1) as avg_s,
         round(max(qd.p95_ms)::numeric / 1000, 1) as p95_s, round(max(qd.max_ms)::numeric / 1000, 1) as max_s,
         sum(qd.n_60s) as n_60s, sum(qd.n_300s) as n_300s,
         max(qd.day) filter (where qd.n_60s > 0) as last_slow_day, max(qd.dataset_id) as dataset_id
    from health.query_daily qd
   where qd.day > current_date - 30 and qd.slice_id is not null
   group by qd.slice_id
)
select case when a.n_300s > 0 then '🔴 Dépasse 5 min' when a.n_60s > 0 then '🟠 Plus d''une minute'
            when a.p95_s >= 10 then '🟡 Plus de 10 s' else '🟢 Rapide' end as state,
       case when a.n_300s > 0 then 1 when a.n_60s > 0 then 2 when a.p95_s >= 10 then 3 else 4 end as state_rank,
       a.slice_id as chart_id, coalesce(s.slice_name, '(supprimé)') as chart, health.chart_link(s.id, s.slice_name) as chart_link,
       (select string_agg(health.dash_link(d.id, d.slug, d.dashboard_title), ' · ')
          from dashboard_slices x join dashboards d on d.id = x.dashboard_id where x.slice_id = a.slice_id) as dashboard_links,
       coalesce(t.table_name, '') as dataset, coalesce(db.database_name, '') as connection,
       a.n, a.avg_s, a.p95_s, a.max_s, a.n_60s, a.n_300s, a.last_slow_day::timestamp as last_slow_day,
       case when a.n_300s > 0 then 'Superset coupe à 5 min : réduire la période, ajouter un filtre ou pré-agréger la vue source (vue matérialisée).'
            when a.n_60s > 0 then 'Lent : le rafraîchissement de nuit le met en cache, mais une première lecture fait attendre. Pré-agréger si possible.'
            else '' end as advice
  from a
  left join slices s on s.id = a.slice_id
  left join tables t on t.id = coalesce(a.dataset_id, case when s.datasource_type = 'table' then s.datasource_id end)
  left join dbs db on db.id = t.database_id;

-- ── every request the refresher replays ──
create view health.platform_refresh as
select case when r.failed_at is not null and (r.read_at is null or r.failed_at > r.read_at) then '🔴 Échec'
            when r.read_at is null then '⚪ Pas encore lu'
            else '🟢 OK' end as state,
       case when r.failed_at is not null and (r.read_at is null or r.failed_at > r.read_at) then 1
            when r.read_at is null then 2 else 3 end as state_rank,
       r.dashboard_id, coalesce(d.dashboard_title, '') as dashboard, health.dash_link(d.id, d.slug, d.dashboard_title) as dashboard_link,
       r.slice_id as chart_id, health.chart_link(s.id, s.slice_name) as chart_link,
       coalesce(t.table_name, '') as dataset, coalesce(db.database_name, '') as connection,
       case when rd.schedule !~ '^(at|every) ' then rd.schedule
            when r.daily then 'Chaque jour (Oracle)' else coalesce(replace(rd.schedule, 'every', 'toutes les'), '') end as schedule,
       health.local(r.read_at) as last_read_at, health.local(r.failed_at) as failed_at, coalesce(r.fails, 0) as fails,
       health.refresh_error_kind(r.error) as error_type, coalesce(r.error, '') as error, health.local(r.seen_at) as seen_at
  from health.refresh_request r
  left join dashboards d on d.id = r.dashboard_id
  left join slices s on s.id = r.slice_id
  left join tables t on t.id = coalesce(r.dataset_id, case when s.datasource_type = 'table' then s.datasource_id end)
  left join dbs db on db.id = t.database_id
  left join health.refresh_dashboard rd on rd.dashboard_id = r.dashboard_id;

-- ── one row per connection: what it holds, what it is asked, how it answers ──
create view health.platform_connection as
with filt as (
  select distinct (t->>'datasetId')::int as ds
    from dashboards d,
         jsonb_array_elements(coalesce(health.try_jsonb(d.json_metadata)->'native_filter_configuration', '[]')) f,
         jsonb_array_elements(coalesce(f->'targets', '[]')) t
   where t ? 'datasetId' and (t->>'datasetId') ~ '^[0-9]+$'
), ch as (
  select s.id, s.datasource_id as ds, exists (select 1 from dashboard_slices x where x.slice_id = s.id) as on_dash
    from slices s where s.datasource_type = 'table'
), q as (
  select t.database_id, sum(qd.n) as n, round(sum(qd.total_ms)::numeric / nullif(sum(qd.n), 0) / 1000, 1) as avg_s,
         round(max(qd.p95_ms)::numeric / 1000, 1) as p95_s, sum(qd.n_60s) as slow, sum(qd.n_300s) as timeouts
    from health.query_daily qd join tables t on t.id = qd.dataset_id
   where qd.day > current_date - 30 group by t.database_id
), r as (
  select t.database_id, count(*) as requests,
         count(*) filter (where rr.failed_at is not null and (rr.read_at is null or rr.failed_at > rr.read_at)) as failing,
         min(rr.read_at) as oldest, max(rr.read_at) as newest
    from health.refresh_request rr join tables t on t.id = rr.dataset_id group by t.database_id
), e as (
  select connection, count(*) as errors from health.chart_events
   where has_error and dttm > now() - interval '30 days' group by connection
)
select db.database_name as connection,
       case split_part(db.sqlalchemy_uri, ':', 1) when 'oracle+cx_oracle' then 'Oracle' when 'mssql+pymssql' then 'SQL Server'
            when 'postgresql+psycopg2' then 'PostgreSQL' when 'yacht' then 'CEM (Spark)' else split_part(db.sqlalchemy_uri, ':', 1) end as backend,
       coalesce(substring(db.sqlalchemy_uri from '@([^/?]+)'), '') as server,
       (select count(*) from tables t where t.database_id = db.id) as datasets,
       (select count(*) from tables t where t.database_id = db.id and not exists (select 1 from ch where ch.ds = t.id)
           and t.id not in (select ds from filt)) as datasets_unused,
       (select count(*) from ch join tables t on t.id = ch.ds where t.database_id = db.id) as charts,
       (select count(*) from ch join tables t on t.id = ch.ds where t.database_id = db.id and not ch.on_dash) as charts_off_dash,
       (select count(distinct x.dashboard_id) from dashboard_slices x join slices s on s.id = x.slice_id
          join tables t on t.id = s.datasource_id and s.datasource_type = 'table' where t.database_id = db.id) as dashboards,
       coalesce(q.n, 0) as queries_30d, q.avg_s, q.p95_s, coalesce(q.slow, 0) as slow_30d, coalesce(q.timeouts, 0) as timeouts_30d,
       coalesce(r.requests, 0) as refresh_requests, coalesce(r.failing, 0) as refresh_failing,
       health.local(r.oldest) as oldest_data_at, health.local(r.newest) as last_refresh_at,
       coalesce(e.errors, 0) as errors_30d
  from dbs db
  left join q on q.database_id = db.id
  left join r on r.database_id = db.id
  left join e on e.connection = db.database_name;

-- ── one row per user ──
create view health.platform_user as
with o as (
  select user_id, count(*) filter (where dttm > health.now_local() - interval '30 days') as opens_30d,
         count(distinct dashboard_id) filter (where dttm > health.now_local() - interval '30 days') as dashboards_30d,
         max(dttm) as last_opened_at
    from health.dashboard_open group by user_id
), lastd as (
  select distinct on (o.user_id) o.user_id, health.dash_link(d.id, d.slug, d.dashboard_title) as last_dashboard
    from health.dashboard_open o left join dashboards d on d.id = o.dashboard_id order by o.user_id, o.dttm desc
), e as (
  select user_name, count(*) as errors from health.chart_events where has_error and dttm > now() - interval '30 days' group by user_name
)
select u.username as user_name, trim(coalesce(u.first_name, '') || ' ' || coalesce(u.last_name, '')) as full_name,
       health.channel(u.username) as channel,
       (select string_agg(r.name, ', ' order by r.name) from ab_user_role ur join ab_role r on r.id = ur.role_id where ur.user_id = u.id) as roles,
       case when u.active then 'Actif' else 'Désactivé' end as active,
       health.local(u.last_login) as last_login, coalesce(o.opens_30d, 0) as opens_30d, coalesce(o.dashboards_30d, 0) as dashboards_30d,
       o.last_opened_at, lastd.last_dashboard, coalesce(e.errors, 0) as errors_30d
  from ab_user u
  left join o on o.user_id = u.id
  left join lastd on lastd.user_id = u.id
  left join e on e.user_name = u.username;

-- ── objects created per week ──
create view health.platform_created as
select date_trunc('week', health.local(created_on)) as week, 'Tableaux de bord' as kind, count(*) as n from dashboards group by 1
union all
select date_trunc('week', health.local(created_on)), 'Graphiques', count(*) from slices group by 1
union all
select date_trunc('week', health.local(created_on)), 'Datasets', count(*) from tables group by 1;

-- ── the headline numbers, one row ──
create view health.platform_kpi as
select (select count(*) from health.platform_open where in_7d) as opens_7d,
       (select count(*) from health.platform_open where dttm between health.now_local() - interval '14 days' and health.now_local() - interval '7 days') as opens_prev_7d,
       (select count(distinct user_name) from health.platform_open where in_7d and channel = 'Superset (direct)') as users_7d,
       (select count(*) from health.platform_open where in_7d and channel = 'Plateforme SharpSight') as platform_opens_7d,
       (select count(distinct dashboard_id) from health.platform_open where in_7d) as dashboards_opened_7d,
       (select count(*) from dashboards) as dashboards, (select count(*) from slices) as charts,
       (select count(*) from tables) as datasets, (select count(*) from dbs) as connections,
       (select count(*) from ab_user where active) as users_active,
       (select coalesce(sum(n), 0) from health.query_daily qd where qd.day > current_date - 7) as queries_7d,
       (select round(100.0 * sum(n_cached) / nullif(sum(n), 0)) from health.query_daily qd join ab_user u on u.id = qd.user_id
         where qd.day > current_date - 7 and u.username <> 'devkit-refresh') as cache_pct_7d,
       (select round(sum(total_ms)::numeric / nullif(sum(n), 0) / 1000, 1) from health.query_daily qd join ab_user u on u.id = qd.user_id
         where qd.day > current_date - 7 and u.username <> 'devkit-refresh') as avg_wait_s_7d,
       (select coalesce(sum(n_60s), 0) from health.query_daily qd where qd.day > current_date - 7) as slow_7d,
       (select coalesce(sum(n_300s), 0) from health.query_daily qd where qd.day > current_date - 7) as timeouts_7d,
       (select count(*) from health.platform_refresh where state_rank = 1) as refresh_failing,
       (select count(*) from health.refresh_request) as refresh_requests,
       (select round(extract(epoch from now() - min(data_from)) / 3600) from health.refresh_dashboard where source = 'daily') as oracle_data_age_h,
       (select count(*) from health.dashboard_status_m where state_rank = 1) as dashboards_to_fix,
       -- the parts health-sync.py writes (not the backup's or the Oracle landing's lines: 2026-12-13)
       (select health.local(min(at)) from health.sync_state
         where part in ('refresher', 'queries', 'opens', 'errors', 'server')) as synced_at;

commit;
