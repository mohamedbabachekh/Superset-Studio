"""The compose overlay the engine runs under, read as it is mounted (ADR 0027).

v1 carries no transformation tool: no one-shot builds a project at start, no volume holds its artifacts, and the
engine's writing role is the records writer, whose secret aibi-db-init hands to the bootstrap under the name the
SQL reads. Read from the file itself, because what compose starts is what this file says, not what the code
expects. The shell side (ai-bi.sh: help, the parked deployment, the retired volumes) is tools/test-ai-bi-sh.sh.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_CANDIDATES = (Path("/app/docker-compose.ai-bi.yaml"), Path(__file__).resolve().parents[2] / "docker-compose.ai-bi.yaml")
COMPOSE = next((c for c in _CANDIDATES if c.is_file()), None)
pytestmark = pytest.mark.skipif(COMPOSE is None, reason="docker-compose.ai-bi.yaml is not mounted here")


@pytest.fixture(scope="module")
def overlay() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_nothing_of_the_removed_transformation_tool_is_left():
    # the name is split so that a search of the repository for it finds what is left, and not this test
    assert ("d" + "bt") not in COMPOSE.read_text(encoding="utf-8").lower()


def test_the_services_and_the_one_volume(overlay):
    assert set(overlay["services"]) == {"aibi-db-init", "aibi-superset-init", "sharpsight-ai-bi", "superset-devkit"}
    assert set(overlay["volumes"]) == {"aibi-state"}


def test_the_records_writer_secret_reaches_the_bootstrap_and_the_engine(overlay):
    init = overlay["services"]["aibi-db-init"]
    assert init["environment"]["RECORDS_WRITER_PW"].startswith("${AIBI_RECORDS_WRITER_PASSWORD:?")
    assert '-v records_writer_pw="$$RECORDS_WRITER_PW"' in init["command"][0]
    engine = overlay["services"]["sharpsight-ai-bi"]["environment"]
    assert engine["AIBI_RECORDS_WRITER_USER"] == "aibi_records_writer"
    assert engine["AIBI_RECORDS_WRITER_PASSWORD"] == "${AIBI_RECORDS_WRITER_PASSWORD}"


def test_the_engine_waits_for_the_bootstrap_and_deployment_is_off_by_default(overlay):
    engine = overlay["services"]["sharpsight-ai-bi"]
    assert engine["depends_on"]["aibi-db-init"] == {"condition": "service_completed_successfully"}
    assert engine["environment"]["AIBI_DEPLOY_ENABLED"] == "${AIBI_DEPLOY_ENABLED:-false}"
    # the governed registry stays read-only, and it is the only governed folder mounted
    governed = [v for v in engine["volumes"] if isinstance(v, str) and v.startswith("./governance/")]
    assert governed == ["./governance/registry:/app/governance/registry:ro"]
