"""The engine's records, shown by Superset: what is copied, who may open it, and the gate as a tag."""
import io
import zipfile

import yaml

from aibi.audit import AuditLog
from aibi.lifecycle import asset_version
from aibi.store import Store
from aibi.superset_view import (CHART_DESCRIPTION, DASHBOARDS, GATE_TAG, RETIRED_DASHBOARDS, RETIRED_TABLES,
                                SYSTEM_TAG, TABLES, VERSION_TAG, SupersetView)


class _Superset:
    """What the view asks of the BI engine, and what it would change there."""
    def __init__(self, dashboards=None, tags=None, charts=None, datasets=None):
        self.dashboards = dashboards or {}          # id or slug → dashboard
        self.tags = tags or {}                      # id → [tag]
        self.charts = charts or {}                  # id → number of charts, or the charts themselves
        self.datasets = datasets or {}              # table → dataset id, in the records' database
        self.calls: list[tuple] = []

    def get_dashboard(self, key):
        return self.dashboards.get(key)

    def dashboard_tags(self, dashboard_id):
        return list(self.tags.get(dashboard_id, []))

    def dashboard_charts(self, dashboard_id):
        found = self.charts.get(dashboard_id, 0)
        return list(found) if isinstance(found, list) else [{"id": n} for n in range(found)]

    def delete_chart(self, chart_id):
        self.calls.append(("delete_chart", chart_id))

    def delete_dashboard(self, dashboard_id):
        self.calls.append(("delete_dashboard", dashboard_id))
        for key in [key for key, found in self.dashboards.items() if found["id"] == dashboard_id]:
            del self.dashboards[key]

    def ensure_database(self, name, uri, sql_lab=True):
        return 1

    def find_dataset(self, database_id, schema, table):
        return {"id": self.datasets[table]} if table in self.datasets else None

    def delete_dataset(self, dataset_id):
        self.calls.append(("delete_dataset", dataset_id))

    def dashboard_roles(self, dashboard_id):
        return ["sharpsight_auditor"]

    def tag_dashboard(self, dashboard_id, names):
        self.calls.append(("tag", dashboard_id, names))
        self.tags.setdefault(dashboard_id, []).extend(names)

    def untag_dashboard(self, dashboard_id, name):
        self.calls.append(("untag", dashboard_id, name))
        self.tags[dashboard_id].remove(name)

    def tag(self, kind, object_id, names):
        self.calls.append((kind, object_id, names))

    def extensions(self):
        return [{"id": "sharpsight.bi", "version": "1.0.0"}]


def _view(registry, tmp_path, superset) -> SupersetView:
    store = Store(tmp_path / "store.db")
    store.save_project("cem-radio", {"project_id": "cem-radio", "tenant": "default", "title": "CEM Radio",
                                     "template": "operational", "created_by": "dev.user",
                                     "attempt": {"status": "VALIDATION_FAILED", "error": "2 checks failed"},
                                     "engine": {"dashboard": {"id": 7, "url": "http://bi/superset/dashboard/cem-radio/"},
                                                "charts": {"kpi_1": {"id": 11, "name": "QoE Score"}, "gone": {"id": None}},
                                                "datasets": {"cem.qoe_daily": 21}}},
                       "2026-10-03T10:00:00+00:00")
    audit = AuditLog(tmp_path / "audit")
    audit.record(action="tool:validate_dashboard", user="dev.user", request_id="r1", project_id="cem-radio",
                 outcome="error", detail={"error": "2 checks failed"})
    audit.record(action="approval:UAT", user="guest.user", request_id="r2", outcome="refused",
                 detail={"reason": "guest.user may not do this"})
    return SupersetView(registry, store, audit, superset, tmp_path, "dsn-not-used", ("records", "uri-not-used"))


