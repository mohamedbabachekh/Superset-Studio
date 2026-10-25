"""These tests need no database and no BI engine: they hold the engine's RULES to account — what it
understands, what it refuses, what it derives. The end-to-end run is `bash ai-bi.sh demo`, against the real things.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from aibi.dashboard_agent import DashboardAgent
from aibi.models import DatasetDef
from aibi.planner import DeterministicParser
from aibi.policy_engine import PolicyEngine
from aibi.registry import Registry
from aibi.semantic_agent import SemanticAgent

DEMO = ("Create a CEM QoE dashboard using the CEM Executive template.\n\n"
        "Use QoE Score, Active Users and Degraded Users.\n\n"
        "Show daily trend, regional ranking, QoE distribution and geographic view.\n\n"
        "Add Date, Region and RAT filters.")


def _registry_dir() -> Path:
    # in the container the registry is mounted at /app/governance/registry; in a checkout it is governance/registry
    # at the root, two folders above this one (engine/tests/)
    parents = Path(__file__).resolve().parents
    candidates = [os.environ.get("AIBI_REGISTRY_DIR"), "/app/governance/registry",
                  parents[2] / "governance" / "registry" if len(parents) > 2 else None]
    for candidate in candidates:
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    raise RuntimeError("the registry folder was not found")


@pytest.fixture()
def registry_copy(tmp_path: Path) -> Path:
    target = tmp_path / "registry"
    shutil.copytree(_registry_dir(), target)
    return target


@pytest.fixture()
def registry(registry_copy: Path, tmp_path: Path) -> Registry:
    return Registry(registry_copy, generated_dir=tmp_path / "generated")


@pytest.fixture()
def policy(registry: Registry) -> PolicyEngine:
    return PolicyEngine(registry)


@pytest.fixture()
def semantic(registry: Registry) -> SemanticAgent:
    return SemanticAgent(registry)


@pytest.fixture()
def dashboards(registry: Registry, policy: PolicyEngine, semantic: SemanticAgent) -> DashboardAgent:
    return DashboardAgent(registry, policy, semantic)


@pytest.fixture()
def requirement(registry: Registry):
    return DeterministicParser(registry).parse(DEMO)


DERIVED = "cem.qoe_daily_derived"


@pytest.fixture()
def with_derived(registry: Registry) -> Registry:
    """The registry with one dataset DERIVED from the QoE mart at its grain, as a dataset built over the mart
    would be declared: what holds for the mart (its metrics, its row-level policy) must follow it there."""
    mart = registry.dataset("cem.qoe_daily")
    derived = mart.model_copy(update={"id": DERIVED, "name": "CEM QoE Daily, derived", "certified": False,
                                      "source_model": "qoe_daily_derived", "derived_from": [mart.id],
                                      "tags": []})
    registry.datasets[derived.id] = DatasetDef(**derived.model_dump())
    return registry
