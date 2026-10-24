# ADR 0026 — Three steps, two modes, and decisions taken in the Studio

*Status: accepted, being built (the owner's decisions, 2026-10-04 and 2026-10-24). Supersedes in part
[ADR 0010](0010-a-commit-goes-through-the-pipeline.md) (« nothing in Superset approves »),
[ADR 0011](0011-the-gateway-token-has-an-allowlist.md) (for the routes that decide) and
[ADR 0025](0025-four-screens-on-one-page.md) (« promoting stays on the command line »).*

## Context

The engine has ten gates, an audit chain and a four-eyes rule, and they hold. What people were shown of them
did not. A live audit of the Studio at 4c23509, clicked through as dev.user, lead.reviewer, release.manager
and cem.analyst, found:

- **raw gates everywhere.** A version reads READY_FOR_REVIEW in one place, « DEV » in another, and the
  pipeline cards say « DEV CURRENT » for a project that is in PROD. An older READY_FOR_REVIEW version stays
  in review for ever, beside the one that replaced it;
- **four ways to validate and two ways to commit**, one of them a `window.prompt`, when a save already runs
  the same level-1 checks (`dashboards.validate`) and a commit already is the move to In review;
- **buttons that cannot work.** Export and Deploy are dead because the payload reads the package's `name`
  where the package records `file` (`main.py:636` against `lifecycle.py:412`). Deploy needs `bi.generate`
  (`main.py:886`), so the release manager gets 403. The report crashes the page on `checks.forEach`. Every
  dbt test is drawn as passed (`view.js:1476`). Preview is a 404 for the person who asked for the dashboard;
- **moves the commit refuses.** The canvas offers widths, heights and « take off the dashboard »; the
  commit's visual QA refuses each of them, about ninety seconds later. A parked chart cannot be put back;
- **nobody can decide inside Superset.** Approving is a shell command run under a name typed on the command
  line (`ai-bi.sh:68`). Today the release manager approves PROD, and approving PROD also publishes it, in
  the same call (`lifecycle.py:474-568`);
- **every SharpSight permission is given to Alpha and Gamma** (`studio/addon/sharpsight_bi.py:116`, `:147`);
- **the dbt experience leaves Superset.** « Modèles de données » opens dbt's own site with no top bar, its
  welcome page is dbt's stock text, a failed build looks like the last good one, an AI-generated model the
  PROD map reads (`bi_dev.aigen_*`) is in none of it, and a new metric is found to be wrong only after a
  seven-and-a-half-minute wait for an engine that does not start.

The owner then decided, and these are binding:

1. Superset is the only interface; SharpSight's pages sit inside Superset's own top bar.
2. People see three steps: **Draft → In review → Live (UAT or PROD)**. Checks run on save; one « Submit for
   review » commits and submits. The engine keeps every gate, the audit chain and separation of duties
   underneath, and **the requester can never approve PROD**.
3. Two Studio modes, **Analyst** (the default) and **Engineer**, one switch remembered per person.
4. Approving and publishing happen in the Studio: a reviewer sees Approve for UAT / Approve for PROD with
   what changed; a release manager sees Publish to <target>. The command line keeps working.
5. The dbt experience is in scope.
6. Fewer clicks, more accuracy: every button that remains works, and says what it does.

Three designs were drawn and judged: analyst-first, governance-first and minimal-change. Both judges chose
**governance-first** and named what to take from the other two. This record is the result.

## Decision

### The principle

**The Studio shows a control only when the engine would accept it, and says why in words when it would
not.** Every `may_*` flag in the payload and its refusal sentence come from one function,
`policy_engine.explain(identity, action, record)`, the same code that judges the click. A mode decides what
is shown, never what is allowed. Every decision names the version and the sha256 of its package, and the
engine refuses (409) when either is no longer what was shown.

### Three steps, mapped once

`STEP` sits in `models.py` beside `ENVIRONMENT`, and the Studio, the Projects page and the command line all
read it from the payload:

| Shown | Engine gates | Detail line |
|---|---|---|
| **Draft** | no version yet, DRAFT, AI_GENERATED, VALIDATING, VALIDATION_FAILED, UAT_FAILED | « Checking… », « Checks found 2 problems », « Sent back by lead.reviewer: … » |
| **In review** | READY_FOR_REVIEW, latest version only | « Waiting for a reviewer » |
| **Live · UAT** | APPROVED_FOR_UAT, UAT, APPROVED_FOR_PROD | for APPROVED_FOR_PROD: « approved for PROD by …, waiting to be published » |
| **Live · PROD** | PROD | |

An older READY_FOR_REVIEW version is shown **« Superseded by <v> »**. That is a display rule computed in the
payload, not a new gate and not a migration: the decision routes already refuse a version that is not the
latest, or whose sha256 differs. The raw gate stays in the payload for Engineer mode's hover.

### What people do, and what moves underneath

| Act | Who (capability) | Underneath |
|---|---|---|
| Save | developer (`bi.generate`) | `PUT draft` runs the level-1 checks and returns them. The layout is sent only when a layout move was made, so a title edit no longer writes widths that visual QA refuses. |
| Submit for review | developer (`bi.generate`) | `POST draft/commit`, unchanged: DRAFT → VALIDATING → READY_FOR_REVIEW, git commit and tag, package. A sheet shows what changed and takes a note. It cannot be sent while the last save's checks failed. |
| Approve for UAT | reviewer (`bi.approve_uat`) | today's `promote(UAT)`: → APPROVED_FOR_UAT, then the package is verified and the version moves to UAT by `system` **in the same call**. In this one-Superset kit UAT is a gate in place ([ADR 0017](0017-one-superset-so-promotion-is-a-gate.md)); a separate « Publish to UAT » would be one more person and more clicks for nothing the audience sees. |
| Approve for PROD | reviewer (`bi.approve_prod`, moved to `bi_reviewer`) | the first half of today's `promote(PROD)`: UAT → APPROVED_FOR_PROD only, with confirm and a comment. It no longer certifies or publishes. |
| Publish to PROD | release manager (new `bi.publish`) | `Lifecycle.publish()`, **lifted, not rewritten**, from the second half of today's `promote(PROD)` (`lifecycle.py:536-568`), which already resumes from APPROVED_FOR_PROD (`:482`): package re-verified, the certified / published / managed marks, the `who_gets_in` probes, the withdrawal to UAT when a probe disagrees. A run (202 + run id, polled), under `service.busy`, with drift re-checked inside the lock. |
| Publish to <target> | release manager (`bi.publish`) | the existing deploy, with its gate rule (`deploy.py:124-145`) kept and `bi.publish` in place of `bi.generate`. A polled run. |
| Send back | reviewer or release manager (`bi.reject`) | today's `reject`, naming the version: READY_FOR_REVIEW → DRAFT, UAT or APPROVED_FOR_PROD → UAT_FAILED (shown as Draft). A comment is required. |
| Discard draft | developer | unchanged, except that after a refused commit it restores the last committed specification, not the refused draft. |
| New dashboard | developer (`bi.generate`) | `generate(as_draft=true)`: the pipeline plans and composes, stores the result as the project's draft and stops before `store_version`. The analyst sees it before submitting. The command line's `generate` keeps today's behaviour. |

HELD is unchanged: nothing is committed over a Live version (`pipeline.py:215`). In this kit the DEV, UAT
and PROD dashboards are one Superset object, so a next version of a Live dashboard would change what the
audience sees before anyone approved it. The Studio says so in words. A DEV copy per version needs its own
record.

### Separation of duties, in the engine

Enforced in `policy_engine.require_approver` and a new `require_publisher`, never in the Studio:

- **roles are disjoint.** `bi_reviewer`: read, approve_uat, approve_prod, reject. `bi_release_manager`:
  read, publish, reject, restore, tools.use, access.manage — it **loses** approve_uat and approve_prod. So no
  one both approves and publishes;
- **nobody who made the version decides on it.** An approver or a publisher, at UAT and at PROD, is neither
  `created_by` nor one of the version's **contributors** — every person who saved its draft. `main.py:697`
  keeps a single `saved_by`; the draft gains a history, and the commit copies it onto the version. A chart
  edited in Superset, where the commit recorded its editors, adds them too;
- **the publisher is not the PROD approver** of the same version;
- **four-eyes cannot be switched off.** `four_eyes_for_prod` stops being a switch (`policy_engine.py:350`
  reads it today). A `false` is ignored, warned and audited as `policy:override_ignored`, and every approval
  record carries the policy values in force;
- **PROD reads only governed data.** A version whose charts read a relation outside the governed schema, or
  a dataset that is not certified, is refused at Approve for PROD with the relation named. From now on: the
  versions already in PROD are flagged, not moved.

### How a decision gets from Superset to the engine

- **A second token.** `AIBI_SUPERSET_DECISION_TOKEN` (`SHARPSIGHT_DECISION_TOKEN` in Superset) reaches only
  the decision routes — `POST /projects/{id}/versions/{v}/decisions/{approve|reject}` and
  `POST /projects/{id}/versions/{v}/publish` — and those are never in `SUPERSET_MAY`. Deploy leaves
  `SUPERSET_MAY` too. The ordinary gateway token keeps the blast radius ADR 0011 gave it. The allowlist, the
  extension and `test_extension_bundle.py` still change together.
- **The identity is `g.user`, and only that.** The body carries `{sha256, comment, confirm, step_up}`, never
  a user. Before it acts, the engine **pins the account** through its own admin session: active, holding
  `sharpsight_bi_reviewer` or `sharpsight_bi_release_manager`, with the Superset user id `people.py`
  recorded when it granted the role. An account made outside the people sync is refused.
- **A step-up for what reaches the audience.** Approve for PROD and every Publish ask for the person's
  password; the engine checks it with a fresh login against Superset (`/api/v1/security/login`, provider
  db), keeps nothing, and refuses after five failures in fifteen minutes (429, audited without the secret).
  Approve for UAT and Send back rest on the decision token and the pinned account, one field fewer per UAT
  approval. This is the owner's to confirm (see below).
- **In Superset.** New FAB permission `can_decide` on SharpSightBI, granted only to the two SharpSight roles;
  Alpha and Gamma stop receiving every SharpSight permission. The decision methods are POST only, on the
  `csrf_exempt=False` class, need `X-CSRFToken`, and refuse an `Origin` or `Referer` that is not the Superset
  host. `studio.html`'s `data-links` moves into a `<script type="application/json">` written with `|tojson`.
- **Audit.** Every attempt to commit, approve, reject, publish or deploy is recorded, accepted or refused,
  with user, channel (`Superset` or `command line`), version, sha256, outcome and reason. Today reject's
  capability check and the deploy and commit refusals are not. `promotion:*` records already in the chain
  keep reading back, and `/audit/verify` keeps passing.
- **Reading.** `GET studio` and `GET report` need a factory capability. cem.analyst reads the Data models
  page, not review material.
- **The command line** keeps every verb. Its token can still name any user, so on the command line
  separation of duties rests on trust; the audit now says which channel a decision came from.

What this does **not** stop: a Superset admin who resets a reviewer's password. The way out is the person's
own OIDC token, checked by the engine — the target architecture (`rbac.yaml:1-3`).

### Two modes

One switch, « Analyst | Engineer », in the Studio header. Analyst is the default. It is stored by the engine
(`GET`/`PUT /me/preferences {studio_mode}`, in `SUPERSET_MAY`, returned as `viewer.studio_mode`), so it
follows the person to another browser; `localStorage` is only a fallback when the call fails.

**Analyst** shows the step chip and its detail line, the switch, **Preview** (the requester owns the DEV
dashboard, so it opens), the **save state** (« Saved · checks passed », « Saved · 2 problems ▸ »), **Submit
for review**, and a ⋯ menu holding « Discard draft ». The canvas is drawn at the template's widths, read from
the payload. A tile shows its title. The inspector is one panel: Title, Description, Top N, and « Where
this number comes from » (metric → dataset → dbt model, with the real test result, linking to the Data
models page at that model). The copilot offers only chips it recognises; a refusal is headed « Not
understood » with examples, and Apply appears only when something is proposed. « Remove chart », with Undo
in the toast, replaces park, and is offered only where the payload says the slot may be empty.

**Engineer** adds the inspector's Data fields (metric, breakdown, chart type, applied in place with the
proposal under the field), the Filters, Interactions and Parameters tabs, row order and « Reset layout to the
template », the Data screen (datasets, columns, the lineage chain chart → metric → dataset → model → source,
tests with their real status, metrics with their expression), and the Versions screen (each version with its
step, approvals and history, what changed, what Superset holds now, the report, Export (.ssbi), Publish to
<target> when one exists, Restore).

