# The V3 brief, section by section — what is built, and what is not

`SharpSight_BI_Studio_AI_Visual_Builder_Spec_V3.md`, all sixty sections, against this repository on
2026-10-19 — **revised on 2026-10-24** for wave 1 of [ADR 0027](adr/0027-copilot-first-v1.md), which removed
or parked several things this file used to call built, and for the re-audit of that day, which found some
« built » verdicts were not true. v1 is a pilot on demo data. Four verdicts and nothing in between:

| | |
|---|---|
| **built** | it is here, it runs, and something tests it |
| **partly** | some of it is here; the rest is named below with what is missing |
| **parked / removed** | it was built, and ADR 0027 took it out of v1 — behind a flag, or deleted. Every one says **why** |
| **not here** | it is not built. Every one says **why**, and whether the reason is a decision, a measurement, or work not yet done |

The first version of this document was not run against a live Superset (no Docker daemon); the re-audit of
2026-10-24 was, as five real accounts, and its findings are in [ADR 0027](adr/0027-copilot-first-v1.md).

---

## §0–§4 · The Superset-native revision

| | | |
|---|---|---|
| §0 | Superset is the BI application; SharpSight extends it | **built** — [ADR 0001](adr/0001-superset-is-the-bi-application.md) |
| §0.1–5 | Do not rebuild Explore, SQL Lab, the dashboard builder, a chart engine, a renderer | **built** — none of the five exists here, by construction ([ADR 0006](adr/0006-the-canvas-edits-the-specification.md)) |
| §0.6 | No large fork | **built** — the fork is empty ([ADR 0002](adr/0002-native-first-then-the-extension-no-fork.md)) |
| §1–2 | Two surfaces: Superset-native BI Studio, and the enterprise portal | **partly** — the BI surface is built; the portal (`sharp-sight-web`) is not, and the API it would call is what the engine already exposes |
| §3 | Build as a family of Superset extensions | **partly** — one `.supx` (a backend API, two commands, a SQL Lab panel). The workspace is a page, because 6.1.0 contributes nowhere else ([ADR 0005](adr/0005-the-studio-is-a-page-not-a-panel.md)) |
| §4 | The native UI map, with SharpSight around it | **built** — Superset's own pages, plus the SharpSight menu, the *Audit trail* dashboard, the Projects page and the Studio. The four other record dashboards were removed in wave 1 (ADR 0027): they drew raw tables a person had to read row by row |

## §5–§12 · The dashboard, the assets, the semantics

| | | |
|---|---|---|
| §5 | Superset's dashboard builder is the canvas | **partly** — Superset's builder stays open and is the runtime; the Studio's canvas edits the specification instead of the dashboard, which is §49.3's option 2 ([ADR 0006](adr/0006-the-canvas-edits-the-specification.md)) |
| §6 | Project context injected into the UI | **built** — the Studio's command bar; tags on the dashboard; the SQL Lab panel. Not inside Explore: no extension point |
| §7 | Asset Library | **built** — the left pane's three tabs: **Components** (the chart kinds grouped as a builder groups them, the governed columns that may become filters, the template's rows, and what a specification does not carry, said rather than hidden), **Templates** (what this project is bound to, slot by slot) and **Outline** (what is on the dashboard now, the free slots, the parked charts, the datasets and the metrics). A kind drags onto a row of the Compose canvas, which is parked (§47.4); what is placed is still a proposal, because a chart without a governed metric is not a chart |
| §8 | Outline | **built** — the explorer's outline, by section |
| §9 | Local vs shared assets | **partly** — certification and ownership are shown everywhere; « local to this project » exists for generated datasets (`dataset.project`), and is not a scope a person chooses |
| §10 | Native Explore stays the chart editor | **built** — and what Explore changes beyond a specification is named and set back on commit |
| §11 | SQL Lab stays the SQL IDE | **built** — with the SharpSight panel in it. Monaco is not swapped in: 6.1.0's editor contribution was not needed |
| §12 | Semantic layer in Explore | **partly** — the registry is the semantic layer and governs everything the engine builds; Superset's own semantic-layer extension module is **absent from the 6.1.0 package**, so governed metrics are mapped into datasets instead. No DAX, no Power Query, no second modeling engine — as asked |

