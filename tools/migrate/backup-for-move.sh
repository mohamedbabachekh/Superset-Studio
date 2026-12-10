#!/usr/bin/env bash
# Take EVERYTHING of a running dev kit, to move it to another machine — accounts, roles, dashboards, charts,
# datasets, connections, the marts, the uploads, the CEM settings, the images and the kit's folder.
#
#   cd ~/sharpsight-superset-devkit-<version>      # the kit's own folder: where its .env is
#   bash backup-for-move.sh                         # → ~/devkit-migration-<date>/ (+ SHA256SUMS)
#
# Run it on the OLD machine, with the kit running. It reads first (an inventory), then asks before it stops
# anything. Nothing is deleted, nothing on the old machine is changed but the kit being stopped: starting it
# again (bash install.sh) is the way back.
#
# The kit is LEFT STOPPED at the end, on purpose: whatever someone saved in it after the backup would not reach
# the new machine. Start it again only if the move is called off.
#
# THE .env TRAVELS WITH IT, UNCHANGED. Superset encrypts the passwords of its connections with
# DEVKIT_SECRET_KEY: the new machine must start with the same key, or every connection is unreadable.
set -euo pipefail

P=sharpsight-superset-devkit
die() { echo "stopped: $*" >&2; exit 1; }
[ -f .env ] && [ -f docker-compose.yaml ] || die "run it from the kit's folder (where .env and docker-compose.yaml are)"
KIT="$(pwd)"
OUT="$HOME/devkit-migration-$(date +%Y%m%d-%H%M)"
by_label() { docker ps -a -q --filter "label=com.docker.compose.project=$P" "$@"; }

DB="$(docker ps -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.service=devkit-db")"
[ -n "$DB" ] || die "the kit's database is not running: start the kit (bash install.sh), then run this again"
mkdir -p "$OUT"
echo "backup folder: $OUT"

# ── 1 · inventory: what must be there on the other side ───────────────────────────────────────────────────────
psql() { docker exec "$DB" psql -U devkit -d "$1" -Atc "$2"; }
{
  echo "taken_at=$(date -u +%FT%TZ) host=$(hostname) kit=$KIT"
  echo "databases: $(psql postgres "select string_agg(datname, ' ' order by datname) from pg_database where not datistemplate")"
  for row in "users:ab_user" "roles:ab_role" "dashboards:dashboards" "charts:slices" "datasets:tables" \
             "connections:dbs" "saved_queries:saved_query" "row_level_rules:row_level_security_filters"; do
    echo "${row%%:*}: $(psql superset "select count(*) from ${row#*:}" 2>/dev/null || echo '-')"
  done
  echo "connection names: $(psql superset "select string_agg(database_name, ' | ' order by id) from dbs")"
  echo "user names: $(psql superset "select string_agg(username, ' ' order by id) from ab_user")"
} | tee "$OUT/inventory.txt"

CONTAINERS="$(by_label)"
VOLUMES="$(docker volume ls -q --filter "label=com.docker.compose.project=$P")"
IMAGES="$(docker inspect -f '{{.Config.Image}}' $CONTAINERS | sort -u)"
echo "containers: $(docker inspect -f '{{.Name}}' $CONTAINERS | tr -d / | tr '\n' ' ')"
echo "volumes:    $(echo $VOLUMES)"
echo "images:     $(echo $IMAGES)"
printf '%s\n' $VOLUMES > "$OUT/volumes.txt"
printf '%s\n' $IMAGES > "$OUT/images.txt"
echo "disk free where the backup goes: $(df -h "$OUT" | awk 'NR==2 {print $4}')"

echo
read -r -p "Superset is stopped now and stays stopped (start it again with bash install.sh). Type yes to go on: " ok
[ "$ok" = yes ] || die "nothing was stopped"

# ── 2 · the databases, as SQL: every database and every role of the kit's PostgreSQL ──────────────────────────
for c in $CONTAINERS; do [ "$c" = "$DB" ] || docker stop "$c" >/dev/null 2>&1 || true; done
echo "dumping every database (pg_dumpall) …"
docker exec "$DB" pg_dumpall -U devkit | gzip > "$OUT/pg_dumpall.sql.gz"
gzip -t "$OUT/pg_dumpall.sql.gz"
DB_IMAGE="$(docker inspect -f '{{.Config.Image}}' "$DB")"
docker stop "$DB" >/dev/null

# ── 3 · the volumes, file for file (the database's too: a second way back if the SQL does not restore) ──────
for v in $VOLUMES; do
  echo "volume $v …"
  docker run --rm -v "$v:/v:ro" -v "$OUT:/out" --entrypoint tar "$DB_IMAGE" -czf "/out/volume-$v.tgz" -C /v .
done

# ── 4 · the images: the new machine needs no internet and no build ────────────────────────────────────────────
echo "saving the images (the biggest part: a few minutes) …"
docker save $IMAGES | gzip > "$OUT/images.tar.gz"

# ── 5 · the kit's folder: .env, cem.env, driver-jars, krb5, exports, and the version that runs today ─────────
echo "the kit's folder …"
tar -czpf "$OUT/kit-folder.tgz" -C "$(dirname "$KIT")" "$(basename "$KIT")"

( cd "$OUT" && sha256sum -- * > SHA256SUMS )
echo
echo "done — $(du -sh "$OUT" | cut -f1) in $OUT"
ls -lh "$OUT"
echo
echo "The kit is stopped. Carry the whole folder to the new machine, into the home of the user who runs docker."
echo "SECRETS ARE INSIDE (.env, cem.env, the connections): keep the copy private, and delete it once moved."
