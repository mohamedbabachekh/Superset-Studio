#!/usr/bin/env bash
# Move ALL THE DATA of a dev kit into another kit that already runs, same version, same .env: every database
# (accounts, roles, dashboards, charts, datasets, connections, the marts), Superset's home (the uploads) and
# the exports. The images and the kit's folder do not travel — the other side already has them
# (backup-for-move.sh is for a machine that has nothing yet).
#
#   on the OLD machine, in the kit's folder:   bash devkit-data.sh dump            → ~/devkit-data-<date>/
#   carry that folder to the new machine (scp -r), then, in the kit's folder there:
#                                              bash devkit-data.sh restore ~/devkit-data-<date>
#
# dump     stops Superset and the refresh while it reads, so nobody saves something it misses, and LEAVES THEM
#          STOPPED: from then on people work on the new machine. --keep-running starts them again (a rehearsal).
# restore  first writes the new machine's own data to ~/devkit-before-restore-<date>/, in the same format, then
#          replaces only the databases the dump carries. The way back: bash devkit-data.sh restore <that folder>.
#
# Both sides must have the same DEVKIT_SECRET_KEY in .env: it decrypts every connection's password.
# The folder holds the connections and the accounts: keep it private, delete it once restored.
set -euo pipefail

P=sharpsight-superset-devkit
die() { echo "stopped: $*" >&2; exit 1; }
[ -f .env ] && [ -f docker-compose.yaml ] || die "run it from the kit's folder (where .env and docker-compose.yaml are)"

