#!/usr/bin/env bash
# The SharpSight AI BI engine, on top of the dev kit.
#
#   bash ai-bi.sh              start the kit and the engine (first use: writes the engine's secrets into .env)
#   bash ai-bi.sh help                                     this list
#   bash ai-bi.sh demo                                     the brief's request, end to end, as dev.user
#   bash ai-bi.sh request "Create a … dashboard using the … template. …"      (generate is the same command)
#   bash ai-bi.sh validate <project>                       what was edited in Superset since: taken, refused, set back
#   bash ai-bi.sh commit <project> ["what changed"]        submit for review: a new version, checked, In review
#   bash ai-bi.sh approve <project> UAT|PROD ["comment"]   as lead.reviewer, on the version and sha256 it prints first
#   bash ai-bi.sh reject <project> "comment"               as lead.reviewer: sent back, to Draft
#   bash ai-bi.sh publish <project> PROD|<target>          as release.manager: a polled run, Live to the audience
#   bash ai-bi.sh deploy <project> <version> --to <target> the same as publish to a target, kept as it was typed
#   bash ai-bi.sh restore <project> <version>              as release.manager: the dashboard put back as a version
#   bash ai-bi.sh targets                                  the other Supersets a version may be published to
#   bash ai-bi.sh deployments <project>                    what went where, when, by whom
#   bash ai-bi.sh audit [project]                          the audit trail, and whether its chain is intact
#   bash ai-bi.sh discard <project>                        a project still in DEV, taken away
#   bash ai-bi.sh people                                   Superset accounts given the roles rbac.yaml says
#   bash ai-bi.sh person <rbac user>                       a Superset account for someone who has none yet
#   bash ai-bi.sh check [registry folder]                  registry and dbt parse, one-shot, beside the engine: seconds
#   bash ai-bi.sh reload                                   the running engine reads the registry again, or keeps its own
#   bash ai-bi.sh dbt-build                                the governed dbt build, then its build-status file
#   bash ai-bi.sh metric new <domain>.<id> --on <dataset>  a metric's file in governance/registry/metrics/ to fill in
#   bash ai-bi.sh check-adapter <project>                  every road of the Superset adapter, on a copy
#   bash ai-bi.sh compatibility                            the compatibility matrix, beside what is running
#   bash ai-bi.sh where                                    where to look: everything is shown in Superset
#   bash ai-bi.sh test                                     the engine's own tests, inside its container
#   bash ai-bi.sh e2e [--only n]                           THE WHOLE SOLUTION, TRIED, end to end (tools/e2e.sh)
#   bash ai-bi.sh run-target [--stop|--erase]              a SECOND Superset here, as a target to publish to
#   bash ai-bi.sh --stop       stop the engine, leave the kit running
#   bash ai-bi.sh --erase      stop the engine and delete ITS two volumes (the kit's are untouched)
#
# PEOPLE SEE THREE STEPS: Draft → In review → Live (UAT or PROD) (docs/adr/0026). commit is « Submit for
# review »; approve UAT puts it Live in UAT; approve PROD only approves; publish PROD is what the audience
# then sees, done by a third person. The engine keeps every gate underneath. This script names each person
# itself, with a token that may name anyone: on the command line, separation of duties rests on trust, and
# the audit records that a decision came from the command line.
#
# SUPERSET IS THE INTERFACE. The engine has no page of its own: what it produces and what it knows are in
# Superset — its dashboards, a SharpSight menu in the top bar, the gate of each project as a tag in the
# dashboard list, and the Studio, where a dashboard is drafted, submitted, approved and published. This script
# does the same from a terminal, and holds what has no button: the registry's checks, dbt's build, the people.
#
# It adds containers to the kit's compose project and nothing anywhere else. Like the kit, it cannot see or
# reach a SharpSight platform running on the same machine.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
PROJECT=sharpsight-superset-devkit
ENGINE=(aibi-db-init dbt-runner aibi-superset-init sharpsight-ai-bi)

