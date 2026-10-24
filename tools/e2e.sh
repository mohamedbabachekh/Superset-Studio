#!/usr/bin/env bash
# THE WHOLE SOLUTION, TRIED END TO END — on a machine where the kit and the engine are running.
#
#   E2E_DEV_USER_PASSWORD=… E2E_LEAD_REVIEWER_PASSWORD=… E2E_RELEASE_MANAGER_PASSWORD=… bash ai-bi.sh e2e
#   bash tools/e2e.sh --help        the options
#
# It walks the lifecycle people are shown (ADR 0026) — Draft → In review → Live · UAT → Live · PROD — through
# the Studio's own routes, the way a browser does: each of the three people signs in to Superset, takes
# Superset's CSRF token, and calls the extension's endpoints with Superset's own Origin. dev.user saves a draft
# and reads its checks back, then submits it; lead.reviewer approves it for UAT; dev.user's Approve for PROD is
# refused for four-eyes and release.manager's for capability; lead.reviewer approves it for PROD with a
# confirmation, a comment and the password; release.manager publishes it, and the run is polled. The engine is
# asked directly, with the command line's token, only to READ what happened: the version, the audit trail.
#
# The passwords come from E2E_<USER>_PASSWORD (E2E_DEV_USER_PASSWORD for dev.user, and so on) and are sent to
# a Superset on this machine only. Nothing is mocked; nothing is written outside a project of its own, named
# end-to-end-check-<time>; the « run » environment is never started and no volume is ever deleted — a guard
# reads all three before and after, and a broken guard is a broken promise.
#
# WHAT IT LEAVES BEHIND, on purpose: the project it created, its versions, its package and, with a target, its
# deployment. This is a dev kit; those are what you look at afterwards. Its project id is printed at the end.
#
# A promise that cannot be kept is printed and counted, and the run goes on: one broken thing should not
# hide the twenty behind it. The exit code is 0 only if every promise held.
set -uo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

ONLY=""
WAIT_FOR_RUN=${E2E_WAIT_FOR_RUN:-0}
while [ $# -gt 0 ]; do
  case "$1" in
    --only) ONLY="${2:?--only needs a section number, e.g. --only 7}"; shift 2 ;;
    --wait-for-run-target) WAIT_FOR_RUN=1; shift ;;
    --help|-h)
      sed -n '2,24p' "$0"; echo
      echo "  --only <n>               one section only (0 the machine · 1 what is governed · 2 a project"
      echo "                           · 3 save · 4 submit · 5 decide · 6 publish · 7 the trail · 8 export"
      echo "                           · 9 deploy · 10 import · 11 the gateway's limits · 12 the suites)."
      echo "                           Alone, a section takes the newest end-to-end-check-* project, or"
      echo "                           E2E_PROJECT when it names one"
      echo "  --wait-for-run-target    wait up to 5 minutes for a run environment someone else started"
      exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
done

# ── the plumbing ────────────────────────────────────────────────────────────────────────────────────────────
# One Python, found once and used everywhere below. On Windows, Git Bash's `python3` is the Store's stub: it
# opens a prompt to install Python and runs nothing, so a name on PATH is not proof of an interpreter. Each
# candidate is asked to print something; the first that does is the one.
PY=()
for candidate in "python3" "python" "py -3"; do
  # shellcheck disable=SC2086  (« py -3 » is a command and its argument, split on purpose)
  if [ "$($candidate -c 'import json, sys; print(sys.version_info[0])' 2>/dev/null)" = 3 ]; then
    read -r -a PY <<< "$candidate"; break
  fi
done
if [ ${#PY[@]} -eq 0 ]; then
  echo "no Python 3 that runs: tried python3, python and py -3 (the walk reads the engine's answers with it)" >&2
  exit 2
fi

# The engine's sentences carry « », — and ·: on Windows a Python prints in the console's code page unless told.
export PYTHONIOENCODING=utf-8

PASSED=0; FAILED=0; SKIPPED=0
BOLD=''; DIM=''; GREEN=''; RED=''; YELLOW=''; OFF=''
if [ -t 1 ]; then BOLD=$'\033[1m'; DIM=$'\033[2m'; GREEN=$'\033[32m'; RED=$'\033[31m'; YELLOW=$'\033[33m'; OFF=$'\033[0m'; fi
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
BODY="$TMP/body"; RAW="$TMP/raw"; CODE=""      # RAW: what Superset answered, before it is unwrapped

section() {
  [ -n "$ONLY" ] && [ "$ONLY" != "$1" ] && return 1
  printf '\n%s%s · %s%s\n' "$BOLD" "$1" "$2" "$OFF"; return 0
}
ok()   { PASSED=$((PASSED+1)); printf '  %s✓%s %s\n' "$GREEN" "$OFF" "$1"; }
no()   { FAILED=$((FAILED+1)); printf '  %s✗%s %s\n' "$RED" "$OFF" "$1"
         [ -n "${2:-}" ] && printf '      %s%s%s\n' "$DIM" "$(printf '%s' "$2" | head -c 400 | tr '\n' ' ')" "$OFF"; }
skip() { SKIPPED=$((SKIPPED+1)); printf '  %s–%s %s\n' "$YELLOW" "$OFF" "$1"
         [ -n "${2:-}" ] && printf '      %s%s%s\n' "$DIM" "$2" "$OFF"; }
# what an answer said, printed under the promise it kept: the refusals are the point of several of them
said() { printf '      %s%s%s\n' "$DIM" "$(printf '%s' "$1" | head -c 300 | tr '\n' ' ')" "$OFF"; }
# holds "what was promised" <0 if it holds>  [why not]
holds() { if [ "$2" = 0 ]; then ok "$1"; else no "$1" "${3:-$(head -c 300 "$BODY" 2>/dev/null)}"; fi; }
yes_if() { if "$@"; then echo 0; else echo 1; fi; }

env_of() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2-; }

ENGINE="http://127.0.0.1:$(env_of AIBI_PORT || true)"
[ "$ENGINE" = "http://127.0.0.1:" ] && ENGINE="http://127.0.0.1:3003"
BI="http://$(env_of DEVKIT_BIND || true)"; [ "$BI" = "http://" ] && BI="http://127.0.0.1"
BI="$BI:$(env_of DEVKIT_PORT || true)"; case "$BI" in *:) BI="${BI}3002" ;; esac
RUN_HOST="http://$(env_of DEVKIT_BIND || true)"; [ "$RUN_HOST" = "http://" ] && RUN_HOST="http://127.0.0.1"
RUN_HOST="$RUN_HOST:$(env_of RUN_PORT || true)"; case "$RUN_HOST" in *:) RUN_HOST="${RUN_HOST}3004" ;; esac
TOKEN="$(env_of AIBI_API_TOKEN)"
GATEWAY="$(env_of AIBI_SUPERSET_GATEWAY_TOKEN)"
DECIDER="$(env_of AIBI_SUPERSET_DECISION_TOKEN)"
EXT="$BI/extensions/sharpsight/bi"               # the extension's API, where the Studio's page sends everything
PREFIX="end-to-end-check-"

