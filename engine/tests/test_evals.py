"""The replay battery as an engine eval (ADR 0027): the re-audit's 27 edits, 16 generation requests, two French
items and the suggestion chips, run through `Copilot.turn` and `Copilot.plan_new` in-process and scored by the
one scorer in evals/score.py.

Offline, on every run, the deterministic reader must hold the limited-mode bar: 20/27 or better, and never an
invented id or a silent substitution. With a model configured, `pytest -m live_llm` holds the v1 bar: 24/27,
14/16, French 2/2, chips 2/2 — and refuses to send the vocabulary card off the premises unless the owner's CNDP
decision is recorded.
"""
from __future__ import annotations

import json

import pytest

from aibi import llm
from evals import replay, score


@pytest.fixture(scope="module")
def limited_report():
    # the provider is « none » whatever this machine's environment says: the offline bar is the limited mode's
    engine = replay.Engine(replay.llm_settings({}))
    records = replay.run(engine)
    return replay.score_run(records)


def _show(capsys, title: str, rep: dict) -> None:
    summary = {k: rep[k] for k in ("mode", "model", "free_text", "generation", "invented_ids",
                                   "silent_substitutions", "french", "chips")}
    with capsys.disabled():
        print(f"\n{title}: {json.dumps(summary, ensure_ascii=False)}")


def test_the_card_on_file_is_the_card_the_registry_gives(registry):
    """vocabulary_card.json is what a model is shown; scored against another card, an eval measures something
    else. It is regenerated with `python -m evals.replay --write-card`."""
    on_file = json.loads(replay.CARD_PATH.read_text(encoding="utf-8"))
    assert on_file == llm.vocabulary_card(registry), replay.card_drift()
    assert replay.card_drift() is None


def test_the_battery_offline_holds_the_limited_mode_bar(limited_report, capsys):
    _show(capsys, "replay battery, offline", limited_report)
    assert limited_report["mode"] == "limited"
    missed = score.passes(limited_report, free_text=20)
    assert not missed, missed
    assert limited_report["invented_ids"] == 0
    assert limited_report["silent_substitutions"] == 0


def test_the_report_has_the_shape_the_bar_reads(limited_report):
    for key, total in (("free_text", 27), ("generation", 16), ("french", 2), ("chips", 2)):
        got, of = limited_report[key].split("/")
        assert int(of) == total and 0 <= int(got) <= total
    assert isinstance(limited_report["invented_ids"], int)
    assert isinstance(limited_report["silent_substitutions"], int)
    assert len(limited_report["card_sha256"]) == 64


def test_a_provider_that_echoes_the_expected_answers_scores_full_marks(tmp_path, capsys):
    """The fake provider answers what expected.json expects, through the planner seam a real provider uses;
    the net and the executor still run. Full marks prove the replay and the scorer are wired, and the command
    line writes the report."""
    out = tmp_path / "out.json"
    assert replay.main(["--echo", "--report", str(out)]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    _show(capsys, "replay battery, echo provider", rep)
    assert rep["mode"] == "model"
    assert rep["free_text"] == "27/27", {k: v for k, v in rep["details"]["free_text"].items() if not v["passed"]}
    assert rep["generation"] == "16/16", {k: v for k, v in rep["details"]["generation"].items() if not v["passed"]}
    assert rep["invented_ids"] == 0 and rep["silent_substitutions"] == 0
    assert rep["french"] == "2/2"


def test_the_scorer_still_reads_the_reaudits_recorded_baseline():
    """The checks are the re-audit's, unchanged: its recorded deterministic run still scores 15/27."""
    assert score.baseline() == 15


def test_a_change_where_only_a_refusal_is_right_is_a_silent_substitution():
    spec = {"components": [{"slot": "kpi_1", "type": "big_number", "metric": "cem.degraded_rate"}]}
    churn = {"plan": {"ops": [{"op": "add", "metric": "cem.degraded_rate"}]},
             "after": {"components": spec["components"]
                       + [{"slot": "kpi_3", "type": "big_number", "metric": "cem.degraded_rate"}]}}
    outcome = score.copilot_outcome(spec, churn)
    rep = score.report([{"key": "c17", "outcome": outcome}], [], [], mode="limited", model="test")
    assert rep["silent_substitutions"] == 1 and rep["details"]["silent_substitutions"] == ["c17"]
    asked = score.copilot_outcome(spec, {"plan": {"ops": [], "questions": ["Churn is not governed"]}, "after": None})
    assert score.report([{"key": "c17", "outcome": asked}], [], [], mode="limited", model="t")["silent_substitutions"] == 0
    device = {"metrics": ["cem.active_users"], "views": [{"intent": "ranking", "dimension": "region"}],
              "unresolved": []}
    assert score.silent_generation("g12dims", device)
    assert not score.silent_generation("g12dims", {**device, "unresolved": ["device type", "hourly"]})


def test_an_id_outside_the_registry_is_counted_as_invented(registry):
    engine_ids = {"metrics": set(registry.metrics), "templates": set(registry.templates),
                  "types": set(registry.visualizations), "dimensions": {"date", "region", "rat"}}
    found = score.invented(engine_ids, {"components": [{"slot": "kpi_1", "type": "big_number",
                                                         "metric": "cem.churn_rate"}]}, {"metrics": ["arpu"]})
    assert found == ["kpi_1: metric cem.churn_rate", "metric arpu"]


# ── the premises ────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url, inside", [
    ("http://localhost:8000/v1", True), ("http://127.0.0.1:11434/v1", True), ("http://10.2.3.4/v1", True),
    ("http://192.168.1.20:8000", True), ("http://172.20.0.5/v1", True), ("http://host.docker.internal:8000", True),
    ("http://vllm:8000/v1", True), ("http://gpu.inwi.local/v1", True),
    ("https://api.openai.com/v1", False), ("https://api.anthropic.com", False), ("http://8.8.8.8/v1", False),
    ("https://myres.openai.azure.com", False), ("http://172.32.0.1/v1", False)])
