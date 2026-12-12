#!/bin/sh
# Run on a Linux host (the server or WSL):  sh tools/migrate/health-119/test-backup/run-tests.sh
# Fakes in bin/: sftp plays .70 in a folder and checks the password arrives only through SSH_ASKPASS; docker plays pg_dump.
# Each case: a fresh .70 folder, a config, the script copied beside the fakes; prints PASS/FAIL per check
set -u
D=$(cd "$(dirname "$0")" && pwd); PATH="$D/bin:$PATH"; export PATH
chmod +x "$D/bin/"*
pass=0; fail=0
check() { if [ "$1" = "$2" ]; then pass=$((pass+1)); echo "PASS  $3"; else fail=$((fail+1)); echo "FAIL  $3 (got: $1, want: $2)"; fi; }
setup() { rm -rf "$D/w"; mkdir -p "$D/w/root" "$D/w/kit"; cp "$D/../backup-superset-db.sh" "$D/../backup-lib.sh" "$D/w/kit/"; export FAKE_ROOT="$D/w/root" FAKE_LOG="$D/w/sftp.log" FAKE_NOTES="$D/w/notes"; : > "$FAKE_LOG"; : > "$FAKE_NOTES"; }
conf() { printf '%s\n' "$@" > "$D/w/conf"; chmod 600 "$D/w/conf"; export BACKUP_CONF="$D/w/conf"; }

# 1. a password with every awkward character, in double quotes in the file
PW='p@ss "w0rd" $HOME `id` #not-a-comment = \back'"'"'slash'
setup; export EXPECT_PW="$PW"
conf "BACKUP_70_HOST=10.99.177.70" "BACKUP_70_PORT=22" "BACKUP_70_USER=svc-backup" "BACKUP_70_PASSWORD=\"$PW\"" "BACKUP_70_DIR=/D:/BACKUPS/Superset"
out=$(sh "$D/w/kit/backup-superset-db.sh" --test 2>&1); check "$(echo "$out" | grep -c '^OK:')" 1 "--test with an awkward password: $out"
check "$(ls "$D/w/root/D:/BACKUPS/Superset" | wc -l)" 0 "--test leaves nothing on .70"
check "$(grep -c "$PW" "$FAKE_LOG")" 0 "the password is in no sftp argument"
check "$(grep -c -- '-P 22' "$FAKE_LOG")" "$(wc -l < "$FAKE_LOG")" "every connection on port 22"
check "$(ls -A /tmp | grep -c '^tmp\.' >/dev/null; [ -z "$(find /tmp -maxdepth 2 -name askpass -user "$(id -u)" 2>/dev/null)" ] && echo gone)" gone "the askpass helper is removed after the run"

# 2. a full nightly run (fake dumps), then 15 more nights: 14 kept on .70, 3 on .119
setup; conf "BACKUP_70_HOST=10.99.177.70" "BACKUP_70_USER=svc-backup" "BACKUP_70_PASSWORD=$PW"
out=$(BACKUP_DBS="superset devkit" sh "$D/w/kit/backup-superset-db.sh" 2>&1); rc=$?
check "$rc" 0 "nightly run exits 0"
check "$(ls "$D/w/root/D:/BACKUPS/Superset" | grep -c '\.dump$')" 2 "two dumps on .70"
check "$(ls "$D/w/root/D:/BACKUPS/Superset" | grep -c '\.part$')" 0 "no .part left on .70"
check "$(grep -c "backup_70', now(), '2 base(s).*vérifiées sur .70 (mot de passe (svc-backup))" "$FAKE_NOTES")" 1 "Santé told: copied and checked, by password"
for i in $(seq -w 1 15); do for db in superset devkit; do head -c 10 /dev/zero > "$D/w/root/D:/BACKUPS/Superset/$db-db-202611$i-0500.dump"; done; done
for i in 1 2 3 4; do head -c 10 /dev/zero > "$D/w/kit/backups/superset-db-2026110$i-0500.dump"; touch -d "2026-11-0$i" "$D/w/kit/backups/superset-db-2026110$i-0500.dump"; done
BACKUP_DBS="superset devkit" sh "$D/w/kit/backup-superset-db.sh" >/dev/null 2>&1
check "$(ls "$D/w/root/D:/BACKUPS/Superset" | grep -c '^superset-db-')" 14 "14 nights of superset kept on .70"
check "$(ls "$D/w/kit/backups" | grep -c '^superset-db-')" 3 "3 nights of superset kept on .119"

# 3. a wrong password: the run fails, Santé is told, nothing half-copied
setup; export EXPECT_PW="the-real-one"; conf "BACKUP_70_HOST=10.99.177.70" "BACKUP_70_USER=svc-backup" "BACKUP_70_PASSWORD=wrong"
BACKUP_DBS="superset" sh "$D/w/kit/backup-superset-db.sh" >/dev/null 2>&1; rc=$?
check "$rc" 1 "wrong password: exit 1"
check "$(grep -c "backup_70', now(), 'ÉCHEC" "$FAKE_NOTES")" 1 "wrong password: Santé shows ÉCHEC"
out=$(sh "$D/w/kit/backup-superset-db.sh" --test 2>&1); check "$(echo "$out" | grep -c 'Permission denied')" 1 "--test says why: $(echo "$out" | tail -1)"

# 4. a config readable by others is refused before anything
setup; export EXPECT_PW="$PW"; conf "BACKUP_70_HOST=10.99.177.70" "BACKUP_70_USER=svc-backup" "BACKUP_70_PASSWORD=$PW"; chmod 644 "$D/w/conf"
sh "$D/w/kit/backup-superset-db.sh" --test >/dev/null 2>&1; rc=$?
check "$rc" 1 "config chmod 644: refused"
check "$(wc -l < "$FAKE_LOG")" 0 "config chmod 644: no connection made"

# 5. no config: the key, as before
setup; unset BACKUP_CONF; export BACKUP_CONF="$D/w/none"; EXPECT_PW=""
sh "$D/w/kit/backup-superset-db.sh" --test >/dev/null 2>&1
check "$(grep -c -- '-b - -i' "$FAKE_LOG")" 3 "no config: sftp with the key (-b, -i), as before"

rm -rf "$D/w"
echo "== $pass passed, $fail failed"
[ $fail -eq 0 ]