# THE GUARD'S FIRST HALF. This walk writes into one project only, its own: a write that names any other is
# refused here, before it leaves the machine, and counted. cem-* are real projects people work on.
mine() { case "$1" in "$PREFIX"*) return 0 ;; *) return 1 ;; esac; }
writes_elsewhere() {                 # <method> <path>: 0 when this write would touch a project not its own
  [ "$1" = GET ] && return 1
  case "$2" in
    /projects/generate) return 1 ;;
    /projects/*) local id="${2#/projects/}"; id="${id%%/*}"; mine "$id" && return 1; return 0 ;;
    *) return 0 ;;                   # nothing else is written by this walk
  esac
}
refuse_write() {
  CODE="guard"; printf '{"message": "the walk refused to %s %s: it writes into %s* projects only"}' "$1" "$2" "$PREFIX" > "$BODY"
  no "the guard: nothing is written outside an $PREFIX* project" "$1 $2 was not sent"
}

# ask <method> <path> [json body] [as whom]   → $CODE, and the answer in $BODY. The command line's road:
# used to READ what happened, and for nothing that decides.
ask() {
  local method="$1" path="$2" body="${3:-}" who="${4:-dev.user}"
  if writes_elsewhere "$method" "$path"; then refuse_write "$method" "$path"; return 0; fi
  if [ -n "$body" ]; then
    CODE="$(curl -sS -m 900 -o "$BODY" -w '%{http_code}' -X "$method" "$ENGINE$path" \
      -H "Authorization: Bearer $TOKEN" -H "X-SharpSight-User: $who" \
      -H 'Content-Type: application/json' --data-binary "$body" 2>"$TMP/curl.err")" || CODE="000"
  else
    CODE="$(curl -sS -m 600 -o "$BODY" -w '%{http_code}' -X "$method" "$ENGINE$path" \
      -H "Authorization: Bearer $TOKEN" -H "X-SharpSight-User: $who" 2>"$TMP/curl.err")" || CODE="000"
  fi
  [ "$CODE" = "000" ] && cp "$TMP/curl.err" "$BODY" 2>/dev/null
  return 0                      # an answer is an answer, whatever its code: the promises read it below
}
# the same, with SUPERSET's tokens rather than the command line's — the gateway's own road, and the decider's
as_superset() {
  local method="$1" path="$2" who="${3:-dev.user}" token="${4:-$GATEWAY}"
  CODE="$(curl -sS -m 120 -o "$BODY" -w '%{http_code}' -X "$method" "$ENGINE$path" \
    -H "Authorization: Bearer $token" -H "X-SharpSight-User: $who" -H 'Content-Type: application/json' \
    --data-binary '{}' 2>/dev/null)" || CODE="000"
  return 0
}

# ── Superset, as a browser ─────────────────────────────────────────────────────────────────────────────────
# A person: their password from the environment, a cookie jar of their own, and the CSRF token Superset gives
# their session. E2E_DEV_USER_PASSWORD is dev.user's: the name in capitals, its dots as underscores.
password_of() { local var; var="E2E_$(printf '%s' "$1" | tr 'a-z.-' 'A-Z__')_PASSWORD"; printf '%s' "${!var:-}"; }
password_var() { printf 'E2E_%s_PASSWORD' "$(printf '%s' "$1" | tr 'a-z.-' 'A-Z__')"; }
# The passwords are typed into a Superset on this machine and nowhere else: a .env pointing at another host
# is not a kit this walk was written for.
LOCAL_KIT=1
case "$BI" in http://127.0.0.1:*|http://localhost:*) ;; *) LOCAL_KIT=0 ;; esac

# signin <user> → 0 when signed in; the session in $TMP/jar.<user>, the CSRF token in $TMP/csrf.<user>
signin() {
  local who="$1" pw jar="$TMP/jar.$1" page="$TMP/login.$1.html" form code
  pw="$(password_of "$who")"
  [ -n "$pw" ] && [ "$LOCAL_KIT" = 1 ] || return 1
  rm -f "$jar"
  curl -sS -m 30 -c "$jar" -b "$jar" -o "$page" "$BI/login/" 2>/dev/null || return 1
  # the login form's own token: Flask-WTF's hidden field, written over several lines
  form="$("${PY[@]}" -c 'import re,sys;h=open(sys.argv[1],encoding="utf-8",errors="replace").read();m=re.search(r"name=\"csrf_token\"[^>]*?value=\"([^\"]+)\"",h,re.S);print(m.group(1) if m else "")' "$page")"
  code="$(curl -sS -m 30 -c "$jar" -b "$jar" -o /dev/null -w '%{http_code} %{redirect_url}' -X POST "$BI/login/" \
    --data-urlencode "csrf_token=$form" --data-urlencode "username=$who" --data-urlencode "password=$pw" 2>/dev/null)"
  # a refused sign-in sends the form back (200) or to /login/ again; an accepted one leaves it
  case "$code" in 302*/login/*|200*) return 1 ;; 302*) ;; *) return 1 ;; esac
  curl -sS -m 30 -c "$jar" -b "$jar" "$BI/api/v1/security/csrf_token/" 2>/dev/null \
    | "${PY[@]}" -c 'import json,sys;print(json.load(sys.stdin).get("result") or "")' > "$TMP/csrf.$who" 2>/dev/null
  [ -s "$TMP/csrf.$who" ]
}

# studio <method> <path> [json body] [as whom] [origin] [csrf: yes|no]   → $CODE, the answer in $BODY
# The extension wraps what the engine said as {"result": …}, or {"message": …} for a refusal: $BODY gets the
# result itself, so the promises read the same shapes as the engine's, and $RAW keeps what came back.
studio() {
  local method="$1" path="$2" body="${3:-}" who="${4:-dev.user}" origin="${5:-$BI}" with_csrf="${6:-yes}"
  if writes_elsewhere "$method" "$path"; then refuse_write "$method" "$path"; return 0; fi
  local args=(-sS -m 900 -o "$RAW" -w '%{http_code}' -X "$method" "$EXT$path" -b "$TMP/jar.$who"
              -H "Origin: $origin" -H "Referer: $origin/sharpsight/studio/${PROJECT:-}/" -H 'Accept: application/json')
  [ "$with_csrf" = yes ] && args+=(-H "X-CSRFToken: $(cat "$TMP/csrf.$who" 2>/dev/null)")
  [ -n "$body" ] && args+=(-H 'Content-Type: application/json' --data-binary "$body")
  CODE="$(curl "${args[@]}" 2>"$RAW.err")" || CODE="000"
  [ "$CODE" = "000" ] && cp "$RAW.err" "$RAW" 2>/dev/null
  "${PY[@]}" - "$RAW" "$BODY" <<'PY'
import json, shutil, sys
try:
    answer = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    shutil.copyfile(sys.argv[1], sys.argv[2]); raise SystemExit
if isinstance(answer, dict) and "result" in answer and len(answer) <= 2:
    answer = answer["result"]
json.dump(answer, open(sys.argv[2], "w", encoding="utf-8"))
PY
  return 0
}
# what a refusal said, in words: the extension's message, or the engine's detail or error
said_by() { "${PY[@]}" - "$RAW" <<'PY'
import json, sys
try:
    b = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    print(open(sys.argv[1], encoding="utf-8", errors="replace").read()[:300]); raise SystemExit
if isinstance(b, dict):
    b = b.get("message") or b.get("detail") or b.get("error") or b
print(b if isinstance(b, str) else json.dumps(b)[:300])
PY
}
# the JSON for a body, from name=value pairs; a value that is true, false or a number is not quoted
json_of() { "${PY[@]}" - "$@" <<'PY'
import json, sys
out = {}
for pair in sys.argv[1:]:
    key, _, value = pair.partition("=")
    if key == "step_up":
        out[key] = value                        # the password asked again, as typed: sent once, kept nowhere
    elif value in ("true", "false"):
        out[key] = value == "true"
    else:
        out[key] = value
print(json.dumps(out))
PY
}
# poll_run <who> <run id> [tries]  → the run's last answer in $BODY. Through the extension, as the page does.
poll_run() {
  local who="$1" run="$2" tries="${3:-180}"
  for _ in $(seq 1 "$tries"); do
    studio GET "/runs/$run" "" "$who"
    case "$CODE:$(of .status)" in 200:running|200:queued|200:) sleep 5 ;; *) break ;; esac
  done
}

# read one thing out of the last answer:  of .project.version   ·   of .0.name   ·   of .checks len
of() { "${PY[@]}" - "$BODY" "$1" "${2:-}" <<'PY'
import json, sys
try:
    body = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    print(""); raise SystemExit
cur = body
for key in sys.argv[2].strip(".").split("."):
    if key == "":
        continue
    try:
        cur = cur[int(key)] if isinstance(cur, list) else cur[key]
    except Exception:
        cur = None
    if cur is None:
        break
if sys.argv[3] == "len":
    print(0 if cur is None else len(cur))
elif isinstance(cur, (dict, list)):
    print(json.dumps(cur))
else:
    print("" if cur is None else cur)
PY
}
# is the body's JSON true for this little expression? `where '.status == "succeeded"'`
where() { "${PY[@]}" - "$BODY" "$1" <<'PY'
import json, sys
try:
    b = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
def get(path, default=None):
    cur = b
    for key in path.strip(".").split("."):
        if key == "":
            continue
        try:
            cur = cur[int(key)] if isinstance(cur, list) else cur[key]
        except Exception:
            return default
    return default if cur is None else cur
expr = sys.argv[2]
if expr.startswith("."):
    expr = "b" + expr
try:
    held = eval(expr, {"b": b, "get": get, "len": len, "any": any, "all": all, "isinstance": isinstance,
                       "dict": dict, "list": list, "str": str, "sorted": sorted})
except Exception as exc:
    print(f"the promise could not be read: {exc}", file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(0 if held else 1)
PY
}
# step_of <payload file> <version> → « step|detail|gate » for that version: the three steps people are shown
# (models.STEP), read from the Studio's payload where it carries them — beside the version, or at its top
step_of() { "${PY[@]}" - "$1" "${2:-}" <<'PY'
import json, sys
try:
    b = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    print("||"); raise SystemExit
wanted, found = sys.argv[2], []
def walk(x):
    if isinstance(x, dict):
        if isinstance(x.get("step"), str):
            found.append(x)
        for v in x.values():
            walk(v)
    elif isinstance(x, list):
        for v in x:
            walk(v)
walk(b)
pick = next((d for d in found if wanted and str(d.get("version")) == wanted), None)
if pick is None and isinstance(b, dict) and isinstance(b.get("step"), str):
    pick = b
if pick is None:
    pick = next((d for d in found if d is (b.get("project") if isinstance(b, dict) else None)), None) \
        or (found[0] if found else {})
print("|".join(str(pick.get(k) or "") for k in ("step", "step_detail", "gate")))
PY
}
# « Live · PROD » and « live·prod » are the same step: letters only, in lower case
flat() { printf '%s' "$1" | tr 'A-Z' 'a-z' | tr -cd 'a-z0-9'; }

# ── the guard: what must be the same after the walk as before it ────────────────────────────────────────────
# Every cem-* project as its versions stand (gate, package, commit, approvals), the docker volumes, and the
# « run » environment's containers. Read, never written.
guard_read() {               # <file> — one line per thing guarded
  {
    "${PY[@]}" - "$ENGINE" "$TOKEN" <<'PY'
import hashlib, json, sys, urllib.request
engine, token = sys.argv[1], sys.argv[2]
def get(path):
    req = urllib.request.Request(engine + path, headers={"Authorization": f"Bearer {token}",
                                                         "X-SharpSight-User": "lead.reviewer"})
    with urllib.request.urlopen(req, timeout=60) as answer:
        return json.load(answer)
try:
    projects = get("/projects")
except Exception as exc:
    print(f"projects|unreadable: {type(exc).__name__}"); raise SystemExit
for p in sorted(projects, key=lambda p: p.get("project_id") or ""):
    pid = p.get("project_id") or ""
    if not pid.startswith("cem-"):
        continue
    try:
        body = get(f"/projects/{pid}")
    except Exception as exc:
        print(f"project {pid}|unreadable: {type(exc).__name__}"); continue
    shape = [(v.get("version"), v.get("status"), (v.get("package") or {}).get("sha256"), v.get("git_commit"),
              len(v.get("approvals") or []), len(v.get("history") or [])) for v in body.get("versions") or []]
    draft = (body.get("project") or {}).get("draft") or {}
    shape.append(("draft", draft.get("saved_at"), draft.get("saved_by")))
    print(f"project {pid}|" + hashlib.sha256(json.dumps(shape, default=str).encode()).hexdigest()[:16])
PY
    if command -v docker >/dev/null 2>&1; then
      docker volume ls -q 2>/dev/null | sort | sed 's/^/volume /; s/$/|there/'
      docker ps --format '{{.Label "com.docker.compose.service"}}' 2>/dev/null | grep -E '^run-' | sort \
        | sed 's/^/running /; s/$/|up/'
    fi
  } > "$1"
}
guard_read "$TMP/guard.before"

printf '%sSharpSight Studio — the whole walk%s\n' "$BOLD" "$OFF"
printf '%s  the engine %s · Superset %s · the run environment %s%s\n' "$DIM" "$ENGINE" "$BI" "$RUN_HOST" "$OFF"

PROJECT="${E2E_PROJECT:-}"; VERSION=""; OLDER=""; SHA=""
if [ -n "$PROJECT" ] && ! mine "$PROJECT"; then
  echo "E2E_PROJECT=$PROJECT is not an $PREFIX* project: this walk writes into its own projects only" >&2
  exit 2
fi
PEOPLE=(dev.user lead.reviewer release.manager)
SIGNED_IN=""

# ── 0 · the machine ─────────────────────────────────────────────────────────────────────────────────────────
if section 0 "the machine: the kit, the engine, and the three people who walk it"; then
  if [ ! -f .env ]; then
    no ".env is there (the kit is installed)" "run bash install.sh first"
  else ok ".env is there (the kit is installed)"; fi
  [ -n "$TOKEN" ] && ok "the engine's own token is in .env" \
    || no "the engine's own token is in .env" "AIBI_API_TOKEN is empty — run bash ai-bi.sh once"
  ask GET /health
  holds "the engine answers, and says what it can reach" "$([ "$CODE" = 200 ] && echo 0 || echo 1)"
  # /health says it at the top level (« "bi_engine": true »); an older engine nested it under checks
  where '.get("bi_engine") is True or get("checks.bi_engine.ok") is True' && ok "and it can reach Superset" \
    || no "and it can reach Superset" "bi_engine: $(of .bi_engine)$(of .checks.bi_engine)"
  CODE=$(curl -sS -m 30 -o /dev/null -w '%{http_code}' "$BI/health" 2>/dev/null) || CODE=000
  holds "Superset itself answers" "$([ "$CODE" = 200 ] && echo 0 || echo 1)" "$BI/health answered $CODE"
  ask GET /compatibility
  where '.get("ok") is True' && ok "what is running is inside the compatibility matrix" \
    || no "what is running is inside the compatibility matrix" "$(of .untested)"
fi
# Everyone signs in once, whatever section runs: every later section speaks as one of them.
if [ "$LOCAL_KIT" = 0 ]; then
  no "the walk signs in to a Superset on this machine" "$BI is not 127.0.0.1 or localhost: no password is sent there"
else
  for who in "${PEOPLE[@]}"; do
    if [ -z "$(password_of "$who")" ]; then
      no "$who signs in to Superset" "$(password_var "$who") is not set — the walk signs in as each person"
    elif signin "$who"; then
      SIGNED_IN="$SIGNED_IN $who"
      [ -z "$ONLY" ] || [ "$ONLY" = 0 ] && ok "$who signs in to Superset and is given a CSRF token"
    else
      no "$who signs in to Superset" "the login at $BI/login/ refused $(password_var "$who"), or gave no CSRF token"
    fi
  done
fi
signed() { case " $SIGNED_IN " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# ── 1 · what is governed: the products a dashboard may be built out of ─────────────────────────────────────
if section 1 "what is governed: the datasets, the metrics, the templates"; then
  ask GET /datasets
  holds "the governed datasets are listed" "$([ "$CODE" = 200 ] && [ "$(of . len)" -gt 0 ] && echo 0 || echo 1)"
  FIRST_DATASET="$(of .0.id)"
  where 'all("certified" in d for d in b)' && ok "and each one says whether it is certified" \
    || no "and each one says whether it is certified"
  ask GET /metrics
  holds "the governed metrics are listed" "$([ "$CODE" = 200 ] && [ "$(of . len)" -gt 0 ] && echo 0 || echo 1)"
  ask GET /templates
  holds "the templates are listed" "$([ "$CODE" = 200 ] && [ "$(of . len)" -gt 0 ] && echo 0 || echo 1)"
  if [ -n "$FIRST_DATASET" ]; then
    ask GET "/datasets/$FIRST_DATASET/lineage"
    holds "a dataset says what it is made of and what would be touched" \
      "$([ "$CODE" = 200 ] && echo 0 || echo 1)"
  else
    skip "a dataset says what it is made of" "no dataset to ask about"
  fi
fi

# ── 2 · a project, from a request in words ─────────────────────────────────────────────────────────────────
# The request names metrics the registry knows (the QoE score, degraded users), in words its synonyms list:
# a request that names none is refused, as designed, and everything after it would have nothing to work on.
# The subject carries the time of the run, so each run is a project of its own, end-to-end-check-<time>:
# the one before went Live, and nothing is committed over a Live version.
STAMP="$(date +%Y%m%d-%H%M%S)"
PROMPT="Create an end-to-end check $STAMP dashboard using the executive template, for the CEM domain. \
Show the daily trend of the QoE score, and a ranking of degraded users by region."
if section 2 "a project: « New dashboard », a request in words, kept as a draft"; then
  if ! signed dev.user; then skip "a new dashboard from the Studio" "dev.user is not signed in"; else
  printf '      %sgenerating — the pipeline plans and composes; this takes a while%s\n' "$DIM" "$OFF"
  # The Projects page's « New dashboard » box: the pipeline stops before a version, and leaves a draft.
  studio POST /projects/generate "$(json_of "request=$PROMPT" "prompt=$PROMPT" as_draft=true)" dev.user
  if [ "${CODE:0:1}" != 2 ]; then
    # the rest of the walk still needs a project: the command line's generate makes it, and says so
    if [ "$CODE" = 404 ] || [ "$CODE" = 405 ]; then
      skip "« New dashboard » is asked through the Studio" "the extension has no POST /projects/generate ($CODE)"
    else
      no "« New dashboard » is asked through the Studio" "answered $CODE: $(said_by)"
    fi
    printf '      %sthe command line generates it instead, as dev.user%s\n' "$DIM" "$OFF"
    ask POST /projects/generate "$(json_of "prompt=$PROMPT" wait=true)" dev.user
  fi
  holds "the request is answered by a run" "$([ "$CODE" = 200 ] || [ "$CODE" = 202 ] && echo 0 || echo 1)" \
    "answered $CODE: $(head -c 300 "$BODY")"
  RUN_ID="$(of .run_id)"; [ -z "$RUN_ID" ] && RUN_ID="$(of .id)"
  if [ "$(of .status)" = running ] && [ -n "$RUN_ID" ]; then poll_run dev.user "$RUN_ID"; fi
  PROJECT="$(of .project_id)"
  where '.get("status") == "succeeded"' && ok "which went all the way through" \
    || no "which went all the way through" "$(of .status) $(of .error)"
  where 'all(s.get("status") in ("done", "skipped") for s in b.get("steps", []))' \
    && ok "with every step done or deliberately skipped" \
    || no "with every step done or deliberately skipped" \
       "$("${PY[@]}" -c 'import json,sys;b=json.load(open(sys.argv[1]));print([ (s.get("key"),s.get("status"),s.get("detail","")[:80]) for s in b.get("steps",[]) if s.get("status") not in ("done","skipped")])' "$BODY" 2>/dev/null)"
  if [ -n "$PROJECT" ] && mine "$PROJECT"; then
    ok "a project of its own was created: $PROJECT"
  elif [ -n "$PROJECT" ]; then
    no "the project is one of the walk's own" "it is called $PROJECT; nothing more is done to it"; PROJECT=""
  else
    no "a project was created" "the run carries no project_id"
  fi
  fi
fi

# the sections below need a project. When one section is run alone, take the newest of the walk's own.
if [ -z "$PROJECT" ] && [ -n "$ONLY" ]; then
  ask GET /projects
  PROJECT="$("${PY[@]}" -c 'import json,sys;b=json.load(open(sys.argv[1]));print(next((p["project_id"] for p in b if str(p.get("project_id","")).startswith(sys.argv[2])),""))' "$BODY" "$PREFIX" 2>/dev/null)"
fi
latest() {                        # VERSION, OLDER and SHA, as the engine records them now — read, not written
  [ -n "$PROJECT" ] || return 0
  ask GET "/projects/$PROJECT"
  VERSION="$(of .versions.-1.version)"; OLDER="$(of .versions.-2.version)"
  cp "$BODY" "$TMP/project.json"
  [ -n "$VERSION" ] && { ask GET "/projects/$PROJECT/versions/$VERSION"; SHA="$(of .package.sha256)"; cp "$BODY" "$TMP/version.json"; }
  return 0
}
latest

# ── 3 · save: a draft, kept, and its checks given back at once ─────────────────────────────────────────────
if section 3 "save: what the analyst changes is kept as a draft, and checked on the spot"; then
  if [ -z "$PROJECT" ] || ! signed dev.user; then skip "save" "there is no project, or dev.user is not signed in"; else
  studio GET "/projects/$PROJECT/studio" "" dev.user
  holds "the Studio draws from one call, through Superset" "$([ "$CODE" = 200 ] && echo 0 || echo 1)" "answered $CODE"
  cp "$BODY" "$TMP/studio.json"
  # a change an analyst makes in the inspector: the description, and the first chart's title. No layout
  # move was made, so no layout is sent — the template's stays in force (ADR 0026: a title edit no longer
  # writes widths the commit's visual QA would refuse).
  "${PY[@]}" - "$TMP/studio.json" "$TMP/draft.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
spec = payload["spec"]
spec["dashboard"]["description"] = (spec["dashboard"].get("description") or "") + " — checked end to end."
if spec.get("components"):
    spec["components"][0]["title"] = (spec["components"][0].get("title") or "Chart") + " (checked)"
if payload.get("layout_of") != "specification":
    spec.pop("layout", None)
json.dump({"spec": spec, "token": payload.get("token") or "none"}, open(sys.argv[2], "w", encoding="utf-8"))
PY
  if [ ! -s "$TMP/draft.json" ]; then
    no "a title and a description changed in the inspector are kept" "the draft could not be built from the payload"
  else
    studio PUT "/projects/$PROJECT/draft" "$(cat "$TMP/draft.json")" dev.user
    DRAFT_TOKEN="$(of .token)"
    holds "a title and a description changed in the inspector are saved as a draft" \
      "$([ "$CODE" = 200 ] && [ -n "$DRAFT_TOKEN" ] && echo 0 || echo 1)" "answered $CODE: $(said_by)"
    # the save IS the validation: its answer carries the level-1 checks, so there is no Validate to press
    where 'any(isinstance(b.get(k), (dict, list)) for k in ("checks", "validation", "report"))' \
      && ok "and the save answers with its checks — there is no separate Validate" \
      || no "and the save answers with its checks" "$(head -c 300 "$BODY")"
    # the checks come as a report ({passed, summary}) or as a list of checks, each with its status
    where 'b.get("passed") is True or any((isinstance(b.get(k), dict) and (b[k].get("passed") is True or (b[k].get("summary") or {}).get("passed") is True)) or (isinstance(b.get(k), list) and all(isinstance(c, dict) and c.get("status") != "fail" and c.get("passed") is not False for c in b[k])) for k in ("checks", "validation", "report"))' \
      && ok "which passed" || no "which passed" "$(of .checks)$(of .validation)$(of .report)"
    # the same save again, with the token the page had BEFORE: refused, not merged in silence
    studio PUT "/projects/$PROJECT/draft" "$(cat "$TMP/draft.json")" dev.user
    holds "a save against an older draft is refused (409), never merged in silence" \
      "$(yes_if [ "$CODE" = 409 ])" "answered $CODE"
    studio POST "/projects/$PROJECT/propose" '{"request": "add a chart of the same metric by region"}' dev.user
    where 'isinstance(b.get("changes"), list) and b.get("summary") is not None' \
      && ok "the copilot answers a sentence with a proposal" \
      || no "the copilot answers a sentence with a proposal" "answered $CODE: $(head -c 300 "$BODY")"
    studio GET "/projects/$PROJECT/studio" "" dev.user
    if [ "$(of .token)" = "$DRAFT_TOKEN" ]; then
      ok "and the proposal did not change the draft: a proposal is not an edit"
    else
      no "a proposal must not change the draft" "the draft's token moved from $DRAFT_TOKEN to $(of .token)"
    fi
  fi
  fi
fi

# ── 4 · submit for review: one act commits and submits ──────────────────────────────────────────────────────
if section 4 "submit for review: the draft goes through the pipeline and becomes a version, In review"; then
  if [ -z "$PROJECT" ] || ! signed dev.user; then skip "submit" "there is no project, or dev.user is not signed in"; else
  BEFORE="$VERSION"
  printf '      %ssubmitting — the same twenty-two steps as any version%s\n' "$DIM" "$OFF"
  studio POST "/projects/$PROJECT/draft/commit" '{"comment": "end-to-end check: a title and a description"}' dev.user
  # The kit runs one generation at a time, and what the generation above left running (its tiles, its
  # read-back) or another person's run may still hold it: the page would say so, and the person try again.
  for _ in $(seq 1 60); do
    [ "$CODE" = 409 ] && said_by | grep -qi "running" || break
    sleep 10
    studio POST "/projects/$PROJECT/draft/commit" '{"comment": "end-to-end check: a title and a description"}' dev.user
  done
  holds "« Submit for review » starts the commit through the pipeline, not a write straight in" \
    "$([ "$CODE" = 200 ] || [ "$CODE" = 202 ] && echo 0 || echo 1)" "answered $CODE: $(said_by)"
  RUN_ID="$(of .run_id)"
  if [ -n "$RUN_ID" ]; then
    poll_run dev.user "$RUN_ID"
    where '.get("status") == "succeeded"' && ok "and that run went through" \
      || no "and that run went through" "$(of .status) $(of .error)"
  fi
  latest
  if [ -n "$VERSION" ] && [ "$VERSION" != "$BEFORE" ]; then
    ok "a version was cut: ${BEFORE:-no version} → $VERSION"
  else
    no "a version was cut" "the latest version is still ${VERSION:-none}"
  fi
  cp "$TMP/version.json" "$BODY"
  where '.get("status") == "READY_FOR_REVIEW"' && ok "and its gate is READY_FOR_REVIEW underneath" \
    || no "and its gate is READY_FOR_REVIEW underneath" "$(of .status)"
  where '.get("created_by") == "dev.user" and "dev.user" in (b.get("contributors") or [])' \
    && ok "submitted by dev.user, who is kept among its contributors" \
    || no "submitted by dev.user, who is kept among its contributors" "created_by $(of .created_by), contributors $(of .contributors)"
  [ -n "$SHA" ] && ok "with a package, sha256 ${SHA:0:16}…" || no "with a package" "the version records no package sha256"
  if signed lead.reviewer; then
    studio GET "/projects/$PROJECT/studio" "" lead.reviewer
    cp "$BODY" "$TMP/review.json"
    IFS='|' read -r STEP DETAIL GATE <<< "$(step_of "$TMP/review.json" "$VERSION")"
    [ "$(flat "$STEP")" = inreview ] && ok "the Studio shows lead.reviewer the step « $STEP »" \
      || no "the Studio shows the step « In review »" "step « $STEP », gate « $GATE »"
    case "$DETAIL" in *[Rr]eviewer*) ok "with « $DETAIL »" ;; *) no "with « Waiting for a reviewer »" "« $DETAIL »" ;; esac
    grep -q "$SHA" "$TMP/review.json" && ok "and the sha256 a decision will name" \
      || no "and the sha256 a decision will name" "the payload does not carry ${SHA:0:16}…"
    if [ -n "$OLDER" ]; then
      grep -q "Superseded by $VERSION" "$TMP/review.json" \
        && ok "the version it replaced, $OLDER, reads « Superseded by $VERSION », not In review" \
        || no "the version it replaced reads « Superseded by $VERSION »" "$(step_of "$TMP/review.json" "$OLDER")"
    fi
  fi
  fi
fi

# ── 5 · decide: the second person, and the people who may not ──────────────────────────────────────────────
# Every decision names the version and its package's sha256, and is sent as the person signed in — the body
# carries no user. What is tried first is what must be refused, while the version is still where it was.
APPROVE="/projects/$PROJECT/versions/$VERSION/decisions/approve"
if section 5 "decide: Approve for UAT, Approve for PROD, and who may not"; then
  if [ -z "$PROJECT" ] || [ -z "$VERSION" ] || [ -z "$SHA" ]; then skip "decide" "there is no version with a package"
  elif ! signed lead.reviewer; then skip "decide" "lead.reviewer is not signed in"; else
  # what Superset itself refuses: a page on another site, and a call without Superset's CSRF token
  studio POST "$APPROVE" "$(json_of target=UAT "sha256=$SHA" "comment=from another site")" lead.reviewer "http://elsewhere.example"
  holds "a decision sent from another site's page is refused (403)" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE: $(said_by)"
  studio POST "$APPROVE" "$(json_of target=UAT "sha256=$SHA" "comment=without the CSRF token")" lead.reviewer "$BI" no
  holds "and one without Superset's CSRF token" "$([ "$CODE" = 400 ] || [ "$CODE" = 403 ] && echo 0 || echo 1)" "answered $CODE"
  # what the engine refuses: a package that is not the one shown, a version that is not the latest
  studio POST "$APPROVE" "$(json_of target=UAT "sha256=$(printf '0%.0s' $(seq 1 64))" "comment=a stale page")" lead.reviewer
  holds "a decision naming another package is refused (409): this version changed since it was opened" \
    "$(yes_if [ "$CODE" = 409 ])" "answered $CODE: $(said_by)"
  if [ -n "$OLDER" ]; then
    studio POST "/projects/$PROJECT/versions/$OLDER/decisions/approve" "$(json_of target=UAT "sha256=$SHA" "comment=the superseded one")" lead.reviewer
    holds "and so is a decision on $OLDER, which $VERSION superseded (409)" "$(yes_if [ "$CODE" = 409 ])" "answered $CODE: $(said_by)"
  fi

  studio GET "/projects/$PROJECT/studio" "" lead.reviewer
  where 'any(k.startswith("may_approve") and v is True for d in [b, b.get("project") or {}, b.get("viewer") or {}] if isinstance(d, dict) for k, v in d.items())' \
    && ok "the Studio offers lead.reviewer a decision to take" \
    || no "the Studio offers lead.reviewer a decision to take" "no may_approve* flag is true in the payload"
  studio POST "$APPROVE" "$(json_of target=UAT "sha256=$SHA" "comment=end-to-end check: reviewed in the Studio")" lead.reviewer
  holds "lead.reviewer approves it for UAT, in the Studio" "$(yes_if [ "$CODE" = 200 ])" "answered $CODE: $(said_by)"
  latest; cp "$TMP/version.json" "$BODY"
  where '.get("status") == "UAT"' && ok "and it is in UAT in the same call: approved, its package verified, moved by system" \
    || no "and it is in UAT in the same call" "$(of .status)"
  studio GET "/projects/$PROJECT/studio" "" lead.reviewer; cp "$BODY" "$TMP/uat.json"
  IFS='|' read -r STEP DETAIL GATE <<< "$(step_of "$TMP/uat.json" "$VERSION")"
  [ "$(flat "$STEP")" = liveuat ] && ok "the step people see is « $STEP »" || no "the step people see is « Live · UAT »" "« $STEP » ($GATE)"

  # The requester, with their own correct password: four-eyes, whatever a policy file says.
  if signed dev.user; then
    studio POST "$APPROVE" "$(json_of target=PROD "sha256=$SHA" confirm=true "comment=approving my own work" "step_up=$(password_of dev.user)")" dev.user
    WHY="$(said_by)"; ANSWERED="$CODE"
    holds "dev.user's Approve for PROD is refused (403)" "$(yes_if [ "$ANSWERED" = 403 ])" "answered $ANSWERED: $WHY"
    said "$ANSWERED · $WHY"
    # The sentence is the engine's: in the refusal when the call reached it, and in the Studio's payload,
    # which is what the page prints in place of the button. Superset may refuse first at its own door
    # (can_decide), and then says only « Forbidden ».
    studio GET "/projects/$PROJECT/studio" "" dev.user
    SHOWN="$(of .project.why_not.approve_prod)"
    FOUR_EYES="four.?eyes|another (reviewer|person)|second person|submitted (this|it|version)|you (made|saved|asked|created|worked)|contributor|requester|own (work|version)|did not make it|who did not"
    if printf '%s\n%s' "$WHY" "$SHOWN" | grep -qiE "$FOUR_EYES"; then
      ok "and the reason given is four-eyes: whoever made a version never approves it"
    else
      no "and the reason given is four-eyes: whoever made a version never approves it" \
        "the refusal said « $WHY »; the Studio tells dev.user « $SHOWN »"
    fi
    [ -n "$SHOWN" ] && said "the Studio tells dev.user: $SHOWN"
  fi
  # The release manager publishes; approving is no longer theirs.
  if signed release.manager; then
    studio POST "$APPROVE" "$(json_of target=PROD "sha256=$SHA" confirm=true "comment=approving as the publisher" "step_up=$(password_of release.manager)")" release.manager
    WHY="$(said_by)"
    if [ "$CODE" = 403 ] && printf '%s' "$WHY" | grep -qiE "capabilit|approve_prod|bi\.approve|not allowed|may not|role"; then
      ok "release.manager's Approve for PROD is refused (403), for capability"; said "403 · $WHY"
    else
      no "release.manager's Approve for PROD is refused (403), for capability" "answered $CODE: $WHY"
    fi
  fi
  # lead.reviewer, as production asks it: a confirmation, a comment, and the password typed again
  studio POST "$APPROVE" "$(json_of target=PROD "sha256=$SHA" "comment=checked in UAT" "step_up=$(password_of lead.reviewer)")" lead.reviewer
  holds "Approve for PROD without the confirmation is refused" "$(yes_if [ "${CODE:0:1}" = 4 ])" "answered $CODE"
  studio POST "$APPROVE" "$(json_of target=PROD "sha256=$SHA" confirm=true "comment=checked in UAT" "step_up=not-$(password_of lead.reviewer)")" lead.reviewer
  holds "and with a wrong password (401), the secret kept out of the answer" \
    "$([ "$CODE" = 401 ] && ! grep -qF "not-$(password_of lead.reviewer)" "$RAW" && echo 0 || echo 1)" "answered $CODE: $(said_by)"
  studio POST "$APPROVE" "$(json_of target=PROD "sha256=$SHA" confirm=true "comment=end-to-end check: the charts read back in UAT" "step_up=$(password_of lead.reviewer)")" lead.reviewer
  holds "lead.reviewer approves it for PROD, confirmed, with a comment and the password" "$(yes_if [ "$CODE" = 200 ])" "answered $CODE: $(said_by)"
  latest; cp "$TMP/version.json" "$BODY"
  where '.get("status") == "APPROVED_FOR_PROD"' && ok "and it stops there: approved for PROD, neither certified nor published" \
    || no "and it stops at APPROVED_FOR_PROD" "$(of .status)"
  studio GET "/projects/$PROJECT/studio" "" release.manager; cp "$BODY" "$TMP/approved.json"
  IFS='|' read -r STEP DETAIL GATE <<< "$(step_of "$TMP/approved.json" "$VERSION")"
  case "$(flat "$STEP"):$DETAIL" in
    liveuat:*lead.reviewer*) ok "release.manager sees « $STEP » — « $DETAIL »" ;;
    *) no "release.manager sees « Live · UAT » — approved for PROD by lead.reviewer, waiting to be published" "« $STEP » — « $DETAIL »" ;;
  esac
  fi
fi

# ── 6 · publish: what reaches the audience, by a third person ──────────────────────────────────────────────
PUBLISH="/projects/$PROJECT/versions/$VERSION/publish"
if section 6 "publish: release.manager puts it in front of its audience, as a polled run"; then
  if [ -z "$PROJECT" ] || [ -z "$SHA" ] || ! signed release.manager; then skip "publish" "there is no approved version, or release.manager is not signed in"; else
  BODY_PUB="$(json_of target=PROD "sha256=$SHA" "step_up=$(password_of release.manager)")"
  # Two at once, as two tabs would: the engine takes its lock without waiting, so one runs and one is told.
  # (the one in the background keeps files of its own: two answers written into one would be neither)
  ( RAW="$TMP/pub.a"; BODY="$TMP/pub.a.body"; studio POST "$PUBLISH" "$BODY_PUB" release.manager
    printf '%s' "$CODE" > "$TMP/pub.a.code" ) &
  first=$!
  sleep 0.3
  studio POST "$PUBLISH" "$BODY_PUB" release.manager; printf '%s' "$CODE" > "$TMP/pub.b.code"; cp "$RAW" "$TMP/pub.b"
  wait "$first"
  A="$(cat "$TMP/pub.a.code")"; B="$(cat "$TMP/pub.b.code")"
  RUN_RAW=""; BUSY_RAW=""
  [ "$A" = 202 ] && { RUN_RAW="$TMP/pub.a"; BUSY_RAW="$TMP/pub.b"; BUSY="$B"; }
  [ "$B" = 202 ] && [ -z "$RUN_RAW" ] && { RUN_RAW="$TMP/pub.b"; BUSY_RAW="$TMP/pub.a"; BUSY="$A"; }
  holds "« Publish to PROD » answers 202 and a run to follow" "$(yes_if [ -n "$RUN_RAW" ])" "answered $A and $B: $(head -c 200 "$TMP/pub.a") $(head -c 200 "$TMP/pub.b")"
  if [ -n "$RUN_RAW" ]; then
    cp "$BUSY_RAW" "$RAW"
    if [ "$BUSY" = 409 ]; then ok "and a second publish sent at the same moment is answered 409"; said "409 · $(said_by)"
    else no "and a second publish sent at the same moment is answered 409" "answered $BUSY: $(said_by)"; fi
    "${PY[@]}" -c 'import json,sys;b=json.load(open(sys.argv[1]));b=b.get("result",b);print(b.get("run_id") or b.get("id") or "")' "$RUN_RAW" > "$TMP/pub.run" 2>/dev/null
    RUN_ID="$(cat "$TMP/pub.run")"
    if [ -n "$RUN_ID" ]; then
      poll_run release.manager "$RUN_ID" 120
      where '.get("status") == "succeeded"' && ok "the run is polled until it says it succeeded" \
        || no "the run is polled until it says it succeeded" "$(of .status) $(of .error)"
    else
      no "the 202 names its run" "$(head -c 300 "$RUN_RAW")"
    fi
  fi
  latest; cp "$TMP/version.json" "$BODY"
  where '.get("status") == "PROD"' && ok "the version's gate is PROD" || no "the version's gate is PROD" "$(of .status)"
  studio GET "/projects/$PROJECT/studio" "" dev.user; cp "$BODY" "$TMP/prod.json"
  IFS='|' read -r STEP DETAIL GATE <<< "$(step_of "$TMP/prod.json" "$VERSION")"
  [ "$(flat "$STEP")" = liveprod ] && ok "$PROJECT $VERSION is at the step « $STEP »" \
    || no "the version is at the step « Live · PROD »" "« $STEP » ($GATE)"
  ask GET "/projects/$PROJECT/changes"
  where '.get("same_as_validated") is True' && ok "and what Superset holds is what was validated — nothing drifted" \
    || no "and what Superset holds is what was validated" "$(of .why_not)"
  fi
fi

# ── 7 · the trail: what was decided, by whom, from where ───────────────────────────────────────────────────
if section 7 "the trail: four records, three people, one chain"; then
  if [ -z "$PROJECT" ] || [ -z "$VERSION" ]; then skip "the trail" "there is no version"; else
  ask GET /audit/verify "" lead.reviewer
  where '.get("ok") is True' && ok "the audit trail's chain is intact, record by record ($(of .records) records)" \
    || no "the audit trail's chain is intact" "$(head -c 300 "$BODY")"
  ask GET "/audit?project_id=$PROJECT&limit=2000" "" lead.reviewer
  cp "$BODY" "$TMP/trail.json"
  "${PY[@]}" - "$TMP/trail.json" "$VERSION" "$SHA" > "$TMP/trail.txt" <<'PY'
import json, sys
records, version, sha = json.load(open(sys.argv[1], encoding="utf-8")), sys.argv[2], sys.argv[3]
def target_of(r):
    a = r.get("action") or ""
    return "PROD" if "PROD" in a else "UAT" if "UAT" in a else ((r.get("deployment") or {}).get("target") or (r.get("detail") or {}).get("target") or "")
acts = {
    "submit": lambda r: r["action"].startswith(("commit:studio_draft", "version:ready_for_review", "submit", "decision:submit")),
    "approve UAT": lambda r: "approv" in r["action"] and target_of(r) == "UAT",
    "approve PROD": lambda r: "approv" in r["action"] and target_of(r) == "PROD",
    "publish": lambda r: "publish" in r["action"] and target_of(r) in ("PROD", ""),
}
people = set()
for name, test in acts.items():
    found = [r for r in records if isinstance(r, dict) and r.get("action") and test(r) and r.get("outcome", "ok") == "ok"
             and r.get("version") == version and r.get("sha256") == sha and r.get("channel") == "Superset"]
    if found:
        r = found[-1]
        people.add(r.get("user"))
        print(f"ok|{name}|{r['action']} · {r.get('user')} · channel {r.get('channel')} · v{r.get('version')} · {str(r.get('sha256'))[:16]}…")
    else:
        near = [r for r in records if isinstance(r, dict) and r.get("action") and test(r)]
        last = near[-1] if near else {}
        print(f"no|{name}|nearest: {last.get('action')} · {last.get('user')} · channel {last.get('channel')} · "
              f"v{last.get('version')} · sha {str(last.get('sha256'))[:16]} · {last.get('outcome')}")
print(f"people|{len(people)}|{', '.join(sorted(p for p in people if p))}")
refused = [r for r in records if isinstance(r, dict) and r.get("outcome") == "refused" and r.get("user") == "release.manager"
           and "approv" in (r.get("action") or "")]
print(f"{'ok' if refused else 'no'}|refusal|{(refused[-1]['action'] + ' · ' + str((refused[-1].get('detail') or {}).get('reason') or '')[:120]) if refused else 'none recorded'}")
PY
  while IFS='|' read -r verdict what line; do
    case "$verdict:$what" in
      people:*) [ "$what" = 3 ] && ok "three distinct people decided: $line" \
                  || no "three distinct people decided" "$what: $line" ;;
      ok:refusal) ok "and release.manager's refused attempt is in the trail too"; said "$line" ;;
      no:refusal) no "and release.manager's refused attempt is in the trail too" "$line" ;;
      ok:*) ok "« $what » is recorded from Superset, naming the version and its sha256"; said "$line" ;;
      no:*) no "« $what » is recorded from Superset, naming the version and its sha256" "$line" ;;
    esac
  done < "$TMP/trail.txt"
  ask GET /audit "" dev.user
  holds "somebody who may not read the trail is refused it" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE"
  fi
fi

# ── 8 · export: the package a version IS ──────────────────────────────────────────────────────────────────
if section 8 "export: the .ssbi package, downloaded from the Studio"; then
  if [ -z "$PROJECT" ] || [ -z "$VERSION" ] || ! signed dev.user; then skip "export" "there is no version, or dev.user is not signed in"; else
  CODE="$(curl -sS -m 300 -o "$TMP/package.ssbi" -w '%{http_code}' -b "$TMP/jar.dev.user" \
    "$EXT/projects/$PROJECT/versions/$VERSION/package" 2>/dev/null)" || CODE=000
  holds "the version exports as one file" "$([ "$CODE" = 200 ] && [ -s "$TMP/package.ssbi" ] && echo 0 || echo 1)" \
    "answered $CODE"
  if [ -s "$TMP/package.ssbi" ]; then
    "${PY[@]}" - "$TMP/package.ssbi" "$TMP/inside.txt" 2>"$TMP/zip.err" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    open(sys.argv[2], "w").write("\n".join(sorted(z.namelist())))
PY
    if [ ! -s "$TMP/inside.txt" ]; then
      no "the package is a file a person can open" "$(tail -2 "$TMP/zip.err" | tr '\n' ' ')"
    else
    # The names are the ones lifecycle.build_package writes: the manifest is YAML, and the specification is
    # the dashboard's own dashboards/<id>.spec.yaml, so it is matched by its shape rather than one fixed name.
    for wanted in "manifest.yaml|^manifest\.yaml$" \
                  "the dashboard's specification|^dashboards/[^/]+\.spec\.yaml$" \
                  "superset/dashboard_export.zip|^superset/dashboard_export\.zip$"; do
      if grep -qE "${wanted#*|}" "$TMP/inside.txt"; then
        ok "it carries ${wanted%%|*}"
      else
        no "it carries ${wanted%%|*}" "$(head -c 300 "$TMP/inside.txt" | tr '\n' ' ')"
      fi
    done
    grep -qE "validation" "$TMP/inside.txt" && ok "and the validation that passed" \
      || no "and the validation that passed"
    # The version records the whole file's digest as package.sha256 (lifecycle.build_package), and the
    # download serves that same stored file, so the two must agree byte for byte.
    HERE_SUM="$("${PY[@]}" -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$TMP/package.ssbi")"
    [ "$SHA" = "$HERE_SUM" ] && ok "and the file is the one every decision named (sha256)" \
      || no "the package is not the file the decisions named" "recorded $SHA, got $HERE_SUM"
    fi
  fi
  fi
fi

# ── 9 · deploy: Publish to <target>, when there is another Superset ───────────────────────────────────────
# This walk never starts one: `bash ai-bi.sh run-target` is a second Superset, and it is the person's to start.
if section 9 "deploy: « Publish to <target> », and what was read back"; then
  if ! signed release.manager; then skip "deploy" "release.manager is not signed in"; else
  studio GET /targets "" release.manager
  holds "the Studio says where a version may go" "$(yes_if [ "$CODE" = 200 ])" "answered $CODE"
  # a target the Studio may publish to; one named « from the command line only » is not offered there
  TARGET="$("${PY[@]}" -c 'import json,sys;b=json.load(open(sys.argv[1]));print(next((t["name"] for t in b if t.get("from_studio", True) is not False),""))' "$BODY" 2>/dev/null)"
  if [ -z "$TARGET" ] && [ "$(of . len)" -gt 0 ] 2>/dev/null; then
    skip "« Publish to <target> », end to end" "every target configured here is published to from the command line only"
  elif [ -z "$TARGET" ]; then
    skip "« Publish to <target> », end to end" "no other Superset is configured for this kit — the walk does not start one (bash ai-bi.sh run-target is yours to run), or name a real one with AIBI_TARGET_<NAME>_URL in the engine's environment"
  elif [ -z "$PROJECT" ] || [ -z "$SHA" ]; then
    skip "« Publish to <target> », end to end" "there is no version to publish"
  else
    ok "a target is configured: $TARGET"
    if [ "$WAIT_FOR_RUN" = 1 ]; then
      printf '      %swaiting for the run environment to answer%s\n' "$DIM" "$OFF"
      for _ in $(seq 1 60); do
        curl -sS -m 10 -o /dev/null "$RUN_HOST/health" 2>/dev/null && break || sleep 5
      done
    fi
    if [ -n "$OLDER" ]; then
      studio POST "/projects/$PROJECT/versions/$OLDER/publish" "$(json_of "target=$TARGET" "sha256=$SHA" "step_up=$(password_of release.manager)")" release.manager
      holds "a version nobody approved is refused, in words a person can act on" \
        "$(yes_if [ "${CODE:0:1}" = 4 ])" "answered $CODE: $(said_by)"
    fi
    printf '      %spublishing %s to %s — import, repoint, grant, and then read every chart back%s\n' \
      "$DIM" "$VERSION" "$TARGET" "$OFF"
    studio POST "$PUBLISH" "$(json_of "target=$TARGET" "sha256=$SHA" "step_up=$(password_of release.manager)")" release.manager
    holds "the approved version is sent there, as a run" "$([ "$CODE" = 202 ] || [ "$CODE" = 200 ] && echo 0 || echo 1)" "answered $CODE: $(said_by)"
    RUN_ID="$(of .run_id)"
    [ -n "$RUN_ID" ] && poll_run release.manager "$RUN_ID" 120
    where '.get("status") == "succeeded"' && ok "and the deployment says it succeeded" \
      || no "and the deployment says it succeeded" "$(of .error) $(of .steps)"
    where 'all(c.get("status") != "fail" for c in (b.get("checks") or (b.get("result") or {}).get("checks") or []))' \
      && ok "and nothing failed in what was read back" || no "something failed in what was read back" "$(of .checks)"
    studio GET "/projects/$PROJECT/deployments" "" release.manager
    where 'len(b) > 0 and b[-1].get("status") == "succeeded"' \
      && ok "and the project remembers where it has been" \
      || no "and the project remembers where it has been" "$(head -c 200 "$BODY")"
  fi
  fi
fi

# ── 10 · import: the package is Superset's own export, and nothing else ──────────────────────────────────
if section 10 "import: what is in the package is what Superset itself imports"; then
  if [ ! -s "$TMP/package.ssbi" ]; then
    skip "the package can be imported by hand too" "no package was exported in this run (--only 8 first)"
  else
    "${PY[@]}" - "$TMP/package.ssbi" "$TMP/export.txt" <<'PY'
import io, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as outer:
    inner = io.BytesIO(outer.read("superset/dashboard_export.zip"))
with zipfile.ZipFile(inner) as z:
    open(sys.argv[2], "w").write("\n".join(sorted(z.namelist())))
PY
    if [ -s "$TMP/export.txt" ]; then
      ok "the package carries Superset's own export, readable on its own"
      for wanted in metadata.yaml dashboards/ charts/ datasets/ databases/; do
        grep -q "$wanted" "$TMP/export.txt" && ok "with $wanted, as Superset's importer expects" \
          || no "with $wanted" "$(tr '\n' ' ' < "$TMP/export.txt" | head -c 300)"
      done
    else
      no "the package carries Superset's own export" "superset/dashboard_export.zip could not be read"
    fi
  fi
fi

# ── 11 · the gateway's limits: what each of Superset's tokens may and may not do ──────────────────────────
if section 11 "the gateway: what Superset's tokens open, and what they do not"; then
  CODE="$(curl -sS -m 30 -o "$BODY" -w '%{http_code}' "$ENGINE/projects" 2>/dev/null)" || CODE=000
  holds "the engine answers nobody without a token" "$(yes_if [ "$CODE" = 401 ])" "answered $CODE"
  as_superset GET /projects
  holds "Superset's gateway token opens the projects" "$(yes_if [ "$CODE" = 200 ])" "answered $CODE"
  as_superset GET /audit lead.reviewer
  holds "and nothing of the audit trail: that is the command line's" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE"
  if [ -n "$PROJECT" ] && [ -n "$VERSION" ]; then
    # Its version is in PROD by now: even a wrongly opened door would have nothing left to approve.
    as_superset POST "/projects/$PROJECT/versions/$VERSION/decisions/approve" lead.reviewer
    holds "and none of the routes that decide" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE"
    as_superset POST "/projects/$PROJECT/versions/$VERSION/publish" release.manager
    holds "publishing included" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE"
    as_superset POST "/projects/$PROJECT/versions/$VERSION/deploy" release.manager
    holds "and deploying is no longer the gateway's either" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE"
  fi
  if [ -n "$DECIDER" ]; then
    as_superset GET /projects lead.reviewer "$DECIDER"
    holds "the decision token opens nothing but the decisions" "$(yes_if [ "$CODE" = 403 ])" "answered $CODE"
  else
    skip "the decision token opens nothing but the decisions" "AIBI_SUPERSET_DECISION_TOKEN is not in .env"
  fi
  if signed lead.reviewer && [ -n "$PROJECT" ] && [ -n "$VERSION" ]; then
    studio GET "/projects/$PROJECT/versions/$VERSION/decisions/approve" "" lead.reviewer
    holds "a decision is never taken by a GET" "$(yes_if [ "${CODE:0:1}" = 4 ])" "answered $CODE"
  fi
  CODE="$(curl -sS -m 30 -o /dev/null -w '%{http_code}' "$BI/sharpsight/studio-assets/studio.js" 2>/dev/null)" || CODE=000
  case "$CODE" in
    200) ok "Superset serves the Studio's own files" ;;
    302|401) ok "Superset serves the Studio's own files to somebody signed in (it answered $CODE)" ;;
    *) no "Superset serves the Studio's own files to somebody signed in" "an anonymous caller got $CODE, where the Studio's pages send them to the login (302)" ;;
  esac
  if [ -n "$PROJECT" ]; then
    CODE="$(curl -sS -m 30 -o /dev/null -w '%{http_code}' "$BI/sharpsight/studio/$PROJECT/" 2>/dev/null)" || CODE=000
    case "$CODE" in
      302|401) ok "and the Studio page itself only to somebody signed in" ;;
      200) no "the Studio page answered an anonymous caller" "it must be behind Superset's own login" ;;
      *) no "the Studio page is behind Superset's login" "answered $CODE" ;;
    esac
  fi
fi

# ── 12 · the suites: the engine's own, and the Studio's in a browser ─────────────────────────────────────
if section 12 "the suites: the engine's own tests, and the Studio's in a browser"; then
  if command -v docker >/dev/null 2>&1; then
    if docker compose -p sharpsight-superset-devkit -f docker-compose.yaml -f docker-compose.ai-bi.yaml \
         exec -T sharpsight-ai-bi sh -c 'cd /app && python -m pytest -q' > "$TMP/pytest.txt" 2>&1; then
      ok "the engine's own tests pass inside its container ($(grep -oE '[0-9]+ passed[^"]*' "$TMP/pytest.txt" | tail -1))"
    else
      no "the engine's own tests pass inside its container" "$(tail -5 "$TMP/pytest.txt" | tr '\n' ' ')"
    fi
  else
    skip "the engine's own tests" "docker is not on PATH"
  fi
  if "${PY[@]}" -c 'import playwright' >/dev/null 2>&1; then
    if "${PY[@]}" studio/web/preview.py --check > "$TMP/studio.txt" 2>&1; then
      ok "the Studio keeps its $(grep -c '✓' "$TMP/studio.txt") promises in a real browser"
    else
      no "the Studio keeps its promises in a browser" "$(grep '✗' "$TMP/studio.txt" | head -3 | tr '\n' ' ')"
    fi
  else
    skip "the Studio's own browser harness" "playwright is not installed here (pip install playwright && playwright install chromium)"
  fi
fi

# ── the guard's second half: what must be as it was ──────────────────────────────────────────────────────
printf '\n%sthe guard: what this walk must not have touched%s\n' "$BOLD" "$OFF"
guard_read "$TMP/guard.after"
CHANGED="$("${PY[@]}" - "$TMP/guard.before" "$TMP/guard.after" <<'PY'
import sys
def load(path):
    return dict(line.rstrip("\n").split("|", 1) for line in open(path, encoding="utf-8") if "|" in line)
before, after = load(sys.argv[1]), load(sys.argv[2])
for key, value in before.items():
    if key.startswith(("project ", "projects")) and after.get(key) != value:
        print(f"{key} changed")
    if key.startswith("volume ") and key not in after:
        print(f"{key} is gone")
for key in after:
    if key.startswith("running ") and key not in before:
        print(f"{key[8:]} was started")
PY
)"
CEM="$(grep -c '^project cem-' "$TMP/guard.before")"
if printf '%s' "$CHANGED" | grep -q 'project\|projects'; then
  no "no cem-* project was modified" "$(printf '%s' "$CHANGED" | grep 'project' | tr '\n' ';')"
else ok "no cem-* project was modified ($CEM read before and after, version by version)"; fi
if printf '%s' "$CHANGED" | grep -q '^volume'; then
  no "no volume was deleted" "$(printf '%s' "$CHANGED" | grep '^volume' | tr '\n' ';')"
else ok "no volume was deleted ($(grep -c '^volume ' "$TMP/guard.before") there before, all there after)"; fi
if printf '%s' "$CHANGED" | grep -q 'was started'; then
  no "the run environment was not started" "$(printf '%s' "$CHANGED" | grep 'was started' | tr '\n' ';')"
else ok "the run environment was not started by this walk"; fi

# ── the tally ────────────────────────────────────────────────────────────────────────────────────────────
printf '\n%s%d kept · %d broken · %d not tried%s\n' "$BOLD" "$PASSED" "$FAILED" "$SKIPPED" "$OFF"
[ -n "$PROJECT" ] && printf '%sthe project this left behind: %s %s — %s/sharpsight/studio/%s/%s\n' \
  "$DIM" "$PROJECT" "${VERSION:-}" "$BI" "$PROJECT" "$OFF"
[ "$FAILED" = 0 ] || exit 1
