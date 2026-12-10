"""Which datasets are used, which are broken — and remove the broken ones nobody uses.

Runs inside the kit's Superset container, reading the script from stdin:

  C=$(docker ps -q --filter label=com.docker.compose.service=superset-devkit)
  docker exec -i $C python - report                     < dataset-audit.py
  docker exec -i $C python - delete <report.csv>        < dataset-audit.py   # shows what it would delete
  docker exec -i $C python - delete <report.csv> --yes  < dataset-audit.py   # deletes it

report  reads only. Every dataset gets its uses (charts, the dashboards they are on, dashboard filters) and a
        state, written to exports/dataset-audit-<date>.csv:
          ok               its table, or every table its SQL names, is there
          broken           a table is missing or not readable, or the connection is gone
          connection-down  its database does not answer now: nothing can be said, nothing is deleted
          unchecked        its SQL template could not be rendered here, or the parser does not know a construct
                           of its SQL (T-SQL FOR JSON, …): nothing is deleted
        Tables in another database of the server (PERF_HUA.dbo.X) are checked by that full name; table functions,
        #temp tables and @table variables are not looked up.
        and an action: delete (broken, unused), review (broken, but a chart or a filter uses it), keep.
        No dataset's SQL is run: a table's existence is read from the database's catalogue, and a table not
        listed there is confirmed with SELECT … WHERE 1=0, which returns no row and reads none.
delete  takes the actions « delete » of a report, checks each dataset again (still there, still broken, still
        unused) and deletes it with Superset's own command, as an administrator. --include-review also deletes
        the « review » ones: the charts on them then show an error instead of a chart. Without --yes it only lists.
delete-ids <id,id,…>  deletes the datasets chosen by id AND THEIR CHARTS (Superset leaves a deleted dataset's
        charts behind, broken). It skips a dataset that works again, one it could not check, and one a dashboard
        or a dashboard filter uses. Without --yes it only lists. Every name, SQL and chart's params is written to
        dataset-deleted-<date>.csv first.
delete-unused  deletes every dataset no chart and no dashboard filter uses, working or not, and every chart whose
        dataset no longer exists, and every dashboard ALL of whose charts are such charts. Without --yes it only
        lists; unused-deleted-<date>.csv keeps what they were.
"""

import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime

import sqlalchemy as sa
from flask import g

from superset.app import create_app

app = create_app()

BROKEN, OK, DOWN, UNCHECKED = "broken", "ok", "connection-down", "unchecked"


def first_line(ex):
    return (str(ex).strip().splitlines() or [type(ex).__name__])[0][:200]


def out_dir():
    for d in ("/app/exports", "/app/superset_home"):
        if os.access(d, os.W_OK):
            return d
    return "/tmp"


