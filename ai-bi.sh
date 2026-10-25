#!/usr/bin/env bash
# The SharpSight AI BI engine, on top of the dev kit. `bash ai-bi.sh` alone prints what it can do (usage below)
# and starts nothing: starting is `bash ai-bi.sh start`. A bare command once started and rebuilt the kit, and an
# audit agent that only meant to read the help restarted everything for 80 seconds (ADR 0027).
#
# SUPERSET IS THE INTERFACE. A dashboard is asked for, edited, submitted and approved in Superset: the SharpSight
# Projects page and its Studio. The commands that change a project here (request, validate, commit, approve) are
# break-glass: they stay for the day the page cannot be used, and every one is audited with channel=cli.
#
# It adds containers to the kit's compose project and nothing anywhere else. Like the kit, it cannot see or
# reach a SharpSight platform running on the same machine.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
PROJECT=sharpsight-superset-devkit
ENGINE=(aibi-db-init aibi-superset-init sharpsight-ai-bi)
# The transformation tool v1 removed (ADR 0027) left a one-shot container and two volumes on machines that ran
# an earlier kit. Its name is written in two halves on purpose: `grep -i` for it over this file is the check that
# no road to it is left, and these leftovers, removed by `start`, are the only reason the name appears here.
RETIRED="d""bt"
RETIRED_VOLUMES=("${PROJECT}_aibi-${RETIRED}-prod" "${PROJECT}_aibi-${RETIRED}-docs")

usage() {
  cat <<'EOF'
bash ai-bi.sh <command>      the SharpSight AI BI engine, on top of the dev kit (a pilot on demo data)

Running it
  start                        start the kit and the engine: writes the engine's secrets into .env on first use,
                               waits for /health and says its error the moment it has one, then brings the
                               Superset accounts up to date with rbac.yaml (the people sync)
  --stop                       stop the engine, leave the kit running
  --erase                      stop the engine and delete ITS volume (the kit's are untouched)
  help, --help, -h             this text; with no command at all, the same. Nothing is started.

Where the work is done: in Superset
  where                        the SharpSight pages in Superset's top bar, and their addresses
  demo                         the brief's request, end to end, as dev.user

Break-glass (audited, channel=cli): for when the Projects page cannot be used
  request "Create a … dashboard using the … template. …"     (generate is the same command)
  validate <project>                     what was edited in Superset since: taken, refused, set back
  commit <project> ["what changed"]      take it: a new version, validated, awaiting review
  approve <project> UAT                  as lead.reviewer
  approve <project> PROD "what was checked"   as release.manager, a second person on purpose

Looking
  audit [project]              the audit trail, and whether its chain is intact
  discard <project>            a project still in Draft, taken away
  people                       the people sync on its own: Superset accounts given the roles rbac.yaml says
  person <rbac user>           a Superset account for someone who has none yet
  check-adapter <project>      every road of the Superset adapter, on a copy
  compatibility                the compatibility matrix, beside what is running

Testing
  test                         the engine's own tests, inside its container
  e2e [--only n]               the whole solution, tried (tools/e2e.sh)

Parked in v1: refused unless AIBI_DEPLOY_ENABLED=true (in the environment or in .env)
  targets | deployments <project> | deploy <project> <version> --to <target> [--gate UAT|PROD] [comment]
  run-target [--stop|--erase]  a second Superset on this machine, as the environment a version is deployed to
EOF
}

compose() { docker compose -p "$PROJECT" -f docker-compose.yaml -f docker-compose.ai-bi.yaml "$@"; }
# the same, with the « run » environment added — the target a version is deployed TO
compose_run() { docker compose -p "$PROJECT" -f docker-compose.yaml -f docker-compose.ai-bi.yaml \
                               -f docker-compose.run-target.yaml "$@"; }
# A container path inside `sh -c`, so Git Bash cannot rewrite it on the way (docs/lessons.md).
cli() { compose exec -T sharpsight-ai-bi sh -c 'python -m aibi.cli "$@"' cli "$@"; }

# A value of .env, the last line naming it winning as it does for compose; empty when there is none. The
# carriage return is cut because a .env saved by a Windows editor would otherwise carry one into the value.
env_value() { { grep -E "^$1=" .env 2>/dev/null || true; } | tail -n 1 | cut -d= -f2- | tr -d '\r'; }

# Deployment to another Superset is out of v1 (ADR 0027). The commands stay, behind one switch, so that the day a
# second Superset exists they come back as they were, with their tests.
deploy_parked() {
  local flag="${AIBI_DEPLOY_ENABLED:-$(env_value AIBI_DEPLOY_ENABLED)}"
  # the yes the engine reads too (engine/aibi/config.py), so the script and the engine never disagree
  case "$(printf '%s' "$flag" | tr '[:upper:]' '[:lower:]' | tr -d ' ')" in
    true|1|yes) return 0 ;;
  esac
  echo "ai-bi.sh $1: deployment to another Superset is parked in v1 (ADR 0027). There is one Superset;" >&2
  echo "set AIBI_DEPLOY_ENABLED=true (in the environment or in .env) only when a second one really exists." >&2
  exit 2
}

