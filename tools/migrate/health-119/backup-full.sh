#!/bin/sh
# THE REBUILD KIT (owner, 2026-12-12: « backup all the solution: docker images, containers, code, dashboards, all the
# config, in one compressed .gz file, ready if .119 crashes, to mount the solution on a new server without any gap »).
#
# One file a night: backups/sharpsight-119-kit-<date>.tar.gz, copied to .70 (D:\BACKUPS\Superset, 14 kept) and checked
# by size there; the last one stays on .119. Inside (MANIFEST.txt lists every file with its sha256):
#   RESTORE.sh, README-RESTORE.txt   rebuild on an empty server with Docker: ./RESTORE.sh (./RESTORE.sh --drill: an
#                                    isolated copy beside a running one, to prove the kit)
#   images/       every image the compose project uses, profiles included (docker save, gzip)
#   db/           every database (pg_dump -Fc): superset = dashboards, charts, datasets, connections, users, tags,
#                 the Santé journal; devkit; roaming; postgres
#   volumes/      devkit-home (Superset's home: the refresher's recorded requests, health-sync.py), devkit-redis-data
#                 (the chart cache: the dashboards open at once after a restore, no Oracle run needed)
#   project/      the kit's folder: compose files, overrides, health-app, cache-rules, nginx, superset-static,
#                 driver-jars, krb5, initdb, scripts (no secret, no dumps)
#   host/         crontab, known_hosts (.70's host key), daemon.json, the TLS certificate, mapcheck.py, the system's
#                 versions and addresses
#   secrets.tar.gz.enc   AES-256 (openssl, pbkdf2), passphrase BACKUP_KIT_PASSPHRASE in backup-70.conf — KEEP IT
#                 OUTSIDE .119 TOO: .env, cem.env, the database roles, volumes devkit-certs and devkit-cem, the TLS
#                 key, backup-70.conf, the .70 key. Without the passphrase they cannot be read.
# The database volume itself is not copied (7 GB, inconsistent while running): its dumps are, and RESTORE.sh loads
# them into a fresh one.
#
# Cron (user-set, 03:00 Morocco time = UTC: Morocco is on GMT since 2026-09-20; owner 2026-12-12):
#   0 3 * * * ~/sharpsight-superset-devkit-20261016/backup-full.sh >> ~/backup-full.log 2>&1
# Make one without copying it:  backup-full.sh --local
set -eu
cd "$(dirname "$0")"
export P="${P:-}"     # the compose files read $P; empty unless set
. ./backup-lib.sh
KEEP_REMOTE=${KIT_KEEP_REMOTE:-14}
KEEP_LOCAL=1
PROJECT=$(docker compose config --format json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')
log() { echo "$(date '+%F %T') $*"; }
fail() { note backup "ÉCHEC du kit : $1"; log "FAILED: $1" >&2; exit 1; }

[ -n "$KIT_PASS" ] || fail "BACKUP_KIT_PASSPHRASE absente de $CONF (les secrets ne sont jamais écrits en clair)"
stamp=$(date +%Y%m%d-%H%M)
name="sharpsight-119-kit-$stamp"
W="backups/$name"
umask 077
rm -rf "$W"; mkdir -p "$W/images" "$W/db" "$W/volumes" "$W/project" "$W/host" "$W/.secrets/project" "$W/.secrets/host" "$W/.secrets/volumes"
trap 'rm -rf "$W" "backups/$name.tar.gz.part"' EXIT INT TERM
Z="pigz -p 8"; command -v pigz >/dev/null || Z="gzip"
t0=$(date +%s)

# 1. images: every one the project names, profiles included (the discover job's too)
for img in $(COMPOSE_PROFILES='*' docker compose config --images | sort -u); do
  f="$W/images/$(echo "$img" | tr '/:' '__').tar.gz"
  docker save "$img" | $Z > "$f" || fail "image $img"
  echo "$img $(docker image inspect -f '{{.Id}}' "$img")" >> "$W/images/IMAGES.txt"
done
log "images: $(wc -l < "$W/images/IMAGES.txt") ($(du -sh "$W/images" | cut -f1))"

# 2. databases: every one but the templates; roles (with their password hashes) go with the secrets
dbs=$(docker compose exec -T devkit-db sh -c 'psql -U "$POSTGRES_USER" -d postgres -Atc "select datname from pg_database where not datistemplate order by 1"')
for db in $dbs; do
  docker compose exec -T devkit-db sh -c "pg_dump -Fc -U \"\$POSTGRES_USER\" -d $db" > "$W/db/$db.dump" || fail "dump $db"
  owner=$(docker compose exec -T devkit-db sh -c "psql -U \"\$POSTGRES_USER\" -d postgres -Atc \"select pg_get_userbyid(datdba) from pg_database where datname = '$db'\"")
  echo "$db $owner" >> "$W/db/DATABASES.txt"
done
docker compose exec -T devkit-db sh -c 'pg_dumpall -U "$POSTGRES_USER" --globals-only' > "$W/.secrets/db-globals.sql" || fail "roles"
# the server's own settings, which no dump holds: ALTER SYSTEM (postgresql.auto.conf: max_connections 600,
# shared_buffers 16GB… — a drill without them refused Superset's connections), postgresql.conf, pg_hba.conf
mkdir -p "$W/db/server"
for f in postgresql.auto.conf postgresql.conf pg_hba.conf; do
  docker compose exec -T devkit-db sh -c "cat \"\$PGDATA/$f\"" > "$W/db/server/$f" || fail "réglages du serveur ($f)"
done
# what RESTORE.sh compares after a restore
docker compose exec -T devkit-db sh -c 'psql -U "$POSTGRES_USER" -d superset -At -F " "' > "$W/db/COUNTS.txt" <<'SQL'
select 'dashboards', count(*) from dashboards union all select 'charts', count(*) from slices
union all select 'datasets', count(*) from tables union all select 'connections', count(*) from dbs
union all select 'users', count(*) from ab_user union all select 'roles', count(*) from ab_role
union all select 'tags', count(*) from tag union all select 'tagged', count(*) from tagged_object
union all select 'saved_queries', count(*) from saved_query;
SQL
log "databases: $(echo $dbs | wc -w) ($(du -sh "$W/db" | cut -f1)); $(tr '\n' ' ' < "$W/db/COUNTS.txt")"

# 3. volumes (not the database's: its dumps are above). Redis is saved to its file first: the cache comes back whole
# (rcli = redis-cli with the password from /run/secrets, since 2026-12-12)
docker compose exec -T devkit-redis sh -c 'before=$(rcli LASTSAVE); rcli BGSAVE >/dev/null; i=0
  while [ "$(rcli LASTSAVE)" = "$before" ] && [ $i -lt 120 ]; do sleep 1; i=$((i+1)); done; [ $i -lt 120 ]' || fail "redis BGSAVE"
echo "$(docker compose exec -T devkit-redis rcli DBSIZE | tr -d '\r')" > "$W/volumes/REDIS_KEYS.txt"
for v in $(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT"); do
  short=$(docker volume inspect -f '{{index .Labels "com.docker.compose.volume"}}' "$v")
  case "$short" in
    devkit-db) continue ;;
    devkit-certs|devkit-cem) dest="$W/.secrets/volumes" ;;
    *) dest="$W/volumes" ;;
  esac
  docker run --rm --network none -v "$v":/v:ro redis:7-alpine tar -C /v -czf - . > "$dest/$short.tar.gz" || fail "volume $short"
