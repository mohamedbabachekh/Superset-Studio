# ADR 0027 — Copilot first: v1 is one loop, ask, see it live in Superset, submit, approve

*Status: accepted, being built (the owner's decisions, 2026-10-24). Supersedes
ADR 0026 (« three steps, two modes », recorded only on the unmerged branch `wip/adr-0026-simplify`) and
the copilot part of [ADR 0012](0012-the-copilot-is-deterministic-and-proposes.md).
Supersedes in part [ADR 0010](0010-a-commit-goes-through-the-pipeline.md) (« nothing in Superset approves »),
[ADR 0011](0011-the-gateway-token-has-an-allowlist.md) (for the routes that decide, and the identity the
gateway carries), [ADR 0021](0021-the-control-plane-and-the-execution-plane.md) (dbt leaves the execution
plane), [ADR 0022](0022-two-canvases-compose-and-live.md) and [ADR 0025](0025-four-screens-on-one-page.md)
(the Studio's v1 surface). Parks [ADR 0024](0024-a-deployment-carries-the-package-and-is-read-back.md).*

## Context

A re-audit of the kit at 4c23509 — probes run live as dev.user, lead.reviewer, cem.analyst, east.analyst and
guest.user, a replay of the copilot's phrasings, and an audit of every chart — found that the parts underneath
hold and that the loop a person would use every day does not exist:

- **the query layer is sound.** 299 of 299 charts return data with 0 errors, and 37 of 37 sampled numbers
  equal direct SQL. Superset's `form_data` matched the specification exactly on the generations checked;
- **nobody can create a dashboard without a terminal.** The extension's API has no generate route
  (`studio/extension/backend/src/sharpsight/bi/api.py:91-341`), and the daily loop takes 6 terminal commands,
  10 in practice;
- **the requester gets a 404 on their own draft.** Dashboard 152, owned by the service account only, answers
  404 to dev.user; dashboard 135, with dev.user as owner, answers 200. Superset 6.1 checks owners before roles
  and before the publish flag;
- **the copilot is a regular-expression reader.** Free text is right 15 times out of 27 on one scorer, and 0
  of 2 French edits. Turning on a model changes none of its answers, because `main.py:85` builds the Copilot
  with no parser. The structured calls the same code exposes (`alter`, `compose`) were right 8 times out of 8,
  including 3 correct refusals. 4 of 16 generations were silently wrong — an unknown term (« Churn », « device
  type », « hourly ») was replaced by something else and nobody was told;
- **an applied edit takes 120 s to appear** (dbt about 44 s, a screenshot about 40 s), and one global lock
  made one audit wait 11-12 minutes behind 409s. A PUT of the changed chart in place takes 0.06-0.11 s, on the
  same id, with the layout and the filters intact; without the native-filter defaults a KPI reads 3900
  instead of 50;
- **dbt earns nothing here.** Its generation steps finished in 2 of 37 runs, both only to add `region_iso`
  for a map, and took 44-82 s each time. They made one copy of the mart per project; one of those copies, 20
  days stale, now feeds PROD chart 906. The dbt project transforms only synthetic rows (`engine/sql/bootstrap.sql`
  generates 23,040), holds 0 semantic models and 0 metrics, and `/health` reports `available: true` over both
  zeros. The Studio draws every dbt test as passed (`view.js:1477`), and the docs page leaves Superset's top bar;
- **security has one critical leak.** guest.user and east.analyst — allowed 0 and 3 regions — downloaded a
  418,398-byte package and a 134 KB screenshot showing all 16 (S1). The gateway trusts the
  `X-SharpSight-User` header the extension sets, so anything holding its token can act as anyone on the
  allowlisted routes (S2). An approval applies the latest version, whatever the reviewer saw (S4), and runs
  outside the lock (S5). Refusals, downloads and sensitive reads are not all audited (S7). Every SharpSight
  permission is granted to Alpha and Gamma (`studio/addon/sharpsight_bi.py:116`, `:147`), and a refusal is
  Superset's raw JSON « Issue 1011 »;
- **the state is fragile.** One stored version carries a field this branch's model refuses (`contributors`,
  written by the paused branch: in 1 of 40 versions, 0 projects, 0 runs), and because `models.py:29-30`
  forbids extra fields, `GET /projects` answers 500 and the SQL Lab panel and the BI Factory sync go down with
  it. `tools/e2e.sh` passed 12 of 12 while that was true, and its leftovers are 11 of the 20 projects the owner
  sees. `bash ai-bi.sh` with no argument starts and rebuilds the kit, which is how an audit agent caused an
  80-second outage.

ADR 0026 had answered an earlier audit with three steps, two modes, a decision token and a password step-up.
Its build (77 files, +14,853 / −4,389) was paused before any rebuild, test or end-to-end run, and the owner
never saw a verified build of it.

The owner then decided, on 2026-10-24, and these are binding:

1. Superset is the only interface. SharpSight's pages sit inside Superset's own top bar; nothing redirects
   out, and a feature that acts is not delivered as a read-only dashboard.
2. v1 is **one loop**: ask for a dashboard in French or English, see it live in Superset within seconds,
   change it in words, submit it, and have it approved — on the same page.
3. The copilot is **a model** over the governed vocabulary, selectable by configuration: Claude, OpenAI,
   Azure OpenAI, or any OpenAI-compatible server on site. With none configured, it runs in a labelled limited
   mode.
4. **dbt is removed entirely**, now. It comes back only if a real data transformation needs it.
5. **One approver.** By default someone other than the requester approves; a setting allows the requester
   to approve their own dashboard, and that approval is recorded as a self-approval.
6. v1 is **a pilot on demo data**, labelled so. There is one Superset, so deploying to another is out of v1.
7. From the paused branch, take three pieces — draft ownership, approval bound to the exact version, the
   three state labels — and nothing else. Do not merge it.

## Decision

### What stays

Superset 6.1 as the only BI application and renderer, reached only through its REST API by
`engine/aibi/superset_adapter.py` — no fork and no write to its metadata database
([ADR 0001](0001-superset-is-the-bi-application.md), [0002](0002-native-first-then-the-extension-no-fork.md),
[0004](0004-superset-only-through-its-rest-api.md)). The governed registry (`governance/registry`) as the only
vocabulary. Spec-first generation from templates (`DashboardSpec`, slot filling, `layout.py`,
`dashboard_agent.validate`). `validation_agent` and `visual_qa_agent`, run on Submit. The proposal → diff →
apply contract of ADR 0012. The security already fixed: the `SUPERSET_MAY` allowlist, CSRF on the
extension, `tools.apply_access`, the `_sees_the_picture` tile rule, the SQL validator, `policy_engine.py` and
the hash-chained `audit.py`. The `.ssbi` package with its checksum and the git history of every
specification, as the release record of each Live version. The CEM QoE Overview layout (KPI row, trend,
distribution, regional bar, map, native filters) as the default generated shape. The ops tooling (install,
start and stop, `ai-bi.sh test`, e2e, check-adapter, compatibility, the bundle tools). The SQL Lab panel,
frozen.

### The copilot is a model that returns a plan, and the engine decides

One turn, on `/sharpsight/studio/<project>/` or from « New dashboard » on the Projects page:

1. **What the model receives** is the vocabulary card (`llm.vocabulary_card`: the registered metrics, the
   dimensions, the grains, the templates, which slot accepts what), the current specification (chart titles
   and ids, slots, native filters and their defaults) and the conversation. **Never a row of data and never a
   credential.**
2. **What it returns** is strict JSON: `{ops: [...], questions: [...], not_done: [...], answer?}`, where an
   op is one of a closed set — `create`, `add`, `replace`, `change_metric`, `change_dimension`,
   `change_chart_type`, `change_grain`, `top_n`, `sort`, `set_time_range`, `remove`, `rename`, `move`,
   `regenerate` (scope `chart`, `section` or `dashboard`, keeping the chart ids wherever the slot survives) and
   `explain`. Anything else is refused as a whole.
3. **The governance net checks it** before anything is built: `coerce_requirement` drops any id outside the
   registry and says so; the existing alter and compose validators check what a slot accepts and the metric
   clearance of that person; `policy_engine` checks the capability. No SQL, script or model is ever taken from
   a prompt.
4. **An unknown term becomes a question, never a substitution** (« Churn is not a governed metric: use
   Degraded Rate? »). A plan that does only part of a request lists what it did not do, and Apply stays off
   until the person accepts that list. A request with no subject never falls back to a shared `untitled`
   project.
5. The person sees **a diff in chart titles**, not slot ids, the expected result of the checks, and every
   « not done » item.

The provider is configuration (`AIBI_LLM_PROVIDER`: `claude`, `openai`, `azure`, `openai_compatible` with
`AIBI_LLM_BASE_URL`, or `none`). With `none`, or when the provider is down, the deterministic reader answers,
widened with French verbs, « top N », « by X instead of Y » and chart-type words, under the same contract;
the page shows one « limited mode » pill, not a paragraph. Every turn — plan, apply, refusal, question — is
audited with the user, the channel, the model id and a hash of the vocabulary card.

### Apply is in place, in seconds, and can be undone

Applying a plan **updates only the changed charts, in place, on the same ids** of the requester's draft
dashboard — `slice_name` and `params` together, layout through `json_metadata` only — re-queries each changed
chart through `chart_agent.query_context` with the dashboard's native-filter defaults rebuilt (including
`defaultToFirstItem`), runs the **fast checks**, and reloads the framed dashboard. No pipeline, no screenshot.
The target is **3 seconds or less** from Apply to visible. Undo re-applies the previous specification in one
click.

