# SharpSight Superset on .119 — Combined Action Plan

**Prepared:** 10 December 2026
**Combines:** `SHARPSIGHT_QUICK_WINS_ACTION_PLAN.md` (operational quick wins, same date) and the architecture review of the running configuration snapshot `D:\sharpsight-data\config-119-20261209-1550-running` (taken 9 December 2026, 15:50 Casablanca).
**Goal:** a reader experience close to Power BI's (data always there, freshness visible, refresh in one go), with as few queries on Oracle, the CEM and SQL Server as possible, without redesigning or interrupting the platform.

Every action has an ID, the evidence behind it, the steps, a "done when" test, an owner and a rollback. Change one control at a time and fill the change record (section 9) for each production change.

---

## 1. Rules this plan respects

These are owner decisions already taken. No action below goes against the first three.

| # | Decision | Effect on this plan |
|---|---|---|
| H1 | No automatic copy of Oracle data outside Oracle (decided 2026-12-08). Only the landing of dataset 3725 stays. | Power BI's Import, aggregations and incremental refresh cannot be copied. Heavy Oracle work goes to Oracle-side views owned by the DBA (C3). |
| H2 | Superset is the only user interface. New pages inside Superset's own top bar are allowed. | Freshness banner and monitoring stay inside Superset. |
| H3 | No refusal-type cap on the admin's source queries (the 8-query limit answering HTTP 429 was removed on 2026-12-09). | **Change from the quick-wins plan (its P0.4):** the source limit is a *queue where queries wait*, never a rejection (C1). |
| S1 | Dashboards are cache-only for everyone except the `admin` account. | Kept. One exception is proposed for the owner to decide (D1). |
| S2 | Oracle and CEM read once a day at 07:00, Oracle cut-off 12:00, every TTL 24 h stretched to the next run. | Kept. |
| S3 | Every Oracle query stops at 15 min. | Kept (A2 makes the setting actually configurable). |

---

## 2. Corrections to the facts in the quick-wins plan

Checked against the snapshot. Use these values, not the ones in ARCHITECTURE.md.

| Quick-wins plan said | Actual state | Evidence |
|---|---|---|
| "Containers use `Africa/Casablanca`" | Only `devkit-refresh` and `devkit-discover` do. The three Superset containers have no `TZ` (most likely UTC); Postgres runs in `Etc/UTC`. | `running/inspect-*.json` Env |
| Oracle limit changed by editing `DEVKIT_ORACLE_TIMEOUT` in `.env` | That variable reaches no container (0 matches in `compose-resolved.yaml`). The 900 s in force is the code default; editing `.env` changes nothing. | `files/overrides/superset_config.py:270` |
| Backup copy to .70 fails on "share credentials" | The script uses SFTP over SSH (port 22) with key `~/.ssh/backup_to_70`, account `superset-backup`. The SMB advice on the Santé page is out of date. | `files/backup-superset-db.sh:18` |
| Main RLS risk is rows leaking between users through the cache | RLS clauses are part of Superset's cache key, so users with different rules get different entries. The real risk under cache-only is the opposite: the refresher (one account, no rules) fills keys such users never compute, so they get "pas encore en cache" (422) **forever**. A leak test is still worth one run (B8). | Superset 6.1.0 `security/manager.py`, `devkit_refresh.py:47-48` |
| "A reader cache miss does not execute a source query" | Not fully true today: see A1 and B9 (bypass header, legacy charts, exports, drill-to-detail, Explore, SQL Lab, fail-open gate). | `devkit_refresh.py:257-291` |
| Postgres theoretical demand 1,216 | 1,456 with the Santé audit pools (60 workers × 4), up to ~2,060 counting source queries on the same Postgres. | `superset_config.py:115-121`, `security_audit.py:91` |
| CEM: connections `cem` and `CEM live` are both daily, one at a time | Only the connection named `cem` is. `CEM live` runs 30 at a time, no cut-off, refetched at any hour. | `devkit_refresh.py:92-93` |

---

## 3. Power BI comparison — where each action fits