def test_what_counts_as_on_the_premises(url, inside):
    assert replay.on_premises(url) is inside


def test_an_off_premises_endpoint_is_refused_without_the_owners_decision():
    base = {"AIBI_LLM_PROVIDER": "openai_compatible", "AIBI_LLM_BASE_URL": "https://llm.example.com/v1"}
    refusal = replay.egress_refusal(replay.llm_settings(base))
    assert refusal and "CNDP" in refusal and "AIBI_LLM_EGRESS_OK=yes" in refusal and "llm.example.com" in refusal
    assert replay.egress_refusal(replay.llm_settings({**base, "AIBI_LLM_EGRESS_OK": "yes"})) is None
    # a cloud provider with no base URL answers from the vendor's own servers
    assert replay.egress_refusal(replay.llm_settings({"AIBI_LLM_PROVIDER": "claude"}))
    # a base URL alone, with no provider named, is still checked
    assert replay.egress_refusal(replay.llm_settings({"AIBI_LLM_BASE_URL": "https://llm.example.com/v1"}))
    # on site, and with no provider at all, nothing is refused
    assert replay.egress_refusal(replay.llm_settings({"AIBI_LLM_PROVIDER": "openai_compatible",
                                                      "AIBI_LLM_BASE_URL": "http://10.0.0.7:8000/v1"})) is None
    assert replay.egress_refusal(replay.llm_settings({})) is None


def test_the_command_refuses_off_the_premises_before_building_anything(monkeypatch, capsys):
    monkeypatch.setenv("AIBI_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("AIBI_LLM_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.delenv("AIBI_LLM_EGRESS_OK", raising=False)
    monkeypatch.setattr(replay, "Engine", lambda *a, **k: pytest.fail("the engine was built before the refusal"))
    assert replay.main([]) == 3
    assert "CNDP" in capsys.readouterr().err


# ── the live bar ────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.live_llm
def test_the_battery_with_the_configured_model_holds_the_v1_bar(capsys):
    settings = replay.llm_settings()
    refusal = replay.egress_refusal(settings)
    if refusal:
        pytest.fail(refusal, pytrace=False)
    if not replay.provider_configured(settings):
        pytest.skip("no model is configured: set AIBI_LLM_PROVIDER (claude, openai, azure or openai_compatible) "
                    "and its AIBI_LLM_* settings to run the live replay")
    try:
        engine = replay.Engine(settings)
    except llm.ProviderNotWired as exc:
        pytest.fail(f"the configured provider cannot be built: {exc}", pytrace=False)
    rep = replay.score_run(replay.run(engine))
    _show(capsys, f"replay battery, {rep['model']}", rep)
    # a turn that fell back to the deterministic reader measured the limited mode, not the model
    assert rep["limited_turns"] == 0, f"{rep['limited_turns']} turns fell back to limited mode: is the provider up?"
    missed = score.passes(rep, free_text=24, generation=14, french=2, chips=2)
    assert not missed, missed