The fast checks, on every apply: each changed chart returns rows with no error; the period in a title matches
its time filter; the chart reads the governed schema `bi` and nothing else; the data is fresh enough for a
relative filter; a Top-N sorts NULLs last; labels are not truncated; duplicate charts are flagged.

### Three states, and one approval in the Studio

People see **Draft → In review → Live**. The ten gates and the pipeline's steps stay underneath as history;
the mapping from gates to the three names is computed once, in the engine, and every surface reads it.

- **Draft.** Generation stores the result as the requester's draft. **The requester owns it**: the engine
  sets the dashboard's owners (the requester, and the assigned reviewer when there is one) and reads them
  back. Hand edits made in Superset's own Explore and dashboard editor are kept, not set back; who made them
  (`changed_by`) is read and shown at Submit.
- **Submit** runs the full checks — the validation, visual QA, a check that saved params match Superset's
  control panel, and the package — and moves the version to In review.
- **Approve** is on the Studio's review card, beside « Request changes ». By default only **someone other
  than the requester** may approve; the policy setting that allows self-approval records such an approval
  as `self_approval: true`. Every decision carries **the version and the sha256 of its package**, and the
  engine refuses (409) a decision whose version or checksum is no longer the one shown. A decision runs under
  **the project's lock**. Approve publishes the dashboard with the roles `rbac.yaml` gives it, and writes the
  package and the audit record.