class Checker:
    """Answers « is this table there » with one catalogue read per schema, and a zero-row query when unsure."""

    def __init__(self):
        self.down = {}      # database id → error, or None when it answers
        self.names = {}     # (db id, catalog, schema) → lower-case table and view names, or None if unreadable
        self.confirmed = {}

    def connection_error(self, database):
        if database.id not in self.down:
            try:
                with database.get_sqla_engine() as engine, engine.connect():
                    pass
                self.down[database.id] = None
            except Exception as ex:  # pylint: disable=broad-except
                self.down[database.id] = first_line(ex)
        return self.down[database.id]

    def listed(self, database, catalog, schema):
        key = (database.id, catalog, schema)
        if key not in self.names:
            try:
                with database.get_sqla_engine(catalog=catalog, schema=schema) as engine:
                    insp = sa.inspect(engine)
                    names = set(insp.get_table_names(schema)) | set(insp.get_view_names(schema))
                    try:
                        names |= set(insp.get_materialized_view_names(schema))
                    except Exception:  # pylint: disable=broad-except
                        pass
                self.names[key] = {n.lower() for n in names}
            except Exception:  # pylint: disable=broad-except
                self.names[key] = None
        return self.names[key]

    def missing(self, database, catalog, schema, table, other_db=None):
        """None when the table is there, else why not. other_db: the SQL names the table in another database
        of the same server (PERF_HUA.dbo.X on SQL Server): only the three-part name itself can answer."""
        if not other_db:
            names = self.listed(database, catalog, schema)
            if names is not None and table.lower() in names:
                return None
        key = (database.id, catalog, other_db, schema, table.lower())
        if key not in self.confirmed:
            # not listed (a synonym, another owner's table, another database, a catalogue we cannot read):
            # ask the table itself, by the name the SQL gives it
            try:
                with database.get_sqla_engine(catalog=catalog, schema=schema) as engine:
                    quote = engine.dialect.identifier_preparer.quote
                    parts = [other_db, schema, table] if other_db else [schema, table]
                    name = ".".join(quote(p) if p else "" for p in parts if p or other_db)
                    with engine.connect() as conn:
                        conn.execute(sa.text(f"SELECT 1 FROM {name} WHERE 1=0")).fetchall()
                self.confirmed[key] = None
            except Exception as ex:  # pylint: disable=broad-except
                where = ".".join(p for p in (other_db, schema) if p)
                self.confirmed[key] = f"{where + '.' if where else ''}{table}: {first_line(ex)}"
        return self.confirmed[key]

    def state(self, ds):
        database = ds.database
        if database is None:
            return BROKEN, "its connection no longer exists"
        err = self.connection_error(database)
        if err:
            return DOWN, err
        catalog = getattr(ds, "catalog", None)
        if not ds.sql:
            why = self.missing(database, catalog, ds.schema or None, ds.table_name)
            return (BROKEN, why) if why else (OK, "")
        from superset.sql.parse import SQLScript

        try:
            sql = ds.get_template_processor().process_template(ds.sql, **ds.template_params_dict)
        except Exception as ex:  # pylint: disable=broad-except
            return UNCHECKED, "template: " + first_line(ex)
        try:
            script = SQLScript(sql, engine=database.db_engine_spec.engine)
        except Exception as ex:  # pylint: disable=broad-except
            # the parser not knowing a construct (T-SQL FOR XML, …) says nothing about the dataset
            return UNCHECKED, "SQL not readable by the parser: " + first_line(ex)
        # a table without a name is a table function (dbo.fn(…)); #t and @t are made by the SQL itself
        tables = {t for st in script.statements for t in getattr(st, "tables", set())
                  if t.table and not re.search(r"[#@]" + re.escape(t.table) + r"\b", sql, re.IGNORECASE)}
        for t in sorted(tables, key=str):
            other_db = t.catalog if t.catalog and t.catalog != catalog else None
            why = self.missing(database, catalog, t.schema or ds.schema or None, t.table, other_db)
            if why:
                return BROKEN, why
        return OK, ""


def uses():
    """dataset id → (chart count, dashboard titles, dashboard titles whose filters use it)"""
    from superset.extensions import db
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    charts, boards, filters = Counter(), defaultdict(set), defaultdict(set)
    for s in db.session.query(Slice).filter(Slice.datasource_type == "table"):
        charts[s.datasource_id] += 1
        for d in s.dashboards:
            boards[s.datasource_id].add(d.dashboard_title)
    for d in db.session.query(Dashboard):
        try:
            meta = json.loads(d.json_metadata or "{}")
        except ValueError:
            continue
        for f in meta.get("native_filter_configuration") or []:
            for t in f.get("targets") or []:
                if t.get("datasetId"):
                    filters[int(t["datasetId"])].add(d.dashboard_title)
    return charts, boards, filters


def as_admin():
    from superset import security_manager
    from superset.extensions import db

    User, Role = security_manager.user_model, security_manager.role_model
    admin = (db.session.query(User).join(User.roles).filter(Role.name == "Admin", User.active.is_(True))
             .order_by(User.id).first())
    if admin is None:
        sys.exit("no active administrator in this Superset: the delete command needs one")
    g.user = admin
    return admin.username


def bar(n, total, width=40):
    return "█" * round(width * n / total) if total else ""