compose() { docker compose -p "$PROJECT" -f docker-compose.yaml -f docker-compose.ai-bi.yaml "$@"; }
# the same, with the « run » environment added — the target a version is deployed TO
compose_run() { docker compose -p "$PROJECT" -f docker-compose.yaml -f docker-compose.ai-bi.yaml \
                               -f docker-compose.run-target.yaml "$@"; }
# The command line of THIS checkout, read on stdin by the running engine's Python, so that a verb added here
# works before the engine's image is rebuilt and never meets an older cli.py that lacks it. It calls the API
# only, with requests, which the image has. A password the engine asks for at a step-up travels in
# AIBI_STEP_UP, from this shell's environment to that one call, and is written nowhere. `sh -c` keeps the
# container's side out of Git Bash's path rewriting (docs/lessons.md).
cli() { compose exec -T ${AIBI_STEP_UP:+-e AIBI_STEP_UP} sharpsight-ai-bi sh -c 'python - "$@"' cli "$@" \
          < "$HERE/engine/aibi/cli.py"; }
# A folder of this machine as Docker on it wants one: D:/… under Git Bash, the path itself elsewhere.
hostpath() { local at; at="$(cd "$1" && pwd)"; if command -v cygpath >/dev/null 2>&1; then cygpath -m "$at"; else echo "$at"; fi; }
# A ONE-SHOT of an engine image, beside the running engine and never instead of it: no port, nothing started
# with it, removed when it ends. The checkout's engine code is mounted over the image's, so it judges with
# the rules the next start would run. MSYS_NO_PATHCONV keeps Git Bash from rewriting the mounts.
oneshot() { MSYS_NO_PATHCONV=1 compose run --rm --no-deps -T -v "$(hostpath engine/aibi):/app/aibi:ro" "$@"; }
# the verbs, as the top of this file lists them
usage() { sed -n '3,/^# SUPERSET IS/p' "$0" | sed -e '$d' -e 's/^# \{0,1\}//'; }