def test_the_copy_says_where_a_project_stands_and_whose_it_is(registry, tmp_path):
    rows = _view(registry, tmp_path, _Superset()).records()
    assert set(rows) == set(TABLES)
    project = dict(zip([name for name, _ in TABLES["projects"]], rows["projects"][0]))
    # no version yet: the gate is where its only attempt stopped
    assert (project["tenant"], project["project_id"], project["gate"], project["environment"]) == \
        ("default", "cem-radio", "VALIDATION_FAILED", "DEV")
    assert project["version"] is None and project["last_error"] == "2 checks failed"
    trail = [dict(zip([name for name, _ in TABLES["audit"]], row)) for row in rows["audit"]]
    assert [(r["seq"], r["action"], r["outcome"], r["note"]) for r in trail] == [
        (1, "tool:validate_dashboard", "error", "2 checks failed"),
        (2, "approval:UAT", "refused", "guest.user may not do this")]
    # a record of a project is its project's tenant's; one without a project, its user's
    assert [r["tenant"] for r in trail] == ["default", "default"]
    assert rows["published"][0][1:] == ("intact", 2, 1)
    # every row of every table has exactly the columns the table is created with
    assert all(len(row) == len(TABLES[table]) for table, found in rows.items() for row in found)


def test_a_reviewer_reads_what_a_commit_took_from_superset(registry, tmp_path):
    """Asked for by a second reader: after a commit, Superset and the specification agree — so what changed
    between two versions was written nowhere a reviewer looks."""
    from aibi.models import RunRecord
    view = _view(registry, tmp_path, _Superset())
    view.store.save_run(RunRecord(id="r9", request_id="req-9", user="dev.user", prompt="Commit …", ai_model="none",
                                  project_id="cem-radio", version="1.1.0", status="succeeded"))
    view.audit.record(action="commit:edited_in_superset", user="dev.user", request_id="req-9", actor="human",
                      project_id="cem-radio", detail={
                          "from_version": "1.0.0", "comment": "weekly trend",
                          "taken": {"trend_1": {"time_grain": {"specification": None, "superset": "P1W"}}},
                          "set_back": {"ranking_1": ["show_legend"]},
                          "undone_on_the_dashboard": ["the layout is no longer the template's: rows were changed"]})
    columns = [name for name, _ in TABLES["version_changes"]]
    found = [dict(zip(columns, row)) for row in view.records()["version_changes"]]
    assert [(r["version"], r["from_version"], r["slot"], r["what"], r["was"], r["now"]) for r in found] == [
        ("1.1.0", "1.0.0", "trend_1", "time_grain", "None", "P1W"),
        ("1.1.0", "1.0.0", "ranking_1", "set back (no place in a specification)", "show_legend", None),
        ("1.1.0", "1.0.0", "the dashboard itself", "undone by the commit",
         "the layout is no longer the template's: rows were changed", None)]
    assert {(r["committed_by"], r["comment"], r["tenant"]) for r in found} == {("dev.user", "weekly trend", "default")}


def test_each_dashboard_over_the_records_has_the_audience_its_capability_names(registry, tmp_path):
    view = _view(registry, tmp_path, _Superset())
    # the API asks audit.read for the trail: so does the dashboard over its copy. A developer is not in it.
    assert view.audience("sharpsight-audit-trail") == ["sharpsight_auditor"]
    # the four over the raw tables left with ADR 0027: the trail is the only one the engine makes
    assert list(DASHBOARDS) == ["sharpsight-audit-trail"]
    assert not set(RETIRED_DASHBOARDS) & set(DASHBOARDS)
    # every chart is drawn from a table the engine writes, and from columns that table has
    for slug, view_ in DASHBOARDS.items():
        for row in (r for r in view_["rows"] if not isinstance(r, str)):
            for key, table, title, width, height, form in row:
                columns = {name for name, _ in TABLES[table]}
                assert set(form.get("all_columns", [])) | set(form.get("groupby", [])) <= columns, (slug, key)
            assert sum(chart[3] for chart in row) == 12, (slug, "a row is twelve columns wide")