The command line's `request`, `validate`, `commit` and `approve` stay, as an audited break-glass path
(`channel=cli`), not as the daily one.

### Identity, permissions and refusals

- **S1.** The package and screenshot routes leave `SUPERSET_MAY` or sit behind `_sees_the_picture`, the rule
  the tiles already obey; the engine routes nothing calls are removed.
- **S2.** The engine stops trusting `X-SharpSight-User` from the gateway. Superset signs a short-lived
  per-user assertion (an HMAC over the user, a timestamp and the route, with an expiry), minted from the
  person's Superset session, and the engine refuses a gateway call without a valid one.
- **S4.** A decision is bound to the version and the sha256, as above.
- **S5.** Approve and Request changes take the project's lock.
- **S7.** Every 401, 403 and policy refusal, and every package, screenshot and tile read, is audited with the
  channel.
- SharpSight's permissions are granted to the `sharpsight_*` roles of `rbac.yaml`, **not to Alpha and
  Gamma**. A refusal renders a styled page under the top bar, never raw JSON.

### Concurrency and state

**One lock per project** replaces the global one, so two people generating on two projects both succeed.
Store reads are **tolerant**: an unknown field is ignored with a logged warning, the list of projects reads
each project in its own try, and every record carries a `schema_version`. One code version uses one
`aibi-state` volume.

### dbt leaves, entirely

Removed: the generation path (`dbt_agent.py`, the pipeline's `generate_dbt_model`, `dbt_compile`, `dbt_test`,
`dbt_run` and `register_dataset` steps, the dbt tools, the `bi_dev` schema and its `aigen_*` tables, the
`ai/<project>` branches); the copilot's dbt vocabulary; the SharpSight menu entry and `/sharpsight/dbt-docs/`;
the Studio's dbt tabs; the dbt tables on the governance dashboards; the semantic-layer probe in `/health`; the
`dbt-runner` container and its two volumes; `governance/dbt`.

In their place: **the QoE mart is one SQL build, run at bootstrap**, with `dim_region` joined in so that
`region_iso` is a column of `bi.mart_cem_qoe_daily` and a map needs no transformation. **The 31 dbt tests
become engine data checks.** Chart 906 on dashboard 117 is repointed to `bi.mart_cem_qoe_daily`, chart 976's
« today » is fixed, and a map turned into a table shows region names, not ISO codes. The metrics stay in the
registry's YAML, where they already were.

### Out of v1, parked or removed

- **Deployment to another Superset** (`deploy.py`, the targets, `run-target`) is parked behind a flag, with
  its tests kept. ADR 0024 holds for the day it is switched back on.
- **The photographed-tiles canvas** (Compose) is behind a flag; the Live, Superset-rendered dashboard is the
  workspace, and Superset's own edit mode moves and resizes.
- **The four raw-table governance dashboards** (BI Factory, Data Quality, Impact Analysis, Releases) are
  removed, replaced by « My work » and « Waiting for my review » on the Projects page. The Audit trail stays,
  read-only, for auditors.