case "${1:-}" in
  --stop)
    compose stop "${ENGINE[@]}" >/dev/null 2>&1 || true
    compose rm -f "${ENGINE[@]}" >/dev/null 2>&1 || true
    echo "the engine is stopped — the kit, its dashboards and the engine's own history are kept"; exit 0 ;;
  --erase)
    compose stop "${ENGINE[@]}" >/dev/null 2>&1 || true
    compose rm -f "${ENGINE[@]}" >/dev/null 2>&1 || true
    docker volume rm "${PROJECT}_aibi-state" "${PROJECT}_aibi-dbt-prod" >/dev/null 2>&1 || true
    echo "erased — the engine's two volumes only (its records and dbt's production artifacts)."
    echo "Still there, in the kit's own Superset and database: the dashboards it created with their gate tags,"
    echo "the two SharpSight dashboards, the schemas bi / bi_dev / bi_factory, and the volume holding dbt's"
    echo "documentation (Superset has it mounted; the next build rewrites it). The next start empties bi_factory:"
    echo "the two dashboards then show an engine that knows no project."; exit 0 ;;
  demo)     shift; cli demo "$@"; exit $? ;;
  request|generate) shift; cli generate "$@"; exit $? ;;
  validate) cli validate "${2:?usage: ai-bi.sh validate <project>}"; exit $? ;;
  help|-h|--help) usage; exit 0 ;;
  commit)   cli commit "${2:?usage: ai-bi.sh commit <project> [what was changed, in a sentence]}" --comment "${3:-}"; exit $? ;;
  approve)
    # The reviewer approves both gates (ADR 0026): UAT goes Live in the same call, PROD waits for a publish
    # by someone else. The version and its package's sha256 are read and printed first, and the engine
    # refuses the decision if either changed in between.
    project="${2:?usage: ai-bi.sh approve <project> UAT|PROD [comment]}"; target="${3:?UAT or PROD}"
    case "$target" in
      PROD) cli approve "$project" PROD --user lead.reviewer --confirm --comment "${4:?production needs a comment: what was checked in UAT}" ;;
      UAT)  cli approve "$project" UAT --user lead.reviewer --comment "${4:-reviewed}" ;;
      *)    echo "approve takes UAT or PROD, not « $target »; publishing is  bash ai-bi.sh publish" >&2; exit 2 ;;
    esac; exit $? ;;
  reject)
    cli reject "${2:?usage: ai-bi.sh reject <project> \"what is wrong\"}" --user lead.reviewer \
        --comment "${3:?a version is sent back with a comment: what is wrong with it}"; exit $? ;;
  publish)
    # PROD is this Superset's audience; any other name is a target, another Superset (ai-bi.sh targets).
    # Never the person who approved the version for PROD, and never one who made it: the engine checks both.
    project="${2:?usage: ai-bi.sh publish <project> PROD|<target> [comment]}"
    target="${3:?PROD, or a target: bash ai-bi.sh targets lists them}"
    cli publish "$project" "$target" --user release.manager --comment "${4:-}"; exit $? ;;
  restore)
    cli restore "${2:?usage: ai-bi.sh restore <project> <version>}" "${3:?the version to put back, e.g. 1.0.0}" \
        --user release.manager; exit $? ;;
  audit)    if [ -n "${2:-}" ]; then cli audit --user lead.reviewer --project "$2"; else cli audit --user lead.reviewer; fi; exit $? ;;
  discard)  cli discard "${2:?usage: ai-bi.sh discard <project>}"; exit $? ;;
  people)   cli people --user release.manager; exit $? ;;
  targets)  cli targets; exit $? ;;
  deployments) cli deployments "${2:?usage: ai-bi.sh deployments <project>}"; exit $? ;;
  deploy)
    # Publishing to a target, as it was typed before publish existed: the same call (publish <project>
    # <target>), on the version named here. What is deployed is the package that was validated, and only a
    # version already approved for the target's gate. Where the targets come from: AIBI_TARGET_<NAME>_URL
    # and the rest, in this service's environment (engine/aibi/config.py).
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
    cli publish "$project" "$to" --version "$version" --gate "$gate" --comment "$comment" --user release.manager
    exit $? ;;
  check)
    # The registry loaded and cross-checked, and dbt's project parsed, the way the engine does at a start —
    # in a one-shot container, in seconds, while the engine goes on serving. A folder given is checked in
    # place of governance/registry (a copy, a branch's), read-only.
    if [ -n "${2:-}" ]; then
      [ -d "$2" ] || { echo "no such folder: $2" >&2; exit 2; }
      oneshot -v "$(hostpath "$2"):/check/registry:ro" sharpsight-ai-bi \
        python -m aibi.cli check --registry /check/registry --label "$2"
    else
      oneshot sharpsight-ai-bi python -m aibi.cli check
    fi; exit $? ;;
  reload)   cli reload --user release.manager; exit $? ;;   # access.manage: what the registry grants changes with it
  dbt-build)
    # The governed build, as at every start: into `bi`, by bi_builder, its artifacts published only when it
    # passed. The engine goes on serving the last good ones meanwhile; then the status file is printed.
    code=0; oneshot dbt-runner || code=$?
    oneshot sharpsight-ai-bi python -m aibi.cli dbt-status || code=$?
    exit "$code" ;;
  metric)
    [ "${2:-}" = "new" ] || { echo "usage: ai-bi.sh metric new <domain>.<id> --on <dataset> [--registry <folder>]" >&2; exit 2; }
    id="${3:?usage: ai-bi.sh metric new <domain>.<id> --on <dataset>}"; shift 3
    on=""; registry="governance/registry"
    while [ $# -gt 0 ]; do
      case "$1" in
        --on) on="${2:?--on needs a dataset, e.g. cem.qoe_daily}"; shift 2 ;;
        --registry) registry="${2:?--registry needs a folder}"; shift 2 ;;
        *) echo "metric new: unknown argument $1" >&2; exit 2 ;;
      esac
    done
    [ -n "$on" ] || { echo "metric new needs --on <dataset>: the governed dataset it is computed on" >&2; exit 2; }
    [ -d "$registry/metrics" ] || { echo "$registry has no metrics/ folder" >&2; exit 2; }
    # the one place a container writes into the repository: the registry folder, for this one file
    oneshot -v "$(hostpath "$registry"):/work/registry" sharpsight-ai-bi \
      python -m aibi.cli metric-new "$id" --on "$on" --registry /work/registry --label "$registry"
    exit $? ;;
  compatibility) cli compatibility; exit $? ;;
  where)
    bind="$(grep -E '^DEVKIT_BIND=' .env 2>/dev/null | cut -d= -f2 || true)"
    bi_port="$(grep -E '^DEVKIT_PORT=' .env 2>/dev/null | cut -d= -f2 || true)"
    bi="http://${bind:-127.0.0.1}:${bi_port:-3002}"
    echo "Everything is in Superset:  $bi   (sign in as the kit's administrator)"
    echo "  Dashboards, Charts    each project's are tagged (env:UAT, gate:UAT, project:… ), and « certified » at PROD"
    echo "  SharpSight ▸ BI Factory        projects, gates, the checks of each validation      $bi/superset/dashboard/sharpsight-bi-factory/"
    echo "  SharpSight ▸ Data Quality      governed datasets, dbt models and their tests       $bi/superset/dashboard/sharpsight-data-quality/"
    echo "  SharpSight ▸ Impact Analysis   what a change to a dataset or a metric would touch  $bi/superset/dashboard/sharpsight-impact-analysis/"
    echo "  SharpSight ▸ Releases          what was approved, by whom, and what shipped        $bi/superset/dashboard/sharpsight-releases/"
    echo "  SharpSight ▸ Audit trail       every action, by whom, how it ended                 $bi/superset/dashboard/sharpsight-audit-trail/"
    echo "  SharpSight ▸ Projets           every project, its step, and what waits on you      $bi/sharpsight/projects/"
    echo "                                 the Studio: draft, submit, approve, publish         $bi/sharpsight/studio/<project>/"
    echo "  SharpSight ▸ Data models       dbt's models, the metrics catalogue, lineage, tests $bi/sharpsight/data-models/"
    echo "A person sees the entries they may open (governance/registry/security/rbac.yaml); an administrator sees them all."
    echo "  SQL ▸ SQL Lab                  the SharpSight panel, on the right: project, gate, Validate, Commit   $bi/sqllab/"
    echo "                                 (for an account named like a user of rbac.yaml:  bash ai-bi.sh person dev.user)"
    echo "The same from here:  bash ai-bi.sh request \"…\"   ·   approve <project> UAT|PROD   ·   publish <project> PROD"
    echo "A chart is edited in Superset's own Explore; then:  bash ai-bi.sh validate <project>   ·   bash ai-bi.sh commit <project>"
    exit 0 ;;
  person)   cli person "${2:?usage: ai-bi.sh person <a user of governance/registry/security/rbac.yaml>}" --user release.manager; exit $? ;;
  check-adapter)
    compose exec -T sharpsight-ai-bi sh -c 'python -m aibi.adapter_check "$@"' check "${2:?usage: ai-bi.sh check-adapter <project>}"; exit $? ;;
  test)     compose exec -T sharpsight-ai-bi sh -c 'cd /app && python -m pytest'; exit $? ;;
  e2e)      shift; exec bash tools/e2e.sh "$@" ;;
  run-target)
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
    bind="$(grep -E '^DEVKIT_BIND=' .env | cut -d= -f2 || true)"
    port="$(grep -E '^RUN_PORT=' .env | cut -d= -f2 || true)"
    user="$(grep -E '^RUN_ADMIN_USER=' .env | cut -d= -f2 || true)"
    echo "the run environment:  http://${bind:-127.0.0.1}:${port:-3004}   (sign in as ${user:-run-admin}; its"
    echo "password is RUN_ADMIN_PASSWORD in .env). It holds no connection and no dashboard until something is"
    echo "deployed to it:  bash ai-bi.sh deploy <project> <version> --to run --gate UAT"
    echo "The engine knows it as the target « run » for as long as it is started this way — plain"
    echo "bash ai-bi.sh starts the engine without it. Everything at once:  bash ai-bi.sh e2e"
    exit 0 ;;
  ""|start) ;;
  *) echo "unknown: $1 — bash ai-bi.sh help lists every verb" >&2; exit 2 ;;
