-- « Santé des graphiques et datasets » (superset-srv, 2026-12-01, v2 2026-12-02): what users actually see fail, read
-- from Superset's own event log (logs: every chart a browser loads, with has_err and the error text) and its metadata.
-- In their own schema `health`, read by a login that may read NOTHING else (the views run with their owner's rights).
-- v2: clickable links (dashboard, chart, dataset), a « Que faire » per kind of error, clearer kinds of error,
-- coloured states, and health.dashboard_status (one row per dashboard).
-- Re-runnable: everything is dropped and created again in one transaction.
begin;
create schema if not exists health;

-- the browser's events only (a few thousand rows among the hundreds of thousands Superset logs a week)
create index if not exists health_logs_browser_events on logs (dttm) where action = 'log';

drop view if exists health.dashboard_status, health.dataset_status, health.chart_status, health.chart_events,
                    health.error_kinds cascade;

-- text made safe to put inside HTML
create or replace function health.h(t text) returns text language sql immutable as
$$ select replace(replace(replace(coalesce(t, ''), '&', '&amp;'), '<', '&lt;'), '>', '&gt;') $$;

-- a link that opens in a new tab
create or replace function health.link(href text, label text) returns text language sql immutable as
$$ select '<a href="' || href || '" target="_blank" rel="noopener">' || health.h(label) || '</a>' $$;

-- position_json read as JSON, or NULL when it is not valid JSON (one bad dashboard must not break the views)
create or replace function health.try_jsonb(t text) returns jsonb language plpgsql immutable as
$$ begin return t::jsonb; exception when others then return null; end $$;

-- every kind of error, in words, with what to do about it
create view health.error_kinds (error_type, sort, advice) as values
  ('Graphique supprimé',               1, 'Le graphique n''existe plus mais sa carte est restée sur le tableau de bord : Modifier le tableau de bord et retirer la carte vide.'),
  ('Délai dépassé / connexion',        2, 'La requête a duré trop longtemps ou la connexion a coupé : réduire la période ou les filtres, sinon vérifier la base.'),
  ('Colonne absente',                  3, 'Une colonne a changé de nom ou disparu dans la source : corriger le dataset (Synchroniser les colonnes) puis le graphique.'),
  ('SQL invalide',                     4, 'La requête SQL du dataset ou une mesure personnalisée est incorrecte : ouvrir le dataset et corriger le SQL.'),
  ('Graphique mal configuré',          5, 'Les réglages du graphique ne vont plus avec ses données : ouvrir le graphique, corriger et enregistrer.'),
  ('Oracle : table ou vue introuvable', 6, 'ORA-00942 : la table n''existe plus ou le compte n''a plus le droit de la lire : voir le DBA.'),
  ('Oracle : GROUP BY incomplet',      7, 'ORA-00937 : une colonne du graphique n''est pas regroupée : ouvrir le graphique et revoir mesures / dimensions.'),
  ('Oracle : table externe',           8, 'ORA-29913 : le fichier derrière la table externe Oracle est absent ou illisible : voir le DBA.'),
  ('Oracle : autre erreur',            9, 'Erreur Oracle : ouvrir le graphique pour lire le code ORA complet.'),
  ('SQL Server',                      10, 'La base SQL Server refuse la connexion ou la requête : vérifier le compte de la connexion.'),
  ('CEM',                             11, 'La source CEM est indisponible ou a refusé la requête : réessayer, sinon voir l''équipe CEM.'),
  ('PostgreSQL',                      12, 'Table PostgreSQL introuvable : vérifier le dataset.'),
  ('Navigateur (affichage)',          13, 'Les données sont arrivées mais l''affichage a échoué : recharger la page, sinon rouvrir le graphique.'),
  ('Réseau',                          14, 'Coupure réseau pendant le chargement : recharger la page.'),
  ('Autre',                           15, 'Ouvrir le graphique pour lire l''erreur complète.'),
  ('OK',                              99, '');

-- every chart load a browser reported, with what it was and what went wrong
create view health.chart_events as
with ev as (
  select l.dttm, l.slice_id, l.dashboard_id, l.user_id, l.json::jsonb as j
    from logs l
   where l.action = 'log' and l.dttm > now() - interval '90 days' and l.slice_id is not null and l.json like '{%' and l.json like '%load_chart%'
), k as (
  select ev.*, coalesce((ev.j->>'has_err')::boolean, false) as err, coalesce(ev.j->>'error_details', '') as msg from ev
), t2 as (
  select k.*,
         case
           when not k.err then 'OK'
           when not exists (select 1 from slices s where s.id = k.slice_id) then 'Graphique supprimé'
           when k.msg ~ 'ORA-00942' then 'Oracle : table ou vue introuvable'
           when k.msg ~ 'ORA-00937' then 'Oracle : GROUP BY incomplet'
           when k.msg ~ 'ORA-29913' then 'Oracle : table externe'
           when k.msg ~ 'ORA-00904' then 'Colonne absente'
           when k.msg ~ 'ORA-[0-9]+' then 'Oracle : autre erreur'
           when k.msg ~* '(timed out|timeout|délai|dépassé)' then 'Délai dépassé / connexion'
           when k.msg ~* '(colonnes absentes|column .* does not exist|la colonne .* n''existe pas|invalid column)' then 'Colonne absente'
           when k.msg ~* '(pymssql|SQL Server|18456|DB-Lib)' then 'SQL Server'
           when k.msg ~* '(SQLException|jaydebeapi|hive|yacht)' then 'CEM'
           when k.msg ~* '(erreur sombre|erreur de syntaxe|syntax error|sous-requêtes|subquer)' then 'SQL invalide'
           when k.msg ~* '(psycopg2|relation .* does not exist|la relation .* n''existe pas)' then 'PostgreSQL'
           when k.msg ~* '(en double|time bounds|must be one of|convert|requête est incorrecte|n''est pas valide)' then 'Graphique mal configuré'
           when k.msg ~* '(erreur de réseau|network error|failed to fetch)' then 'Réseau'
           when k.msg ~* '(cannot read|undefined|is not a function|typeerror)' then 'Navigateur (affichage)'
           else 'Autre'
         end as error_type
    from k
)
select t2.dttm,
       t2.slice_id                                    as chart_id,
       coalesce(s.slice_name, '(supprimé)')           as chart,
       case when s.id is null then health.h('(supprimé) #' || t2.slice_id)
            else health.link('/explore/?slice_id=' || s.id, s.slice_name) end as chart_link,
       s.viz_type,
       t2.dashboard_id,
       coalesce(d.dashboard_title, '-')               as dashboard,
       case when d.id is null then '-'
            else health.link('/superset/dashboard/' || coalesce(d.slug, d.id::text) || '/', d.dashboard_title) end as dashboard_link,
       coalesce(t.table_name, '-')                    as dataset,
       coalesce(db.database_name, '-')                as connection,
       coalesce(u.username, '-')                      as user_name,
       t2.err                                         as has_error,
       nullif(split_part(t2.msg, E'\n', 1), '')       as error,
       t2.error_type,
       coalesce(ek.advice, '')                        as advice
  from t2
  left join slices s     on s.id = t2.slice_id
  left join dashboards d on d.id = t2.dashboard_id
  left join tables t     on t.id = s.datasource_id
  left join dbs db       on db.id = t.database_id
  left join ab_user u    on u.id = t2.user_id
  left join health.error_kinds ek on ek.error_type = t2.error_type;

-- every chart: its dataset, its dashboards, and how it fared in the last 30 days
create view health.chart_status as
with e as (
  select chart_id,
         count(*) filter (where has_error)       as errors_30d,
         count(*) filter (where not has_error)   as ok_30d,
         max(dttm) filter (where has_error)      as last_error_at,
         max(dttm) filter (where not has_error)  as last_ok_at,
         (array_agg(error order by dttm desc) filter (where has_error))[1]      as last_error,
         (array_agg(error_type order by dttm desc) filter (where has_error))[1] as error_type
    from health.chart_events where dttm > now() - interval '30 days' group by chart_id
), b as (
  select ds.slice_id,
         string_agg(distinct d.dashboard_title, ' | ') as dashboards,
         string_agg(health.link('/superset/dashboard/' || coalesce(d.slug, d.id::text) || '/', d.dashboard_title), '<br>'
                    order by health.link('/superset/dashboard/' || coalesce(d.slug, d.id::text) || '/', d.dashboard_title)) as dashboard_links,
         count(distinct d.id) as n_dashboards
    from dashboard_slices ds join dashboards d on d.id = ds.dashboard_id group by ds.slice_id
), st as (
  select s.id as chart_id,
         case
           when t.id is null then 'Sans dataset'
           when e.last_error_at is not null and e.last_error_at > coalesce(e.last_ok_at, '-infinity') then 'En erreur'
           when coalesce(e.errors_30d, 0) > 0 then 'Erreurs passées (rétabli)'
           when e.chart_id is null then 'Non ouvert (30 j)'
           else 'OK'
         end as s
    from slices s left join tables t on t.id = s.datasource_id left join e on e.chart_id = s.id
)
select s.id as chart_id, s.slice_name as chart,
       health.link('/explore/?slice_id=' || s.id, s.slice_name) as chart_link,
       s.viz_type,
       coalesce(t.table_name, '-')     as dataset,
       coalesce(db.database_name, '-') as connection,
       coalesce(b.dashboards, '-')     as dashboards,
       coalesce(b.dashboard_links, '-') as dashboard_links,
       coalesce(b.n_dashboards, 0)     as n_dashboards,
       coalesce(e.errors_30d, 0)       as errors_30d,
       coalesce(e.ok_30d, 0)           as ok_30d,
       e.last_error_at, e.last_ok_at, e.last_error,
       case when st.s = 'Sans dataset' then 'Sans dataset' else coalesce(e.error_type, '-') end as error_type,
       case when st.s = 'Sans dataset'
            then 'Le dataset du graphique a été supprimé : rattacher le graphique à un autre dataset, ou le supprimer.'
            else coalesce(ek.advice, '') end as advice,
       case st.s when 'En erreur' then '🔴 En erreur' when 'Sans dataset' then '🔴 Sans dataset'
                 when 'Erreurs passées (rétabli)' then '🟠 Erreurs passées (rétabli)'
                 when 'Non ouvert (30 j)' then '⚪ Non ouvert (30 j)' else '🟢 OK' end as state,
       case st.s when 'En erreur' then 1 when 'Sans dataset' then 2 when 'Erreurs passées (rétabli)' then 3
                 when 'OK' then 4 else 5 end as state_rank,
       s.changed_on
  from slices s
  join st            on st.chart_id = s.id
  left join tables t on t.id = s.datasource_id
  left join dbs db   on db.id = t.database_id
  left join e        on e.chart_id = s.id
  left join b        on b.slice_id = s.id
  left join health.error_kinds ek on ek.error_type = e.error_type;

-- every dataset: its charts, and how many of them are failing now
create view health.dataset_status as
with c as (
  select s.datasource_id as dataset_id, cs.chart_id, cs.state_rank, cs.errors_30d, cs.last_error_at, cs.last_error, cs.error_type
    from slices s join health.chart_status cs on cs.chart_id = s.id
   where s.datasource_type = 'table'
), a as (
  select t.id as dataset_id, t.table_name as dataset,
         health.link('/explore/?datasource_type=table&datasource_id=' || t.id, t.table_name) as dataset_link,
         coalesce(db.database_name, '-') as connection,
         case when t.sql is null then 'physique' else 'virtuel (SQL)' end as kind,
         count(c.chart_id)                                       as charts,
         count(c.chart_id) filter (where c.state_rank = 1)       as charts_in_error,
         coalesce(sum(c.errors_30d), 0)                          as errors_30d,
         max(c.last_error_at)                                    as last_error_at,
         (array_agg(c.last_error order by c.last_error_at desc nulls last) filter (where c.last_error is not null))[1] as last_error,
         (array_agg(c.error_type order by c.last_error_at desc nulls last) filter (where c.state_rank = 1))[1] as error_type,
         db.id is null as no_connection,
         t.changed_on
    from tables t
    left join dbs db on db.id = t.database_id
    left join c on c.dataset_id = t.id
   group by t.id, t.table_name, db.database_name, db.id, t.sql, t.changed_on
)
select a.dataset_id, a.dataset, a.dataset_link, a.connection, a.kind, a.charts, a.charts_in_error, a.errors_30d,
       a.last_error_at, a.last_error, coalesce(a.error_type, '-') as error_type,
       case when a.no_connection then 'La connexion du dataset n''existe plus : le rattacher à une connexion ou le supprimer.'
            when a.charts = 0 then 'Aucun graphique ne l''utilise : à supprimer s''il ne sert pas ailleurs (cartes intégrées : vérifier avant).'
            else coalesce(ek.advice, '') end as advice,
       case when a.no_connection then '🔴 Sans connexion'
            when a.charts = 0 then '⚪ Sans graphique'
            when a.charts_in_error = a.charts then '🔴 En erreur'
            when a.charts_in_error > 0 then '🟠 En erreur (en partie)'
            else '🟢 OK' end as state,
       case when a.no_connection then 1 when a.charts_in_error = a.charts and a.charts > 0 then 2
            when a.charts_in_error > 0 then 3 when a.charts = 0 then 5 else 4 end as state_rank,
       a.changed_on
  from a left join health.error_kinds ek on ek.error_type = a.error_type;

-- every dashboard: what is broken on it now, and what its viewers saw fail lately
create view health.dashboard_status as
with cs as (
  select ds.dashboard_id, count(*) as charts,
         count(*) filter (where c.state_rank = 1) as charts_in_error,
         count(*) filter (where c.state_rank = 2) as charts_no_dataset
    from dashboard_slices ds join health.chart_status c on c.chart_id = ds.slice_id group by ds.dashboard_id
), gone as (   -- cards left on the layout whose chart was deleted
  select d.id as dashboard_id, count(distinct (v.value->'meta'->>'chartId')) as missing_charts
    from dashboards d, jsonb_each(coalesce(health.try_jsonb(d.position_json), '{}'::jsonb)) v
   where v.value->>'type' = 'CHART' and (v.value->'meta'->>'chartId') ~ '^[0-9]+$'
     and not exists (select 1 from slices s where s.id = (v.value->'meta'->>'chartId')::int)
   group by d.id
), ev as (
  select dashboard_id,
         count(*) filter (where has_error and dttm > now() - interval '7 days')  as errors_7d,
         count(*) filter (where has_error and dttm > now() - interval '30 days') as errors_30d,
         count(distinct user_name) filter (where has_error and dttm > now() - interval '7 days') as users_7d,
         count(distinct user_name) filter (where dttm > now() - interval '30 days') as viewers_30d,
         max(dttm) filter (where has_error) as last_error_at,
         max(dttm)                          as last_opened_at,
         mode() within group (order by error_type) filter (where has_error and dttm > now() - interval '30 days') as main_error
    from health.chart_events where dashboard_id is not null group by dashboard_id
), o as (
  select do2.dashboard_id, string_agg(distinct coalesce(nullif(trim(u.first_name || ' ' || u.last_name), ''), u.username), ', ') as owners
    from dashboard_user do2 join ab_user u on u.id = do2.user_id group by do2.dashboard_id
), x as (
  select d.id as dashboard_id, d.dashboard_title as dashboard,
         health.link('/superset/dashboard/' || coalesce(d.slug, d.id::text) || '/', d.dashboard_title) as dashboard_link,
         case when d.published then 'Publié' else 'Brouillon' end as published,
         coalesce(o.owners, '-') as owners,
         coalesce(cs.charts, 0) as charts, coalesce(cs.charts_in_error, 0) as charts_in_error,
         coalesce(cs.charts_no_dataset, 0) as charts_no_dataset, coalesce(gone.missing_charts, 0) as missing_charts,
         coalesce(ev.errors_7d, 0) as errors_7d, coalesce(ev.errors_30d, 0) as errors_30d,
         coalesce(ev.users_7d, 0) as users_7d, coalesce(ev.viewers_30d, 0) as viewers_30d,
         ev.last_error_at, ev.last_opened_at, coalesce(ev.main_error, '-') as main_error
    from dashboards d
    left join cs   on cs.dashboard_id = d.id
    left join gone on gone.dashboard_id = d.id
    left join ev   on ev.dashboard_id = d.id
    left join o    on o.dashboard_id = d.id
)
select x.*,
       case when x.charts_in_error + x.charts_no_dataset + x.missing_charts > 0 then '🔴 À corriger'
            when x.errors_7d > 0 then '🟠 Erreurs cette semaine'
            when x.last_opened_at is null or x.last_opened_at < now() - interval '30 days' then '⚪ Non ouvert (30 j)'
            else '🟢 OK' end as state,
       case when x.charts_in_error + x.charts_no_dataset + x.missing_charts > 0 then 1
            when x.errors_7d > 0 then 2 when x.last_opened_at is null or x.last_opened_at < now() - interval '30 days' then 4
            else 3 end as state_rank,
       concat_ws(' · ',
         case when x.charts_in_error > 0 then x.charts_in_error || ' graphique(s) en erreur' end,
         case when x.charts_no_dataset > 0 then x.charts_no_dataset || ' sans dataset' end,
         case when x.missing_charts > 0 then x.missing_charts || ' carte(s) vide(s) (graphique supprimé)' end,
         case when x.errors_7d > 0 then x.errors_7d || ' erreur(s) vue(s) en 7 j' end) as summary,
       coalesce(case when x.missing_charts > 0 then (select advice from health.error_kinds where error_type = 'Graphique supprimé')
                     else (select advice from health.error_kinds ek where ek.error_type = x.main_error) end, '') as advice
  from x;
commit;