| Power BI mechanism | .119 today | Action |
|---|---|---|
| Scheduled refresh of the model | Refresher at 07:00 + `refresh:*` tags | Kept |
| Refresh commits all visuals together; failure keeps the last good data | Last good data kept ✓; charts switch one by one, so a dashboard mixes two days until 12:00 ✗ | B5 |
| Cached initial page load | Cache-only (stricter) ✓, but with leaks | A1, B9 |
| Any filter combination answered without the source | Only recorded combinations; others refused or replayed forever | Not possible under H1 → C3 (Oracle-side views), B3, D3 |
| Max connections per data source (default 10, extra queries wait) | None: refresher 30 + admin unlimited + landing in the same minute (113 Oracle sessions on 2026-12-09) | C1 |
| Query reduction (Apply button, cross-highlight off) | Apply ✓; cross-filters on, each click = 422 + permanent recording | B3, D3 |
| "Refreshed / Next refresh" shown to readers | Nothing | B5 |
| E-mail on refresh failure; refresh paused after 2 months unused | No alert; recordings replayed for 3,650 days | B2, B3 |

---

## 4. Phase 0 — Today: baseline (no change)

### P0 — Capture a baseline and answer the open questions

**Why:** several findings depend on live values the snapshot does not hold. Every later action is compared with this baseline.

**Steps** (from `~/sharpsight-superset-devkit-20261016`, `export P=` first):

```bash
date; docker compose ps
docker compose exec devkit-refresh python /app/pythonpath/devkit_refresh.py --status
systemctl status sharpsight.slice; cat /sys/fs/cgroup/sharpsight.slice/cpu.stat

# Redis: memory, evictions, persistence, size of the recordings
docker compose exec devkit-redis redis-cli INFO memory
docker compose exec devkit-redis redis-cli INFO stats        # evicted_keys, keyspace_hits/misses
docker compose exec devkit-redis redis-cli INFO persistence  # rdb_last_bgsave_status
docker compose exec devkit-redis redis-cli HLEN devkit_refresh:requests   # limit is 5000
docker compose exec devkit-redis redis-cli ZCARD devkit_oracle_timeout:stopped

docker compose logs --since 24h --no-color \
  devkit-refresh superset-refresh-api superset-data devkit-db devkit-redis devkit-proxy > ~/baseline-logs-$(date +%Y%m%d).txt
grep -c ' 429 ' ~/baseline-logs-*.txt    # Flask-Limiter: 50 requests/s per client IP
```

Postgres, in `psql` on database `superset` (read-only):

```sql
SHOW max_connections;
SELECT datname, usename, application_name, state, count(*) FROM pg_stat_activity
GROUP BY 1,2,3,4 ORDER BY 5 DESC;

-- Datasets that can never be served from the cache, or cost a source connection per view
SELECT id, table_name, database_id, (sql IS NOT NULL AND sql <> '') AS is_virtual,
       sql ~ '(current_user|current_username|current_user_id|current_user_email|url_param|cache_key_wrapper)' AS per_user_key
FROM tables ORDER BY per_user_key DESC, is_virtual DESC;
SELECT count(*) FROM row_level_security_filters;

-- Own cache timeouts (override the 24 h; -1 disables the cache)
SELECT 'chart' k, id, cache_timeout FROM slices WHERE cache_timeout IS NOT NULL
UNION ALL SELECT 'dataset', id, cache_timeout FROM tables WHERE cache_timeout IS NOT NULL
UNION ALL SELECT 'database', id, cache_timeout FROM dbs WHERE cache_timeout IS NOT NULL;

-- Dashboards with auto-refresh (each tick forces every chart for admin)
SELECT id, dashboard_title, json_metadata::json->>'refresh_frequency' AS every_s
FROM dashboards WHERE coalesce((json_metadata::json->>'refresh_frequency')::int, 0) > 0;

-- Connection names (the daily rule matches the name)
SELECT id, database_name FROM dbs ORDER BY id;
```

Also check: the Linux cron implementation (`cron --version` / `systemctl status cron crond`) for `CRON_TZ` support, the TLS certificate (`openssl x509 -noout -subject -enddate -ext subjectAltName` on `tls.crt`), and free disk under `/var/lib/docker` and `/home/user-set`.

**Done when:** a dated baseline file exists in a restricted operations folder (never in Git: it may hold connection names and log lines).
**Owner:** Superset administrator. **Effort:** 1 h.

---

## 5. Phase 1 — This week: configuration-only fixes

Each item is small, has a backup file and a one-line rollback. Apply in this order, one per change record.

### A1 — Close the bypass header (P0, security + source load)

**Evidence:** any signed-in user who adds the header `X-Devkit-Refresh` skips the cache-only rule and the recorder (`devkit_refresh.py:261`); with `force` the chart runs on Oracle/CEM at any hour. nginx forwards the header. The refresher and discover call `superset-refresh-api:8088` directly, never through nginx.
**Do:** in `nginx/default.conf.template`, next to the other server-level `proxy_set_header` lines, add:

