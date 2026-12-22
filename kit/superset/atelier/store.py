"""Where a published view is recorded.

One table in Superset's own metadata database, created by this module and owned by it. It is NOT one of
Superset's tables and it is not in Superset's alembic history, so an upgrade can neither migrate it nor
collide with it — the price is that we create it ourselves, which is the cheaper side of that trade.

A published view is a DECISION: someone looked at a relation in a source and said "this, with these columns,
under these names, is what a client may read". The decision belongs beside the platform's other decisions,
so every row here can also be written out as a registry YAML (see `to_contract`).
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from sqlalchemy import text

log = logging.getLogger("sharpsight.atelier")

TABLE = "atelier_published_view"

DDL = f"""
create table if not exists {TABLE} (
    id            serial primary key,
    view_id       text        not null unique,
    database_id   integer     not null,
    schema_name   text        not null,
    object_name   text        not null,
    label         text,
    description   text,
    certified     boolean     not null default false,
    max_rows      integer     not null default 10000,
    deny_raw_over integer,
    row_estimate  bigint,
    columns_json  text        not null,
    enabled       boolean     not null default true,
    created_by    text,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now()
)
"""

REPORTS = "atelier_report"

REPORTS_DDL = f"""
create table if not exists {REPORTS} (
    id          serial primary key,
    slug        text        not null unique,
    name        text        not null,
    owner       text        not null,
    view_id     text        not null,
    state_json  text        not null,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
)
"""

#: Columns added after the table was first created somewhere. `create table if not exists` does NOT add a
#: column to a table that already exists, so a new field would simply be missing on every machine that ran
#: the earlier version — including this one. Each entry is applied on its own and may already be there.
MIGRATIONS = (
    f"alter table {TABLE} add column if not exists exportable boolean not null default true",
    f"alter table {TABLE} add column if not exists default_sort text",
)


def _session():
    from superset.extensions import db

    return db.session


def ensure_schema() -> None:
    """Create the table if it is not there. Safe to call at every start, and safe when several gunicorn
    workers start at once — which they do.

    `create table if not exists` is NOT atomic against a concurrent create in PostgreSQL: the table check
    passes in both workers, then both try to create the sequence behind `serial` and one loses with a
    duplicate-key error on pg_class (seen 2026-12-21, two workers, every restart). The right answer is not
    to serialise the start; it is to treat "someone else just made it" as success, and to prove it by
    looking rather than by assuming.
    """
    session = _session()

    for ddl, table in ((DDL, TABLE), (REPORTS_DDL, REPORTS)):
        try:
            session.execute(text(ddl))
            session.commit()
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            if not session.execute(text("select to_regclass(:t)"), {"t": table}).scalar():
                raise
            log.debug("atelier: %s already created by another worker (%s)", table, type(exc).__name__)

    for statement in MIGRATIONS:
        try:
            session.execute(text(statement))
            session.commit()
        except Exception as exc:  # noqa: BLE001 — a column that is already there is not a failure
            session.rollback()
            log.debug("atelier: migration skipped (%s): %s", type(exc).__name__, statement)


def _row_to_dict(row: Any) -> dict:
    d = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
    d["columns"] = json.loads(d.pop("columns_json") or "[]")
    for key in ("created_at", "updated_at"):
        if d.get(key) is not None:
            d[key] = str(d[key])[:19]
    return d


def all_views(include_disabled: bool = False) -> list[dict]:
    sql = f"select * from {TABLE}"
    if not include_disabled:
        sql += " where enabled"
    sql += " order by view_id"
    return [_row_to_dict(r) for r in _session().execute(text(sql)).fetchall()]


def get_view(view_id: str, include_disabled: bool = False) -> dict | None:
    """What a client may read: enabled views only. Only the console passes `include_disabled`."""
    only = "" if include_disabled else " and enabled"
    row = _session().execute(
        text(f"select * from {TABLE} where view_id = :v{only}"), {"v": view_id}
    ).fetchone()
    return _row_to_dict(row) if row else None


def upsert(record: dict, username: str) -> dict:
    """Publish a relation, or republish it with a changed configuration."""
    session = _session()
    params = {
        "view_id": record["view_id"],
        "database_id": int(record["database_id"]),
        "schema_name": record["schema_name"],
        "object_name": record["object_name"],
        "label": record.get("label") or record["view_id"],
        "description": record.get("description"),
        "certified": bool(record.get("certified")),
        "max_rows": int(record.get("max_rows") or 10000),
        "deny_raw_over": record.get("deny_raw_over"),
        "row_estimate": record.get("row_estimate"),
        "columns_json": json.dumps(record.get("columns") or [], ensure_ascii=False),
        "enabled": True,
        "exportable": bool(record.get("exportable", True)),
        "who": username,
    }
    session.execute(text(f"""
        insert into {TABLE} (view_id, database_id, schema_name, object_name, label, description,
                             certified, max_rows, deny_raw_over, row_estimate, columns_json, enabled,
                             exportable, created_by, created_at, updated_at)
        values (:view_id, :database_id, :schema_name, :object_name, :label, :description,
                :certified, :max_rows, :deny_raw_over, :row_estimate, :columns_json, :enabled,
                :exportable, :who, now(), now())
        on conflict (view_id) do update set
            database_id = excluded.database_id, schema_name = excluded.schema_name,
            object_name = excluded.object_name, label = excluded.label,
            description = excluded.description, certified = excluded.certified,
            max_rows = excluded.max_rows, deny_raw_over = excluded.deny_raw_over,
            row_estimate = excluded.row_estimate, columns_json = excluded.columns_json,
            exportable = excluded.exportable, enabled = true, updated_at = now()
    """), params)
    session.commit()
    log.info("atelier: %s published %s", username, record["view_id"])
    return get_view(record["view_id"]) or {}


def set_enabled(view_id: str, enabled: bool, username: str) -> None:
    """Withdrawing a view is not deleting it: the record of what was once readable has to survive."""
    session = _session()
    session.execute(
        text(f"update {TABLE} set enabled = :e, updated_at = now() where view_id = :v"),
        {"e": bool(enabled), "v": view_id},
    )
    session.commit()
    log.info("atelier: %s %s %s", username, "re-enabled" if enabled else "withdrew", view_id)


def to_contract(view: dict) -> str:
    """The same decision, as a registry YAML. The console offers it so a published view can be committed
    beside the platform's other governed files instead of living only in a table."""
    import yaml

    doc = {
        "view": {
            "id": view["view_id"],
            "label": view.get("label"),
            "relation": f'{view["schema_name"]}.{view["object_name"]}',
            "certified": bool(view.get("certified")),
            "rows": view.get("row_estimate"),
            "description": view.get("description"),
        },
        "columns": [
            {k: v for k, v in {
                "name": c.get("name"), "type": c.get("type"), "label": c.get("label"),
                "decimals": c.get("decimals"), "unit": c.get("unit"), "scale": c.get("scale"),
                "note": c.get("note"), "agg": c.get("aggs") or None,
            }.items() if v not in (None, "", [])}
            for c in view.get("columns", []) if not c.get("hidden")
        ],
        "limits": {
            "max_rows": view.get("max_rows"),
            "deny_raw_over": view.get("deny_raw_over"),
        },
    }
    header = (
        f"# Published view, exported from the Atelier console on "
        f"{time.strftime('%Y-%m-%d')}.\n"
        f"# Source: database #{view['database_id']} · {view['schema_name']}.{view['object_name']}\n"
    )
    return header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)


