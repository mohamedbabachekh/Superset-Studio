-- the login the « Santé Superset (lecture seule) » connection uses: it reads schema health and nothing else.
-- psql -v pw=… ; re-runnable.
select format('create role superset_health login password %L', :'pw')
 where not exists (select 1 from pg_roles where rolname = 'superset_health') \gexec
alter role superset_health password :'pw';
revoke all on schema public from superset_health;
grant connect on database superset to superset_health;
grant usage on schema health to superset_health;
grant select on all tables in schema health to superset_health;
alter default privileges in schema health grant select on tables to superset_health;