## §13–§18 · Transformations, AI, visualizations, code

| | | |
|---|---|---|
| §13 | A transformation tool inside the Superset experience | **parked / removed** — dbt was removed on 2026-10-24 because it transformed only demo rows and slowed every generation that used it ([ADR 0027](adr/0027-copilot-first-v1.md)). Its dashboard, its documentation page and the Studio's tabs went with it; the governed tables are one SQL build at bootstrap |
| §14 | AI assistant inside the interface | **partly** — the Studio's copilot is deterministic ([ADR 0012](adr/0012-the-copilot-is-deterministic-and-proposes.md)): the re-audit measured it right 15 times out of 27 on free text, 0 of 2 in French, and unable to create a dashboard. ADR 0027 makes it a model returning a checked plan (*planned*). Superset's own chat contribution does not exist in 6.1.0, which is moot on a page of ours |
| §15 | The AI workflow | **partly** — discovery, plan, specification, validation, preview, commit are built. The brief's transformation step is not: dbt was removed on 2026-10-24 because its steps finished in 2 of 37 runs, only to add a region code the mart now carries ([ADR 0027](adr/0027-copilot-first-v1.md)) |
| §16 | AI fills a template's slots | **built** — a template's slots are what both the planner and the copilot fill |
| §17 | Custom telecom visualizations | **not here** — a visualization plugin is compiled into Superset's frontend; this kit does not rebuild it. `governance/registry/visualizations.yaml` lists `TelecomQoEChart` as approved-but-not-installed, and a specification asking for it is refused rather than silently redrawn |
| §18 | Advanced JS/CSS, safely | **built** — the AI never writes CSS: a template names design tokens, and the generator turns a token into a rule scoped to one dashboard. No `<script>`, no Python, no shell from a prompt |

## §19–§25 · Governance, git, review, release, the extension API

| | | |
|---|---|---|
| §19 | Governance drawer | **built** — the chart's inspector (metric, definition, owner, certification, dataset, domain, grain, section) and the dashboard's *Security* tab (audience, classifications, row-level rules, what is not certified) |
| §20 | Version control and git in the menus | **partly** — validate and commit are commands in SQL Lab and in the Studio; git holds every version's specification, and the engine's `restore` route re-applies one — with no command and no button calling it. Superset's own dashboard menu takes no SharpSight entry: no extension point |
| §21 | BI review inside Superset | **partly** — the Studio's « Changes » tab shows what a draft changes about its version, and what Superset holds against what was validated. Approving is deliberately elsewhere ([ADR 0010](adr/0010-a-commit-goes-through-the-pipeline.md)) |
| §22 | Release and deployment controls | **partly** — the « Releases » tab lists every version, its gate and its package. Promotion is the command line, on purpose; deployment to another Superset is parked (§48.4) |
| §23 | The Superset API boundary | **built** — REST only, never the metadata database ([ADR 0004](adr/0004-superset-only-through-its-rest-api.md)) |
| §24 | A suite of extensions (core/ai/data/devops/viz) | **partly** — one `sharpsight-bi.supx`, as §24 itself allows for V0 |
| §25 | Views, commands, menus, editors, chat, backend API, MCP, semantic layer | **partly** — commands and a backend API are contributed; views are a page; menus are Flask-AppBuilder's; **no chat, no MCP tool, no semantic-layer module** on the pinned version (`fastmcp` is not in the image) |

## §26–§37 · Theme, fork policy, backend, data, AI factory, QA, environments

