#!/bin/bash
# Rebuild SharpSight Superset (.119) from a kit made by backup-full.sh — on an empty server with Docker, or as a drill.
#
#   tar -xzf sharpsight-119-kit-<date>.tar.gz && cd sharpsight-119-kit-<date>
#   ./RESTORE.sh                 rebuild for real: ~/<kit folder>, the same compose project, cron and host files
#   ./RESTORE.sh --drill         prove the kit beside a running platform: project ss-restore-drill, no published port,
#                                an internal network (no Oracle, no CEM, no .59), no refresher, no cron, nothing in
#                                ~; checked, then removed (--keep to look at it)
#   Options: --target DIR  --project NAME  --keep  --yes  --kit DIR (an unpacked kit; default: this script's folder)
#   The passphrase of the secrets: KIT_PASSPHRASE in the environment, or asked.
#
# Every step says what it did; the end compares the rebuilt platform with what the kit recorded (dashboards, charts,
# datasets, connections, users, roles, tags, saved queries, cached results, the maps) and exits 1 on any difference.
set -euo pipefail
umask 077
export P="${P:-}"     # the compose files read $P; empty unless set
KIT=$(cd "$(dirname "$0")" && pwd)
DRILL=0 KEEP=0 YES=0 TARGET="" PROJECT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --drill) DRILL=1 ;; --keep) KEEP=1 ;; --yes) YES=1 ;;
    --target) TARGET=$2; shift ;; --project) PROJECT=$2; shift ;; --kit) KIT=$(cd "$2" && pwd); shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
sysv() { awk -v k="$1" '$1 == k {sub(/^[^ ]+ /, ""); print}' "$KIT/host/SYSTEM.txt"; }
OLD_FOLDER=$(sysv kit_folder); DIRNAME=$(cat "$KIT/project/DIRNAME.txt")
if [ $DRILL = 1 ]; then
  PROJECT=${PROJECT:-ss-restore-drill}; TARGET=${TARGET:-${TMPDIR:-/tmp}/ss-restore-drill/$DIRNAME}
else
  PROJECT=${PROJECT:-$(sysv compose_project)}; TARGET=${TARGET:-$HOME/$DIRNAME}
fi
DC="docker compose -p $PROJECT"
PASS=0 FAIL=0
step() { echo; echo "== $*"; }
check() {  # label got want
  if [ "$2" = "$3" ]; then PASS=$((PASS+1)); echo "  ok    $1: $2"; else FAIL=$((FAIL+1)); echo "  FAIL  $1: $2 (kit: $3)"; fi
}
die() { echo "STOPPED: $*" >&2; exit 1; }
Z="gzip"; command -v pigz >/dev/null && Z="pigz"

