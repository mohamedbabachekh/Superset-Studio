#!/usr/bin/env bash
# The operational promises of ai-bi.sh, tried without Docker: a copy of the script runs in a scratch folder with
# docker, curl and openssl replaced by stubs that write down every call. Nothing of the kit is touched, so this can
# run beside a working kit (ADR 0027: an audit agent that only read the help once restarted everything).
#
#   bash tools/test-ai-bi-sh.sh          under two minutes: two cases wait out the 30 s an error is given to clear
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
failed=0; passed=0
ok()  { passed=$((passed + 1)); echo "  ok    $1"; }
no()  { failed=$((failed + 1)); echo "  FAIL  $1${2:+ — $2}"; }
check() { if eval "$2"; then ok "$1"; else no "$1" "${3:-}"; fi; }

mkdir -p "$WORK/bin"
# docker: answers what ai-bi.sh asks, from STUB_* variables, and logs each call on one line
cat > "$WORK/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
args=" $* "
case "$1" in
  compose)
    case "$args" in
      *" ps -a -q "*) echo c1 ;;
      *" exec "*"people"*) echo "  nobody to bring up to date"; exit "${STUB_PEOPLE_RC:-0}" ;;
      *" up -d"*) exit "${STUB_UP_RC:-0}" ;;
      *" logs "*) echo "LOGS: the engine's own words" ;;
    esac ;;
  inspect)
    case "$args" in
      *"{{.State.Status}}"*) echo "${STUB_STATE:-running} ${STUB_EXIT:-0} ${STUB_RESTARTS:-0}" ;;
      *"{{.RestartCount}}"*) echo 0 ;;
      *"{{.Name}}"*) echo "/user-of-volume" ;;
    esac ;;
  ps)
    case "$args" in
      *"volume="*) [ -n "${STUB_VOLUME_USED:-}" ] && echo c9 ;;
      *"service="*) [ -n "${STUB_OLD_RUNNER:-}" ] && echo c8 ;;
    esac ;;
  volume)
    case "$2" in
      inspect) case " ${STUB_VOLUMES:-} " in *" $3 "*) exit 0 ;; *) exit 1 ;; esac ;;
    esac ;;
esac
exit 0
EOF
cat > "$WORK/bin/curl" <<'EOF'
#!/usr/bin/env bash
echo "curl $*" >> "$STUB_LOG"
printf '%s\n%s' "${STUB_HEALTH:-}" "${STUB_HTTP:-200}"
EOF
cat > "$WORK/bin/openssl" <<'EOF'
#!/usr/bin/env bash
echo "fresh0123456789abcdef"
EOF
chmod +x "$WORK/bin/"*
export PATH="$WORK/bin:$PATH"

# A fresh copy of the script and a .env for each case.
setup() {
  rm -rf "$WORK/kit"; mkdir -p "$WORK/kit"
  cp "$HERE/ai-bi.sh" "$WORK/kit/ai-bi.sh"
  printf 'DEVKIT_PORT=3002\nAIBI_PORT=3003\n%s' "${1:-}" > "$WORK/kit/.env"
  export STUB_LOG="$WORK/kit/calls.log"; : > "$STUB_LOG"
  unset STUB_STATE STUB_RESTARTS STUB_HEALTH STUB_HTTP STUB_VOLUMES STUB_VOLUME_USED STUB_OLD_RUNNER STUB_PEOPLE_RC \
        STUB_UP_RC AIBI_DEPLOY_ENABLED
}
run() { (cd "$WORK" && bash kit/ai-bi.sh "$@" > kit/out.txt 2>&1); echo $? > "$WORK/kit/rc"; }
rc() { cat "$WORK/kit/rc"; }
out() { cat "$WORK/kit/out.txt"; }
calls() { cat "$STUB_LOG"; }
HEALTHY='{"status":"ok","bi_engine":true,"warehouse":true,"shown_in_superset":{"at":"x","extension":"sharpsight.bi 0.7.0","error":null}}'

echo "ai-bi.sh — help, never a start"
for arg in "" --help -h help; do
  setup; run $arg
  check "« bash ai-bi.sh ${arg:-(no argument)} » exits 0" '[ "$(rc)" = 0 ]' "rc=$(rc)"
  check "  and prints the help" 'out | grep -q "Break-glass (audited, channel=cli)"'
  check "  and calls docker not once" '! grep -q . "$STUB_LOG"' "$(calls | head -3)"
done
setup; run bogus
check "an unknown command exits 2 with the help, and starts nothing" \
  '[ "$(rc)" = 2 ] && out | grep -q "^unknown: bogus" && ! grep -q . "$STUB_LOG"'
check "the script never names the removed transformation tool, but for its leftovers' names" \
  '[ "$(grep -ci dbt "$HERE/ai-bi.sh")" = 0 ]'

echo "deployment is parked"
for cmd in targets "deployments p1" "deploy p1 1.0.0 --to run" run-target; do
  setup; run $cmd
  check "« $cmd » is refused (exit 2) without AIBI_DEPLOY_ENABLED" '[ "$(rc)" = 2 ] && out | grep -q "parked in v1"' "rc=$(rc)"
  check "  and nothing was called" '! grep -q . "$STUB_LOG"'
done
setup; AIBI_DEPLOY_ENABLED=true run targets
check "« targets » runs with AIBI_DEPLOY_ENABLED=true" '[ "$(rc)" = 0 ] && grep -q "exec -T sharpsight-ai-bi" "$STUB_LOG"'
setup "AIBI_DEPLOY_ENABLED=TRUE"$'\r\n'; run targets
check "  and with AIBI_DEPLOY_ENABLED=TRUE in a .env saved with CRLF" '[ "$(rc)" = 0 ]'
setup "AIBI_DEPLOY_ENABLED=false"$'\n'; run deploy p1 1.0.0 --to run
check "  and is refused with AIBI_DEPLOY_ENABLED=false in .env" '[ "$(rc)" = 2 ]'

