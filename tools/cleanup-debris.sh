#!/usr/bin/env bash
# WHAT TESTS AND AUDITS LEFT BEHIND, listed — and removed only when asked.
#
#   bash tools/cleanup-debris.sh                          list what would go, change nothing
#   bash tools/cleanup-debris.sh --apply                  delete it
#   bash tools/cleanup-debris.sh --include-review-copies  also the four near-copies of CEM QoE Overview
#   bash tools/cleanup-debris.sh --prefix e2e-20261024-…  only what one run created (tools/e2e.sh uses this)
#   bash tools/cleanup-debris.sh --check                  exit 3 when anything would still be deleted
#   bash tools/cleanup-debris.sh --self-test              the rules below, on a made-up inventory, no kit needed
#
# Earlier end-to-end runs and the re-audit of 2026-10-24 left dashboards, charts, datasets, engine projects
# and .ssbi packages in the one Superset the owner looks at (11 of 20 projects, 10 of 24 dashboards). ADR 0027
# removes them once, before acceptance, and this is the one road for it, so that it is the same each time.
#
# What it looks for, by name (a title or a slug that starts with): end-to-end-check-, e2e-, reaudit-,
# untitled. And every Superset dataset on schema bi_dev, which only the generated copies ever used. With
# --prefix, only that prefix, and nothing on bi_dev that is not that run's.
#
# What it never touches, whatever the names say: cem-qoe and the CEM QoE Overview, the dashboards on the deny
# list below (115, 117 and 135, the real business dashboards, the SharpSight dashboards), any chart still on a
# dashboard that stays, and any dataset a chart that stays still draws. A dashboard that stays keeps its charts.
#
# It runs inside the engine's container, with the engine's own Store and Superset adapter: an engine project
# is deleted through aibi.store.Store, never by editing the SQLite file by hand, and Superset through its REST
# API with the engine's service account. What stays on purpose: the runs (what was attempted is history), the
# commits in the bi-projects repository, and the audit trail, whose chain the engine holds in memory and a
# second writer would break. A generated dataset whose file is removed here is forgotten by the engine at its
# next start.
set -uo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

APPLY=0; REVIEW=0; CHECK=0; SELF_TEST=0; PREFIXES=()
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --include-review-copies) REVIEW=1; shift ;;
    --check) CHECK=1; shift ;;
    --prefix) PREFIXES+=("${2:?--prefix needs a prefix, e.g. --prefix e2e-20261024-220000}"); shift 2 ;;
    --self-test) SELF_TEST=1; shift ;;
    --help|-h) sed -n '2,29p' "$0"; exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
done
# A prefix this short would match far more than one run's objects; e2e's are « e2e-<date>-<time> ».
for p in "${PREFIXES[@]+"${PREFIXES[@]}"}"; do
  if [ "${#p}" -lt 4 ]; then echo "--prefix $p is too short to name one run's objects" >&2; exit 2; fi
done

read -r -d '' PYCODE <<'PY'
import json
import re
import sys

DEFAULT_PREFIXES = ["end-to-end-check-", "e2e-", "reaudit-", "untitled"]
# The deny list. 117 is the CEM QoE Overview; 135 is the draft that showed ownership opens a dashboard to its
# requester (re-audit gap 1.4) and 115 its counterpart, kept as evidence; 1 and 2 are the real business
# dashboards (Bassin de vie, Roaming Outbound). The slugs and the title catch the same dashboards should they
# ever be re-imported under another id.
PROTECTED_DASHBOARD_IDS = {1, 2, 115, 117, 135}
PROTECTED_SLUGS = {"cem-qoe-overview", "bassin-de-vie", "roaming-outbound"}
PROTECTED_TITLES = {"cem qoe overview"}
# The SharpSight dashboards (BI Factory, Data Quality, Impact Analysis, Releases, Audit trail) are another
# change's to remove or keep; this one never touches them.
PROTECTED_SLUG_PREFIXES = ("sharpsight-",)
PROTECTED_PROJECTS = {"cem-qoe"}
# The four near-copies of CEM QoE Overview on the same dataset: listed always, deleted only when asked,
# because somebody may still be looking at one of them.
REVIEW_PROJECTS = {"cem-network-pulse", "cem-brand-accent", "cem-ux-review", "cem-audit"}
REVIEW_SLUGS = {"cem-network-pulse-operations", "cem-brand-accent-management-review", "cem-ux-review-overview",
                "cem-audit-overview"}