done
log "volumes: $(ls "$W/volumes" "$W/.secrets/volumes" | grep -c tar.gz) ($(du -sh "$W/volumes" | cut -f1) + secrets)"

# 4. the kit's folder, without dumps, old install images or anything secret
tar -czf "$W/project/project.tar.gz" --exclude=./backups --exclude=./images --exclude='*/__pycache__' \
  --exclude=./.env --exclude='./.env.before-*' --exclude=./cem.env --exclude='./cem.env.before-*' . || fail "project"
for f in .env .env.before-* cem.env cem.env.before-*; do [ -f "$f" ] && cp -p "$f" "$W/.secrets/project/"; done
echo "$(basename "$PWD")" > "$W/project/DIRNAME.txt"

# 5. the host: what the containers do not hold
crontab -l > "$W/host/crontab.txt" 2>/dev/null || true
# host files the platform depends on: the systemd slice the containers run in (compose: cgroup_parent), Docker's
# own settings (data-root, log rotation)
for sl in $(grep -ho 'cgroup_parent: *[A-Za-z0-9_.-]*' docker-compose*.y*ml | awk '{print $2}' | sort -u); do
  [ -f "/etc/systemd/system/$sl" ] && cp -p "/etc/systemd/system/$sl" "$W/host/"
done
for f in ~/mapcheck.py ~/maps-baseline-20261210.txt ~/superset-119.crt ~/.ssh/known_hosts /etc/docker/daemon.json; do
  [ -f "$f" ] && cp -p "$f" "$W/host/"