def test_the_registries_are_rows_and_nothing_is_dbt_s(registry, tmp_path):
    """dbt left the kit (ADR 0027): no table of the copy, and no column of one, is about it any more — and the
    tables an earlier engine wrote for it are named so that the first publish drops them."""
    assert not [name for name in TABLES if "dbt" in name]
    assert not [(table, name) for table, columns in TABLES.items() for name, _ in columns if "dbt" in name]
    assert set(RETIRED_TABLES) == {"dbt_models", "dbt_tests"} and not set(RETIRED_TABLES) & set(TABLES)
    rows = _view(registry, tmp_path, _Superset()).records()
    datasets = {row[1]: dict(zip([name for name, _ in TABLES["datasets"]], row)) for row in rows["datasets"]}
    daily = datasets["cem.qoe_daily"]
    assert (daily["certified"], daily["domain"]) == ("yes", "cem")
    assert {row[0] for row in rows["metrics"]} == set(registry.metrics)
    assert all(len(row) == len(TABLES[table]) for table, found in rows.items() for row in found)


def _retired_superset() -> _Superset:
    """Superset as an earlier engine left it: the four retired dashboards, each with the charts it made (and
    one a person added), the trail in place, and beside them a person's own dashboard under an old title."""
    dashboards, tags, charts = {}, {}, {}
    trail = sum(len(row) for row in DASHBOARDS["sharpsight-audit-trail"]["rows"] if not isinstance(row, str))
    for number, slug in enumerate(RETIRED_DASHBOARDS, 1):
        dashboards[slug] = dashboards[number] = {"id": number, "slug": slug, "is_managed_externally": True}
        tags[number] = [SYSTEM_TAG, "sharpsight:view-v4"]
        charts[number] = [{"id": number * 100 + n, "description": CHART_DESCRIPTION + "projects)."} for n in range(3)]
    charts[1].append({"id": 199, "description": "My own chart, kept on the factory's page"})
    dashboards["sharpsight-audit-trail"] = dashboards[5] = {"id": 5, "slug": "sharpsight-audit-trail",
                                                            "is_managed_externally": True}
    tags[5], charts[5] = [SYSTEM_TAG, VERSION_TAG], trail
    dashboards["my-bi-factory"] = dashboards[6] = {"id": 6, "slug": "my-bi-factory", "dashboard_title": "BI Factory",
                                                   "is_managed_externally": False}
    charts[6] = [{"id": 600, "description": CHART_DESCRIPTION + "projects)."}]
    return _Superset(dashboards=dashboards, tags=tags, charts=charts,
                     datasets={table: 50 + n for n, table in enumerate([*TABLES, *RETIRED_TABLES])})


def test_a_sync_deletes_the_four_retired_dashboards_and_their_charts_and_nothing_else(registry, tmp_path):
    superset = _retired_superset()
    view = _view(registry, tmp_path, superset)
    assert view.ensure_dashboards() == []                            # the trail was in place: not made again
    assert sorted(view.retired) == sorted(RETIRED_DASHBOARDS)
    deleted_charts = sorted(call[1] for call in superset.calls if call[0] == "delete_chart")
    assert deleted_charts == sorted(number * 100 + n for number in (1, 2, 3, 4) for n in range(3))
    assert sorted(call[1] for call in superset.calls if call[0] == "delete_dashboard") == [1, 2, 3, 4]
    # the datasets over the dbt tables go with them; those over the tables still written stay
    retired_ids = sorted(superset.datasets[table] for table in RETIRED_TABLES)
    assert sorted(call[1] for call in superset.calls if call[0] == "delete_dataset") == retired_ids
    # the trail and the person's own « BI Factory » are untouched, and so is the chart a person added
    assert 5 in superset.dashboards and 6 in superset.dashboards and 199 not in deleted_charts
    superset.calls.clear()
    view._dashboards_ready = False
    assert view.ensure_dashboards() == [] and view.retired == []     # the next sync finds nothing left to delete
    assert not [call for call in superset.calls if call[0] in ("delete_chart", "delete_dashboard")]