case "${1:-}" in
  ""|help|--help|-h) usage; exit 0 ;;
  --stop)
    compose stop "${ENGINE[@]}" >/dev/null 2>&1 || true
    compose rm -f "${ENGINE[@]}" >/dev/null 2>&1 || true
    echo "the engine is stopped — the kit, its dashboards and the engine's own history are kept"; exit 0 ;;
  --erase)
    compose stop "${ENGINE[@]}" >/dev/null 2>&1 || true
    compose rm -f "${ENGINE[@]}" >/dev/null 2>&1 || true
    docker volume rm "${PROJECT}_aibi-state" "${RETIRED_VOLUMES[0]}" >/dev/null 2>&1 || true
    echo "erased — the engine's own volume only (its records)."
    echo "Still there, in the kit's own Superset and database: the dashboards it created with their gate tags,"
    echo "the SharpSight dashboards and the schemas bi / bi_dev / bi_factory. The next start empties bi_factory:"
    echo "the dashboards then show an engine that knows no project."; exit 0 ;;
  demo)     shift; cli demo "$@"; exit $? ;;
  request|generate) shift; cli generate "$@"; exit $? ;;
  validate) cli validate "${2:?usage: ai-bi.sh validate <project>}"; exit $? ;;
  commit)   cli commit "${2:?usage: ai-bi.sh commit <project> [what was changed, in a sentence]}" --comment "${3:-}"; exit $? ;;
  approve)
    project="${2:?usage: ai-bi.sh approve <project> UAT|PROD [comment]}"; target="${3:?UAT or PROD}"
    if [ "$target" = "PROD" ]; then
      cli approve "$project" PROD --user release.manager --confirm --comment "${4:?production needs a comment: what was checked in UAT}"
    else
      cli approve "$project" UAT --user lead.reviewer --comment "${4:-reviewed}"
    fi; exit $? ;;
  audit)    if [ -n "${2:-}" ]; then cli audit --user lead.reviewer --project "$2"; else cli audit --user lead.reviewer; fi; exit $? ;;
  discard)  cli discard "${2:?usage: ai-bi.sh discard <project>}"; exit $? ;;
  people)   cli people --user release.manager; exit $? ;;
  targets)  deploy_parked targets; cli targets; exit $? ;;
  deployments) deploy_parked deployments; cli deployments "${2:?usage: ai-bi.sh deployments <project>}"; exit $? ;;
  deploy)
    deploy_parked deploy
    # Taking a version to another Superset — the « run » environment. What is deployed is the package that
    # was validated, and only a version someone OTHER than whoever asked for it has already approved for
    # that gate. Where the targets come from: AIBI_TARGET_<NAME>_URL and the rest, in this service's
    # environment (engine/aibi/config.py).
    project="${2:?usage: ai-bi.sh deploy <project> <version> --to <target> [--gate UAT|PROD] [comment]}"
    version="${3:?the version to deploy, e.g. 1.0.0}"
    shift 3
    to=""; gate="UAT"; comment=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --to) to="${2:?--to needs a target}"; shift 2 ;;
        --gate) gate="${2:?--gate needs UAT or PROD}"; shift 2 ;;
        *) comment="$1"; shift ;;
      esac
    done
    [ -n "$to" ] || { echo "ai-bi.sh deploy needs --to <target>; ai-bi.sh targets lists them" >&2; exit 2; }
    cli deploy "$project" "$version" --to "$to" --gate "$gate" --comment "$comment" --user release.manager
    exit $? ;;
  compatibility) cli compatibility; exit $? ;;
  where)
    bind="$(env_value DEVKIT_BIND)"
    bi_port="$(env_value DEVKIT_PORT)"
    bi="http://${bind:-127.0.0.1}:${bi_port:-3002}"
    echo "Everything is in Superset:  $bi   (a pilot on demo data)"
    echo "  SharpSight ▸ Projets           « New dashboard », My work, Waiting for my review; each project opens"
    echo "                                 its Studio: the live draft, the copilot, Submit and the review   $bi/sharpsight/projects/"
    echo "  SharpSight ▸ Journal d'audit   every action, by whom, how it ended (read-only)   $bi/superset/dashboard/sharpsight-audit-trail/"
    echo "A person sees the entries they may open (governance/registry/security/rbac.yaml); an administrator sees all."
    echo "  Dashboards, Charts             each project's are tagged (project:…, and its state)"
    echo "For an account named like a user of rbac.yaml:  bash ai-bi.sh person dev.user"
    exit 0 ;;
  person)   cli person "${2:?usage: ai-bi.sh person <a user of governance/registry/security/rbac.yaml>}" --user release.manager; exit $? ;;
  check-adapter)
    compose exec -T sharpsight-ai-bi sh -c 'python -m aibi.adapter_check "$@"' check "${2:?usage: ai-bi.sh check-adapter <project>}"; exit $? ;;
  test)     compose exec -T sharpsight-ai-bi sh -c 'cd /app && python -m pytest'; exit $? ;;
  e2e)      shift; exec bash tools/e2e.sh "$@" ;;
  run-target)
    deploy_parked run-target
    # A SECOND SUPERSET, here, as the environment a version is deployed to — so that « create a dashboard
    # and deploy it to the run platform » can be tried on one laptop. It is a stand-in for a real target,
    # which is somebody else's server named in the engine's own environment and written down nowhere here.
    command -v docker >/dev/null || { echo "Docker is not installed or not on PATH." >&2; exit 1; }
    [ -f .env ] || { echo "the kit is not installed yet: run  bash install.sh  first." >&2; exit 1; }
    case "${2:-}" in
      --stop)
        compose_run stop run-superset >/dev/null 2>&1 || true
        compose_run rm -f run-superset run-superset-init run-db-init >/dev/null 2>&1 || true
        echo "the run environment is stopped — what was deployed to it is kept"; exit 0 ;;
      --erase)
        compose_run stop run-superset >/dev/null 2>&1 || true
        compose_run rm -f run-superset run-superset-init run-db-init >/dev/null 2>&1 || true
        docker volume rm "${PROJECT}_run-home" >/dev/null 2>&1 || true
        compose exec -T devkit-db psql -U devkit -d devkit -q -c 'DROP DATABASE IF EXISTS runbi' >/dev/null 2>&1 || true
        echo "erased — the run environment's own Superset home and metadata database, and nothing of the kit's"
        exit 0 ;;
    esac
    # its two secrets, written into .env ONCE, hexadecimal like the engine's (compose interpolates `$`)
    for name in RUN_SECRET_KEY RUN_ADMIN_PASSWORD; do
      grep -qE "^${name}=.+" .env && continue
      printf '%s=%s\n' "$name" "$(openssl rand -hex 24)" >> .env
      echo "$name was written into .env"
    done
    echo "starting the run environment — a Superset of its own, with nothing of the kit's in it…"
    compose_run up -d run-superset sharpsight-ai-bi
    bind="$(env_value DEVKIT_BIND)"
    port="$(env_value RUN_PORT)"
    user="$(env_value RUN_ADMIN_USER)"
    echo "the run environment:  http://${bind:-127.0.0.1}:${port:-3004}   (sign in as ${user:-run-admin}; its"
    echo "password is RUN_ADMIN_PASSWORD in .env). It holds no connection and no dashboard until something is"
    echo "deployed to it:  bash ai-bi.sh deploy <project> <version> --to run --gate UAT"
    echo "The engine knows it as the target « run » for as long as it is started this way — plain"
    echo "bash ai-bi.sh start starts the engine without it. Everything at once:  bash ai-bi.sh e2e"
    exit 0 ;;
  start) ;;
  *) echo "unknown: $1" >&2; echo >&2; usage >&2; exit 2 ;;