```nginx
    proxy_set_header X-Devkit-Refresh "";
```

Then `docker compose restart devkit-proxy` and check with `docker compose exec devkit-proxy nginx -T | grep -i devkit-refresh`.
**Done when:** a non-admin chart request on an uncached chart sent through `https://10.99.177.119:8443` with the header still gets the 422, and the 07:00 run still works.
**Rollback:** restore `default.conf.template.before-header-<date>`, restart the proxy.
**Owner:** Superset administrator. **Effort:** 30 min.

### A2 — Make the Oracle limit configurable (P2)

**Evidence:** `DEVKIT_ORACLE_TIMEOUT` is in `.env` but passed to no service; ARCHITECTURE Part 3's procedure does nothing.
**Do:** add `DEVKIT_ORACLE_TIMEOUT: ${DEVKIT_ORACLE_TIMEOUT:-900}` to the `x-devkit-env` block of `docker-compose.yaml`; `docker compose up -d` (recreates the three Superset services — do it after the 12:00 cut-off).
**Done when:** `docker compose exec superset-data env | grep ORACLE_TIMEOUT` shows 900, and Santé still shows the 15-min limit.
**Owner:** Superset administrator. **Effort:** 15 min.

### A3 — Treat « CEM live » like « cem » (P2)

**Evidence:** `DEVKIT_DAILY_CONNECTIONS="cem=07:00"` matches the connection name only; `CEM live` charts run 30 in parallel, no cut-off, refetched at any hour.
**Do:** first confirm the names with the P0 query. Then in `docker-compose.override.yml`, all four places (lines 41, 66, 132, 161): `DEVKIT_DAILY_CONNECTIONS: "cem=07:00,cem live=07:00"`. Restart `devkit-refresh` and the Superset services.
**Done when:** `--status` lists CEM live charts as daily, one at a time.
**Owner:** Superset administrator. **Effort:** 15 min.

### A4 — One time zone for every scheduler (P2)

**Evidence:** Superset's "today" (relative date ranges) is midnight UTC; the refresher is Casablanca; host cron is UTC. During Ramadan 2027 (expected 7 Feb – 14 Mar 2027, Morocco at UTC+0) every cron job moves one hour earlier relative to the refresher: the Oracle landing would run at 06:00 local, maybe before Oracle's J-1 tables are complete, and `--retry` would not redo an early but incomplete load.
**Do:**
1. Add `TZ: Africa/Casablanca` to the three Superset services (via `x-devkit-env`). Before production, test on a dashboard with "Last day"/"Last week" ranges and on any Oracle dataset using `CURRENT_DATE`/`LOCALTIMESTAMP` (session time zone) — `SYSDATE` is unaffected.
2. If the host cron supports it (cronie), add `CRON_TZ=Africa/Casablanca` at the top of the crontab and rewrite the times in local time (backup 06:00, landing 07:00, retries 08:00/10:00, discover 05:30, `--new` every 15 min 07:00–22:45). Otherwise use systemd timers with `OnCalendar=... Africa/Casablanca`.
3. Log local time and UTC in every job's log line.
**Done when:** a dry run with `faketime` or the timer's `systemd-analyze calendar` output shows the same local times in February 2027 as today.
**Owner:** Infrastructure operations. **Effort:** 2 h.

### A5 — Fix the off-host backup and prove a restore (P0, from quick-wins P0.2)

**Evidence:** copy to .70 fails; restore never tested; no copy of `.env` (`SUPERSET_SECRET_KEY` decrypts connection passwords) off the host; the Santé backup check turns green even when the dumps say `ÉCHEC` (`platform_checks.py:450`).
**Do:**
1. Read `~/backup-superset-db.log` for the SFTP error. On .70, run `setup-backup-account-70.ps1` (OpenSSH Server, account `superset-backup`, key) — or choose another off-host target. Confirm whether .70 is also the Oracle host; if so, pick another target.
2. Copy and verify with a checksum (`sha256sum` on both sides), not only the remote size.
3. Restore `superset` and `devkit` into a throw-away Postgres container (never over production); start a Superset against it with the same `SECRET_KEY` and open one dashboard.
4. Keep an encrypted copy of `.env` and `cem.env` with the off-host backups, access-restricted.
5. Make the Santé backup check read the row text and turn critical on `ÉCHEC`, like the .70 check.
6. Write the measured restore time and last recoverable backup time in the runbook.
**Owner decision D5:** the `devkit` dump contains the landed Oracle table; keep it (needed for a full restore) or dump its schema only.
**Done when:** the quick-wins recovery checklist (section 8) passes.
**Owner:** Server admin + DBA. **Effort:** ½ day.

