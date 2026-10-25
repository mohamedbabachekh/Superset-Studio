# engine

The SharpSight AI BI service: a request in, a governed, validated, versioned dashboard out — a pilot on demo
data. **How to run it, what it does and what it does not do yet is in [docs/ai-bi.md](../docs/ai-bi.md)**; what
v1 is to become is [ADR 0027](../docs/adr/0027-copilot-first-v1.md). Start it with `bash ai-bi.sh start`.

| | |
|---|---|
| `aibi/main.py` | the API the portal calls |
| `aibi/pipeline.py` | the steps of a generation, and the quality gates beside them |
| `aibi/planner.py` · `aibi/llm.py` | reading a request; where a language model plugs in |
| `aibi/tools.py` | the tool layer — the only way the engine acts |
| `aibi/policy_engine.py` · `aibi/data_gateway.py` | who may do what; the one read-only road to the data |
| `aibi/dataset_agent.py` · `aibi/semantic_agent.py` · `aibi/sql_agent.py` | discovery, governed metrics, the SQL it writes |
| `aibi/dashboard_agent.py` · `aibi/chart_agent.py` | the specification; one component → one chart |
| `aibi/copilot.py` · `aibi/layout.py` · `aibi/picture.py` | the Studio's deterministic copilot; the layout a specification carries; the photographed tiles of the Compose canvas, parked by ADR 0027 |
| `aibi/superset_adapter.py` · `aibi/adapter_check.py` | Superset's REST API, and nothing but; every road of it driven on a copy (`bash ai-bi.sh check-adapter`) |
| `aibi/validation_agent.py` · `aibi/visual_qa_agent.py` | the validation engine; looking at the result |
| `aibi/lifecycle.py` · `aibi/git_adapter.py` | versions, the `.ssbi` package, the gates from review to PROD, restore |
| `aibi/deploy.py` | a version taken to another Superset and read back — parked behind `AIBI_DEPLOY_ENABLED` in v1, its tests kept |
| `aibi/compatibility.py` | the compatibility matrix, beside what is actually running |
| `aibi/superset_view.py` | what Superset shows of the engine's own records: the copy in `bi_factory`, the *Audit trail* dashboard under the SharpSight menu, the gate of each project as a tag — and who may open them |
| `aibi/audit.py` · `aibi/store.py` | the audit trail; SharpSight's own memory of projects, read tolerantly (an unknown field is ignored with a warning, every record has a `schema_version`) |
| `sql/bootstrap.sql` | the warehouse roles, schemas, the synthetic landed extract, and the governed QoE mart built once in SQL, `region_iso` included |
| `tests/` | the rules, held to account without a database (`bash ai-bi.sh test`) |
