"""What a person sees of SharpSight inside Superset, after v1 was cut down to one loop (ADR 0027).

dbt left the kit, and deployment to other Supersets is parked behind a flag. Both were drawn by files that run
inside Superset or in a browser (studio/addon/, studio/web/), not here, so what is checked is their text: a
menu entry, a route or a tab that is still written is one a person can still reach.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest


def _studio() -> Path | None:
    """studio/ is beside the engine in a checkout; a copy of the engine alone has none, and is skipped."""
    here = Path(__file__).resolve()
    for folder in (Path("/app/studio"), *(parent / "studio" for parent in here.parents)):
        if (folder / "addon" / "sharpsight_bi.py").is_file() and (folder / "web" / "view.js").is_file():
            return folder
    return None


@pytest.fixture(scope="module")
def studio() -> Path:
    found = _studio()
    if found is None:
        pytest.skip("studio/ is not beside this checkout")
    return found


@pytest.fixture(scope="module")
def addon(studio):
    loaded = importlib.util.spec_from_file_location("sharpsight_bi_surface", studio / "addon" / "sharpsight_bi.py")
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    return module


def test_nothing_a_person_sees_names_dbt(studio):
    """The same search the acceptance runs (`grep -rn -i dbt studio/addon studio/web`), so a word left in a
    label, a tooltip or a class name is found here first."""
    said = [f"{path.relative_to(studio)}:{number}"
            for root in ("addon", "web") for path in sorted((studio / root).rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
            if re.search("dbt", line, re.IGNORECASE)]
    assert said == []


def test_the_preview_server_is_gone(studio):
    # it served the workspace against a stand-in engine that still drew dbt's graph; the browser harness
    # against the running kit replaces it
    assert not (studio / "web" / "preview.py").exists()


def test_the_menu_leads_to_the_projects_and_the_audit_trail_only(addon, tmp_path):
    assert [(name, href) for name, _, href, _ in addon.LINKS] == [
        ("Projects", "/sharpsight/projects/"),
        ("Audit trail", "/superset/dashboard/sharpsight-audit-trail/")]
    assert not hasattr(addon, "DBT_DOCS")
    # every entry has an audience of its own: no entry is left to a rule « for anyone granted a dataset »
    assert all(capabilities for *_, capabilities in addon.LINKS)
    rbac = tmp_path / "rbac.yaml"
    rbac.write_text("roles:\n"
                    "  bi_developer: {capabilities: [bi.read, bi.generate], datasets: ['cem.*']}\n"
                    "  cem_analyst: {capabilities: [bi.read], datasets: ['cem.*']}\n"
                    "  auditor: {capabilities: [bi.read, audit.read], datasets: []}\n", encoding="utf-8")
    shown = addon.audiences(rbac)
    assert shown == {"Projects": {"sharpsight_bi_developer"}, "Audit trail": {"sharpsight_auditor"}}
    # a role granted a dataset and nothing else is shown no SharpSight entry at all
    assert not any("sharpsight_cem_analyst" in roles for roles in shown.values())


def test_the_addon_serves_no_documentation_route(studio):
    source = (studio / "addon" / "sharpsight_bi.py").read_text(encoding="utf-8")
    routes = re.findall(r'@pages\.route\("([^"]+)"\)', source)
    assert routes == ["/projects/", "/studio/<project_id>/", "/studio-assets/<name>"]


def test_deployment_is_drawn_only_when_the_payload_turns_it_on(studio):
    """Parked, not deleted: the Deployments entry of the rail, the Environments tab (where the Deploy button
    is) and its entry in the command palette all ask the same switch, and the switch reads the payload."""
    state = (studio / "web" / "state.js").read_text(encoding="utf-8")
    view = (studio / "web" / "view.js").read_text(encoding="utf-8")
    studio_js = (studio / "web" / "studio.js").read_text(encoding="utf-8")
    assert "export const deployEnabled = () => Boolean(state.payload && state.payload.deploy_enabled === true);" \
        in state
    assert "if (what.deploy && !act.deployEnabled()) return;" in view
    assert "...(act.deployEnabled() ? [['environments', 'Environments']] : [])" in view
    assert "state.releaseTab === 'environments' && !act.deployEnabled() ? 'versions'" in view
    assert "['environments', 'Environments', act.deployEnabled()]" in studio_js
    assert "if (!act.deployEnabled()) return;" in studio_js
    # the Data Modeling screen lost the tabs that drew the transformation tool's graph and its tests
    assert "['lineage', 'Lineage']" not in view and "['tests', 'Tests']" not in view
    assert "'data-status': 'pass'" not in view


def test_the_releases_stay_reachable_when_deployment_is_parked(studio):
    """The rail's « Deployments » entry was the only way to the versions and their approval: parked with
    deployment, it would have taken them with it. « Releases » leads there whatever the switch says."""
    view = (studio / "web" / "view.js").read_text(encoding="utf-8")
    studio_js = (studio / "web" / "studio.js").read_text(encoding="utf-8")
    assert "['releases', 'Releases', { screen: 'release' }]," in view
    rail = view[view.index("const RAIL = ["):view.index("];", view.index("const RAIL = ["))]
    releases = next(line for line in rail.splitlines() if "'Releases'" in line)
    assert "deploy: true" not in releases
    # a rail entry that names no tab never lands on Environments, even when deployment is on
    assert "state.releaseTab === 'environments' && (!tab || !act.deployEnabled())" in studio_js