**Layout moves come from one rule set.** `layout.allowed_moves()` and `may_be_empty` are served in the
payload, and the save-time checks use the rules the commit's visual QA uses. Width, height and park are not
offered today, because visual QA refuses them; a move comes back the day `allowed_moves()` offers it, and a
test proves that every move it offers passes visual QA.

**Role panels, not modes.** A reviewer with a decision to take gets a Review panel in place of the copilot:
what changed against the last Live version, the checks, who submitted, then Approve for UAT or Approve for
PROD, and Send back. A release manager gets Publish to PROD or to <target>. A button exists only when its
flag is true; otherwise the panel prints the reason. Someone who may not edit sees no editing control at
all, and one sentence saying why. The Projects page lists « Waiting on you » first, and `?review=1` opens
the Studio with the Review panel already showing.

### dbt, inside the top bar

- **/sharpsight/data-models/**, a page under Superset's top bar, holds dbt's site in a same-origin iframe
  below it; `?model=` and `?table=` open it at a model. `/sharpsight/dbt-docs/` stays the raw file server for
  that iframe, and nothing links to it directly. The SharpSight menu entry points to the page.
- A header strip shows the last build — time, passed or failed, the failed node — and test counts from the
  prod build, with the dev branch counted apart. `dbt_build.py` writes a build-status file on every build and
  keeps the last good manifest.
- An **Overview** docs block in SharpSight's words replaces dbt's welcome; tests get descriptions.
- A **metrics catalogue**, readable with `bi.read`, searched by metric, synonym **or table name** — the name
  copied from « Voir la requête », `aigen_*` included and labelled « generated for <project>, not certified ».
- **Lineage reaches Superset**: `lineage.py` builds dashboard → chart → metric → dataset → model → source from
  the engine's records, behind `GET /models` and `GET /lineage/{kind}/{id}`; dbt exposures are generated at
  build time so dbt's own graph ends at the dashboards.
- **Adding a metric**: `ai-bi.sh metric new <id> --on <dataset>` writes the file with every required field;
  `ai-bi.sh check` loads the registry in a one-shot container and prints the error in seconds;
  `ai-bi.sh reload` calls a command-line-only `POST /registry/reload`, which builds and cross-checks a new
  registry and swaps it in only when it passes. The cross-check now finds a `lineage.dbt_models` absent from
  the manifest and an expression naming a column the dataset lacks.

### What is removed or merged

The four Validate entries (« Run Validation », « Validate now », the palette's « Validate the draft », the
key `v`) merge into Save. « + New Release », the palette's « Commit a version » and the `window.prompt` merge
into Submit for review. Gone: the three « promoting is on the command line » callouts and Settings' « Nothing
here approves » (replaced by the panels); the DEV/UAT/PROD pipeline cards (replaced by the step chip);
width, height, park and their keys (until `allowed_moves()` offers them); « + Add metric », which was always
disabled; the rail's copies of Superset's own links, and rail « Releases »; zoom and « Widest » (the canvas
is drawn at Fit); the duplicate « dbt Models » tab and the duplicate Lineage and Tests tabs; the carets that
do nothing; and every chip the copilot does not recognise. « Open dbt docs » in a new tab becomes « Open in
Data models », same tab, at the model.

## Consequences

- People count fewer clicks where they asked for it and a few more where a second person is the point:
  inside the Studio, change a title and save, 2; draft to In review, 2, and it no longer fails 90 s later.
  From Superset's top bar: a typed request to a dashboard in review, 6 (SharpSight, Projets, New dashboard,
  Create, Submit for review, Submit); approve for UAT, 5 (SharpSight, Projets, the row, Approve for UAT,
  Approve); approve for PROD, 6 with the confirm box, plus a comment and the password; publish to PROD, 5
  plus the password; an analyst finding where a number comes from, 4 instead of 11, never leaving the top
  bar. Each was impossible in Superset before, or failed.
- The kit has one account per role, so three different people are needed to reach PROD, and someone who
  saved a draft can no longer decide on it. That is correct, and it can stall the kit: the end-to-end check
  uses dev.user, lead.reviewer and release.manager, and nothing else.
- `ai-bi.sh approve <p> PROD` now stops at « approved for PROD »; `ai-bi.sh publish <p> PROD`, as
  release.manager, finishes it. Anything outside this repository that calls approve PROD sees that change.
- A re-publication of today's cem-qoe to PROD is refused until its map stops reading `bi_dev.aigen_*` or that
  model is governed. The Review panel says so instead of looking like a regression.
- Publishing is a polled run, not a call held open for sixty seconds: the command line and `tools/e2e.sh`
  read a run id, and two attempts at once give 202 and 409.
- The Studio's harness promises change with it: no `window.prompt`, no « Run Validation », no
  `data-status: 'pass'` written by hand, and every enabled button, clicked, changes what its label says or
  answers in a sentence.

## Open for the owner

1. **The password at UAT.** This record asks for it at Approve for PROD and at Publish only. Asking it at UAT
   too would make « Superset alone cannot approve » true for both gates, at one field per UAT approval.
2. **PROD approval moves to the reviewer**, and the release manager publishes without approving — the
   owner's wording, but not today's meaning of `ai-bi.sh approve … PROD`.
3. **Whether the engine starts on a failed dbt build.** If it does, governed data may be stale while the
   Studio looks healthy; if it does not, the Data models page cannot show the failure.
4. **A next version of a Live dashboard** needs a DEV copy per version, and its own record.

## Revisit when

- the person's OIDC token reaches the engine: the decision token, the account pinning and the password step
  are then replaced by checking that token;
- a second Superset is the norm rather than the exception: UAT then needs its own Publish, as PROD has;
- visual QA learns a width or height rule that `allowed_moves()` can serve: the moves come back in Engineer.