FILE_ROOTS = ("exports", "packages", "work", "workspaces", "studio")


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def named(prefixes, *names):
    """A title is matched by the slug it would have (« end-to-end check 2026… » is end-to-end-check-2026…)."""
    for name in names:
        for prefix in prefixes:
            if name and (slug(name).startswith(prefix) or name.lower().startswith(prefix)):
                return True
    return False


def owns_file(project_id, name):
    """A project's package is <project>-<version>.ssbi; its folders are named after it."""
    return name == project_id or re.fullmatch(re.escape(project_id) + r"-\d+(\.\d+)*\.ssbi", name) is not None


def plan(inv, prefixes, sweep_bi_dev, review):
    """What to delete and what to keep, and why, from an inventory — no call to anything, so it is testable.

    inv: dashboards [{id, title, slug}], charts [{id, name, dashboards: [id], dataset}], datasets [{id, table,
    schema}], projects [{project_id, dashboard, charts: [id], datasets: {registry id: superset id}}],
    files [(root, name)], generated [registry id], rules [{id, name}]."""
    out = {k: [] for k in ("dashboard", "chart", "dataset", "row_rule", "generated", "project", "file")}

    def put(kind, ident, name, delete, why):
        out[kind].append({"id": ident, "name": name, "delete": delete, "why": why})

    def protected_dashboard(d):
        return (d["id"] in PROTECTED_DASHBOARD_IDS or (d.get("slug") or "") in PROTECTED_SLUGS
                or (d.get("title") or "").strip().lower() in PROTECTED_TITLES
                or (d.get("slug") or "").startswith(PROTECTED_SLUG_PREFIXES))

    # the engine's projects first: what each recorded tells where its dashboard, charts and datasets are
    doomed_projects, review_projects = {}, {}
    for p in inv["projects"]:
        pid = p["project_id"]
        if pid in PROTECTED_PROJECTS:
            continue
        if named(prefixes, pid):
            doomed_projects[pid] = p
            put("project", pid, pid, True, "named like test debris")
        elif sweep_bi_dev and pid in REVIEW_PROJECTS:
            review_projects[pid] = p
            put("project", pid, pid, review, "a near-copy of CEM QoE Overview"
                + ("" if review else " (kept: --include-review-copies deletes it)"))
    dashboard_of = {}
    for pid, p in list(doomed_projects.items()) + list(review_projects.items()):
        if p.get("dashboard") is not None:
            dashboard_of[p["dashboard"]] = pid

    gone_dashboards = set()
    for d in inv["dashboards"]:
        label = f"{d.get('title')} ({d.get('slug')})"
        is_debris = named(prefixes, d.get("title"), d.get("slug")) or dashboard_of.get(d["id"]) in doomed_projects
        is_review = sweep_bi_dev and ((d.get("slug") or "") in REVIEW_SLUGS or dashboard_of.get(d["id"]) in review_projects)
        if not (is_debris or is_review):
            continue
        if protected_dashboard(d):
            put("dashboard", d["id"], label, False, "kept: on the deny list")
        elif is_debris:
            gone_dashboards.add(d["id"])
            put("dashboard", d["id"], label, True, "named like test debris" if named(prefixes, d.get("title"), d.get("slug"))
                else f"the dashboard of project {dashboard_of[d['id']]}")
        else:
            if review:
                gone_dashboards.add(d["id"])
            put("dashboard", d["id"], label, review, "a near-copy of CEM QoE Overview"
                + ("" if review else " (kept: --include-review-copies deletes it)"))

    project_charts = {c for p in doomed_projects.values() for c in p.get("charts", [])}
    if review:
        project_charts |= {c for p in review_projects.values() for c in p.get("charts", [])}
    gone_charts = set()
    for c in inv["charts"]:
        on = c.get("dashboards") or []
        candidate = (named(prefixes, c.get("name")) or c["id"] in project_charts
                     or (on and all(d in gone_dashboards for d in on)))
        if not candidate:
            continue
        staying = [d for d in on if d not in gone_dashboards]
        label = f"{c.get('name')} (on {', '.join(map(str, on)) or 'no dashboard'})"
        if staying:
            put("chart", c["id"], label, False, f"kept: still on dashboard {', '.join(map(str, staying))}")
        else:
            gone_charts.add(c["id"])
            put("chart", c["id"], label, True, "only on dashboards that go" if on else "debris, on no dashboard")

    project_datasets = {sid for p in doomed_projects.values() for sid in (p.get("datasets") or {}).values()}
    if review:
        project_datasets |= {sid for p in review_projects.values() for sid in (p.get("datasets") or {}).values()}
    # A dataset a project that stays has recorded is that project's, wherever it lives: cem-qoe's region copy
    # is on bi_dev and drawn by no chart between two applies, and deleting it would break its next apply.
    going = set(doomed_projects) | (set(review_projects) if review else set())
    held_by = {sid: p["project_id"] for p in inv["projects"] if p["project_id"] not in going
               for sid in (p.get("datasets") or {}).values()}
    drawn_by = {}
    for c in inv["charts"]:
        if c.get("dataset") is not None and c["id"] not in gone_charts:
            drawn_by.setdefault(c["dataset"], []).append(c)
    gone_datasets = set()
    for ds in inv["datasets"]:
        on_dev = ds.get("schema") == "bi_dev"
        candidate = (sweep_bi_dev and on_dev) or named(prefixes, ds.get("table")) or (on_dev and ds["id"] in project_datasets)
        if not candidate:
            continue
        label = f"{ds.get('schema')}.{ds.get('table')}"
        users = drawn_by.get(ds["id"], [])
        if ds["id"] in held_by:
            put("dataset", ds["id"], label, False, f"kept: a dataset of project {held_by[ds['id']]}, which stays")
        elif users:
            where = ", ".join(f"chart {c['id']} on {', '.join(map(str, c.get('dashboards') or [])) or 'no dashboard'}"
                              for c in users[:3])
            put("dataset", ds["id"], label, False, f"kept: still drawn by {where}")
        else:
            gone_datasets.add(ds["id"])
            put("dataset", ds["id"], label, True, "on bi_dev" if on_dev else "named like test debris")

    # a generated dataset's registry file and its row rules go with its Superset dataset, and only then
    for pid, p in list(doomed_projects.items()) + (list(review_projects.items()) if review else []):
        for registry_id, sid in (p.get("datasets") or {}).items():
            if sid in gone_datasets and registry_id in inv["generated"]:
                put("generated", registry_id, registry_id, True, f"generated for {pid}")
                for rule in inv["rules"]:
                    if rule["name"].split(":", 2)[-1] == registry_id:
                        put("row_rule", rule["id"], rule["name"], True, f"on {registry_id}")

    owners = list(doomed_projects) + (list(review_projects) if review else [])
    kept_projects = [p["project_id"] for p in inv["projects"] if p["project_id"] not in owners]
    for root, name in inv["files"]:
        owner = next((pid for pid in owners if owns_file(pid, name)), None)
        if owner is None and named(prefixes, name) and not any(owns_file(k, name) for k in kept_projects):
            owner = "no project"
        if owner is not None:
            put("file", f"{root}/{name}", f"{root}/{name}", True, f"of {owner}")
    return out