def report():
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db

    checker = Checker()
    charts, boards, filters = uses()
    datasets = db.session.query(SqlaTable).order_by(SqlaTable.id).all()
    path = os.path.join(out_dir(), f"dataset-audit-{datetime.now():%Y%m%d-%H%M}.csv")
    rows = []
    for i, ds in enumerate(datasets, 1):
        state, detail = checker.state(ds)
        used = charts[ds.id] > 0 or bool(filters[ds.id])
        action = ("review" if used else "delete") if state == BROKEN else "keep"
        rows.append({
            "id": ds.id, "dataset": ds.table_name, "kind": "virtual" if ds.sql else "physical",
            "connection": ds.database.database_name if ds.database else "-", "schema": ds.schema or "",
            "charts": charts[ds.id], "dashboards": " | ".join(sorted(boards[ds.id])),
            "filter_on": " | ".join(sorted(filters[ds.id])), "used": "yes" if used else "no",
            "state": state, "detail": detail, "action": action,
            "changed_on": f"{ds.changed_on:%Y-%m-%d}" if ds.changed_on else "",
            "changed_by": str(ds.changed_by or ""),
        })
        if i % 25 == 0 or i == len(datasets):
            print(f"  checked {i}/{len(datasets)}", file=sys.stderr, flush=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["id"])
        w.writeheader()
        w.writerows(rows)

    total = len(rows)
    by = Counter((r["state"], r["used"]) for r in rows)
    print(f"\n{total} datasets")
    for (state, used), n in sorted(by.items()):
        print(f"  {state:<16} {'used' if used == 'yes' else 'unused':<7} {n:>5}  {bar(n, total)}")
    act = Counter(r["action"] for r in rows)
    print(f"\n  delete  {act['delete']:>5}  broken and unused: safe to remove")
    print(f"  review  {act['review']:>5}  broken but used by a chart or a filter: decide one by one")
    print(f"  keep    {act['keep']:>5}")
    down = {r["connection"]: r["detail"] for r in rows if r["state"] == DOWN}
    for name, why in down.items():
        print(f"\n  connection down, its datasets left alone: {name} — {why}")
    print(f"\nreport: {path}")
    if path.startswith("/app/exports"):
        print("        (the kit's exports/ folder on this machine)")


def delete(path, include_review, yes):
    from superset.commands.dataset.delete import DeleteDatasetCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db

    with open(path, encoding="utf-8") as fh:
        wanted = [r for r in csv.DictReader(fh)
                  if r["action"] == "delete" or (include_review and r["action"] == "review")]
    checker = Checker()
    charts, _, filters = uses()
    go, skipped = [], []
    for r in wanted:
        ds = db.session.get(SqlaTable, int(r["id"]))
        if ds is None:
            skipped.append((r, "already gone"))
            continue
        state, detail = checker.state(ds)
        used = charts[ds.id] > 0 or bool(filters[ds.id])
        if state != BROKEN:
            skipped.append((r, f"now {state}"))
        elif used and not include_review:
            skipped.append((r, "used since the report"))
        else:
            go.append((ds, detail))

    for ds, detail in go:
        print(f"  {'delete' if yes else 'would delete'}  #{ds.id:<6} {ds.table_name:<45} {detail[:90]}")
    for r, why in skipped:
        print(f"  skip    #{r['id']:<6} {r['dataset']:<45} {why}")
    if not yes:
        print(f"\n{len(go)} would be deleted, {len(skipped)} skipped. Add --yes to delete them.")
        return
    if not go:
        print("\nnothing to delete")
        return
    who = as_admin()
    done = os.path.join(out_dir(), f"dataset-deleted-{datetime.now():%Y%m%d-%H%M}.csv")
    with open(done, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "dataset", "connection", "schema", "kind", "sql", "why"])
        for ds, detail in go:
            w.writerow([ds.id, ds.table_name, ds.database.database_name if ds.database else "-", ds.schema or "",
                        "virtual" if ds.sql else "physical", ds.sql or "", detail])
    ids = [ds.id for ds, _ in go]
    for start in range(0, len(ids), 50):
        DeleteDatasetCommand(ids[start:start + 50]).run()
    print(f"\n{len(ids)} datasets deleted as {who}; their names and SQL are in {done}")