done
for f in ~/.config/sharpsight/backup-70.conf ~/superset-119.key ~/.ssh/backup_to_70 ~/.ssh/backup_to_70.pub; do
  [ -f "$f" ] && cp -p "$f" "$W/.secrets/host/"
done
{ echo "hostname $(hostname)"; echo "kit_folder $(pwd)"; echo "compose_project $PROJECT"
  echo "compose_profiles $(grep -E '^COMPOSE_PROFILES=' .env | tail -1 | cut -d= -f2-)"
  echo "docker $(docker version --format '{{.Server.Version}}')"; echo "compose $(docker compose version --short)"
  echo "os $(. /etc/os-release && echo "$PRETTY_NAME")"; echo "timezone $(cat /etc/timezone 2>/dev/null || date +%Z)"
  echo "addresses $(hostname -I)"; echo "cpus $(nproc)"; echo "memory_gb $(free -g | awk '/Mem:/ {print $2}')"
} > "$W/host/SYSTEM.txt"

# 6. the secrets, encrypted; checked by decrypting them again before the clear copy is removed
tar -C "$W/.secrets" -czf - . | KIT_PASS="$KIT_PASS" openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt \
  -pass env:KIT_PASS -out "$W/secrets.tar.gz.enc" || fail "chiffrement des secrets"
KIT_PASS="$KIT_PASS" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:KIT_PASS -in "$W/secrets.tar.gz.enc" |
  tar -tzf - > "$W/secrets.list" || fail "relecture des secrets"
rm -rf "$W/.secrets"
sed 's#^\./##' "$W/secrets.list" | grep -v '/$' | grep -v '^\.\{0,1\}$' > "$W/SECRETS-CONTENTS.txt"; rm -f "$W/secrets.list"

# 7. how to rebuild, and what is inside
cp kit-restore/RESTORE.sh kit-restore/README-RESTORE.txt "$W/"; chmod 755 "$W/RESTORE.sh"
{ echo "kit $name"; echo "made $(date -u '+%F %T') UTC on $(hostname)"; echo "format 1"
  cat "$W/host/SYSTEM.txt"; echo; echo "# sha256  file"
  (cd "$W" && find . -type f ! -name MANIFEST.txt ! -name SHA256SUMS | sort | xargs sha256sum)
} > "$W/MANIFEST.txt"
(cd "$W" && find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS)

# 8. one file
tar -C backups -cf - "$name" | $Z > "backups/$name.tar.gz.part"
mv "backups/$name.tar.gz.part" "backups/$name.tar.gz"
sha256sum "backups/$name.tar.gz" | sed 's#backups/##' > "backups/$name.tar.gz.sha256"
nimg=$(wc -l < "$W/images/IMAGES.txt")
rm -rf "$W"
size=$(du -h "backups/$name.tar.gz" | cut -f1)
log "kit backups/$name.tar.gz: $size in $(( $(date +%s) - t0 )) s"
note backup "kit complet $size : $nimg images, $(echo $dbs | wc -w) bases, volumes, config, secrets chiffrés"

# 9. to .70, checked by size; the 14 most recent kept there, the last one here
if [ "${1:-}" != "--local" ]; then
  if put_checked "backups/$name.tar.gz" && put_checked "backups/$name.tar.gz.sha256"; then
    log "$name.tar.gz copied to .70 and checked"
    note backup_70 "kit $size vérifié sur .70 ($HOW)"
    rotate_remote "sharpsight-119-kit-" ".tar.gz" "$KEEP_REMOTE"
    rotate_remote "sharpsight-119-kit-" ".tar.gz.sha256" "$KEEP_REMOTE"
  else
    why=$(cat sftp.why 2>/dev/null || tr -d "'" < sftp.err 2>/dev/null | tail -1 | cut -c1-100)
    note backup_70 "ÉCHEC copie du kit : $why"; rm -f sftp.err sftp.why
    log "FAILED: copy to .70: $why" >&2; exit 1
  fi
  rm -f sftp.err sftp.why
fi
ls -1t backups/sharpsight-119-kit-*.tar.gz | tail -n +$((KEEP_LOCAL + 1)) | while read -r old; do rm -f "$old" "$old.sha256"; done
log "done in $(( $(date +%s) - t0 )) s"