def to_delete(out):
    return sum(1 for items in out.values() for i in items if i["delete"])


def show(out, apply):
    titles = {"dashboard": "Superset dashboards", "chart": "Superset charts", "dataset": "Superset datasets",
              "row_rule": "Superset row-level rules", "generated": "generated registry datasets",
              "project": "engine projects (and their versions)", "file": "packages and folders"}
    for kind, items in out.items():
        if not items:
            continue
        print(f"\n{titles[kind]}")
        for i in items:
            mark = ("deleted" if apply else "would delete") if i["delete"] else "keep"
            print(f"  {mark:13} {kind} {i['id']} · {i['name']} — {i['why']}")
    print(f"\nto delete: {to_delete(out)}")


def self_test():
    inv = {
        "dashboards": [{"id": 117, "title": "CEM QoE Overview", "slug": "cem-qoe-overview"},
                       {"id": 135, "title": "end-to-end check 20261024-202647 Overview",
                        "slug": "end-to-end-check-20261024-202647-overview"},
                       {"id": 124, "title": "end-to-end check 20261024-112304 Overview",
                        "slug": "end-to-end-check-20261024-112304-overview"},
                       {"id": 137, "title": "reaudit g01 QoE Overview", "slug": "reaudit-g01-qoe-overview"},
                       {"id": 145, "title": "Untitled Overview", "slug": "untitled-overview"},
                       {"id": 122, "title": "CEM Network Pulse Operations", "slug": "cem-network-pulse-operations"},
                       {"id": 2, "title": "Roaming Outbound Analytics", "slug": "roaming-outbound"},
                       {"id": 99, "title": "Audit trail", "slug": "sharpsight-audit-trail"},
                       {"id": 160, "title": "e2e-20261024-220000 Overview", "slug": "e2e-20261024-220000-overview"}],
        "charts": [{"id": 906, "name": "QoE Score by region", "dashboards": [117], "dataset": 92},
                   {"id": 990, "name": "QoE Score", "dashboards": [135], "dataset": 91},
                   {"id": 950, "name": "Chart (checked)", "dashboards": [124], "dataset": 91},
                   {"id": 951, "name": "shared", "dashboards": [124, 2], "dataset": 91},
                   {"id": 1004, "name": "QoE Score by region", "dashboards": [137], "dataset": 93},
                   {"id": 970, "name": "pulse", "dashboards": [122], "dataset": 91},
                   {"id": 1100, "name": "QoE Score", "dashboards": [160], "dataset": 91}],
        "datasets": [{"id": 91, "table": "mart_cem_qoe_daily", "schema": "bi"},
                     {"id": 92, "table": "aigen_cem_qoe__qoe_daily_region_iso", "schema": "bi_dev"},
                     {"id": 93, "table": "aigen_reaudit_g01_qoe__qoe_daily_region_iso", "schema": "bi_dev"},
                     {"id": 94, "table": "aigen_cem_qoe__qoe_site_daily", "schema": "bi_dev"},
                     {"id": 95, "table": "aigen_old__orphan", "schema": "bi_dev"}],
        "projects": [{"project_id": "cem-qoe", "dashboard": 117, "charts": [906], "datasets": {"cem.x": 92, "cem.y": 94}},
                     {"project_id": "end-to-end-check-20261024-202647", "dashboard": 135, "charts": [990], "datasets": {}},
                     {"project_id": "reaudit-g01-qoe", "dashboard": 137, "charts": [1004],
                      "datasets": {"cem.reaudit_g01_qoe__qoe_daily_region_iso": 93, "cem.qoe_daily": 91}},
                     {"project_id": "cem-network-pulse", "dashboard": 122, "charts": [970], "datasets": {}},
                     {"project_id": "e2e-20261024-220000", "dashboard": 160, "charts": [1100], "datasets": {}}],
        "files": [("exports", "cem-qoe-1.0.0.ssbi"), ("exports", "reaudit-g01-qoe-1.1.0.ssbi"),
                  ("exports", "untitled-1.0.0.ssbi"), ("packages", "cem-network-pulse-1.0.0.ssbi"),
                  ("work", "end-to-end-check-20261024-202647"), ("work", "cem-qoe"),
                  ("exports", "e2e-20261024-220000-1.0.0.ssbi")],
        "generated": ["cem.reaudit_g01_qoe__qoe_daily_region_iso", "cem.x"],
        "rules": [{"id": 7, "name": "sharpsight:region:cem.reaudit_g01_qoe__qoe_daily_region_iso"},
                  {"id": 8, "name": "sharpsight:region:cem.x"}],
    }

    def deleted(out, kind):
        return {i["id"] for i in out[kind] if i["delete"]}

    def listed(out, kind):
        return {i["id"] for i in out[kind]}

    out = plan(inv, DEFAULT_PREFIXES, sweep_bi_dev=True, review=False)
    checks = [
        ("the debris dashboards go", deleted(out, "dashboard") == {124, 137, 145, 160}),
        ("117, 135, the business and SharpSight dashboards stay", not deleted(out, "dashboard") & {117, 135, 2, 99}),
        ("135 is listed as kept by the deny list", 135 in listed(out, "dashboard") - deleted(out, "dashboard")),
        ("a review copy is listed but kept", 122 in listed(out, "dashboard") - deleted(out, "dashboard")),
        ("a chart on a dashboard that stays stays", not deleted(out, "chart") & {906, 990, 951, 970}),
        ("the debris charts go, 'Chart (checked)' among them", deleted(out, "chart") == {950, 1004, 1100}),
        ("a bi_dev dataset still drawn on 117 stays", 92 not in deleted(out, "dataset")),
        ("a bi_dev dataset cem-qoe records stays, even drawn by no chart", 94 in listed(out, "dataset") - deleted(out, "dataset")),
        ("a bi_dev dataset nobody draws or records goes", deleted(out, "dataset") == {93, 95}),
        ("the projects go, 202647 among them, cem-qoe never",
         deleted(out, "project") == {"end-to-end-check-20261024-202647", "reaudit-g01-qoe", "e2e-20261024-220000"}),
        ("its generated dataset and row rule go with it", deleted(out, "generated") == {"cem.reaudit_g01_qoe__qoe_daily_region_iso"}
         and deleted(out, "row_rule") == {7}),
        ("the files of debris go, cem-qoe's and the review copy's stay",
         deleted(out, "file") == {"exports/reaudit-g01-qoe-1.1.0.ssbi", "exports/untitled-1.0.0.ssbi",
                                  "work/end-to-end-check-20261024-202647", "exports/e2e-20261024-220000-1.0.0.ssbi"}),
    ]
    out = plan(inv, DEFAULT_PREFIXES, sweep_bi_dev=True, review=True)
    checks += [
        ("--include-review-copies deletes the near-copy and its chart", 122 in deleted(out, "dashboard")
         and 970 in deleted(out, "chart") and "cem-network-pulse" in deleted(out, "project")
         and "packages/cem-network-pulse-1.0.0.ssbi" in deleted(out, "file")),
        ("and still never 117 or cem-qoe", 117 not in deleted(out, "dashboard") and "cem-qoe" not in deleted(out, "project")),
    ]
    out = plan(inv, ["e2e-20261024-220000"], sweep_bi_dev=False, review=False)
    checks += [
        ("--prefix takes one run's objects and nothing else",
         deleted(out, "dashboard") == {160} and deleted(out, "chart") == {1100}
         and deleted(out, "project") == {"e2e-20261024-220000"} and not deleted(out, "dataset")
         and deleted(out, "file") == {"exports/e2e-20261024-220000-1.0.0.ssbi"} and not listed(out, "dashboard") & {122, 124}),
    ]
    failed = 0
    for what, held in checks:
        print(("  ok   " if held else "  FAIL ") + what)
        failed += 0 if held else 1
    print(f"{len(checks) - failed} of {len(checks)} rules hold")
    raise SystemExit(1 if failed else 0)