### A6 — Redis: password and healthcheck (P1)

**Evidence:** no password, protected-mode off, listening on all interfaces of the Docker network. Flask-Caching stores pickled objects, so whoever can write to Redis can make every Superset worker run code. Any container (including the headless Chromium of discover) can flush it, which under cache-only blanks every dashboard until 07:00. No healthcheck: Superset starts while Redis is still loading a multi-GB snapshot.
**Do:**
1. Add `--requirepass ${DEVKIT_REDIS_PASSWORD}` to the Redis command, and the password in every `SUPERSET_REDIS_URL` / `RATELIMIT_STORAGE_URI` (`redis://:<pw>@devkit-redis:6379/0`), in compose, the refresher and discover.
2. Healthcheck `redis-cli -a "$DEVKIT_REDIS_PASSWORD" ping` and `depends_on: devkit-redis: condition: service_healthy` on the Superset services.
3. `stop_grace_period: 120s` on `devkit-redis` so the final snapshot completes.
4. Before the restart: `redis-cli save`. Apply after the 12:00 cut-off.
**Done when:** `redis-cli ping` without the password returns `NOAUTH`; dashboards serve from the cache after the restart.
**Owner:** Superset administrator. **Effort:** 1 h.

### A7 — Small correctness fixes in the Santé page and docs (P2)

**Do:**
- Texts: "Passe de nuit (Oracle, 00:30)" → 07:00; "Superset les coupe à 300 s" → 15 min; « Rafraîchir » dialog "00:30" → 07:00.
- Remove the advice "la poser dans oracle_landing" (`platform_checks.py:405`, contradicts H1); replace with "ask the Oracle DBA for a narrower view or an Oracle-side summary".
- `HB_MAX` 3900 → 7500 to match the container healthcheck.
- `fresh_copy()` / `synced_at`: use only health-sync's own rows, so a page view does not start health-sync every time.
- Add a check for the landing outcome (`health.sync_state` row `landing:kpivoix_ville_carte_j1`).
- ARCHITECTURE.md: fix the items in section 2 above; remove the « Recharger depuis la source » button (not deployed); list the `.env` values overridden by compose (keep-days, refresh-at, capacity variables).
**Owner:** Application developer. **Effort:** ½ day.

### A8 — Bound the CEM driver's memory (P2)

**Evidence:** one JVM per Superset worker that touches the CEM (up to 60), started without `-Xmx`, in containers with no memory limit — each JVM sizes its default heap from the host's 503 GB.
**Do:** add `JAVA_TOOL_OPTIONS: "-Xmx512m"` to the Superset services; check that a CEM chart still runs.
**Owner:** Superset administrator. **Effort:** 15 min.

### A9 — Session cookie and headers (P2, from quick-wins 4.3)

**Evidence:** the only entry is HTTPS but the cookie is not `Secure` (because the refresher signs in over plain HTTP); Talisman is off (no HSTS); nginx adds no security headers.
**Do:** in a test window, set `DEVKIT_COOKIE_SECURE=true` on `superset-devkit` and `superset-data` only (not on `superset-refresh-api`, which the refresher reaches over HTTP); add `add_header Strict-Transport-Security "max-age=31536000" always;` and `X-Content-Type-Options nosniff` in nginx. Test the SharpSight platform's form login (`WTF_CSRF_SSL_STRICT=False` must stay) before production.
**Owner:** Superset administrator + security. **Effort:** 2 h with the login test.

---

## 6. Phase 2 — This month: code and topology changes

These change `devkit_refresh.py`, the Santé app or the compose topology. Each needs a test on a copy first, a dated `.before-*` backup and the change record.

### B1 — Split Redis: state that must never be evicted vs. disposable cache (P0)

