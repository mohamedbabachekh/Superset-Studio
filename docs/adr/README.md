# Architecture decisions

One file per decision that would be expensive to reverse. Each says what was true when it was taken, what was
decided, what follows from it, and what would make it worth revisiting. They are **records, not plans**: a
decision here has already been built, or has already been refused.

Where a decision came from a measurement, the measurement is in [`../lessons.md`](../lessons.md) and is linked
rather than repeated. Where it is the owner's and not ours, it says so and is listed in
[`../superset-studio.md` §13](../superset-studio.md).

| | Decision | Status |
|---|---|---|
| [0001](0001-superset-is-the-bi-application.md) | Superset is the BI application; SharpSight extends it | accepted |
| [0002](0002-native-first-then-the-extension-no-fork.md) | Native first, then the extension — and no fork | accepted |
| [0003](0003-the-engine-is-an-overlay.md) | The AI BI engine is an overlay the kit starts without | accepted |
| [0004](0004-superset-only-through-its-rest-api.md) | Superset is touched only through its REST API | accepted |
| [0005](0005-the-studio-is-a-page-not-a-panel.md) | The Studio is a page of Superset's own, not an extension panel | accepted |
| [0006](0006-the-canvas-edits-the-specification.md) | The canvas edits the specification, not the dashboard | accepted |
| [0007](0007-the-layout-belongs-to-the-specification.md) | The layout belongs to the specification, in Superset's own shape | accepted |
| [0008](0008-a-tile-is-a-photograph.md) | A tile is a photograph; Preview is the real dashboard | accepted |
| [0009](0009-the-draft-is-the-third-state.md) | The draft is the third state, and carries a token | accepted |
| [0010](0010-a-commit-goes-through-the-pipeline.md) | A commit goes through the pipeline; nothing in Superset approves | accepted; superseded in part by [0027](0027-copilot-first-v1.md) |
| [0011](0011-the-gateway-token-has-an-allowlist.md) | Superset's own token opens an allowlist, not the engine | accepted; superseded in part by [0027](0027-copilot-first-v1.md) |
| [0012](0012-the-copilot-is-deterministic-and-proposes.md) | The copilot is deterministic, and proposes rather than changes | superseded by [0027](0027-copilot-first-v1.md) for the copilot; the proposal contract stays |
| [0013](0013-no-data-preview-in-the-studio.md) | The Studio shows no sample of the data | accepted |
| [0014](0014-no-build-step-and-no-second-react.md) | No build step, and no second React on the page | accepted |
| [0015](0015-a-section-owns-whole-rows.md) | A section owns whole rows, and a chart does not leave its section | accepted |
| [0016](0016-postgresql-only-for-governed-data.md) | Governed data is PostgreSQL only, and the matrix says so | accepted |
| [0017](0017-one-superset-so-promotion-is-a-gate.md) | One Superset, so promotion is a gate and a package | accepted |
| [0018](0018-a-modular-monolith-with-named-domains.md) | A modular monolith with named domains, not microservices | accepted |
| [0019](0019-a-backend-for-the-frontend-not-superset-s-credentials.md) | The Studio talks to a backend for the frontend, never to credentials | accepted |
| [0020](0020-adapters-at-every-boundary.md) | Every external system is reached through an adapter | accepted |
| [0021](0021-the-control-plane-and-the-execution-plane.md) | SharpSight is the control plane; Superset and dbt execute | accepted; superseded in part by [0027](0027-copilot-first-v1.md) (dbt removed) |
| [0022](0022-two-canvases-compose-and-live.md) | Two canvases: Compose edits the specification, Live frames Superset's own | accepted; superseded in part by [0027](0027-copilot-first-v1.md) (Compose behind a flag) |
| [0023](0023-a-rail-of-short-cuts-inside-the-studio.md) | A rail of short cuts inside the Studio, and Superset's menu is still the authority | accepted |
| [0024](0024-a-deployment-carries-the-package-and-is-read-back.md) | A deployment carries the package that was validated, and is not done until it is read back | accepted; parked by [0027](0027-copilot-first-v1.md) (behind a flag in v1) |
| [0025](0025-four-screens-on-one-page.md) | Four screens on one page, and the rail switches them | accepted; superseded in part by [0027](0027-copilot-first-v1.md) |
| 0026 | Three steps, two modes, and decisions taken in the Studio (on the unmerged branch `wip/adr-0026-simplify`) | superseded by [0027](0027-copilot-first-v1.md) before it was verified |
| [0027](0027-copilot-first-v1.md) | Copilot first: v1 is one loop, ask, see it live in Superset, submit, approve | accepted, being built |