# ── saved reports ────────────────────────────────────────────────────────────────────────────────────
#
# A *rapport* is what the client actually keeps: a published view, the columns they chose, their filters,
# their sort and their formats. It is not a copy of any data — reopening it runs the same compiled query
# again — so a report can never go stale, and withdrawing its view stops it at once rather than quietly
# serving yesterday's numbers.

def _report_to_dict(row: Any) -> dict:
    d = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
    d["state"] = json.loads(d.pop("state_json") or "{}")
    for key in ("created_at", "updated_at"):
        if d.get(key) is not None:
            d[key] = str(d[key])[:19]
    return d


def reports_for(owner: str) -> list[dict]:
    rows = _session().execute(
        text(f"select * from {REPORTS} where owner = :o order by updated_at desc"), {"o": owner}
    ).fetchall()
    return [_report_to_dict(r) for r in rows]


def all_reports() -> list[dict]:
    """Everybody's reports. The route checks the caller may publish before asking for this."""
    rows = _session().execute(text(f"select * from {REPORTS} order by updated_at desc")).fetchall()
    return [_report_to_dict(r) for r in rows]


def get_report(slug: str, owner: str | None) -> dict | None:
    """One report. `owner=None` means whoever's it is, and is for an administrator only."""
    mine = "" if owner is None else " and owner = :o"
    row = _session().execute(
        text(f"select * from {REPORTS} where slug = :s{mine}"),
        {"s": slug} if owner is None else {"s": slug, "o": owner},
    ).fetchone()
    return _report_to_dict(row) if row else None


def save_report(slug: str | None, name: str, owner: str, view_id: str, state: dict) -> dict:
    """Create a report, or replace the one this person owns under that slug.

    The owner is part of the key on purpose: a slug guessed from someone else's URL updates nothing.
    """
    session = _session()
    slug = slug or f"r{int(time.time() * 1000):x}"
    params = {
        "slug": slug, "name": name or "Rapport", "owner": owner, "view_id": view_id,
        "state_json": json.dumps(state or {}, ensure_ascii=False),
    }
    session.execute(text(f"""
        insert into {REPORTS} (slug, name, owner, view_id, state_json, created_at, updated_at)
        values (:slug, :name, :owner, :view_id, :state_json, now(), now())
        on conflict (slug) do update set
            name = excluded.name, view_id = excluded.view_id, state_json = excluded.state_json,
            updated_at = now()
        where {REPORTS}.owner = excluded.owner
    """), params)
    session.commit()
    saved = get_report(slug, owner)
    if saved is None:                    # the slug exists, but it is somebody else's
        raise PermissionError("Ce rapport appartient à quelqu’un d’autre.")
    log.info("atelier: %s saved report %s (%s)", owner, slug, view_id)
    return saved


def delete_report(slug: str, owner: str) -> bool:
    session = _session()
    done = session.execute(
        text(f"delete from {REPORTS} where slug = :s and owner = :o"), {"s": slug, "o": owner}
    ).rowcount
    session.commit()
    if done:
        log.info("atelier: %s deleted report %s", owner, slug)
    return bool(done)


def report_counts() -> dict[str, int]:
    """How many saved reports read each view — what an administrator needs to know before withdrawing one."""
    rows = _session().execute(text(f"select view_id, count(*) from {REPORTS} group by view_id")).fetchall()
    return {r[0]: int(r[1]) for r in rows}
