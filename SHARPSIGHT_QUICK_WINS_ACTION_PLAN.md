# SharpSight Superset — Quick Wins & Best-Practice Action Plan

**Prepared:** 10 December 2026  
**Baseline reviewed:** `ARCHITECTURE.md`, describing the live environment as of 9 December 2026 at 15:50 Casablanca time.  
**Scope:** Start improving the existing single-server Superset deployment without redesigning or interrupting the platform.

---

## 1. Executive recommendation

The current design has a useful separation between page-serving, chart-data and scheduled-refresh workloads. Its most important near-term risks are not missing features; they are operational controls around **recoverability, cached-data authorization, query concurrency and shared infrastructure limits**.

Start with these five actions, in this order:

1. **Prove that PostgreSQL backups can be recovered off-host.** The documented copy to server `.70` is failing.
2. **Prove that cached chart results cannot cross user or role boundaries.** The reader path is cache-first, so cache authorization is a release-blocking test.
3. **Put a finite limit on administrator-forced source queries.** The documented `DEVKIT_FORCE_PARALLEL=0` means unlimited concurrency.
4. **Measure and control PostgreSQL connection consumption.** The documented theoretical pool demand is 1,216 versus `max_connections=600`.
5. **Measure Redis evictions and protect refresher control state.** The same Redis service holds chart caches and refresher state while using `allkeys-lru`.

These actions can begin today. Do not start by adding workers, raising connection limits, changing Redis eviction policy or redesigning the infrastructure. First capture a baseline, validate the risk and prepare a rollback.

## 2. Current-state facts taken from the architecture

| Area | Documented state | Why it matters |
|---|---|---|
| Hosting | One host, `10.99.177.119`; all core services run inside one shared systemd slice | A host-level failure affects the complete platform |
| Resource envelope | Slice capped at 44.8 CPU cores and 402 GiB RAM | Changes to worker counts must be tested against the shared cap |
| User chart requests | Readers are intended to receive cached data; cache misses are refused and recorded | Correct cache keys and authorization are essential |
| Query execution | Separate Superset services handle pages, chart data and refreshes | The separation should remain effective during failure and fallback |
| Forced queries | `admin` is the configured force user; `DEVKIT_FORCE_PARALLEL=0` means no concurrency limit | A forced-query burst can overload source systems or application capacity |
| Refresh | Up to 30 replay requests in parallel; Oracle and CEM daily at 07:00 Casablanca | Refresh load needs source-specific controls and freshness monitoring |
| PostgreSQL | `max_connections=600`; documented theoretical metadata-pool demand is 1,216 | Connection exhaustion is possible under unusual concurrency |
| Redis | 6 GB `maxmemory`, `allkeys-lru`; stores cache and refresher state | Any key can be evicted under memory pressure; control-state resilience needs testing |
| Backups | Three local PostgreSQL dumps retained; remote copy to `.70` currently fails | Off-host recoverability is not demonstrated |
| TLS/session | HTTPS entry uses a self-signed certificate; Superset session cookie is documented with `Secure` off | Production trust and cookie settings need a controlled review |
| Monitoring | Superset Santé page checks platform services and reports some health history | Monitoring inside the same platform cannot be the only alert path |
| Time | Host cron uses UTC; containers use `Africa/Casablanca` | Scheduled jobs need explicit timezone and Ramadan-offset validation |

**Important distinction:** these are facts recorded in the supplied architecture file. The risks and tasks below are recommendations to validate against the live configuration before changing it.

---

## 3. Start today — first working session

### P0.1 — Establish a safe baseline before changing anything

**Goal:** Know whether the platform is healthy now and preserve a rollback point.

**Actions**

- Record the date/time, current release/image tag and the state of all containers.
- Capture refresher status and current scheduled-refresh progress.
- Capture the shared systemd slice CPU and memory limits and current usage.
- Capture Redis memory, eviction, persistence and keyspace statistics.
- Capture PostgreSQL active/idle connection counts and configured connection limit.
- Review the last 24 hours of errors for the refresher, chart-data service, database, Redis and proxy.
- Save the evidence in a restricted operations folder. Do not commit `.env`, `cem.env`, credentials, resolved Compose output or certificates to Git or a shared report.

**Safe inspection commands**

Run from the deployment folder, using an account authorized to inspect the host and containers:

