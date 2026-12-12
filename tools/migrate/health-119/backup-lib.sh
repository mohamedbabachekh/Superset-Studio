# SharpSight backups on .119: the settings (~/.config/sharpsight/backup-70.conf) and the SFTP copy to .70, shared by
# backup-superset-db.sh (the database dumps) and backup-full.sh (the full rebuild kit). Sourced, never run; the caller
# has cd'ed into the kit's folder (note() runs docker compose there).
#
# Gives: note PART INFO (a line on SharpSight ▸ Santé), sftp_b CMD… (one SFTP session), put_checked FILE (copied
# under .part, renamed, checked by size on .70), rotate_remote PREFIX SUFFIX KEEP, and $HOW, $TARGET, $RDIR, $KIT_PASS.
TARGET="${BACKUP_TARGET:-superset-backup@10.99.177.70}"   # the Windows account on .70 that may write the folder
RDIR="${BACKUP_DIR:-/D:/BACKUPS/Superset}"                 # D:\BACKUPS\Superset as Windows OpenSSH names it
KEY="${BACKUP_KEY:-$HOME/.ssh/backup_to_70}"               # made on .119 for this copy only
note() {  # part, info: what the health page reads (in Superset's database, schema health)
  docker compose exec -T devkit-db sh -c "psql -U \"\$POSTGRES_USER\" -d superset -qc \"insert into health.sync_state (part, at, info) values ('$1', now(), '$2') on conflict (part) do update set at = excluded.at, info = excluded.info\"" || true
}
CONF="${BACKUP_CONF:-$HOME/.config/sharpsight/backup-70.conf}"
HOST70="" PORT70=22 USER70="" PASS70="" KIT_PASS=""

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
      BACKUP_70_PASSWORD) PASS70=$v ;; BACKUP_70_DIR) RDIR=$v ;; BACKUP_KIT_PASSPHRASE) KIT_PASS=$v ;;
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


put_checked() {  # FILE: copied to $RDIR under its own name, checked by size; 0 if the size on .70 is right
  f=$1; n=$(basename "$f"); bytes=$(stat -c %s "$f")
  sftp_b "cd $RDIR" "put $f $n.part" "rename $n.part $n" >/dev/null || return 1
  remote=$(sftp_b "cd $RDIR" "ls -l $n" | awk -v n="$n" '$NF == n {print $5}')
  [ "$remote" = "$bytes" ] || { echo "taille ${remote:-absente} au lieu de $bytes" > sftp.why; return 1; }
}
rotate_remote() {  # PREFIX SUFFIX KEEP: on .70, only the KEEP most recent PREFIX<date>SUFFIX files stay
  sftp_b "cd $RDIR" "ls -1 $1*$2" | grep -o "$1[0-9-]*$(printf '%s' "$2" | sed 's/\./\\./g')" | sort -r | tail -n +$(($3 + 1)) |
    while read -r old; do sftp_b "cd $RDIR" "rm $old" >/dev/null && echo "removed $old from .70"; done
}