def main(options):
    import os
    import shutil
    from pathlib import Path

    from aibi.config import get_settings
    from aibi.store import Store
    from aibi.superset_adapter import SupersetAdapter, SupersetError
    import prison

    settings = get_settings()
    superset = SupersetAdapter(settings.superset_url, settings.superset_user, settings.superset_password)
    store = Store(settings.state_dir / "control-plane.sqlite")
    prefixes = options["prefixes"] or DEFAULT_PREFIXES
    sweep = not options["prefixes"]

    def charts():
        # the adapter's own pager has no order for charts; without one PostgreSQL may repeat or skip rows
        found = []
        for page in range(200):
            q = {"page_size": 100, "page": page, "order_column": "slice_name", "order_direction": "asc",
                 "columns": ["id", "slice_name", "datasource_id", "datasource_type", "dashboards.id"]}
            answer = superset._request("GET", "/api/v1/chart/", params={"q": prison.dumps(q)})
            batch = answer.get("result", [])
            found.extend(batch)
            if len(batch) < 100:
                break
        return [{"id": c["id"], "name": c.get("slice_name"), "dashboards": [d["id"] for d in c.get("dashboards") or []],
                 "dataset": c.get("datasource_id") if c.get("datasource_type") in (None, "table") else None}
                for c in found]

    projects = []
    for body in store.list_projects():
        engine = body.get("engine") or {}
        projects.append({"project_id": body.get("project_id"),
                         "dashboard": (engine.get("dashboard") or {}).get("id"),
                         "charts": [c["id"] for c in (engine.get("charts") or {}).values() if c.get("id") is not None],
                         "datasets": engine.get("datasets") or {}})
    roots = {"exports": settings.exports_dir, "packages": settings.state_dir / "packages",
             "work": settings.state_dir / "work", "workspaces": settings.state_dir / "workspaces",
             "studio": settings.state_dir / "studio"}
    files = []
    for root, path in roots.items():
        if path.is_dir():
            files += [(root, name) for name in sorted(os.listdir(path))
                      if root not in ("exports", "packages") or name.endswith(".ssbi")]
    generated_dir = settings.state_dir / "registry" / "datasets"
    generated = [p.stem for p in generated_dir.glob("*.yaml")] if generated_dir.is_dir() else []
    inv = {"dashboards": [{"id": d["id"], "title": d.get("dashboard_title"), "slug": d.get("slug")}
                          for d in superset._list("dashboard", [], ["id", "dashboard_title", "slug"])],
           "charts": charts(),
           "datasets": [{"id": d["id"], "table": d.get("table_name"), "schema": d.get("schema")}
                        for d in superset._list("dataset", [], ["id", "table_name", "schema"])],
           "projects": projects, "files": files, "generated": generated,
           "rules": [{"id": r["id"], "name": r["name"]} for r in superset.row_rules("sharpsight:")]}
    out = plan(inv, prefixes, sweep_bi_dev=sweep, review=options["review"])
    if options["apply"]:
        failures = []
        # dashboards before their charts, charts before their datasets: Superset refuses the other order
        steps = [("dashboard", superset.delete_dashboard), ("chart", superset.delete_chart),
                 ("row_rule", superset.delete_row_rule), ("dataset", superset.delete_dataset),
                 ("generated", lambda rid: (generated_dir / f"{rid}.yaml").unlink(missing_ok=True)),
                 ("project", store.delete_project)]
        for kind, act in steps:
            for item in out[kind]:
                if item["delete"]:
                    try:
                        act(item["id"])
                    except (SupersetError, OSError) as exc:
                        item["delete"], item["why"] = False, f"NOT deleted: {exc}"[:300]
                        failures.append(item)
        for item in out["file"]:
            root, name = item["id"].split("/", 1)
            path = Path(roots[root]) / name
            try:
                shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
            except OSError as exc:
                item["delete"], item["why"] = False, f"NOT deleted: {exc}"[:300]
                failures.append(item)
        show(out, apply=True)
        if failures:
            print(f"{len(failures)} could not be deleted (marked NOT deleted above)")
            raise SystemExit(1)
        return
    show(out, apply=False)
    print("dry run: nothing was changed; --apply deletes what is marked « would delete »")
    if options["check"] and to_delete(out):
        raise SystemExit(3)