```bash
docker compose ps
docker compose exec devkit-refresh python /app/pythonpath/devkit_refresh.py --status
systemctl status sharpsight.slice
cat /sys/fs/cgroup/sharpsight.slice/cpu.stat

docker compose exec devkit-redis redis-cli INFO memory
docker compose exec devkit-redis redis-cli INFO stats
docker compose exec devkit-redis redis-cli INFO persistence
docker compose exec devkit-redis redis-cli INFO keyspace

docker compose logs --since 24h --no-color \
  devkit-refresh superset-refresh-api superset-data devkit-db devkit-redis devkit-proxy
```

Read-only PostgreSQL checks, executed in an authorized `psql` session:

```sql
SHOW max_connections;

SELECT state, count(*) AS connections
FROM pg_stat_activity
GROUP BY state
ORDER BY connections DESC;

SELECT datname, usename, application_name, state, count(*) AS connections
FROM pg_stat_activity
GROUP BY datname, usename, application_name, state
ORDER BY connections DESC;
```

**Completion evidence**

- Timestamped baseline saved.
- Container and refresher states recorded.
- Redis `used_memory`, `evicted_keys`, `rejected_connections` (if present), persistence status and keyspace recorded.
- PostgreSQL current and peak connection usage can be compared in subsequent checks.

**Owner:** Platform operations / Superset administrator.

### P0.2 — Fix the off-host backup and prove a restore

**Why first:** The architecture explicitly reports that the backup copy to `.70` fails. A successful dump on the production host is not proof that the platform can recover after that host is lost.

**Actions**

1. Inspect the backup job's actual failure reason: destination availability, share permissions, credentials, network path, disk space or copy command.
2. Restore the ability to transfer the backup to the approved off-host destination. Keep credentials out of scripts, logs and Git.
3. Verify the copied artifact using a checksum and compare size/timestamp with the source dump.
4. Restore the dump into an isolated test database or recovery environment. Do not restore over production.
5. Run basic integrity checks and confirm that Superset metadata can be read from the restored database.
6. Record the backup timestamp, restore timestamp, duration, result and any missing dependencies.
7. Add an alert for both dump failure and remote-copy failure. A job that exits successfully after creating only a local dump must not be reported as a successful off-host backup.

**Acceptance criteria**

- At least one recent backup exists outside `.119`.
- Checksum verification passes.
- A restore into an isolated target completes successfully.
- The team records a measured restore duration and the last recoverable backup time.
- Failure of the remote copy generates an alert.

**Do not:** delete old backups, change retention or overwrite production data as part of this first test.

**Owner:** Server/storage administrator + PostgreSQL DBA.

### P0.3 — Test cache authorization and row-level security

**Why this is critical:** Reader chart requests are designed to use Redis results without querying the source. Superset documents RLS as part of chart query and cache-key behavior, but this deployment also has a custom recorder/cache-only hook. The actual deployed path must be tested end-to-end.

**Actions**

1. Create or select two non-production test users with deliberately different dataset permissions or RLS scopes.
2. Use the same dashboard, chart, filter values and time range for both users.
3. Test a cold-cache request as user A, then a warm-cache request as user B.
4. Reverse the order: warm as B, then request as A.
5. Repeat with a cache miss, a forced refresh and the scheduled refresher path.
6. Confirm that each user receives only the rows permitted by their role/RLS policy.
7. Inspect the effective chart cache-key inputs for user/RLS-dependent rules. Do not assume that a dashboard permission alone protects cached row-level data.
8. Test the nginx fallback path while `superset-data` is deliberately unavailable in a controlled test environment. Confirm that a reader request remains cache-only and cannot unexpectedly reach a source database.

**Acceptance criteria**

- No response warmed by one test user exposes rows to the other user outside that user's allowed scope.
- The same result holds for both request orders and for the scheduled refresh path.
- A cache miss for a reader does not execute a source query.
- The fallback behavior is documented and tested.
- Evidence is retained without using real customer-sensitive data.

**Release rule:** Treat any cross-user or cross-role data exposure as a release blocker. Disable the affected cache path or affected dashboard audience until corrected.

**Owner:** Superset administrator + data owner + security reviewer.

### P0.4 — Put a finite limit on administrator-forced source queries

**Documented state:** `DEVKIT_FORCE_USERS=admin` and `DEVKIT_FORCE_PARALLEL=0`; the architecture explains that `0` means no limit.

**Actions**