**Evidence:** one 6 GiB Redis (`allkeys-lru`, db 0) holds readers' only copy of the data **and** the refresher's state, none of which has a TTL. An evicted Oracle/CEM result means a 422 until the next 07:00. If `devkit_refresh:requests` is evicted, the next refusal recreates the hash, so the `requests.json` restore never runs and the file is then overwritten with the small set. `stop-writes-on-bgsave-error yes` with 2 GiB of headroom for the snapshot fork can freeze all writes.
**Do (after the P0 baseline shows the eviction rate):**
1. New service `devkit-redis-state`: `--maxmemory-policy noeviction --appendonly yes --appendfsync everysec`, 1–2 GB. Move `devkit_refresh:*` and `devkit_oracle_timeout:*` there (new env `DEVKIT_STATE_REDIS_URL` read by `devkit_refresh.py`, `platform_checks.py`, discover).
2. Data cache Redis: `--maxmemory 48gb --maxmemory-policy volatile-lru` (every Superset cache key has a TTL), container limit 64 GB, `save "300 100"`.
3. Fix the restore: restore from `requests.json` when the hash holds fewer than half of the file's entries, not only when it is empty.
4. Test on a copy: kill the state Redis, restart, confirm recordings and progress come back.
**Done when:** `evicted_keys` stays 0 in the data cache during a 07:00 run; a state-Redis restart loses nothing.
**Owner:** Application developer + operations. **Effort:** 2–3 days.

### B2 — Measure what readers suffer, and alert a person (P1, from quick-wins 4.2)

