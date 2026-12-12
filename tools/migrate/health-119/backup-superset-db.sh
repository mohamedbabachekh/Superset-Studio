#!/bin/sh
# Nightly backup of the databases on superset-srv (.119): `superset` (dashboards, charts, datasets, connections, users,
# schema `health` = the journal), `devkit` (« Dev kit store ») and `roaming`. The dump is copied to .70 (D:\BACKUPS\Superset) and checked
# there by size; .70 keeps 14 nights, .119 keeps the last 3 for a quick restore. The health page (SharpSight ▸ Santé de
# la plateforme ▸ Plateforme) shows when each copy last succeeded.
#
# Run from user-set's crontab at 05:00, after the night's Oracle pass:
#   0 5 * * * ~/sharpsight-superset-devkit-20261016/backup-superset-db.sh >> ~/backup-superset-db.log 2>&1
#
# The copy goes over SFTP (OpenSSH Server on .70, port 22). Two ways to sign in:
#   · a user name and password (owner, 2026-12-12) in ~/.config/sharpsight/backup-70.conf, mode 600 — see
#     backup-70.conf.example. The file is READ, never run as shell; the password goes to OpenSSH through a helper
#     (SSH_ASKPASS) made for the run in a private folder and removed after: never on a command line, never logged.
#     .70's host key must already be in ~/.ssh/known_hosts (StrictHostKeyChecking=yes);
#   · without a password there: the key ~/.ssh/backup_to_70 (setup-backup-account-70.ps1 on .70), as before.
#
# Test the copy without a dump:  backup-superset-db.sh --test   (puts a 1 kB file on .70, checks it, removes it)
#
# Restore: docker compose exec -T devkit-db sh -c 'pg_restore -U "$POSTGRES_USER" -d <database> --clean --if-exists' < <database>-db-<date>.dump
set -eu
cd "$(dirname "$0")"
. ./backup-lib.sh
KEEP_LOCAL=3
KEEP_REMOTE=14
DBS="${BACKUP_DBS:-superset devkit roaming}"   # superset = Superset's own database; devkit = « Dev kit store »; roaming

if [ "${1:-}" = "--test" ]; then   # the copy alone: a 1 kB file put, checked by size, removed
  t="sharpsight-test-$(date +%Y%m%d-%H%M%S).txt"; head -c 1024 /dev/zero | tr '\0' 'x' > "/tmp/$t"
  sftp_b "cd $RDIR" "put /tmp/$t $t" >/dev/null || true
  got=$(sftp_b "cd $RDIR" "ls -l $t" | awk -v n="$t" '$NF == n {print $5}')
  sftp_b "cd $RDIR" "rm $t" >/dev/null || true
  rm -f "/tmp/$t"
  if [ "$got" = "1024" ]; then echo "OK: $TARGET:$RDIR writable by $HOW (1024 bytes put, checked, removed)"; rm -f sftp.err; exit 0; fi
  echo "FAILED: $TARGET:$RDIR by $HOW — $(tail -2 sftp.err 2>/dev/null | tr '\n' ' ')" >&2; rm -f sftp.err; exit 1
fi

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
  if [ "$remote" != "$bytes" ]; then
    failed="$failed $name(taille ${remote:-absente} au lieu de $bytes ; $(tr -d "'" < sftp.err 2>/dev/null | tail -1 | cut -c1-80))"; continue
  fi
  echo "$(date '+%F %T') $name copied to .70 and checked ($bytes bytes)"
done
if [ -n "$failed" ]; then
  note backup_70 "ÉCHEC :$failed"
  cat sftp.err >&2 2>/dev/null; rm -f sftp.err
  echo "failed:$failed" >&2
  exit 1
fi
note backup_70 "$(echo $made | wc -w) base(s), $size, vérifiées sur .70 ($HOW)"
for db in $DBS; do
  sftp_b "cd $RDIR" "ls -1 $db-db-*.dump" | grep -o "$db-db-[0-9-]*\.dump" | sort -r | tail -n +$((KEEP_REMOTE + 1)) |
    while read -r old; do sftp_b "cd $RDIR" "rm $old" >/dev/null && echo "removed $old from .70"; done
done
rm -f sftp.err

# 3. the last 3 nights of each database kept on .119
for db in $DBS; do
  ls -1t backups/$db-db-*.dump 2>/dev/null | tail -n +$((KEEP_LOCAL + 1)) | xargs -r rm -f
done