if __name__ == "__main__":
    if sys.argv[1] == "--self-test":
        self_test()
    main(json.loads(sys.argv[1]))
PY

PY=()
for candidate in "python3" "python" "py -3"; do
  # shellcheck disable=SC2086  (« py -3 » is a command and its argument, split on purpose)
  if [ "$($candidate -c 'import sys; print(sys.version_info[0])' 2>/dev/null)" = 3 ]; then
    read -r -a PY <<< "$candidate"; break
  fi
done

if [ "$SELF_TEST" = 1 ]; then
  [ ${#PY[@]} -gt 0 ] || { echo "the self-test needs a Python 3 on this machine" >&2; exit 2; }
  PYTHONIOENCODING=utf-8 "${PY[@]}" -I - --self-test <<< "$PYCODE"
  exit $?
fi

command -v docker >/dev/null 2>&1 || { echo "docker is not on PATH: the clean-up runs inside the engine's container" >&2; exit 2; }
CONTAINER="${AIBI_CONTAINER:-$(docker ps -q --filter label=com.docker.compose.project=sharpsight-superset-devkit \
  --filter label=com.docker.compose.service=sharpsight-ai-bi | head -1)}"
[ -n "$CONTAINER" ] || { echo "the engine's container is not running (bash ai-bi.sh start)" >&2; exit 2; }

OPTIONS="$(printf '{"apply": %s, "review": %s, "check": %s, "prefixes": [%s]}' \
  "$([ "$APPLY" = 1 ] && echo true || echo false)" "$([ "$REVIEW" = 1 ] && echo true || echo false)" \
  "$([ "$CHECK" = 1 ] && echo true || echo false)" \
  "$(for p in "${PREFIXES[@]+"${PREFIXES[@]}"}"; do printf '"%s",' "${p//\"/}"; done | sed 's/,$//')")"
# The code goes in on stdin, which carries its bytes as they are; a Windows command line would not.
# Git Bash would rewrite /app into a Windows path on its way to docker; nothing here is a host path.
MSYS_NO_PATHCONV=1 docker exec -i -w /app -e PYTHONIOENCODING=utf-8 "$CONTAINER" \
  python - "$OPTIONS" <<< "$PYCODE"