**Evidence:** nothing counts the 422 refusals (not in Superset's logs, not in the journal); the Redis "hit rate" on Santé mixes every key type; nothing measures Oracle queries in flight or gunicorn queueing; no mail, webhook or cron `MAILTO` exists.
**Do:**
1. In `_cache_only`, just before returning 422: `HINCRBY devkit_refresh:refused:<YYYYMMDD> <dash>:<slice_id> 1` (state Redis, 14-day TTL). Show "refused today per dashboard" on Santé.
2. Count Oracle queries in flight with SQLAlchemy `before_cursor_execute`/`after_cursor_execute` events next to the existing `connect`/`handle_error` listeners (`superset_config.py:280-305`); keep current and 24-h max per container.
3. A host cron (or systemd timer) every 10 min runs `platform_checks` and sends critical items to a channel outside .119 (company SMTP relay or chat webhook — to be chosen): backup or copy `ÉCHEC`, landing failed, refresher heartbeat, Oracle stops, Redis evictions, daily requests not done by 12:00, disk days left, refusals above a threshold.
4. Add an nginx `log_format` with `$request_time $upstream_response_time $upstream_addr` to see queueing.
**Done when:** a deliberately failed backup copy produces a message outside .119 within 15 min.
**Owner:** Application developer + infrastructure operations. **Effort:** 3 days.

### B3 — Stop replaying one-off requests forever (P1, biggest Oracle saving)

**Evidence:** every refused request (each cross-filter click, drill-by, one-off filter) is recorded and then **forced every day for 3,650 days**, up to 5,000 recordings (`devkit_refresh.py:281, 757`). Oracle load therefore grows with use. Power BI stops refreshing content nobody opened for 2 months.
**Do:**
1. Mark each recording with its origin: `default` (discover, admin, a dashboard's default view) or `reader` (a refusal), and a count of times seen per day.
2. Replay at 07:00 only: `default` recordings, plus `reader` recordings seen on at least 3 days in the last 30 days.
3. Others stay recorded but are filled only on demand (admin « Rafraîchir »).
4. Lower `DEVKIT_REFRESH_KEEP_DAYS` to 60 (**owner decision D4**).
5. Report before/after: number of Oracle requests and query-hours of the 07:00 run.
**Done when:** the 07:00 Oracle run's request count stops growing week over week.
**Owner:** Application developer. **Effort:** 2 days.

### B4 — Never run the same source query twice (P1)

**Evidence:** recordings are grouped by dashboard (`devkit_refresh.py:143`) but Superset's cache key ignores the dashboard, so a chart shown on two dashboards is forced twice; filter value lists are forced twice each morning (`expand_filters` then the replay); the now_worker forces unmerged copies; nothing prevents the same query running in parallel (admin + refresher, two refresher threads).
**Do:**
1. Group recordings by Superset cache key (from `state.keys`), not by dashboard.
2. `filter_values()` updates the refresher state so the replay skips value lists it just forced.
3. Before any forced query (refresher and the admin path), take `SET devkit_lock:<cache_key> NX EX 1800`; if taken, wait for the key to appear instead of querying.
**Done when:** the 07:00 run log shows each cache key forced once.
**Owner:** Application developer. **Effort:** 2 days.

### B5 — Refresh whole dashboards and show the data's age (P1, from quick-wins 4.1)

**Evidence:** the run is sorted by dataset cost across all dashboards (`devkit_refresh.py:969`), so until 12:00 most dashboards show part today, part yesterday. Readers see no date; the refresher already computes `data_from` per dashboard (`devkit_refresh.py:1409`) but only `--status` reads it.
**Do:**
1. Order the daily run by dashboard: cheapest dashboards first, at most 2 dashboards open at once, the existing parallel slots shared between them. A cut-off then leaves whole dashboards fresh or whole dashboards on yesterday's data.
2. Freshness banner inside Superset (H2): a small script in `head_custom_extra.html` calls a new `GET /devkit/freshness/<dashboard_id>` (any signed-in user, reads `devkit_refresh:dashboards`) and shows « Données du 10/12 à 07:14 · prochaine mise à jour demain 07:00 », in orange when older than the last 07:00, with the error kind (source failure, timeout, cut-off, waiting).
3. Change the 422 text to say *when* the chart will be filled and offer nothing that suggests the reader did something wrong.
**Done when:** at 09:00, no dashboard mixes two days, and every dashboard shows its data date.
**Owner:** Application developer. **Effort:** 3 days.

### B6 — Morning run starts on time (P2)

**Evidence:** `expand_filters` (one request at a time, forced) and `check_keys` run in the main thread before the 07:00 work list is built (`devkit_refresh.py:1293-1317`) and write no heartbeat, so a long morning can mark the refresher unhealthy.
**Do:** run them in the worker pool; write the heartbeat after each step; log the time between 07:00 and the first replay.
**Owner:** Application developer. **Effort:** ½ day.

### B7 — A real reader role; Admin for 2–3 people (P1, from quick-wins 4.3)

**Evidence:** everyone holds Admin, so everyone can use SQL Lab, Explore, CSV/XLSX exports and drill-to-detail — all of which reach the sources (not gated), edit datasets (which changes every chart's cache key on that dataset and empties it until 07:00), and see or act on the Santé and Sécurité pages. « Dev kit store » runs SQL Lab with DML as the Postgres superuser.
**Do:**
1. Create role `SharpSight Lecteur`: dashboards and charts read, the datasets of their dashboards, no SQL Lab, no Explore write, no CSV export (or CSV only where agreed). Keep `Gamma`-style menus.
2. Move day-to-day users to it; keep Admin for a named group. Keep the `sharpsight_reader` rule (no data-wide permission).
3. « Dev kit store »: a non-superuser role for Superset, SQL Lab without DML.
4. Later (C6): corporate SSO with MFA.
**Done when:** a reader account cannot open SQL Lab or Explore and its dashboards still load from the cache.
**Owner:** Superset administrator + security. **Effort:** 1–2 days including user moves.

### B8 — Find the charts that can never be served (P1, from quick-wins P0.3)

**Evidence (Superset 6.1.0 source, to confirm live):** these get a 422 forever under cache-only:
- datasets using `current_user*`, `url_param` or `cache_key_wrapper`, and users with RLS rules — per-user keys the refresher never fills;
- Table charts with percentage metrics + totals — the hook computes the totals key with a row limit Superset does not use;
- Time grain / Time column native filters.
**Do:**
1. From B2's refusal counter, list charts refused every day for 3 days.
2. Two test users with different RLS rules, same dashboard: confirm no rows cross users (leak test from the quick-wins plan), and see which charts are refused.
3. Fix per case: fill per-RLS-group keys in the refresher (sign in as one user per rule set), fix the totals key in `_keys_of`, let `timegrains`/`columns` result types through.
**Done when:** no chart is refused on 3 consecutive days.
**Owner:** Superset administrator + application developer + data owner. **Effort:** 2–3 days.

### B9 — Close the remaining source leaks (P1)

**Evidence:** besides A1 and B7, reader requests still reach sources through: legacy `explore_json` charts on a miss (deck.gl GeoJSON / Multiple Layers, Country Map, World Map…), and also when discover opens them; the gate failing open when Redis is down or loading (`devkit_refresh.py:289-291`). To confirm from Superset 6.1 source: virtual SQL datasets open a source connection on **every** request, even a cache hit (default-schema lookup), and fail while the source is down; AUTO currency format runs an uncached query.
**Do:**
1. Gate `explore_json` like `/api/v1/chart/data` (serve if cached, else 422 + record), or convert those charts to non-legacy types.
2. Fail closed: if the gate cannot check, answer 503 "cache indisponible" instead of letting the request through.
3. Measure (B2's Oracle counter) whether cache hits open Oracle connections; if yes, set the schema on those virtual datasets or patch `get_extra_cache_keys` for them.
**Owner:** Application developer. **Effort:** 2 days.

### B10 — Postgres connections under control (P1, from quick-wins P1.1)

**Evidence:** pools allow 1,216 + 240 audit connections + up to 608 source queries on the same Postgres, against `max_connections` 600. Its tuning lives only inside the data volume (no `-c` flags), so a rebuild or the move to the target platform loses it silently.
**Do:**
1. Measure the 07:00 peak (P0 query, every minute 07:00–08:00).
2. Put `max_connections`, `shared_buffers`, `effective_cache_size`, `work_mem`, `maintenance_work_mem` as `-c` flags in compose.
3. Add PgBouncer (transaction mode) in front of the `superset` database for the Santé/audit pools first, then the metadata pools after a test; reduce `max_overflow` once queueing is measured.
4. Set `application_name` per container in `SQLALCHEMY_ENGINE_OPTIONS` connect args.
**Done when:** worst-case budget < 500 with headroom, and alerted at 80%.
**Owner:** PostgreSQL DBA + Superset administrator. **Effort:** 2 days.

---

## 7. Phase 3 — Next: larger changes

| ID | Action | Why | Notes |
|---|---|---|---|
| C1 | **Source queue: queries wait, never refused** (replaces quick-wins P0.4) | 30–60 Oracle queries at once froze pages on 2026-12-09; Superset 6.1 has no per-database limit. Power BI's equivalent: 10 connections per source, extra queries queue. | Option A: a Redis semaphore per source in Superset's `ENGINE_CONTEXT_MANAGER` hook, shared by refresher, admin and landing (e.g. Oracle 12, CEM 2, SQL Server 8), that *waits* for a slot. Option B: Celery workers + Global Async Queries with one queue per source — charts show a spinner instead of holding web threads (GAQ is still "testing" in 6.1: test on a copy). Limits to agree with the source DBAs. Respects H3. |
| C2 | Remove the nginx fallback of chart data to `superset-devkit` | When `superset-data` restarts, long admin queries land on the page server again (the 12-09 failure). | Only after C1 and the fallback test from the quick-wins plan (4.4). |
| C3 | Oracle-side summary views for the slowest datasets | Power BI aggregations, without a copy outside Oracle (H1). Views of ~12 min (dashboard 455) are close to the 15-min limit. | Owned by the Oracle DBA; datasets repointed to them. Start with the top 10 from the `devkit_refresh:cost` hash. |
| C4 | Oracle landing: validation and timing | Landing starts at 07:00 with the 30-way pass and competes with it; its outcome is not checked. | From quick-wins 4.5: run ID, row counts, reconciliation, completion marker; move it before 07:00 if Oracle's J-1 data is ready earlier (ask the DBA). |
| C5 | Recovery point | Only a nightly dump; a day of dashboard edits can be lost. | WAL archiving or a second dump at 13:00; agree RPO/RTO. |
| C6 | Corporate SSO with MFA | From quick-wins 4.3. | After B7. |
| C7 | Trusted TLS certificate | Self-signed; SAN may not include 10.99.177.119. | Expiry in the B2 alerts. |
| C8 | Ready for the target platform (EKS Anywhere) | Single-host assumptions: systemd slice, host cron with `flock`, bind-mounted Python, local images without a registry. | Cron jobs → CronJobs; Redis → Valkey (two instances, as B1); Postgres → CloudNativePG + PgBouncer (as B10); Santé checks → Prometheus metrics. Do B1, B10, A4 first so they carry over. |

---

## 8. Decisions needed from the owner

| ID | Question | Recommendation |
|---|---|---|
| D1 | Should local Postgres and SQL Server charts first opened during the day be filled at once, instead of waiting up to 24 h? (changes S1 for local sources only; Oracle and CEM unchanged) | Yes: those queries take seconds. |
| D2 | Source queue sizes for C1 (Oracle, CEM, SQL Server) | Agree with each DBA; start Oracle at 12. |
| D3 | Turn cross-filters off on Oracle dashboards (each click = refusal + permanent recording)? | Yes on Oracle dashboards; keep them on Postgres/CEM dashboards. |
| D4 | Keep unrequested recordings 60 days instead of 3,650 | Yes (with B3). |
| D5 | Keep the landed Oracle table inside the off-host `devkit` dumps? | Keep (needed for a full restore), restricted access. |

---

## 9. Changes to avoid (from the quick-wins plan, updated)

- Do not add gunicorn workers or threads before B10 and C1.
- Do not raise Postgres `max_connections` as the first fix.
- Do not raise refresher parallelism (30) while Oracle sessions are unmeasured (B2).
- **Do not add a cap that rejects admin queries** (H3). Use a waiting queue (C1).
- Do not change the Redis eviction policy on the current shared instance; do it as part of the split (B1), after the test.
- Do not bulk-update `changed_on` (or edit many datasets) during the day: it changes every cache key of those datasets and empties them until 07:00.
- Do not land or copy more Oracle data outside Oracle (H1); ask the DBA for Oracle-side views instead.
- Do not remove the chart-data fallback before C1 and its test.
- Do not put `.env`, `cem.env`, `running/compose-resolved.yaml`, `running/inspect-*.json` (they contain passwords in clear), TLS keys or connection strings in Git, tickets or reports.

---

## 10. Acceptance checklist

**Recovery**
- [ ] A Postgres backup is copied off-host and checksum-verified (A5).
- [ ] A restore on an isolated target works, with measured duration (A5).
- [ ] An encrypted copy of `.env` / `cem.env` is kept off-host (A5).
- [ ] Backup, copy and landing failures alert a person outside .119 (A5, B2).

**Cache and source load**
- [ ] The bypass header is stripped (A1).
- [ ] Reader cache misses never reach a source: legacy charts gated, gate fails closed (B9).
- [ ] Readers hold a reader role; Admin is a named group (B7).
- [ ] The data cache shows no evictions during the 07:00 run; refresher state is in its own non-evicting Redis (B1).
- [ ] The 07:00 run forces each cache key once and stops growing week over week (B3, B4).
- [ ] No chart is refused 3 days in a row (B8).
- [ ] Source queries wait in a per-source queue (C1).

**Reader experience**
- [ ] Every dashboard shows its data date and next refresh (B5).
- [ ] At 09:00 no dashboard mixes two days (B5).
- [ ] Refusals per dashboard are counted and visible (B2).

**Operations**
- [ ] One time zone for all schedulers, Ramadan 2027 checked (A4).
- [ ] `DEVKIT_ORACLE_TIMEOUT` and `DEVKIT_DAILY_CONNECTIONS` take effect (A2, A3).
- [ ] Postgres worst-case connection budget is below the limit with headroom (B10).
- [ ] Santé texts and ARCHITECTURE.md match the running configuration (A7).

---

## 11. Change record template

```text
Change ID (e.g. A1):
Date/time (Casablanca):
Service/component:
Evidence (file:line or baseline value):
Expected impact:
Backup / rollback point (*.before-<what>-<date>):
Exact change:
Test performed:
Result / evidence location:
Monitoring during rollout:
Rollback trigger:
Rollback procedure:
Approved by:
Implemented by:
```

Apply production changes after the 12:00 cut-off, never during the 07:00 run. `docker compose up -d` does not restart a service when only a bind-mounted file changed: use `docker compose restart <service>`. Before any Redis restart: `redis-cli save`.

---

## 12. Order of work

| When | Actions |
|---|---|
| Today | P0 baseline |
| This week | A1 → A2 → A3 → A6 → A8 (config, ~half a day in total) · A5 backup and restore · A4 time zones · A7 texts · A9 cookie test |
| Weeks 2–3 | B2 measure + alerts · B1 Redis split · B3 + B4 fewer Oracle queries · B6 |
| Weeks 3–4 | B5 whole-dashboard refresh + freshness banner · B7 reader role · B8 never-served charts · B9 leaks · B10 Postgres |
| Next | C1 source queue → C2 → C3 with the DBA → C4–C8 |

## 13. References

1. Apache Superset 6.1.0 source — cache keys (`superset/common/query_object.py`, `query_context_processor.py`), async queries (`superset/charts/data/api.py`), warm-up (`superset/tasks/cache.py`): https://github.com/apache/superset/tree/6.1.0
2. Superset — Caching: https://superset.apache.org/docs/configuration/cache/ · Async queries via Celery: https://superset.apache.org/docs/configuration/async-queries-celery
3. Superset — Securing a production installation: https://superset.apache.org/docs/security/securing_superset/
4. Power BI — Data refresh: https://learn.microsoft.com/en-us/power-bi/connect-data/refresh-data · Query caching: https://learn.microsoft.com/en-us/power-bi/connect-data/power-bi-query-caching · DirectQuery (max connections per data source): https://learn.microsoft.com/en-us/power-bi/connect-data/desktop-directquery-about
5. Redis — Persistence: https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/ · Eviction: https://redis.io/docs/latest/develop/reference/eviction/
6. PostgreSQL 16 — Connections: https://www.postgresql.org/docs/16/runtime-config-connection.html · Monitoring: https://www.postgresql.org/docs/16/monitoring-stats.html
