#!/bin/sh
# Nightly backup of the databases on superset-srv (.119): `superset` (dashboards, charts, datasets, connections, users,
# schema `health` = the journal), `devkit` (« Dev kit store ») and `roaming`. The dump is copied to .70 (D:\BACKUPS\Superset) and checked
# there by size; .70 keeps 14 nights, .119 keeps the last 3 for a quick restore. The health page (SharpSight ▸ Santé de
# la plateforme ▸ Plateforme) shows when each copy last succeeded.
#
# Run from user-set's crontab at 05:00, after the night's Oracle pass:
#   0 5 * * * ~/sharpsight-superset-devkit-20261016/backup-superset-db.sh >> ~/backup-superset-db.log 2>&1
#
# The copy goes over SFTP (OpenSSH Server on .70) with the key ~/.ssh/backup_to_70, whose public half is in the
# key file sshd reads for the account superset-backup on .70 (setup-backup-account-70.ps1 sets up .70). Neither
# smbclient nor a password is needed on .119.
#
# Restore: docker compose exec -T devkit-db sh -c 'pg_restore -U "$POSTGRES_USER" -d <database> --clean --if-exists' < <database>-db-<date>.dump
set -eu
cd "$(dirname "$0")"
TARGET="${BACKUP_TARGET:-superset-backup@10.99.177.70}"   # the Windows account on .70 that may write the folder
RDIR="${BACKUP_DIR:-/D:/BACKUPS/Superset}"                 # D:\BACKUPS\Superset as Windows OpenSSH names it
KEY="${BACKUP_KEY:-$HOME/.ssh/backup_to_70}"               # made on .119 for this copy only
KEEP_LOCAL=3
KEEP_REMOTE=14
DBS="${BACKUP_DBS:-superset devkit roaming}"   # superset = Superset's own database; devkit = « Dev kit store »; roaming

note() {  # part, info: what the health page reads (in Superset's database, schema health)
  docker compose exec -T devkit-db sh -c "psql -U \"\$POSTGRES_USER\" -d superset -qc \"insert into health.sync_state (part, at, info) values ('$1', now(), '$2') on conflict (part) do update set at = excluded.at, info = excluded.info\"" || true
}
sftp_b() { printf '%s\n' "$@" | sftp -q -b - -i "$KEY" -o BatchMode=yes -o ConnectTimeout=20 "$TARGET" 2>sftp.err; }

mkdir -p backups
stamp=$(date +%Y%m%d-%H%M)
made="" total=0 failed=""

# 1. one dump per database, with the database's own credentials read inside its container
for db in $DBS; do
  name="$db-db-$stamp.dump"
  out="backups/$name"
  if ! docker compose exec -T devkit-db sh -c "pg_dump -Fc -U \"\$POSTGRES_USER\" -d $db" > "$out.part"; then
    rm -f "$out.part"; failed="$failed $db(dump)"; continue
  fi
  mv "$out.part" "$out"
  made="$made $name"
  total=$((total + $(stat -c %s "$out")))
  echo "$(date '+%F %T') dump $out $(du -h "$out" | cut -f1)"
done
size=$(numfmt --to=iec "$total" 2>/dev/null || echo "$total B")
note backup "$(echo $made | wc -w) base(s), $size${failed:+, ÉCHEC :$failed}"

# 2. each dump copied to .70 over SFTP, checked by size; the 14 most recent of each database kept there
for name in $made; do
  out="backups/$name"; bytes=$(stat -c %s "$out")
  if ! sftp_b "cd $RDIR" "put $out $name.part" "rename $name.part $name" >/dev/null; then
    failed="$failed $name(copie : $(tr -d "'" < sftp.err | tail -1 | cut -c1-100))"; continue
  fi
  remote=$(sftp_b "cd $RDIR" "ls -l $name" | awk -v n="$name" '$NF == n {print $5}')
  if [ "$remote" != "$bytes" ]; then failed="$failed $name(taille $remote au lieu de $bytes)"; continue; fi
  echo "$(date '+%F %T') $name copied to .70 and checked ($bytes bytes)"
done
if [ -n "$failed" ]; then
  note backup_70 "ÉCHEC :$failed"
  cat sftp.err >&2 2>/dev/null; rm -f sftp.err
  echo "failed:$failed" >&2
  exit 1
fi
note backup_70 "$(echo $made | wc -w) base(s), $size, vérifiées sur .70"
for db in $DBS; do
  sftp_b "cd $RDIR" "ls -1 $db-db-*.dump" | grep -o "$db-db-[0-9-]*\.dump" | sort -r | tail -n +$((KEEP_REMOTE + 1)) |
    while read -r old; do sftp_b "cd $RDIR" "rm $old" >/dev/null && echo "removed $old from .70"; done
done
rm -f sftp.err

# 3. the last 3 nights of each database kept on .119
for db in $DBS; do
  ls -1t backups/$db-db-*.dump 2>/dev/null | tail -n +$((KEEP_LOCAL + 1)) | xargs -r rm -f
done