| | | |
|---|---|---|
| §26 | Token-based theme | **built** — SharpSight's colours lead the interface and the dashboards; a client's brand is an accent and a series. The tokens still live in three files kept alike by hand |
| §27 | Fork policy, extension-first | **built** — the decision tree was followed and recorded ([ADR 0002](adr/0002-native-first-then-the-extension-no-fork.md)) |
| §28 | SharpSight as an external control plane | **partly** — the engine is that control plane; Keycloak and the portal are not built, and identity arrives as a header behind a shared token |
| §29 | Sources → transformation → registry → Superset | **partly** — built on PostgreSQL ([ADR 0016](adr/0016-postgresql-only-for-governed-data.md)), on synthetic rows; the transformation is one SQL build at bootstrap, since dbt was removed on 2026-10-24 for transforming only demo rows ([ADR 0027](adr/0027-copilot-first-v1.md)). Airflow is not used |
| §30 | The AI BI factory, Superset-native | **built, deterministic** — the pipeline's steps, the registries, the gates. Started from the command line only: the extension has no generate route yet (ADR 0027, *planned*) |
| §31 | AI testing and visual QA | **built** — 220 checks, the dashboard rendered in a browser, a screenshot read back, the queries the real charts made. Never bypassing Superset's permissions: the probes are accounts holding one role or none |
| §32 | Separate DEV/UAT/PROD Supersets | **not here** — one Superset and one warehouse; promotion is a gate, a package and a record ([ADR 0017](adr/0017-one-superset-so-promotion-is-a-gate.md)) |
| §33 | The `.ssbi` package | **built** — cut from the committed version, with its manifest, its checksums and what it was built with |
| §34 | On-prem deployment | **partly** — Docker Compose, the kit plus the overlay. No Keycloak, RabbitMQ, MinIO or git server: the slice needs none of them |
| §35 | Versioning strategy | **built** — `governance/registry/compatibility.yaml`, with what is actually running put beside it, and `/health` saying when something is untested |
| §36 | Security | **partly** — Superset RBAC, SharpSight RBAC, RLS, read-only AI SQL, timeouts and limits, extension checksums, audit. **Keycloak SSO is not built**; the extension bundle is checksummed, not signed |
| §37 | Performance | **partly** — the workspace loads one payload and then the lists; long work is the engine's, with a run id. But the re-audit measured about 150 s for a generation and 120 s for an applied edit to appear; ADR 0027's target is 3 s for an edit, by updating the changed charts in place (*planned*) |

## §38–§45 · The POC, its acceptance, the backlog

| | | |
|---|---|---|
| §38 | The fourteen-item POC package | **partly — no score claimed.** This row used to say 12 of 14; the re-audit counted 7 built in a usable form, 5 Studio-only or stood in for by a dashboard, and 2 missing (a custom telecom visualization, §17; an MCP tool, `fastmcp` absent). Wave 1 then removed the dashboards behind three of the five. Item by item: [`ai-bi.md` §3](ai-bi.md) |
| §39 | POC acceptance — native BI | **built** — a developer opens Superset, sees the project context, uses SQL Lab, Explore and the dashboard builder, and takes governed datasets and metrics from the Studio |
| §39 | — governance | **partly** — certification, owner, domain and freshness are visible. The impact-analysis dashboard was removed in wave 1, and the transformation status went when dbt was removed for transforming only demo rows ([ADR 0027](adr/0027-copilot-first-v1.md)) |
| §39 | — AI | **partly** — the chat is there, discovery and certified metrics are used, a chart is created and validated. A chart *preview before saving* is the proposal and its validation, not a rendered preview; and nothing generates a transformation any more |
| §39 | — lifecycle | **partly** — validate, commit, review, DEV → UAT, PROD needing a second person, every promotion recorded. Approving is on the command line, and an approval is not yet bound to the version and checksum the reviewer saw (ADR 0027, S4, *planned*) |
| §39 | — technical | **built** — no metadata-database writes, a real `.supx` through the approved mechanism, Superset independently upgradeable within the matrix |
| §40–41 | The phase backlog and the coding rules | **built** — the twelve rules are ADRs 0001, 0004, 0006, 0010–0012 and this file |
| §42–45 | Final architecture, the reference baseline | **built** — pinned version, extension APIs checked against the image before use, a compatibility matrix rather than `latest` |

## §46–§60 · The AI Visual Builder