def delete_ids(ids, yes):
    """Datasets chosen by id, with their charts. Skipped: a dataset that works again, one the parser could not
    read, one a dashboard or a dashboard filter uses."""
    from superset.commands.chart.delete import DeleteChartCommand
    from superset.commands.dataset.delete import DeleteDatasetCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.slice import Slice

    checker = Checker()
    _, boards, filters = uses()
    go, skipped = [], []
    for i in ids:
        ds = db.session.get(SqlaTable, i)
        if ds is None:
            skipped.append((i, "?", "already gone"))
            continue
        state, detail = checker.state(ds)
        if state in (OK, UNCHECKED):
            skipped.append((i, ds.table_name, f"now {state}"))
        elif boards[i] or filters[i]:
            skipped.append((i, ds.table_name, "on a dashboard: " + " | ".join(sorted(boards[i] | filters[i]))[:80]))
        else:
            charts = (db.session.query(Slice)
                      .filter(Slice.datasource_type == "table", Slice.datasource_id == i).order_by(Slice.id).all())
            go.append((ds, charts, state, detail))

    for ds, charts, state, detail in go:
        conn = ds.database.database_name if ds.database else "-"
        print(f"  {'delete' if yes else 'would delete'}  #{ds.id:<6} {ds.table_name:<40} {len(charts):>3} charts  {conn[:35]}")
    for i, name, why in skipped:
        print(f"  skip    #{i:<6} {name:<40} {why}")
    n_charts = sum(len(c) for _, c, _, _ in go)
    if not yes:
        print(f"\n{len(go)} datasets and {n_charts} charts would be deleted, {len(skipped)} skipped. Add --yes to delete them.")
        return
    if not go:
        print("\nnothing to delete")
        return
    who = as_admin()
    done = os.path.join(out_dir(), f"dataset-deleted-{datetime.now():%Y%m%d-%H%M}.csv")
    with open(done, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["what", "id", "name", "dataset_id", "connection", "schema", "sql_or_params", "why"])
        for ds, charts, state, detail in go:
            conn = ds.database.database_name if ds.database else "-"
            w.writerow(["dataset", ds.id, ds.table_name, ds.id, conn, ds.schema or "", ds.sql or "", f"{state}: {detail}"])
            for c in charts:
                w.writerow(["chart", c.id, c.slice_name, ds.id, conn, "", c.params or "", c.viz_type])
    chart_ids = [c.id for _, charts, _, _ in go for c in charts]
    for start in range(0, len(chart_ids), 50):
        DeleteChartCommand(chart_ids[start:start + 50]).run()
    ids_go = [ds.id for ds, _, _, _ in go]
    for start in range(0, len(ids_go), 50):
        DeleteDatasetCommand(ids_go[start:start + 50]).run()
    print(f"\n{len(ids_go)} datasets and {len(chart_ids)} charts deleted as {who}; what they were is in {done}")