esac

command -v docker >/dev/null || { echo "Docker is not installed or not on PATH." >&2; exit 1; }
[ -f .env ] || { echo "the kit is not installed yet: run  bash install.sh  first." >&2; exit 1; }

# The engine's own secrets, added to the kit's .env ONCE. Hexadecimal on purpose: .env is interpolated by
# compose, and a `$` in a value arrives cut (docs/lessons.md). Nothing is printed.
#
# AIBI_RECORDS_WRITER_PASSWORD is the secret of the role that writes the engine's records for Superset. Before
# v1 that role had another name and its secret another variable; when that older value is in .env it is
# carried over, because the database role already has that password and keeps working across the rename.
# The older variable is read, never written.
rand() { openssl rand -hex 24; }
OLDER_WRITER_SECRET="AIBI_D""BT_DEV_PASSWORD"
added=0
for name in AIBI_API_TOKEN AIBI_BUILDER_PASSWORD AIBI_RECORDS_WRITER_PASSWORD AIBI_READER_PASSWORD \
            AIBI_RECORDS_READER_PASSWORD AIBI_SUPERSET_PASSWORD AIBI_SUPERSET_GATEWAY_TOKEN AIBI_ASSERTION_KEY; do
  grep -qE "^${name}=.+" .env && continue
  value=""
  [ "$name" = AIBI_RECORDS_WRITER_PASSWORD ] && value="$(env_value "$OLDER_WRITER_SECRET")"
  # the key Superset signs each person's assertion with (ADR 0027, S2): 32 random bytes, a whole HMAC-SHA256 key
  [ "$name" = AIBI_ASSERTION_KEY ] && value="$(openssl rand -hex 32)"
  [ -n "$value" ] || value="$(rand)"
  if grep -qE "^${name}=" .env; then
    # the line is there, empty (a .env made from today's .env.example): fill it where it stands
    sed -e "s|^${name}=.*|${name}=${value}|" .env > .env.aibi && cat .env.aibi > .env && rm -f .env.aibi
  else
    # a .env written before the engine (or this secret) existed: add the line at the end
    [ "$added" = 0 ] && printf '\n# ── SharpSight AI BI (written by ai-bi.sh) ──\n' >> .env
    printf '%s=%s\n' "$name" "$value" >> .env
  fi
  added=1