echo "start: secrets"
OLD="AIBI_D""BT_DEV_PASSWORD"
setup "$OLD=c0ffee01"$'\n'; export STUB_HEALTH="$HEALTHY"; run start
check "start, healthy, exits 0" '[ "$(rc)" = 0 ]' "$(out | tail -5)"
check "  the records writer's secret is carried over from the older variable" \
  'grep -qx "AIBI_RECORDS_WRITER_PASSWORD=c0ffee01" "$WORK/kit/.env"'
check "  the older variable is not written again" '[ "$(grep -c "^$OLD=" "$WORK/kit/.env")" = 1 ]'
check "  the other secrets are generated" 'grep -qx "AIBI_API_TOKEN=fresh0123456789abcdef" "$WORK/kit/.env"'
check "  only the engine's image is built" 'grep -q "compose .* build sharpsight-ai-bi$" "$STUB_LOG"'
check "  the people sync ran" 'grep -q "people --user release.manager" "$STUB_LOG"'
check "  no volume was removed (none of the retired ones exists)" '! grep -q "volume rm" "$STUB_LOG"'
setup "AIBI_RECORDS_WRITER_PASSWORD="$'\n'"$OLD=beef02"$'\n'; export STUB_HEALTH="$HEALTHY"; run start
check "an empty AIBI_RECORDS_WRITER_PASSWORD line is filled where it stands, from the older value" \
  '[ "$(grep -c "^AIBI_RECORDS_WRITER_PASSWORD=" "$WORK/kit/.env")" = 1 ] && grep -qx "AIBI_RECORDS_WRITER_PASSWORD=beef02" "$WORK/kit/.env"'
setup "AIBI_RECORDS_WRITER_PASSWORD=kept03"$'\n'"$OLD=beef02"$'\n'; export STUB_HEALTH="$HEALTHY"; run start
check "an AIBI_RECORDS_WRITER_PASSWORD already set is kept" 'grep -qx "AIBI_RECORDS_WRITER_PASSWORD=kept03" "$WORK/kit/.env"'
setup; export STUB_HEALTH="$HEALTHY"; run start
check "with no older value, a fresh one is generated" 'grep -qx "AIBI_RECORDS_WRITER_PASSWORD=fresh0123456789abcdef" "$WORK/kit/.env"'

echo "start: the retired volumes"
P=sharpsight-superset-devkit
V1="${P}_aibi-d""bt-prod"; V2="${P}_aibi-d""bt-docs"
setup; export STUB_HEALTH="$HEALTHY" STUB_VOLUMES="$V1 $V2 ${P}_aibi-state ${P}_devkit-home" STUB_OLD_RUNNER=1; run start
check "both are removed, by their exact names" \
  'grep -qx "docker volume rm $V1" "$STUB_LOG" && grep -qx "docker volume rm $V2" "$STUB_LOG"'
check "  and said so" '[ "$(out | grep -c "removed the retired volume")" = 2 ]'
check "  and no other volume is removed" '[ "$(grep -c "volume rm" "$STUB_LOG")" = 2 ]'
check "  the exited one-shot that used them is removed first" 'grep -qx "docker rm c8" "$STUB_LOG"'
setup; export STUB_HEALTH="$HEALTHY" STUB_VOLUMES="$V1" STUB_VOLUME_USED=1; run start
check "a retired volume still used by a container is kept, and said so" \
  '! grep -q "volume rm" "$STUB_LOG" && out | grep -q "kept the retired volume $V1"'

echo "start: a failure is said when it happens"
setup; export STUB_HEALTH="$HEALTHY" STUB_STATE=restarting STUB_RESTARTS=2; t0=$SECONDS; run start
check "a container that restarts ends the wait at once, with its logs" \
  '[ "$(rc)" = 1 ] && out | grep -q "restarting" && out | grep -q "LOGS:" && [ $((SECONDS - t0)) -lt 10 ]'
setup; export STUB_UP_RC=1; run start
check "a one-shot that fails (compose up) is said with the logs" '[ "$(rc)" = 1 ] && out | grep -q "LOGS:"'
setup; export STUB_HEALTH="{\"status\":\"degraded\",\"shown_in_superset\":{\"error\":\"OperationalError: password authentication failed for user \\\"aibi_records_writer\\\"\"}}"
t0=$SECONDS; run start
check "an error in /health is printed, its text whole, and ends the wait within 60 s" \
  '[ "$(rc)" = 1 ] && out | grep -q "password authentication failed for user" && [ $((SECONDS - t0)) -lt 60 ]' \
  "rc=$(rc) after $((SECONDS - t0)) s: $(out | head -3)"
check "  printed once, not at every poll" '[ "$(out | grep -c "/health error")" = 1 ]'
setup; export STUB_HEALTH='{"detail":"boom"}' STUB_HTTP=500; t0=$SECONDS; run start
check "a /health that answers 500 is printed with its body" '[ "$(rc)" = 1 ] && out | grep -q "answered HTTP 500"'
setup; export STUB_HEALTH="$HEALTHY" STUB_PEOPLE_RC=1; run start
check "a people sync that fails makes start fail, and says how to retry" \
  '[ "$(rc)" = 1 ] && out | grep -q "people sync failed"'

echo
echo "$passed passed, $failed failed"
[ "$failed" = 0 ]