def test_a_retired_slug_without_the_engine_s_marks_is_not_the_engine_s_to_delete(registry, tmp_path):
    superset = _retired_superset()
    superset.tags[2] = ["a tag a person added"]                      # no system tag: a person's, under that slug
    superset.dashboards[3]["is_managed_externally"] = False          # a person took it over in Superset
    view = _view(registry, tmp_path, superset)
    assert sorted(view.retire_dashboards()) == ["sharpsight-bi-factory", "sharpsight-releases"]
    assert sorted(call[1] for call in superset.calls if call[0] == "delete_dashboard") == [1, 4]


def test_a_project_the_store_cannot_read_is_passed_over_not_the_whole_copy(registry, tmp_path):
    """The re-audit found one record with a field the model forbids taking the copy and /health down for
    every project. It is named, and the others are shown."""
    view = _view(registry, tmp_path, _Superset(dashboards={7: {"id": 7}}))
    view.store.save_project("broken", {"project_id": "broken", "tenant": "default", "title": "Broken"},
                            "2026-10-04T10:00:00+00:00")
    with view.store._connect() as db:
        db.execute("insert into versions (project_id, version, body, created_at) values (?, ?, ?, ?)",
                   ("broken", "1.0.0", '{"project_id": "broken", "version": "1.0.0", "a_field_from_elsewhere": 1}',
                    "2026-10-04T10:00:00+00:00"))
    rows = view.records()
    assert [row[1] for row in rows["projects"]] == ["cem-radio"] and view.skipped == ["broken"]
    assert [change["project_id"] for change in view.mark_projects()] == ["cem-radio"]


def test_health_shows_the_records_without_an_error_over_a_store_with_a_skipped_project(registry, tmp_path,
                                                                                       monkeypatch):
    """/health says `shown_in_superset: {**view.last, "error": view.error}`: a project passed over is named
    there, and is not an error — the others are shown."""
    view = _view(registry, tmp_path, _Superset(dashboards={7: {"id": 7}, "sharpsight-audit-trail": {"id": 5}}))
    view.store.save_project("broken", {"project_id": "broken", "tenant": "default", "title": "Broken"},
                            "2026-10-04T10:00:00+00:00")
    with view.store._connect() as db:
        db.execute("insert into versions (project_id, version, body, created_at) values (?, ?, ?, ?)",
                   ("broken", "1.0.0", '{"project_id": "broken", "version": "1.0.0", "a_field_from_elsewhere": 1}',
                    "2026-10-04T10:00:00+00:00"))
    # the warehouse is not in a unit test: the rows are counted as publish would count them
    monkeypatch.setattr(view, "publish", lambda: {table: len(found) for table, found in view.records().items()})
    view._dashboards_ready = True
    view.refresh()
    shown = {**view.last, "error": view.error}
    assert shown["error"] is None and shown["projects_skipped"] == ["broken"]
    assert shown["rows"]["projects"] == 1 and shown["dashboards_retired"] == []
    assert set(shown["rows"]) == set(TABLES) and not [name for name in shown["rows"] if "dbt" in name]
    assert {"at", "dashboards_made", "gates_tagged", "extension"} <= set(shown)


def test_a_dashboard_s_tags_are_kept_exact_and_a_person_s_own_are_left_alone(registry, tmp_path):
    superset = _Superset(dashboards={7: {"id": 7}}, tags={7: ["gate:DRAFT", "radio", "env:UAT", "project:cem-radio", "domain:cem"]})
    view = _view(registry, tmp_path, superset)
    changed = view.mark_projects()
    # the gate moved and so did the environment; a domain is not said on a dashboard (it hid the gate in
    # Superset's list); the project and a person's own tag were already there
    assert sorted(superset.tags[7]) == ["env:DEV", "gate:VALIDATION_FAILED", "project:cem-radio", "radio"]
    assert [(c["project_id"], c["tag"], sorted(c["was"])) for c in changed] == [
        ("cem-radio", GATE_TAG + "VALIDATION_FAILED", ["domain:cem", "env:UAT", "gate:DRAFT", "project:cem-radio"])]
    # its charts say which project they are of, its datasets their domain and whether they are certified
    assert ("chart", 11, ["project:cem-radio", "domain:cem"]) in superset.calls
    assert ("dataset", 21, ["domain:cem", "sharpsight:certified"]) in superset.calls
    superset.calls.clear()
    assert view.mark_projects() == [] and superset.calls == []       # already right: Superset is not written to