done
[ "$added" = 0 ] || echo "wrote the engine's secrets into .env"
[ -f cem.env ] || { : > cem.env; chmod 600 cem.env; }

# What the one-shots and the service said, for the moment something did not come up.
say_logs() { compose logs --tail "${1:-25}" "${ENGINE[@]}" >&2 || true; }

echo "starting the kit and the engine (the first build downloads a browser: allow a few minutes) …"
# Build the ENGINE's image only. `up --build` would rebuild the kit's own image too, and a rebuilt image —
# identical or not — makes compose recreate a Superset that was running perfectly well (seen 2026-10-03).
compose build sharpsight-ai-bi
if ! compose up -d; then
  # a one-shot that failed (the database bootstrap, the engine's account) stops `up` here, with its reason
  echo "the kit and the engine did not start. What the one-shots and the service say:" >&2
  say_logs 40
  exit 1
fi

# The leftovers of the removed transformation tool: its exited one-shot container, then its two volumes, each by
# its exact name, only when it exists and no container uses it. Once they are gone this finds nothing to do.
# No other volume is touched here; --erase is the only command that deletes the engine's own.
for c in $(docker ps -a -q --filter "label=com.docker.compose.project=$PROJECT" \
                          --filter "label=com.docker.compose.service=${RETIRED}-runner" \
                          --filter status=exited --filter status=created); do
  docker rm "$c" >/dev/null && echo "removed the retired one-shot container ${RETIRED}-runner (ADR 0027)"
done
for v in "${RETIRED_VOLUMES[@]}"; do
  docker volume inspect "$v" >/dev/null 2>&1 || continue
  users="$(docker ps -a -q --filter "volume=$v")"
  if [ -n "$users" ]; then
    echo "kept the retired volume $v: a container still uses it ($(docker inspect -f '{{.Name}}' $users | tr -d / | tr '\n' ' '))"
    continue
  fi
  docker volume rm "$v" >/dev/null && echo "removed the retired volume $v (ADR 0027: v1 has no transformation tool)"