esac

command -v docker >/dev/null || { echo "Docker is not installed or not on PATH." >&2; exit 1; }
[ -f .env ] || { echo "the kit is not installed yet: run  bash install.sh  first." >&2; exit 1; }

# The engine's own secrets, added to the kit's .env ONCE. Hexadecimal on purpose: .env is interpolated by
# compose, and a `$` in a value arrives cut (docs/lessons.md). Nothing is printed.
rand() { openssl rand -hex 24; }
added=0
for name in AIBI_API_TOKEN AIBI_BUILDER_PASSWORD AIBI_DBT_DEV_PASSWORD AIBI_READER_PASSWORD \
            AIBI_RECORDS_READER_PASSWORD AIBI_SUPERSET_PASSWORD AIBI_SUPERSET_GATEWAY_TOKEN \
            AIBI_SUPERSET_DECISION_TOKEN; do
  grep -qE "^${name}=.+" .env && continue
  if grep -qE "^${name}=" .env; then
    # the line is there, empty (a .env made from today's .env.example): fill it where it stands
    sed -e "s|^${name}=.*|${name}=$(rand)|" .env > .env.aibi && cat .env.aibi > .env && rm -f .env.aibi
  else
    # a .env written before the engine existed: add the lines at the end
    [ "$added" = 0 ] && printf '\n# ── SharpSight AI BI (written by ai-bi.sh) ──\n' >> .env
    printf '%s=%s\n' "$name" "$(rand)" >> .env
  fi
  added=1
