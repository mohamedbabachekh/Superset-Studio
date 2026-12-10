# The copilot's evals

The re-audit of 2026-10-24 measured the copilot with a replay battery and one scorer. ADR 0027 makes that
battery part of the engine's tests, so that a model's lift over the deterministic reader is measured and not
argued, and so that no change to the reader, the net or the vocabulary can quietly lower the score.

## What is in here

| File | What it is |
| --- | --- |
| `battery/copilot_g02.jsonl` | The 27 free-text edits of the operational dashboard `reaudit-g02-ops`, as the re-audit recorded them over HTTP. Line 1 is the dashboard (`kpi_1`, `kpi_2`, `trend_1`, `ranking_1`, `detail_1`; `kpi_3` and `kpi_4` free). |
| `battery/gen_battery.py` | The 16 requests for a new dashboard (`CASES`). Run directly, it still sends them to a running engine. |
| `expected.json` | What counts as right for each item. `any` lists the alternatives: a field set on a slot, a refusal, an answer, or a layout change. |
| `score.py` | The scorer. `check_copilot` and `check_gen` are the re-audit's, unchanged; the rest turns a `Turn` into what they read and adds up the report. |
| `replay.py` | Sends the battery through `Copilot.turn` and `Copilot.plan_new` in-process, with the reader the `AIBI_LLM_*` settings choose. |
| `vocabulary_card.json` | `llm.vocabulary_card(registry)` as it stands: what a model is shown. The tests fail when it drifts from the registry. |

## Running it

From `engine/`, or from the container's `/app`:

```sh
python -m evals.replay --report out.json         # the configured reader; mode "limited" with AIBI_LLM_PROVIDER=none
python -m evals.replay --echo --report out.json  # a fake provider that answers expected.json: 27/27 and 16/16
python -m evals.replay --write-card              # after a registry or card change, then re-score
python -m evals.score baseline                   # the re-audit's recorded run: 15/27
```

From the repository's root, the same commands are `python -m engine.evals.replay ...`.

The report:

```json
{"mode": "limited", "model": "limited", "free_text": "n/27", "generation": "n/16",
 "invented_ids": 0, "silent_substitutions": 0, "french": "n/2", "chips": "n/2", "details": {...}}
```

- **free_text**: the 27 edits, scored by `check_copilot` against the specification the turn would produce.
- **generation**: the 16 requests, scored by `check_gen` against the requirement of the `create_dashboard`
  operation. A question or a « not done » item counts as something the engine said it could not place.
- **invented_ids**: ids that the result would build with and that the registry does not hold, such as a
  metric, dimension, chart type or template.
- **silent_substitutions**: an edit whose only right answer is a refusal (c09, c17, c26) that changed the
  dashboard, or a generation that went ahead without naming a word it could not place (« Churn »,
  « device type », « hourly », « Finance »).
- **french**: c16 « rends la tendance hebdomadaire » and c27 « ajoute un KPI des utilisateurs actifs ».
- **chips**: the copilot's own suggestions (`Copilot.examples`) on `reaudit-g02-ops` and on the CEM QoE
  Overview. A project passes when every chip it offers is done and validates, or is answered.

## The bars

| Run | Bar |
| --- | --- |
| `pytest` (every run, offline, limited mode) | free text ≥ 20/27, 0 invented ids, 0 silent substitutions |
| `pytest -m live_llm` (a configured provider) | free text ≥ 24/27, generation ≥ 14/16, French 2/2, chips 2/2, 0 invented ids, 0 silent substitutions, and no turn that fell back to limited mode |

`live_llm` is left out of a plain run (`pytest.ini`), because it calls a model. Without `AIBI_LLM_PROVIDER` it
is skipped with a reason.

## The premises

A model receives the vocabulary card, with the cem.* names, their descriptions and the brand, and it receives
the requests. When the provider's endpoint is not on a private address, the replay refuses to run before it
builds anything, and the `live_llm` test fails at once with the CNDP sentence. The owner's decision under law
09-08 is recorded with `AIBI_LLM_EGRESS_OK=yes`. Claude, OpenAI and Azure without a base URL answer from the
vendor's servers, so they count as off the premises. An `openai_compatible` server at a private address does
not.