- **The auto-fix loop** (`fix_problems`, `re_render`, which failed 4 times out of 4): a failed check comes back
  to the person as a sentence or a proposal.
- **Test debris**: e2e runs under its own prefix and deletes what it creates; what earlier runs and the
  re-audit left (`end-to-end-check-*`, `reaudit-*`, `untitled`) is removed once, before acceptance.
- From `wip/adr-0026-simplify`: everything except the three pieces named above. Each piece is re-tested
  here; the branch is deleted once they have landed.

### The surface

- The Projects page gets a **« New dashboard »** prompt (French and English) and the two lists.
- The Studio page is the live draft, a copilot pane, the diff, the « not done » list, Undo and Submit, and the
  review card. Labels are in French to match Superset's top bar, with English kept; chart titles replace slot
  ids and plain state names replace `READY_FOR_REVIEW`. The Studio follows Superset's theme. The review view
  reads at phone width, read-only.
- One allowlisted, generic forwarder in the extension replaces its hand-written methods and carries
  generate, the copilot turn, undo, submit and the decisions.
- `bash ai-bi.sh` with no argument prints help; starting is `bash ai-bi.sh start`. e2e fails on a `/health`
  error or a 500 from `GET /projects`.

### The bar for v1

On the running kit, on the cleaned state, as the real accounts:

- dev.user creates a dashboard from the Projects page with no terminal and opens it as its owner (HTTP 200,
  the charts render); the median from prompt to visible is 60 s or less;
- ten scripted edits — weekly; top 5 regions; by RAT instead of region; replace the ranking with a map; remove
  the distribution; rename; add a KPI; « rends la tendance hebdomadaire »; « ajoute un KPI des utilisateurs
  actifs »; regenerate with a monthly view — are each visible within 3 s (p95) on the same chart ids, with
  native-filter numbers right; « churn » produces a question;
- the replay battery, with the configured model: free text 24/27 or better (baseline 15/27), generation 14/16
  or better (baseline 10/16), 0 invented ids, both French items and both chips; in limited mode, 20/27 or
  better;
- Submit catches every chart without rows, every `bi_dev` dataset and every title whose period disagrees with
  its filter;
- lead.reviewer approves in the Studio; dev.user's self-approval is refused and audited while the setting is
  off; a stale sha256 is refused; a gateway call naming another user without a valid assertion is refused;
- east.analyst and guest.user get 403 on the package, the screenshot and the tile of a full-row render;
  cem.analyst gets a styled « not allowed » page;
- `ai-bi.sh test`, e2e and the copilot battery pass; `GET /projects` answers 200 and `/health` has no error,
  after a restart too; e2e leaves nothing behind; two people generating on two projects at once both succeed.

## Consequences

- The model sees the vocabulary card and the request: the metric names, their descriptions and the brand
  leave the premises when the provider is not on site. That is the owner's to clear (CNDP, law 09-08) per
  provider; `openai_compatible` on site keeps everything in, and `none` sends nothing.
- A model is less predictable than a regular expression, so the net does the deciding: the model can only
  name ids the registry holds and operations the engine executes, and its lift is measured by one scorer, in
  the engine's tests, not argued.
- Making the requester an owner lets them hand-edit their draft. That is wanted, and it is why `changed_by` is
  read at Submit and the fingerprint is checked after approval: an unreviewed edit must not reach Live
  silently, and good native work must not be lost.
- Self-approval exists as a setting because the kit, and a small team, may have one person. Where a second
  person exists, the default holds, and every self-approval is visible in the audit as one.
- In one Superset the draft and the Live dashboard are one object until a DEV copy per version exists: a next
  version of a Live dashboard is edited on a copy, never on Live in place.
- Removing dbt goes against the written brief, which names dbt (« dbt when required »). The owner said yes
  explicitly; it returns as an upstream data job, never inside the copilot, the day a real extract needs a
  transformation.
- The pilot runs on synthetic CEM data. The real Roaming and Bassin de vie dashboards read datasets the
  registry does not cover; a business go-live needs real, fresh data first.
- The command line can still name any user with its own token. On that channel separation of duties rests on
  trust, and the audit says which channel a decision came from.

## Revisit when

- a real CEM extract lands and needs a transformation: dbt comes back as a scheduled upstream job;
- the owner confirms a separate UAT or PROD Superset: deployment is unparked, with its own capability for the
  release manager, under ADR 0024;
- the owner confirms the visual builder of the V3 brief: Compose comes back with real renders per slot and
  only the moves visual QA accepts;
- the person's own OIDC token reaches the engine: it replaces the signed assertion.