def delete_unused(yes):
    """Every dataset no chart and no dashboard filter uses, whatever its state, and every chart whose dataset no
    longer exists. Nothing is checked against the sources: being unused is enough."""
    from superset.commands.chart.delete import DeleteChartCommand
    from superset.commands.dataset.delete import DeleteDatasetCommand
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db
    from superset.models.slice import Slice

    charts, _, filters = uses()
    # A dataset NAMED in a chart's settings or a dashboard's layout is used, even with no chart on it: the embedded
    # apps of Handlebars charts (<iframe srcdoc>) look their data and their JavaScript libraries up by name.
    # Forgetting this deleted 109 of them on 2026-12-01 (tools/migrate/restore-referenced-datasets.py put them back).
    import html as _html
    from superset.models.dashboard import Dashboard as _Dashboard

    named = set()
    for (text,) in db.session.query(Slice.params):
        named.update(re.findall(r"\w+", _html.unescape(text or "")))
    for pj, jm in db.session.query(_Dashboard.position_json, _Dashboard.json_metadata):
        named.update(re.findall(r"\w+", _html.unescape((pj or "") + (jm or ""))))
    unused = [ds for ds in db.session.query(SqlaTable).order_by(SqlaTable.id)
              if charts[ds.id] == 0 and not filters[ds.id] and ds.table_name not in named]
    existing = {i for (i,) in db.session.query(SqlaTable.id)}
    orphans = [s for s in db.session.query(Slice).filter(Slice.datasource_type == "table").order_by(Slice.id)
               if s.datasource_id not in existing]

    # a dashboard whose every chart lost its dataset shows nothing but errors: it goes with them
    from superset.models.dashboard import Dashboard

    orphan_ids = {s.id for s in orphans}
    dead_boards = [d for d in db.session.query(Dashboard).order_by(Dashboard.id)
                   if d.slices and all(s.id in orphan_ids for s in d.slices)]

    by_conn = Counter(ds.database.database_name if ds.database else "-" for ds in unused)
    print(f"datasets no chart or filter uses: {len(unused)}")
    for name, n in by_conn.most_common():
        print(f"  {n:>5}  {name}")
    print(f"\ncharts whose dataset no longer exists: {len(orphans)}")
    for s in orphans[:40]:
        boards = " | ".join(sorted(d.dashboard_title for d in s.dashboards))
        print(f"  #{s.id:<7} {s.slice_name[:50]:<50} {('on: ' + boards)[:60] if boards else ''}")
    if len(orphans) > 40:
        print(f"  … and {len(orphans) - 40} more (all in the CSV written with --yes)")
    print(f"\ndashboards whose every chart lost its dataset: {len(dead_boards)}")
    for d in dead_boards:
        print(f"  #{d.id:<7} {d.dashboard_title[:50]:<50} {len(d.slices)} charts, all without a dataset")
    if not yes:
        print(f"\n{len(unused)} datasets, {len(orphans)} charts and {len(dead_boards)} dashboards would be deleted. "
              "Add --yes to delete them.")
        return
    if not unused and not orphans and not dead_boards:
        print("\nnothing to delete")
        return
    who = as_admin()
    done = os.path.join(out_dir(), f"unused-deleted-{datetime.now():%Y%m%d-%H%M}.csv")
    with open(done, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["what", "id", "name", "dataset_id", "connection", "schema", "sql_or_params", "dashboards"])
        for ds in unused:
            w.writerow(["dataset", ds.id, ds.table_name, ds.id, ds.database.database_name if ds.database else "-",
                        ds.schema or "", ds.sql or "", ""])
        for s in orphans:
            w.writerow(["chart", s.id, s.slice_name, s.datasource_id, "", "", s.params or "",
                        " | ".join(sorted(d.dashboard_title for d in s.dashboards))])
        for d in dead_boards:
            w.writerow(["dashboard", d.id, d.dashboard_title, "", "", "", d.json_metadata or "", d.slug or ""])
    dead_board_ids = [d.id for d in dead_boards]
    failed = []

    def run(command, ids, what):
        for start in range(0, len(ids), 50):
            batch = ids[start:start + 50]
            try:
                command(batch).run()
            except Exception:  # pylint: disable=broad-except
                db.session.rollback()
                for i in batch:          # one at a time, to keep the others: a chart with a report refuses
                    try:
                        command([i]).run()
                    except Exception as ex:  # pylint: disable=broad-except
                        db.session.rollback()
                        failed.append(f"{what} #{i}: {first_line(ex)}")

    from superset.commands.dashboard.delete import DeleteDashboardCommand

    run(DeleteDashboardCommand, dead_board_ids, "dashboard")
    run(DeleteChartCommand, [s.id for s in orphans], "chart")
    run(DeleteDatasetCommand, [ds.id for ds in unused], "dataset")
    for f in failed:
        print(f"  not deleted: {f}")
    print(f"\n{len(unused)} datasets, {len(orphans)} charts and {len(dead_board_ids)} dashboards handled as {who}, "
          f"{len(failed)} refused; what they were is in {done}")


def main(argv):
    with app.test_request_context():
        if argv[:1] == ["report"]:
            report()
        elif argv[:1] == ["delete"] and len(argv) >= 2:
            delete(argv[1], "--include-review" in argv, "--yes" in argv)
        elif argv[:1] == ["delete-unused"]:
            delete_unused("--yes" in argv)
        elif argv[:1] == ["delete-ids"] and len(argv) >= 2:
            delete_ids([int(x) for x in argv[1].replace(" ", ",").split(",") if x.strip()], "--yes" in argv)
        else:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