step "0. checks"
command -v docker >/dev/null || die "Docker is not installed"
cv=$(docker compose version --short 2>/dev/null) || die "docker compose (v2) is not installed"
[ "$(printf '%s\n2.24.0\n' "$cv" | sort -V | head -1)" = "2.24.0" ] || die "docker compose $cv: 2.24 or later needed (!reset in the compose files)"
(cd "$KIT" && sha256sum --quiet -c SHA256SUMS) || die "the kit is damaged (SHA256SUMS)"
echo "  kit $(awk '$1 == "kit" {print $2}' "$KIT/MANIFEST.txt"), made $(awk '$1 == "made" {print $2, $3, $4}' "$KIT/MANIFEST.txt"), checksums ok"
echo "  → project $PROJECT in $TARGET$([ $DRILL = 1 ] && echo ' (DRILL: isolated, removed at the end)')"
# the compose files run the containers in a systemd slice of the host (cgroup_parent), which no kit can create
for sl in "$KIT"/host/*.slice; do
  [ -f "$sl" ] || continue
  if ! systemctl cat "$(basename "$sl")" >/dev/null 2>&1; then
    die "this server has no $(basename "$sl") (the containers run in it). As root:
      sudo cp $sl /etc/systemd/system/ && sudo systemctl daemon-reload
    (it caps the platform at 80 % of .119: CPUQuota=4480%, MemoryMax=402G — lower them for a smaller server), then run RESTORE.sh again"
  fi
done
if docker volume inspect "${PROJECT}_devkit-db" >/dev/null 2>&1; then
  die "a platform named $PROJECT already exists here (volume ${PROJECT}_devkit-db): refusing to overwrite it"
fi
[ -e "$TARGET" ] && die "$TARGET already exists"
if [ $YES = 0 ] && [ $DRILL = 0 ]; then
  read -r -p "  Rebuild $PROJECT in $TARGET, install its cron jobs and host files? [y/N] " a; [ "$a" = y ] || exit 1
fi

step "1. secrets"
if [ -z "${KIT_PASSPHRASE:-}" ]; then read -r -s -p "  passphrase of the secrets: " KIT_PASSPHRASE; echo; fi
SEC=$(mktemp -d); chmod 700 "$SEC"
cleanup() {
  rc=$?
  rm -rf "$SEC"
  # a drill that stops half-way removes what it made too (unless --keep): never a stray copy beside the platform
  if [ $DRILL = 1 ] && [ $KEEP = 0 ] && [ $rc != 0 ] && [ -d "$TARGET" ]; then
    (cd "$TARGET" && $DC down -v --remove-orphans >/dev/null 2>&1) || true
    for v in $(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT"); do docker volume rm "$v" >/dev/null 2>&1 || true; done
    rm -rf "$TARGET"; rmdir "$(dirname "$TARGET")" 2>/dev/null || true
    echo "  drill stopped: what it made is removed"
  fi
}
trap cleanup EXIT
KIT_PASSPHRASE="$KIT_PASSPHRASE" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:KIT_PASSPHRASE \
  -in "$KIT/secrets.tar.gz.enc" | tar -xzf - -C "$SEC" || die "wrong passphrase, or secrets damaged"
echo "  $(find "$SEC" -type f | wc -l) secret files (.env, cem.env, roles, certificates, keys, backup-70.conf)"

step "2. images"
while read -r img id <&3; do
  f="$KIT/images/$(echo "$img" | tr '/:' '__').tar.gz"
  if [ "$(docker image inspect -f '{{.Id}}' "$img" 2>/dev/null)" = "$id" ]; then echo "  $img already here"; continue; fi
  $Z -dc "$f" | docker load -q
  check "image $img" "$(docker image inspect -f '{{.Id}}' "$img")" "$id"
done 3< "$KIT/images/IMAGES.txt"

step "3. the kit's folder"
mkdir -p "$TARGET"
# -p: the modes of the archive, not this script's umask 077 (a drill found initdb/*.sql at 600: postgres could not
# read it and the database restarted in a loop)
tar -xpzf "$KIT/project/project.tar.gz" -C "$TARGET"
cp -a "$SEC/project/." "$TARGET/"          # with the dot files: .env first of all (a drill found it missing)
[ -s "$TARGET/.env" ] || die "the secrets hold no .env"
chmod 600 "$TARGET"/.env* "$TARGET"/cem.env* 2>/dev/null || true
mkdir -p "$TARGET/backups"
cd "$TARGET"
if [ $DRILL = 1 ]; then
  cat > docker-compose.drill.yml <<'EOF'
# RESTORE.sh --drill: nothing leaves this network, nothing is published, so a drill beside a running platform
# reaches neither its sources nor its readers.
networks:
  default:
    internal: true
services:
  superset-devkit:
    ports: !reset []
  devkit-proxy:
    ports: !reset []
EOF
  export COMPOSE_FILE=docker-compose.yaml:docker-compose.override.yml:docker-compose.drill.yml
fi
echo "  $(find . -type f | wc -l) files in $TARGET"

step "4. volumes"
for f in "$KIT"/volumes/*.tar.gz "$SEC"/volumes/*.tar.gz; do
  [ -f "$f" ] || continue
  short=$(basename "$f" .tar.gz); vol="${PROJECT}_$short"
  docker volume create --label "com.docker.compose.project=$PROJECT" --label "com.docker.compose.volume=$short" "$vol" >/dev/null
  docker run --rm -i --network none -v "$vol":/v redis:7-alpine tar -C /v -xzf - < "$f"
  echo "  $vol: $(docker run --rm --network none -v "$vol":/v:ro redis:7-alpine du -sh /v | cut -f1)"
done

step "5. databases"
$DC up -d --no-build devkit-db >/dev/null
for i in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$($DC ps -q devkit-db)")" = healthy ] && break; sleep 5
done
psql_() { $DC exec -T devkit-db sh -c "psql -U \"\$POSTGRES_USER\" $*"; }
# the server's own settings first (ALTER SYSTEM of .119: max_connections 600, shared_buffers 16GB…): with
# PostgreSQL's defaults (100 connections) the three Superset services were refused and restarted in a loop
if [ -f "$KIT/db/server/postgresql.auto.conf" ]; then
  $DC cp "$KIT/db/server/postgresql.auto.conf" devkit-db:/tmp/postgresql.auto.conf >/dev/null
  $DC exec -T -u 0 devkit-db sh -c 'install -o postgres -g postgres -m 600 /tmp/postgresql.auto.conf "$PGDATA/postgresql.auto.conf" && rm /tmp/postgresql.auto.conf' </dev/null
  $DC restart devkit-db >/dev/null 2>&1
  for i in $(seq 1 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$($DC ps -q devkit-db)")" = healthy ] && break; sleep 5
  done
  want=$(grep -E '^max_connections' "$KIT/db/server/postgresql.auto.conf" | tr -dc '0-9')
  [ -n "$want" ] && check "server settings (max_connections)" "$(psql_ "-d postgres -Atc 'show max_connections'" </dev/null)" "$want"
fi
psql_ "-d postgres -q" < "$SEC/db-globals.sql" 2>&1 | grep -vE "already exists|^$" || true
echo "  roles: $(psql_ "-d postgres -Atc \"select count(*) from pg_roles where rolname !~ '^pg_'\"")"
# fd 3, not stdin: docker compose exec reads stdin, and swallowed the rest of the list (a drill restored only the
# first database)
while read -r db owner <&3; do
  $DC cp "$KIT/db/$db.dump" "devkit-db:/tmp/$db.dump" >/dev/null
  psql_ "-d template1 -qc 'drop database if exists \"$db\" with (force)'"
  psql_ "-d template1 -qc 'create database \"$db\" owner \"$owner\"'"
  rc=0
  $DC exec -T devkit-db sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $db -j 8 /tmp/$db.dump" 2> "$SEC/restore-$db.err" || rc=$?
  check "database $db restored (pg_restore exit)" "$rc" 0
  [ $rc = 0 ] || tail -5 "$SEC/restore-$db.err" | sed 's/^/        /'
  $DC exec -T devkit-db rm -f "/tmp/$db.dump"
done 3< "$KIT/db/DATABASES.txt"

step "6. the platform"
services=$($DC config --services)
[ $DRILL = 1 ] && services=$(echo "$services" | grep -vE '^(devkit-refresh|devkit-discover)$')
$DC up -d --no-build $services >/dev/null 2>&1 || $DC up -d --no-build $services
for i in $(seq 1 120); do
  waiting=0
  for c in $($DC ps -q); do
    h=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c")
    [ "$h" = healthy ] || [ "$h" = none ] || waiting=1
  done
  [ $waiting = 0 ] && break; sleep 5
done
for c in $($DC ps -aq); do
  n=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$c")
  st=$(docker inspect -f '{{.State.Status}}' "$c"); code=$(docker inspect -f '{{.State.ExitCode}}' "$c")
  h=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c")
  case "$n" in
    devkit-init|devkit-cem-sync|devkit-cert) check "$n (one-shot)" "$st $code" "exited 0" ;;
    *) if [ "$h" = none ]; then check "$n" "$st" running; else check "$n" "$st $h" "running healthy"; fi ;;
  esac
done

step "7. host"
if [ $DRILL = 1 ]; then
  echo "  drill: no cron, nothing written in ~"
else
  if crontab -l >/dev/null 2>&1; then crontab -l > "$HOME/crontab.before-restore-$(date +%Y%m%d-%H%M)"; fi
  sed "s#$OLD_FOLDER#$TARGET#g; s#~/$(basename "$OLD_FOLDER")#$TARGET#g" "$KIT/host/crontab.txt" | crontab -
  echo "  cron: $(crontab -l | grep -cvE '^(#|$)') job(s)"
  for f in mapcheck.py maps-baseline-20261210.txt superset-119.crt; do [ -f "$KIT/host/$f" ] && cp -p "$KIT/host/$f" "$HOME/"; done
  mkdir -p "$HOME/.ssh" "$HOME/.config/sharpsight"; chmod 700 "$HOME/.ssh" "$HOME/.config/sharpsight"
  [ -f "$KIT/host/known_hosts" ] && { touch "$HOME/.ssh/known_hosts"; grep -vxFf "$HOME/.ssh/known_hosts" "$KIT/host/known_hosts" >> "$HOME/.ssh/known_hosts" || true; }
  [ -f "$SEC/host/backup-70.conf" ] && install -m 600 "$SEC/host/backup-70.conf" "$HOME/.config/sharpsight/backup-70.conf"
  [ -f "$SEC/host/superset-119.key" ] && install -m 600 "$SEC/host/superset-119.key" "$HOME/superset-119.key"
  for k in backup_to_70 backup_to_70.pub; do [ -f "$SEC/host/$k" ] && install -m 600 "$SEC/host/$k" "$HOME/.ssh/$k"; done
  if [ -f "$KIT/host/daemon.json" ] && ! cmp -s "$KIT/host/daemon.json" /etc/docker/daemon.json 2>/dev/null; then
    echo "  NOTE: /etc/docker/daemon.json differs from .119's (host/daemon.json: data-root, log rotation); sudo to apply"
  fi
fi

step "8. is anything missing?"
table_of() {
  case "$1" in dashboards) echo dashboards ;; charts) echo slices ;; datasets) echo tables ;; connections) echo dbs ;;
    users) echo ab_user ;; roles) echo ab_role ;; tags) echo tag ;; tagged) echo tagged_object ;; saved_queries) echo saved_query ;; esac
}
while read -r what n <&3; do
  got=$(psql_ "-d superset -Atc 'select count(*) from $(table_of "$what")'")
  check "$what" "$got" "$n"
done 3< "$KIT/db/COUNTS.txt"
want=$(cat "$KIT/volumes/REDIS_KEYS.txt"); got=$($DC exec -T devkit-redis sh -c 'if command -v rcli >/dev/null; then exec rcli DBSIZE; else exec redis-cli DBSIZE; fi' </dev/null | tr -d '\r')   # rcli since 2026-12-12; older kits: redis-cli
check "cached results (Redis keys, ≥ 98 % of the kit's)" "$([ "$got" -ge $((want * 98 / 100)) ] && echo yes || echo "$got of $want")" yes
hc=$($DC exec -T superset-devkit python -c "import urllib.request as u; print(u.urlopen('http://localhost:8088/health').read().decode())" 2>&1 </dev/null) || true
check "Superset answers" "$(echo "$hc" | tail -1 | cut -c1-160)" OK
if [ -f "$KIT/host/mapcheck.py" ]; then
  docker cp "$KIT/host/mapcheck.py" "$($DC ps -q superset-devkit):/tmp/mapcheck.py"
  mc=$($DC exec -T superset-devkit python /tmp/mapcheck.py 2>&1 </dev/null || true)
  echo "$mc" | grep -q "SANTE maps" || echo "$mc" | tail -3 | sed 's/^/        /'
  check "maps (Santé check)" "$(echo "$mc" | grep -o 'SANTE maps: [a-z]*')" "SANTE maps: good"
  check "maps on a localhost tile server" "$(echo "$mc" | sed -n 's/.*localhost tile server: //p')" "none"
  echo "  $(echo "$mc" | grep 'in cache')"
fi

step "result: $PASS ok, $FAIL FAILED"
if [ $DRILL = 1 ] && [ $KEEP = 0 ]; then
  $DC down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$TARGET"; rmdir "$(dirname "$TARGET")" 2>/dev/null || true
  echo "  drill removed (containers, volumes, $TARGET); the images stay (shared with the running platform)"
elif [ $DRILL = 0 ]; then
  cat <<EOF
  Next, if this server's address is not $(sysv addresses | awk '{print $1}'):
    · the TLS certificate names the old address: remove the volume's certificate and restart devkit-cert, or install
      yours (README-RESTORE.txt); browsers will ask once;
    · the SharpSight platform (.59) calls Superset at the old address: change it there;
    · Oracle (10.99.177.70:1523) and the CEM may only let the old address in: ask their administrators;
    · then open SharpSight ▸ Santé de la plateforme: every check should be green after the 07:00 run.
EOF
fi
[ $FAIL = 0 ]