| | | |
|---|---|---|
| §46 | The product decision, the feasibility table | **built** — the staged reading is [`superset-studio.md`](superset-studio.md) |
| §47.1 | Three panes and a drawer | **built, then replaced by the owner's layouts** — four SCREENS on one page (builder, assistant, governed data, releases), switched from the rail, each with its own tab row and its own actions. The builder keeps the three panes; the drawer's tabs became the release screen's ([ADR 0025](adr/0025-four-screens-on-one-page.md)) |
| §47.2 | The command bar: environment, save state, undo/redo, preview, validate, commit, export, deploy | **partly** — environment, save state, undo/redo, preview, validate and commit are built. **Export .ssbi is not working as built**: the re-audit found the Studio's version list reads the package's `name` while the package record stores `file` (`engine/aibi/main.py`, `engine/aibi/lifecycle.py`). Wave 1 makes the list read `file`; until a run on the kit downloads a package from the Studio, Export is not called built. **Deploy is parked** behind `AIBI_DEPLOY_ENABLED` ([ADR 0027](adr/0027-copilot-first-v1.md)): v1 has one Superset, so there is nowhere to deploy to; the code and its tests are kept under [ADR 0024](adr/0024-a-deployment-carries-the-package-and-is-read-back.md). Draft / version / package are never conflated |
| §47.3 | The project and asset explorer | **built** — see §7: three tabs, and search in the bar as well as in the pane |
| §47.4 | The canvas | **parked / removed** — the **Compose** canvas (grid, drag to another row, resize, reorder rows, row heights, zoom, the template's viewport widths, each tile a photograph cut from one picture of the dashboard) is parked behind a flag by [ADR 0027](adr/0027-copilot-first-v1.md): a picture took 22 to 74 s, so the tiles were never what Superset was showing. **Live** stays — Superset's own standalone dashboard framed inside the workspace ([ADR 0022](adr/0022-two-canvases-compose-and-live.md)) — and Superset's own edit mode is what moves and resizes in v1 |
| §47.1 | Small screens: collapse the panes into drawers rather than squeezing the canvas | **built** — under 1240px the side panes are drawers over the canvas, closed to begin with |
| §47.5 | The contextual inspector | **built** — « Chart Properties », in the owner's own tabs: **Data** (dataset, chart type, metrics, breakdown, time column, time grain, the dashboard's filters — the first four ask for a proposal, because they are the registry's), **Style** (title, what it is for, the kinds the slot accepts as a row of icons, Top N, order, number format, where it sits on its row), **Interactions** (which filters reach this chart, and what is Superset's own) and **Governance**. For the dashboard (nothing selected): Dashboard, **Filters** (the columns the template allows, on datasets it already uses), **Security** (who may open it, and the row-level rules that follow), Layout. Style is deliberately thin: colour and legend have no place in a specification |
| §47.6 | The AI copilot | **partly, deterministic** — a proposal with its changes, what it touches, its validation, Apply / Reject, history per project, suggestions drawn from the project. Measured by the re-audit: right 15 times out of 27 on free text, 0 of 2 in French, and an unknown term silently replaced in 4 of 16 generations. **Not built**: a model, clarifying questions, « not done » items, streaming, cancel — ADR 0027 (*planned*) |
| §47.7 | The validation drawer | **partly, as a screen** — the drawer became **Release & Deployment**: Version History, Validation (level 1, and what Superset holds against what was validated), Environments and Releases (the versions, their approvals, and the levels only a run can produce), beside a **release pipeline** that shows where this project stands. The deployment steps it showed are parked with Deploy (§47.2). **No data preview** ([ADR 0013](adr/0013-no-data-preview-in-the-studio.md)) |
| §48.1 | Create a dashboard from a prompt | **partly** — on the command line only (`ai-bi.sh request`): the extension has no generate route, so nobody can create a dashboard without a terminal. The « New dashboard » prompt on the Projects page is ADR 0027's (*planned*) |
| §48.2 | Modify an existing dashboard with AI | **built** — select, ask, read the diff, apply or reject, validate, commit |
| §48.3 | Manual chart creation | **built** — the gallery: a free slot, a governed metric, a type the slot accepts, and a proposal |
| §48.4 | Deploy to production | **partly** — commit, review, package, approval by a second person, the record and the rollback version are built. The deployment to another Superset (`aibi/deploy.py`, `bash ai-bi.sh deploy`, the Studio's Deployments tab, `docker-compose.run-target.yaml`) is **parked** behind `AIBI_DEPLOY_ENABLED` ([ADR 0027](adr/0027-copilot-first-v1.md)): v1 has one Superset. Its tests are kept |
| §49 | The logical architecture and the responsibilities | **built** |
| §50.1 | The canonical draft specification | **built**, with one deliberate difference: the layout is rows and widths, not `x, y, w, h`, because that is what Superset stores ([ADR 0007](adr/0007-the-layout-belongs-to-the-specification.md)) |
| §50.2 | Three state types | **built** — draft, Superset assets, release manifest |
| §50.3 | Concurrency | **partly** — optimistic token, refusal with what to do, reload. « Compare » and « create branch » are not offered |
| §51.1 | The AI pipeline | **built** |
| §51.2 | Typed, scoped tools | **built** — `aibi/tools.py`, one audited entry point, a policy check on each |
| §51.3 | AI policy | **built** — DEV only, no metric or RLS change, read-only SQL, audited calls, a person applies every change. Separation of duties rests on the command line's token today: an approval is not bound to the version the reviewer saw (ADR 0027, S4, *planned*) |
| §52 | Transformations and semantics in the builder | **parked / removed** — the Studio's *Data Modeling* screen showed the governed models with their lineage and the tests they declared, and drew every dbt test as passed whatever its result (`studio/web/view.js`, found by the re-audit). Its model tabs went when dbt was removed on 2026-10-24 for transforming only demo rows ([ADR 0027](adr/0027-copilot-first-v1.md)). What stays: the governed datasets, their columns with type, role and classification, and the metrics valid on each. No row of the data is shown anywhere ([ADR 0013](adr/0013-no-data-preview-in-the-studio.md)) |
| §53 | Validation levels 1–6 | **built** — Level 1 in the Studio without touching Superset; 2 to 6 in the pipeline, shown in « Last run » |
| §54 | Collaboration | **partly** — ownership, roles, review, version history, changed assets, audit. **No comments** on a dashboard or a component, and no real-time editing (§54 itself says later) |
| — | *Beyond the brief*: a command palette (⌘K), a dark theme, a design system written down ([`design-system.md`](design-system.md)), a navigation rail ([ADR 0023](adr/0023-a-rail-of-short-cuts-inside-the-studio.md)), the areas Design / Data / Filters / Interactions, and device widths | **built** — from the design direction of 2026-10-19 and 2026-10-20 |
| §55 | The `.ssbi` package and promotion | **partly** — the package is cut, checksummed and immutable. The promotion to another Superset, with its environment mapping, is parked with Deploy (§48.4); the lesson it rests on stays in `docs/lessons.md` |
| §56 | API and service contracts | **partly** — the engine's API covers projects, drafts, proposals, validation, commits, packages, gates. The route names are the engine's own, not the brief's `/api/bi/...`, and the extension has no generate route |
| §57 | The implementation plan, phases 0–6 | **superseded** — ADR 0027 replaces it with one loop built in waves; wave 1 (the foundations) is what this file describes. Phase 5 (a model) is ADR 0027's copilot; phase 6 (comments, real-time) is not started |
| §58 | The first vertical slice | **13 of 15 steps** — the two refused are named: a site map needs tiles from outside, and UAT is not a second Superset |
| §59 | Risks | **built** — each mitigation is in place: pinned version, round-trip test, certified registry, proposals, import validation, no production code execution, security probes, progressive disclosure, stage gates |
| §60 | The final product decision | **partly** — one governed project model under the Studio; ADR 0027 narrows v1 to one loop — ask, see it live, change it, submit, approve — on demo data |

---

## What is missing, in one list

Everything above that is **not here**, with its reason. Nothing here is forgotten; each is a decision, a
measurement, or work with a known shape.

**Decided against, for a reason that would have to change first**

1. **A second Superset as the kit's own UAT and PROD** — one kit, one engine: UAT and PROD are gates on a
   version, not places ([ADR 0017](adr/0017-one-superset-so-promotion-is-a-gate.md)). A second Superset
   *elsewhere* is a deployment **target**; that road was built ([ADR 0024](adr/0024-a-deployment-carries-the-package-and-is-read-back.md))
   and is **parked** behind `AIBI_DEPLOY_ENABLED` in v1, which has one Superset ([ADR 0027](adr/0027-copilot-first-v1.md)).
2. **A data preview in the Studio** — a developer's Superset account has no database in SQL Lab ([ADR 0013](adr/0013-no-data-preview-in-the-studio.md)).
3. **Promotion from the page, as it stands** — PROD needs a second person, and the gateway cannot prove who
   is asking yet. ADR 0027 changes this: an approval in the Studio's review card, bound to the version and the
   package's sha256, with a signed per-user assertion from Superset (*planned*).
4. **Free `x, y` coordinates on the canvas** — Superset stores none ([ADR 0007](adr/0007-the-layout-belongs-to-the-specification.md)).
5. **A fork of Superset** — the brief's own last resort, not reached ([ADR 0002](adr/0002-native-first-then-the-extension-no-fork.md)).

**Impossible on the pinned version — measured, not assumed**

6. **A chat, a view, a panel outside SQL Lab, a semantic-layer extension** — `apache-superset-core 0.1.0rc3`
   contributes to SQL Lab only. The Studio exists *because* of this.
7. **An MCP tool** — the decorator exists; `fastmcp` is not in the image.
8. **A custom telecom visualization** — compiling Superset's frontend. Listed as approved-but-not-installed,
   and refused rather than silently redrawn.
9. **Superset's own screenshots** — no browser in its image; the engine brought one.

**Not built yet, and nothing stands in the way**

10. **A language model in the copilot** — decided by ADR 0027: a model returns a plan over closed operations,
    the engine's validators decide, with Claude, OpenAI, Azure OpenAI or an OpenAI-compatible server on site
    selectable by configuration. Not built yet; where the vocabulary may be sent is the owner's to clear per
    provider.
11. **Keycloak SSO and the portal** — identity arrives as a header behind a shared token.
12. **Airflow** — the bootstrap builds the governed tables at each start.
13. **The engine's image in the offline bundle** — `build-devkit-bundle.sh` does not carry it.
14. **Comments and real-time collaboration** — §54 says later, and this agrees.
15. **Warehouses other than PostgreSQL** — the matrix says `not_tested`, which is a statement about what was
    run, not a limitation of the design.
16. **The canvas** — parked with Compose (§47.4); « compare » and « branch » on a conflicting draft,
    streaming in the copilot. Clarifying questions are ADR 0027's (*planned*).
17. **A site-level map** — map tiles come from outside, and this kit calls nobody.
18. **One source for the brand values** — they are in three files kept alike by hand.
19. **Real data** — v1 is a pilot on demo data: the registry covers the synthetic CEM mart only, and a
    business go-live needs a real, fresh extract first ([ADR 0027](adr/0027-copilot-first-v1.md)).

**Parked or removed by ADR 0027, each with its reason**

20. **dbt, and every screen over it** — dbt was removed on 2026-10-24 because it transformed only demo rows, held 0 metrics and slowed generations by 44-82 s ([ADR 0027](adr/0027-copilot-first-v1.md)).
    The 31 tests of the governed models are engine data checks now.
21. **Deployment to another Superset** — parked behind `AIBI_DEPLOY_ENABLED`: one Superset in v1.
22. **The Compose canvas** — behind a flag: its tiles were photographs, 22 to 74 s each.
23. **Four record dashboards** (BI Factory, Data Quality, Impact Analysis, Releases) — removed: raw tables;
    « My work » and « Waiting for my review » on the Projects page replace them (*planned*). The Audit trail
    stays.

**Owed before any of this is called finished:** ADR 0027's bar for v1 — on the running kit, on the cleaned
state, as the real accounts — is the list now ([ADR 0027](adr/0027-copilot-first-v1.md), « The bar for v1 »).
