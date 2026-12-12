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
TARGET="${BACKUP_TARGET:-superset-backup@10.99.177.70}"   # the Windows account on .70 that may write the folder
RDIR="${BACKUP_DIR:-/D:/BACKUPS/Superset}"                 # D:\BACKUPS\Superset as Windows OpenSSH names it
KEY="${BACKUP_KEY:-$HOME/.ssh/backup_to_70}"               # made on .119 for this copy only
note() {  # part, info: what the health page reads (in Superset's database, schema health)
  docker compose exec -T devkit-db sh -c "psql -U \"\$POSTGRES_USER\" -d superset -qc \"insert into health.sync_state (part, at, info) values ('$1', now(), '$2') on conflict (part) do update set at = excluded.at, info = excluded.info\"" || true
}
CONF="${BACKUP_CONF:-$HOME/.config/sharpsight/backup-70.conf}"
HOST70="" PORT70=22 USER70="" PASS70=""
KEEP_LOCAL=3
KEEP_REMOTE=14
DBS="${BACKUP_DBS:-superset devkit roaming}"   # superset = Superset's own database; devkit = « Dev kit store »; roaming

unquote() {  # one pair of surrounding quotes, "…" or '…', is taken off; nothing else is interpreted
  case "$1" in \"*\") v=${1#\"}; printf '%s' "${v%\"}" ;; \'*\') v=${1#\'}; printf '%s' "${v%\'}" ;; *) printf '%s' "$1" ;; esac
}
if [ -f "$CONF" ]; then
  case "$(stat -c %a "$CONF")" in
    600|400) ;;
    *) note backup_70 "ÉCHEC : $CONF lisible par d'autres comptes (chmod 600 attendu)"
       echo "refused: $CONF must be chmod 600" >&2; exit 1 ;;
  esac
  while IFS= read -r line || [ -n "$line" ]; do
    line=$(printf '%s' "$line" | tr -d '\r')
    case "$line" in ''|'#'*) continue ;; esac
    k=$(printf '%s' "${line%%=*}" | tr -d ' '); v=$(unquote "${line#*=}")
    case "$k" in
      BACKUP_70_HOST) HOST70=$v ;; BACKUP_70_PORT) PORT70=$v ;; BACKUP_70_USER) USER70=$v ;;
      BACKUP_70_PASSWORD) PASS70=$v ;; BACKUP_70_DIR) RDIR=$v ;;
    esac
  done < "$CONF"
fi
if [ -n "$PASS70" ]; then
  [ -n "$HOST70" ] && [ -n "$USER70" ] || { note backup_70 "ÉCHEC : $CONF sans BACKUP_70_HOST ou BACKUP_70_USER"; exit 1; }
  TARGET="$USER70@$HOST70"
  PRIV=$(mktemp -d); chmod 700 "$PRIV"; trap 'rm -rf "$PRIV"' EXIT INT TERM
  printf '%s\n' '#!/bin/sh' 'printf "%s\n" "$BACKUP_70_PASSWORD"' > "$PRIV/askpass"; chmod 700 "$PRIV/askpass"
  # sftp -b forces BatchMode, which forbids a password: the commands come on stdin instead. A command that fails
  # there does not stop sftp, so every copy is checked by its size on .70 below (as it always was).
  sftp_b() {  # sftp's own exit status (255: not connected or refused), its output without the echoed commands
    rc=0
    printf '%s\n' "$@" | BACKUP_70_PASSWORD="$PASS70" SSH_ASKPASS="$PRIV/askpass" SSH_ASKPASS_REQUIRE=force \
      sftp -q -P "$PORT70" -o BatchMode=no -o StrictHostKeyChecking=yes -o PubkeyAuthentication=no \
        -o PreferredAuthentications=password,keyboard-interactive -o NumberOfPasswordPrompts=1 \
        -o ConnectTimeout=20 "$TARGET" > "$PRIV/out" 2>sftp.err || rc=$?
    grep -v '^sftp>' "$PRIV/out" || true
    return $rc
  }
  HOW="mot de passe ($USER70)"
else
  sftp_b() { printf '%s\n' "$@" | sftp -q -b - -i "$KEY" -o BatchMode=yes -o ConnectTimeout=20 "$TARGET" 2>sftp.err; }
  HOW="clé"
fi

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