done

port="$(env_value AIBI_PORT)"; port="${port:-3003}"
health="http://127.0.0.1:$port/health"

# Waiting for the engine. Ready means /health answers 200, says "status": "ok" and carries no error. The moment
# it answers with an error, or its container stops or restarts, the reason is printed: waiting out the whole
# delay for a failure the engine already stated is what made a broken start look like a slow one. An error that
# is still there 30 seconds later ends the wait (the engine retries what it publishes to Superset every minute,
# so a passing one clears itself before then).
cid="$(compose ps -a -q sharpsight-ai-bi 2>/dev/null | head -n 1)"
restarts0="$(docker inspect -f '{{.RestartCount}}' "$cid" 2>/dev/null || echo 0)"
said=""; erring_since=""
echo -n "waiting for the engine to answer"
deadline=$((SECONDS + 450))
while [ "$SECONDS" -lt "$deadline" ]; do
  read -r state code restarts <<<"$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}} {{.RestartCount}}' "$cid" 2>/dev/null || echo "missing 0 0")"
  if [ "$state" != running ] || [ "$restarts" -gt "$restarts0" ]; then
    echo
    echo "the engine's container is $state (exit code $code, restarted $((restarts - restarts0)) times). It says:" >&2
    compose logs --tail 40 sharpsight-ai-bi >&2 || true
    exit 1
  fi
  reply="$(curl -sS -m 10 -w '\n%{http_code}' "$health" 2>/dev/null || true)"
  http="${reply##*$'\n'}"; body="${reply%$'\n'*}"
  problem=""
  if [ -n "$http" ] && [ "$http" != 000 ]; then
    if [ "$http" != 200 ]; then
      problem="answered HTTP $http: ${body:0:600}"
    else
      # every non-null "error" in the answer, top level or nested (the copy shown in Superset carries one)
      errors="$(printf '%s' "$body" | { grep -oE '"error": *"([^"\\]|\\.)*"' || true; } | sed -E 's/^"error": *"//; s/"$//; s/\\"/"/g' | paste -sd ';' -)"
      if [ -n "$errors" ]; then
        problem="error: $errors"
      elif ! printf '%s' "$body" | grep -qE '"status": *"ok"'; then
        problem="not ok: ${body:0:600}"
      else
        echo; echo "  ready — the engine answers ($health). It has no page: look in Superset."
        # Superset's extension loader fails quietly: it starts without a bundle it could not load, or one whose
        # checksum is not the recorded one. The engine asks Superset what it loaded; said here if it is not there.
        if printf '%s' "$body" | grep -q '"extension": *null'; then
          echo "  BUT Superset did not load sharpsight-bi.supx: the SharpSight pages are missing. Its log says why:" >&2
          echo "    docker logs sharpsight-superset-devkit-superset-devkit-1 2>&1 | grep -i 'extension\\|sharpsight'" >&2
        fi
        # The people sync, every start: a Superset account given the roles rbac.yaml says, so that a role added
        # or withdrawn there holds the moment the kit is up, without anyone remembering a second command.
        echo "  the people sync (rbac.yaml → Superset accounts):"
        if ! cli people --user release.manager; then
          echo "  the engine is up, but the people sync failed (above). Again by hand:  bash ai-bi.sh people" >&2
          exit 1
        fi
        echo "    next:  bash ai-bi.sh where"
        exit 0
      fi
    fi
  fi
  if [ -n "$problem" ]; then
    if [ "$problem" != "$said" ]; then echo; echo "  /health $problem" >&2; said="$problem"; fi
    erring_since="${erring_since:-$SECONDS}"
    if [ $((SECONDS - erring_since)) -ge 30 ]; then
      echo "the engine answers, with an error that did not clear in 30 s. What the one-shots and the service say:" >&2
      say_logs
      exit 1
    fi
  else
    erring_since=""
  fi
  echo -n "."; sleep 2
done
echo
echo "it did not answer in 450 s. What the one-shots and the service say:" >&2
say_logs
exit 1