- Capture normal and peak admin-forced query concurrency and source impact.
- Agree per-source concurrency limits with the Oracle, CEM and SQL Server owners.
- Replace unlimited concurrency with an explicit finite limit through the supported configuration mechanism.
- If possible, separate limits by source rather than applying one global number to all systems.
- Add a visible queue/limit response so users understand that a request is waiting rather than silently retrying.
- Test the limit with a small canary workload and verify that scheduled refresh jobs still make progress.

**Acceptance criteria**

- There is no production path where administrator-forced queries are unintentionally unlimited.
- The selected limit is approved by source owners and is backed by observed capacity.
- Requests above the limit are queued or rejected predictably.
- Admin activity and source query duration are auditable.

**Do not:** choose a large arbitrary limit or change the refresher's `30` parallel requests at the same time. Change one control at a time.

**Owner:** Superset administrator + source DBAs.

### P1.1 — Measure PostgreSQL connection pressure

**Documented state:** PostgreSQL allows 600 connections, while the theoretical metadata-pool calculation in the architecture reaches 1,216. This is a worst-case configuration estimate, not evidence that 1,216 connections are currently open.

**Actions**

- Capture live connection counts by database, user, application and state during normal operation and during the morning refresh window.
- Confirm the effective pool size and `max_overflow` for each Superset process from the running configuration, not only from `.env`.
- Build a connection budget that includes all three Superset services, refresh/discovery jobs, administration, monitoring and emergency DBA access.
- Preserve reserved capacity for maintenance and incident response.
- Reduce excessive application pool capacity or concurrency only after measuring the effect on request latency and queueing.
- Consider a connection pooler only after validating compatibility with the deployed SQLAlchemy/Superset version and session behavior.

**Acceptance criteria**

- A documented worst-case connection budget is below the database limit with operational headroom.
- Peak live connections are monitored and alerted before exhaustion.
- No service relies on raising `max_connections` as the first fix.

**Owner:** PostgreSQL DBA + Superset administrator.

### P1.2 — Check Redis eviction and protect refresher state

**Documented state:** Redis uses `maxmemory 6gb` and `allkeys-lru`; it holds chart and metadata caches as well as refresher state and counters.

**Actions**

- Record `used_memory`, `maxmemory`, `evicted_keys`, keyspace distribution and persistence status at least at baseline and during/after the refresh window.
- Confirm whether `evicted_keys` increases during normal workload.
- Identify which Redis logical databases and key prefixes contain disposable chart caches versus operational state.
- Test the documented request-recording recovery path from the saved `devkit-home` JSON when Redis starts empty.
- Verify that dashboard refresh scheduling and progress recover correctly after a controlled Redis restart in a test environment.
- Evaluate separating disposable chart-cache data from operational coordination/state. Separate Redis instances provide stronger isolation than merely using different logical database numbers, because logical databases share the same memory limit and eviction policy.

**Acceptance criteria**

- Eviction behavior is visible and alertable.
- The team knows whether operational state can be reconstructed after Redis loss.
- A test restart does not permanently lose dashboard request recordings or leave refresh jobs stuck.
- Any Redis policy or topology change is supported by a recovery test.

**Do not:** switch to `noeviction`, `volatile-lru` or another policy blindly. Each changes failure behavior and must be tested against all key types and TTLs.

**Owner:** Platform operations + application developer.

---

## 4. Additional quick wins — complete within 2–5 working days

### 4.1 Make data freshness explicit

The architecture schedules Oracle and CEM daily at 07:00 Casablanca and retains prior data when some Oracle requests miss the 12:00 cutoff. Make that behavior visible to dashboard readers.

- Define freshness targets by source and dashboard class (critical, standard, low priority).
- Publish `last_successful_refresh`, `data_as_of`, refresh duration and refresh status for every dashboard or dataset.
- Visibly label stale data; never make yesterday's data look current when today's refresh failed.
- Distinguish source failure, query timeout, refresh queue delay and cache miss.
- Alert on critical dashboards that have not refreshed within their agreed freshness target.

**Done when:** support teams and readers can identify the age and status of the data without opening container logs.

### 4.2 Add independent alerting

The Santé page is useful, but it runs inside the same Superset environment it monitors. Add an independent monitoring path for at least:

- Host availability, disk space, memory pressure and systemd slice saturation.
- Container health/restarts and proxy 5xx rate.
- PostgreSQL connection saturation, disk growth and backup/restore job outcomes.
- Redis memory pressure, evictions and persistence failures.
- Refresher heartbeat, queue depth, failed refreshes and age of last successful refresh.
- Oracle/CEM reachability, timeout counts and refresh completion.

Route critical alerts to an operational channel outside the monitored host. Avoid sending passwords, SQL bind values or customer data in alert payloads.

### 4.3 Harden identity, sessions and database permissions

- Review moving from local database authentication to the corporate identity provider (SSO through the supported OAuth/LDAP integration), including MFA and joiner/mover/leaver lifecycle.
- Keep the built-in Admin role restricted to a small, named group. Use least-privilege roles for day-to-day dashboard administration.
- Review the documented `Secure` cookie setting (`off`) against the HTTPS reverse-proxy deployment. Test the setting behind nginx before enabling it in production.
- Replace the self-signed certificate with a certificate trusted by managed client devices where required; document renewal and expiry monitoring.
- Verify that each source connection uses a dedicated least-privilege account, ideally read-only for reporting workloads, and can access only the required schemas/views.
- Keep database-side grants and network controls as the actual security boundary; Superset protections are an additional layer, not a database firewall.
- Review `WTF_CSRF_SSL_STRICT=False` and the platform login flow. Do not relax CSRF or security headers further to work around client integration without a documented exception.

### 4.4 Validate the workload isolation and fallback design

- Test what happens when `superset-data` is unavailable and nginx routes chart-data traffic to `superset-devkit`.
- Confirm that cache-only enforcement is active in every relevant Superset process, including fallback routes.
- Measure whether page latency increases during a source-query burst.
- Ensure discovery does not overlap itself (the architecture documents `flock`) and confirm that a discovery failure does not block scheduled refresh.
- Document the degradation mode for each service: fail closed, serve last known cache, queue for refresh or reject.

### 4.5 Make the Oracle landing repeatable and verifiable

For `oracle_landing.py` and `devkit.oracle_landing.kpivoix_ville_carte_j1`:

- Define the expected source date and target date for each run.
- Make reruns idempotent: rerunning the same source period must not duplicate or partially corrupt rows.
- Record run ID, start/end time, source period, row counts and status.
- Reconcile source and target counts or agreed control totals.
- Publish a completion marker only after validation succeeds.
- Test recovery after interruption between extraction and final publication.

### 4.6 Clarify time-zone ownership

- Keep a single documented timezone for each scheduler.
- Record that host cron is UTC and containers use `Africa/Casablanca`.
- Validate the UTC-to-Casablanca conversion across Morocco's Ramadan offset period.
- Where possible, use timezone-aware scheduling rather than manually changing UTC cron expressions twice a year.
- Add the expected local execution time and actual timestamp to job logs.

---

## 5. One-week engineering backlog

| Priority | Work item | Expected deliverable | Suggested owner |
|---|---|---|---|
| P0 | Off-host backup and restore test | Verified backup artifact + restore evidence + alert | Server admin / DBA |
| P0 | Cache/RLS isolation test | Test matrix and signed-off results | Superset admin / security |
| P0 | Admin forced-query cap | Approved finite limits and load-test evidence | Superset admin / source DBAs |
| P1 | PostgreSQL connection budget | Effective pool inventory and safe budget | PostgreSQL DBA |
| P1 | Redis eviction/recovery test | Redis baseline, eviction alert and restart test | Platform operations |
| P1 | Data freshness status | Last-success timestamp and stale-data indicator | Application developer / data owners |
| P1 | Independent monitoring | Alerts outside `.119` | Infrastructure operations |
| P1 | Source least-privilege review | Access matrix for Oracle, CEM, SQL Server and PostgreSQL | DBAs / security |
| P2 | Time-zone validation | Scheduler calendar and Ramadan test evidence | Infrastructure operations |
| P2 | Oracle landing validation | Idempotency and reconciliation checks | Data engineering / Oracle DBA |

---

## 6. Changes to avoid making blindly

These changes may be valid later, but should not be used as same-day fixes without measurement and a rollback plan:

- **Do not increase Gunicorn workers or threads** before resolving the PostgreSQL connection budget and measuring CPU/memory saturation.
- **Do not increase PostgreSQL `max_connections`** as the first response to pool pressure. PostgreSQL allocates additional resources based on this setting; first correct client pool sizing and concurrency.
- **Do not increase refresher parallelism** while source systems, connection pools and the shared CPU slice are unmeasured.
- **Do not leave forced admin queries unlimited.** Agree a finite limit with source owners.
- **Do not change Redis eviction policy blindly.** `allkeys-lru` can evict any key; alternatives can instead reject writes or behave differently for keys with/without TTL.
- **Do not assume the saved Redis snapshot is a complete backup of the platform.** PostgreSQL metadata, refresher request recordings, configuration, certificates and source dependencies have separate recovery requirements.
- **Do not enable/disable cookie, CSRF, CSP or proxy settings directly in production** without testing the real SharpSight login and reverse-proxy flow.
- **Do not remove the chart-data fallback** until its current behavior, failure mode and reader impact are tested.
- **Do not put resolved Compose files, `.env`, `cem.env`, TLS private keys or connection strings in Git, tickets or this report.**

---

## 7. Operational acceptance checklist

Use this checklist at the end of the first improvement cycle.

### Recovery

- [ ] A PostgreSQL backup is copied off-host.
- [ ] Checksum and restore test pass on an isolated target.
- [ ] RPO and RTO are agreed, measured and documented.
- [ ] Backup and restore failures alert an operator.

### Access and data isolation

- [ ] Admin membership is reviewed and minimized.
- [ ] Source database users follow least privilege.
- [ ] Two-user cache/RLS tests pass in both warm-cache request orders.
- [ ] Reader cache misses do not query the source.
- [ ] nginx fallback behavior is tested and documented.
- [ ] TLS trust, cookie security and CSRF settings have an approved production posture.

### Performance and reliability

- [ ] Administrator-forced query concurrency is finite.
- [ ] PostgreSQL connection budget includes all processes and emergency headroom.
- [ ] Redis evictions and memory pressure are monitored.
- [ ] Refresher operational state can be recovered after a Redis restart.
- [ ] Critical dashboards expose data age and last successful refresh.
- [ ] Refresh queue and source-specific limits are visible.

### Operations

- [ ] Monitoring/alerting works independently of `.119`.
- [ ] Host, container, source and refresh incidents have runbooks.
- [ ] UTC/Casablanca scheduling is validated.
- [ ] Changes have an owner, evidence, test result and rollback procedure.

---

## 8. Suggested change record template

Use one record for each production change.

```text
Change ID:
Date/time (Casablanca):
Service/component:
Reason and observed evidence:
Expected impact:
Pre-change backup / rollback point:
Exact configuration or code change:
Test performed:
Result / evidence location:
Monitoring during rollout:
Rollback trigger:
Rollback procedure:
Approved by:
Implemented by:
```

## 9. External best-practice references

These official references support the recommendations. Always verify the guidance against the exact deployed versions (Superset 6.1.0, PostgreSQL 16.4 and Redis 7) before applying configuration changes.

1. **Apache Superset — Securing a production installation:** enterprise identity provider, MFA, least-privilege roles and production security controls.  
   https://superset.apache.org/docs/security/securing_superset/
2. **Apache Superset — Security configurations:** role permissions, database-side access controls and Row Level Security.  
   https://superset.apache.org/docs/security/
3. **Apache Superset — Caching:** cache backend configuration and operational behavior.  
   https://superset.apache.org/docs/configuration/cache/
4. **Redis — Persistence:** RDB and AOF trade-offs, snapshot recovery and data-loss considerations.  
   https://redis.io/docs/latest/management/persistence/
5. **PostgreSQL — Connections and authentication:** `max_connections`, reserved connection slots and resource implications.  
   https://www.postgresql.org/docs/16/runtime-config-connection.html
6. **PostgreSQL — Monitoring database activity:** `pg_stat_activity` and database activity inspection.  
   https://www.postgresql.org/docs/16/monitoring-stats.html

---

## 10. Final execution order

**Today:** capture the baseline → restore and test off-host backup → run cache/RLS isolation tests → agree a finite admin query cap → measure PostgreSQL and Redis pressure.

**This week:** implement freshness indicators → independent alerts → least-privilege review → fallback and landing tests → time-zone validation.

**Next phase:** define RPO/RTO and a recovery environment, then plan high availability, CI/CD/security scanning and broader data governance. These are important, but they should follow the immediate evidence-gathering and risk-reduction work above.

**Bottom line:** protect the data first, prove access isolation second, control source-query pressure third, then improve observability and resilience. This sequence reduces today's operational risk without destabilizing the working platform.