def test_a_project_whose_dashboard_is_gone_is_passed_over(registry, tmp_path):
    superset = _Superset()                                           # dashboard 7 was deleted in the BI engine
    assert _view(registry, tmp_path, superset).mark_projects() == [] and superset.calls == []


def test_a_system_dashboard_is_made_again_when_it_is_an_older_version_s_or_lost_a_chart(registry, tmp_path):
    slug = "sharpsight-audit-trail"
    charts = sum(len(row) for row in DASHBOARDS[slug]["rows"] if not isinstance(row, str))
    in_place = _Superset(dashboards={slug: {"id": 3}}, tags={3: [SYSTEM_TAG, VERSION_TAG]}, charts={3: charts})
    assert _view(registry, tmp_path, in_place)._in_place(slug) == 3
    older = _Superset(dashboards={slug: {"id": 3}}, tags={3: [SYSTEM_TAG, "sharpsight:view-v0"]}, charts={3: charts})
    assert _view(registry, tmp_path, older)._in_place(slug) is None
    short = _Superset(dashboards={slug: {"id": 3}}, tags={3: [SYSTEM_TAG, VERSION_TAG]}, charts={3: charts - 1})
    assert _view(registry, tmp_path, short)._in_place(slug) is None
    assert _view(registry, tmp_path, _Superset())._in_place(slug) is None


def _export(tags) -> bytes:
    """A dashboard as Superset 6.1 exports it: its tags are in the dashboard's own file (measured)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        marks = {} if tags is None else {"tags": ["project:cem-qoe"]}
        dashboard = {"dashboard_title": "CEM QoE Overview", "slug": "cem-qoe-overview", "uuid": "d-1",
                     "position": {"CHART-kpi_1": {"type": "CHART", "id": "CHART-kpi_1",
                                                  "meta": {"chartId": 5, "uuid": "c-1", "width": 4}}}}
        if tags is not None:
            dashboard["tags"] = tags
        archive.writestr("export/metadata.yaml", yaml.safe_dump({"version": "1.0.0"}))
        archive.writestr("export/dashboards/CEM_QoE_Overview_1.yaml", yaml.safe_dump(dashboard))
        archive.writestr("export/charts/QoE_Score_5.yaml", yaml.safe_dump({
            "slice_name": "QoE Score", "viz_type": "big_number_total", "uuid": "c-1", "dataset_uuid": "ds-1",
            "params": {"datasource": "9__table", "metric": "cem__qoe_score"}, **marks,
            # a chart approved for PROD is certified with its dashboard: a mark, like the dashboard's own
            **({} if tags is None else {"certified_by": "release.manager (SharpSight)"})}))
        archive.writestr("export/datasets/BI/mart_cem_qoe_daily_9.yaml", yaml.safe_dump({
            "schema": "bi", "table_name": "mart_cem_qoe_daily", "uuid": "ds-1", **marks}))
    return buffer.getvalue()


def test_a_tag_is_not_a_change_made_after_validation():
    """Showing a gate tags the dashboard. Measured on Superset 6.1: the export then differs — and before this
    was left out of the fingerprint, every tagged dashboard was refused at its next gate as « changed »."""
    validated = asset_version(_export(None))
    assert validated == asset_version(_export(["gate:READY_FOR_REVIEW"]))
    assert validated == asset_version(_export(["gate:UAT", "a tag a person added"]))