by_label() { docker ps -q --filter "label=com.docker.compose.project=$P" "$@"; }
service()  { docker ps -a -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=$1"; }
volume()   { docker volume ls -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.volume=$1"; }

DB="$(by_label --filter "label=com.docker.compose.service=devkit-db")"
[ -n "$DB" ] || die "the kit's database is not running: start the kit, then run this again"
DB_IMAGE="$(docker inspect -f '{{.Config.Image}}' "$DB")"
psql() { docker exec "$DB" psql -U devkit -d "$1" -Atc "$2"; }
databases() { psql postgres "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1"; }
fingerprint() { grep -E '^DEVKIT_SECRET_KEY=' .env | sha256sum | cut -c1-16; }

# what must be the same on both sides; the first line says where and when, and is left out of comparisons
inventory() {
  echo "taken_at=$(date -u +%FT%TZ) host=$(hostname) kit=$(pwd)"
  echo "databases: $(databases | tr '\n' ' ')"
  for row in "users:ab_user" "roles:ab_role" "dashboards:dashboards" "charts:slices" "datasets:tables" \
             "connections:dbs" "saved_queries:saved_query" "row_level_rules:row_level_security_filters" "tags:tag"; do
    echo "${row%%:*}: $(psql superset "select count(*) from ${row#*:}" 2>/dev/null || echo '-')"
  done
  psql superset "select 'connection: ' || database_name || ' → ' || coalesce(substring(sqlalchemy_uri from '@([^/:?]+)'),
                 substring(sqlalchemy_uri from '://([^/:?@]+)'), '-') from dbs order by database_name"
}

# the other services of the kit, running now: stopped while the data is read or replaced, started again after
others() { by_label | grep -v "^${DB:0:12}" || true; }

# one data folder: what dump writes and what restore reads (its rollback copy too). The services must be stopped.
write_data() {
  local out="$1" d
  mkdir -p "$out"
  inventory > "$out/inventory.txt"
  fingerprint > "$out/secret-key.fingerprint"
  docker exec "$DB" pg_dumpall -U devkit --globals-only > "$out/globals.sql"
  for d in $(databases); do
    echo "  database $d …"
    docker exec "$DB" pg_dump -U devkit -Fc -d "$d" > "$out/db-$d.dump"
    docker exec -i "$DB" pg_restore -l < "$out/db-$d.dump" > /dev/null    # readable back, or stop here
  done
  echo "  Superset's home (the uploads) …"
  docker run --rm -v "$(volume devkit-home):/v:ro" -v "$out:/out" --entrypoint tar "$DB_IMAGE" -czf /out/home.tgz -C /v .
  if [ -d exports ]; then tar -czf "$out/exports.tgz" exports; fi
  # the kit's settings (.env, cem.env, compose files and overrides, superset_config.py …): kept, NOT applied by
  # restore — the other machine has its own .env (TLS, sizes); compare with: tar -xzOf kit-config.tgz ./.env
  echo "  the kit's settings …"
  tar -czf "$out/kit-config.tgz" --exclude=./exports --exclude='./devkit-data-*' --exclude='./*.dump' \
      --exclude='./*.tar' --exclude='./*.tar.gz' --exclude=./dist .
  # which image each service runs, by id: restore says when the other machine's differ
  docker ps -a --filter "label=com.docker.compose.project=$P" --format '{{.Label "com.docker.compose.service"}} {{.Image}}' \
    | sort -u | while read -r svc img; do echo "$svc $img $(docker image inspect -f '{{.Id}}' "$img" 2>/dev/null | cut -c8-19)"; done \
    > "$out/images.txt"
  ( cd "$out" && sha256sum -- * > SHA256SUMS )
}

wait_healthy() {
  local s i
  s="$(service superset-devkit)"
  for i in $(seq 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$s" 2>/dev/null)" = healthy ] && { echo "Superset is up."; return; }
    sleep 5
  done
  echo "Superset is not healthy after 5 minutes: docker compose -p $P logs --tail 80 superset-devkit"
}

case "${1:-}" in
dump)
  OUT="$HOME/devkit-data-$(date +%Y%m%d-%H%M)"
  inventory
  echo
  read -r -p "Superset and the refresh stop now$([ "${2:-}" = --keep-running ] && echo ' and start again after' || echo ' and STAY STOPPED'). Type yes to go on: " ok
  [ "$ok" = yes ] || die "nothing was stopped"
  RUNNING="$(others)"
  [ -z "$RUNNING" ] || docker stop $RUNNING > /dev/null
  echo "writing $OUT …"
  write_data "$OUT"
  if [ "${2:-}" = --keep-running ] && [ -n "$RUNNING" ]; then docker start $RUNNING > /dev/null; wait_healthy; fi
  echo
  echo "done — $(du -sh "$OUT" | cut -f1) in $OUT"
  ls -lh "$OUT"
  [ "${2:-}" = --keep-running ] || echo "Superset is stopped here. Whatever is saved here from now on would not reach the new machine."
  echo "Next: scp -r $OUT user@new-machine:~/   then on it: bash devkit-data.sh restore ~/$(basename "$OUT")"
  ;;

restore)
  IN="${2:?usage: bash devkit-data.sh restore <folder written by dump>}"
  IN="$(cd "$IN" && pwd)"
  [ -f "$IN/SHA256SUMS" ] && [ -f "$IN/globals.sql" ] || die "$IN is not a folder written by devkit-data.sh dump"
  ( cd "$IN" && sha256sum -c --quiet SHA256SUMS ) || die "the files in $IN do not match their checksums: copy them again"
  [ "$(cat "$IN/secret-key.fingerprint")" = "$(fingerprint)" ] \
    || die "DEVKIT_SECRET_KEY differs from the dump's: every connection's password would be unreadable. Use the old .env's key here."
  DUMPED="$(ls "$IN"/db-*.dump | sed 's#.*/db-##; s#\.dump$##' | tr '\n' ' ')"
  echo "from:    $(head -1 "$IN/inventory.txt")"
  sed 1d "$IN/inventory.txt" | grep -v '^connection: '
  echo
  echo "These databases are REPLACED on this machine: $DUMPED"
  echo "Superset's home (uploads) is replaced; exports are added to. Nothing else changes."
  read -r -p "Superset stops for the restore and starts again after. Type yes to go on: " ok
  [ "$ok" = yes ] || die "nothing was changed"

  RUNNING="$(others)"
  [ -z "$RUNNING" ] || docker stop $RUNNING > /dev/null
  SAFE="$HOME/devkit-before-restore-$(date +%Y%m%d-%H%M)"
  echo "this machine's data first, for the way back: $SAFE …"
  write_data "$SAFE"
  trap 'echo; echo "THE RESTORE STOPPED HALF-WAY. Put this machine back as it was: bash devkit-data.sh restore $SAFE" >&2' ERR

  echo "roles …"
  docker exec -i "$DB" psql -U devkit -d postgres -q < "$IN/globals.sql" 2>&1 | grep -v 'already exists' || true
  for d in $DUMPED; do
    echo "database $d …"
    psql postgres "drop database if exists \"$d\" with (force)" > /dev/null
    docker exec -i "$DB" pg_restore -U devkit -d postgres --create --exit-on-error < "$IN/db-$d.dump"
  done
  echo "Superset's home …"
  docker run --rm -v "$(volume devkit-home):/v" -v "$IN:/in:ro" --entrypoint sh "$DB_IMAGE" \
    -c 'find /v -mindepth 1 -delete && tar -xzf /in/home.tgz -C /v'
  if [ -f "$IN/exports.tgz" ]; then tar -xzf "$IN/exports.tgz"; fi
  trap - ERR

  # the cache still holds the replaced charts' results: empty it before Superset serves anything
  REDIS="$(service devkit-redis)"
  [ -z "$REDIS" ] || { docker start "$REDIS" > /dev/null; docker exec "$REDIS" redis-cli FLUSHALL > /dev/null; }
  [ -z "$RUNNING" ] || docker start $RUNNING > /dev/null
  wait_healthy

  echo
  inventory > "$SAFE/inventory-after.txt"
  if diff <(sed 1d "$IN/inventory.txt") <(sed 1d "$SAFE/inventory-after.txt") > /dev/null; then
    echo "Every count matches the dump: $(sed -n 's/^dashboards: /dashboards /p; s/^charts: /charts /p; s/^users: /users /p' "$SAFE/inventory-after.txt" | tr '\n' ' ')"
  else
    echo "DIFFERENCES between the dump and this machine now (< dump, > here):"
    diff <(sed 1d "$IN/inventory.txt") <(sed 1d "$SAFE/inventory-after.txt") || true
  fi
  CHANGED="$(comm -23 <(grep '^connection: ' "$SAFE/inventory.txt" | sort) <(grep '^connection: ' "$SAFE/inventory-after.txt" | sort))"
  if [ -n "$CHANGED" ]; then
    echo
    echo "These connections pointed elsewhere on this machine before the restore; they now carry the old machine's host."
    echo "Check each in Superset (Settings › Database Connections) and set this machine's host again if needed:"
    echo "$CHANGED"
  fi
  if [ -f "$IN/images.txt" ]; then
    DIFF_IMG="$(join <(sort "$IN/images.txt") <(sort "$SAFE/images.txt") | awk '$3 != $5 {print "  " $1 ": dump " $2 " " $3 ", here " $4 " " $5}')"
    if [ -n "$DIFF_IMG" ]; then
      echo
      echo "These services run a DIFFERENT image here than on the old machine (same tag, other build, or other tag):"
      echo "$DIFF_IMG"
    fi
  fi
  echo
  echo "The old machine's settings are kept in $IN/kit-config.tgz (not applied)."
  echo "The way back: bash devkit-data.sh restore $SAFE"
  ;;

*)
  sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
  ;;
esac