done
[ "$added" = 0 ] || echo "wrote the engine's secrets into .env"
[ -f cem.env ] || { : > cem.env; chmod 600 cem.env; }

echo "starting the kit and the engine (the first build downloads a browser: allow a few minutes) …"
# Build the ENGINE's image only. `up --build` would rebuild the kit's own image too, and a rebuilt image —
# identical or not — makes compose recreate a Superset that was running perfectly well (seen 2026-10-03).
compose build dbt-runner sharpsight-ai-bi
compose up -d
port="$(grep -E '^AIBI_PORT=' .env | cut -d= -f2 || true)"; port="${port:-3003}"

echo -n "waiting for the engine to answer"
for _ in $(seq 1 90); do
  # ready means: the engine answers AND what Superset's SharpSight menu leads to has been made. The menu is
  # there as soon as Superset starts; its two dashboards are made by the engine a little later.
  if curl -fsS "http://127.0.0.1:$port/health" 2>/dev/null | grep -q '"dashboards_made"'; then
    echo; echo "  ready — the engine answers (http://127.0.0.1:$port/health). It has no page: look in Superset."
    # Superset's extension loader fails quietly: it starts without a bundle it could not load, or one whose
    # checksum is not the recorded one. The engine asks Superset what it loaded; said here if it is not there.
    if curl -fsS "http://127.0.0.1:$port/health" 2>/dev/null | grep -q '"extension": *null'; then
      echo "  BUT Superset did not load sharpsight-bi.supx: SQL Lab has no SharpSight panel. Its log says why:" >&2
      echo "    docker logs sharpsight-superset-devkit-superset-devkit-1 2>&1 | grep -i 'extension\\|sharpsight'" >&2
    fi
    echo "    next:  bash ai-bi.sh demo        then:  bash ai-bi.sh where"
    exit 0
  fi
  echo -n "."; sleep 5
done
echo
echo "it did not answer. What the one-shots and the service say:" >&2
compose logs --tail 25 aibi-db-init dbt-runner aibi-superset-init sharpsight-ai-bi >&2
exit 1
