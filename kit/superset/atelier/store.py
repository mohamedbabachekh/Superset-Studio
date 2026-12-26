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
    # HOW A VIEW IS FILED. Two free labels, because the client's own words for these are not ours to
    # invent and no list of them exists in this repository. They sort and filter a growing catalogue;
    # neither is a permission, and `audience` is the field that decides who may read.
    f"alter table {TABLE} add column if not exists domaine text",
    f"alter table {TABLE} add column if not exists thematique text",
    # WHO A VIEW IS FOR. Rows that existed before this column were published for clients, which is what
    # the default makes them. A view an analyst defines starts at 'team' and only an administrator moves
    # it to 'clients' — releasing data to the client audience is not a step one takes by accident.
    f"alter table {TABLE} add column if not exists audience text not null default 'clients'",
    # A view an analyst wrote as a SELECT rather than picked from the catalogue. It is compiled as a
    # derived table; nothing is ever created in the source.
    f"alter table {TABLE} add column if not exists definition_sql text",
    f"alter table {TABLE} add column if not exists compose_json text",
    f"alter table {REPORTS} add column if not exists shared boolean not null default false",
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
    raw = d.pop("compose_json", None)
    d["compose"] = json.loads(raw) if raw else None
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


def _keep(record: dict, key: str, existing: dict | None):
    """The new value, or the one already stored when the caller did not mention the field.

    Absent, or None, means « leave it alone ». An empty string means « clear it »: that is somebody
    emptying the box on the form, which is a decision, where silence is not.
    """
    if key not in record or record[key] is None:
        return (existing or {}).get(key)
    value = str(record[key]).strip()
    return value or None


def upsert(record: dict, username: str) -> dict:
    """Publish a relation, or republish it with a changed configuration.

    `view_id` is `schema.object` and says nothing about the connection. Several of the connections on
    this Superset point at the same database, so two of them can offer the same `schema.object`; before
    2026-12-26 the upsert simply overwrote `database_id`, which silently repointed a published view — and
    every saved report reading it — at another source. A republish that names a different connection is
    now refused, and the view has to be withdrawn and published again on purpose.
    """
    session = _session()
    existing = get_view(record["view_id"], include_disabled=True)
    if existing and int(existing["database_id"]) != int(record["database_id"]):
        raise PermissionError(
            "Cette vue est déjà publiée sur la connexion « %s ». Retirez-la avant de la publier sur une "
            "autre connexion : les rapports enregistrés la lisent sur celle d’origine."
            % existing.get("database_name", existing["database_id"]))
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
        # WITHDRAWN IS A DECISION, AND A CALLER THAT SAYS NOTHING DOES NOT UNDO IT. This used to be a
        # hardcoded `true`, so any republish put a withdrawn view back in front of its audience. A
        # contract import is the caller that made it bite: importing eleven contracts on 2026-12-26 put
        # all eight withdrawn views back, `bi.dim_region` among them — and that one is open to clients.
        # Publishing from the form still means « publish », because that route says so explicitly.
        "enabled": (bool(record["enabled"]) if record.get("enabled") is not None
                    else (bool(existing["enabled"]) if existing else True)),
        "exportable": bool(record.get("exportable", True)),
        # A FIELD NOT MENTIONED IS A FIELD NOT CHANGED. `check_api.py` republishes a view with the
        # payload it cares about and nothing else, and the first version of this read that silence as
        # « set it to null » — two views lost their filing to a test run on 2026-12-26. An empty string
        # still clears, because that is a person emptying the box on the form.
        "domaine": _keep(record, "domaine", existing),
        "thematique": _keep(record, "thematique", existing),
        # Only an administrator may hand a view to the client audience; the route checks that and passes
        # the value through. A republish that says nothing keeps what the row already had.
        "audience": record.get("audience") or (existing or {}).get("audience") or "clients",
        "definition_sql": _keep(record, "definition_sql", existing),
        # A composed view carries its recipe here instead of a relation or a SELECT: which published
        # views it joins, on which keys. Silence keeps what was there, like every other field.
        "compose_json": (json.dumps(record["compose"], ensure_ascii=False) if record.get("compose")
                         else (json.dumps(existing["compose"], ensure_ascii=False)
                               if existing and existing.get("compose") else None)),
        "who": username,
    }
    session.execute(text(f"""
        insert into {TABLE} (view_id, database_id, schema_name, object_name, label, description,
                             certified, max_rows, deny_raw_over, row_estimate, columns_json, enabled,
                             exportable, domaine, thematique, audience, definition_sql,
                             compose_json, created_by, created_at, updated_at)
        values (:view_id, :database_id, :schema_name, :object_name, :label, :description,
                :certified, :max_rows, :deny_raw_over, :row_estimate, :columns_json, :enabled,
                :exportable, :domaine, :thematique, :audience, :definition_sql,
                :compose_json, :who, now(), now())
        on conflict (view_id) do update set
            database_id = excluded.database_id, schema_name = excluded.schema_name,
            object_name = excluded.object_name, label = excluded.label,
            description = excluded.description, certified = excluded.certified,
            max_rows = excluded.max_rows, deny_raw_over = excluded.deny_raw_over,
            row_estimate = excluded.row_estimate, columns_json = excluded.columns_json,
            exportable = excluded.exportable, domaine = excluded.domaine,
            thematique = excluded.thematique, audience = excluded.audience,
            definition_sql = excluded.definition_sql, compose_json = excluded.compose_json,
            enabled = excluded.enabled, updated_at = now()
    """), params)
    session.commit()
    log.info("atelier: %s published %s", username, record["view_id"])
    # include_disabled, because a republish that kept a withdrawn row withdrawn must still answer with
    # the row it just wrote rather than with an empty object.
    return get_view(record["view_id"], include_disabled=True) or {}


def set_enabled(view_id: str, enabled: bool, username: str) -> None:
    """Withdrawing a view is not deleting it: the record of what was once readable has to survive."""
    session = _session()
    session.execute(
        text(f"update {TABLE} set enabled = :e, updated_at = now() where view_id = :v"),
        {"e": bool(enabled), "v": view_id},
    )
    session.commit()
    log.info("atelier: %s %s %s", username, "re-enabled" if enabled else "withdrew", view_id)


CONTRACT_VERSION = 1


def to_contract(view: dict, connection: str | None = None) -> str:
    """The same decision, as a registry YAML. The console offers it so a published view can be committed
    beside the platform's other governed files instead of living only in a table.

    `connection` is the Superset connection's NAME. It is written into the document, not only into the
    comment header, because a contract exported here and imported on another Superset has no use for a
    numeric id: ids differ per instance, names are what a team agrees on. `from_contract` resolves by
    name and falls back to the id only as a hint.
    """
    import yaml

    class LiteralText(str):
        """A multi-line SQL body belongs in a block scalar, not in one escaped line."""

    yaml.add_representer(
        LiteralText,
        lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", str(v), style="|"),
        Dumper=yaml.SafeDumper,
    )

    sql = (view.get("definition_sql") or "").strip()
    doc = {
        "contract": CONTRACT_VERSION,
        "source": {"connection": connection, "database_id": view.get("database_id"),
                   "schema": view.get("schema_name"), "object": view.get("object_name")},
        "view": {
            "id": view["view_id"],
            "label": view.get("label"),
            # A written view carries its query below; the identifier is then only a handle.
            "relation": None if sql else f'{view["schema_name"]}.{view["object_name"]}',
            "certified": bool(view.get("certified")),
            "rows": view.get("row_estimate"),
            "description": view.get("description"),
            "domaine": view.get("domaine"),
            "thematique": view.get("thematique"),
            "audience": view.get("audience") or "clients",
        },
        # EVERY COLUMN, HIDDEN ONES INCLUDED. Dropping them made a contract that looked complete and
        # imported as a different view: a column hidden here came back visible there, which for a
        # published view is a disclosure, not a cosmetic difference.
        "columns": [
            {k: v for k, v in {
                "name": c.get("name"), "type": c.get("type"), "label": c.get("label"),
                "decimals": c.get("decimals"), "unit": c.get("unit"), "scale": c.get("scale"),
                "note": c.get("note"), "agg": c.get("aggs") or None,
                "hidden": True if c.get("hidden") else None,
            }.items() if v not in (None, "", [])}
            for c in view.get("columns", [])
        ],
        "limits": {
            "max_rows": view.get("max_rows"),
            "deny_raw_over": view.get("deny_raw_over"),
            # Whether the data may leave as a file is part of what was decided about this view, so it
            # belongs in the file. The import used to force it back on.
            "exportable": bool(view.get("exportable", True)),
        },
    }
    if sql:
        doc["definition_sql"] = LiteralText(sql + "\n")
    if view.get("compose"):
        # A composition has no relation and no SQL of its own: what it IS, is the recipe. Exporting it
        # without this would produce a file that imports as a view reading nothing.
        doc["view"]["relation"] = None
        doc["compose"] = view["compose"]
    header = (
        f"# Published view, exported from the Atelier console on "
        f"{time.strftime('%Y-%m-%d')}.\n"
        f"# Source: database #{view['database_id']} · {view['schema_name']}.{view['object_name']}\n"
    )
    return header + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)


class ContractError(ValueError):
    """A contract that cannot be read, with a sentence saying which one and why."""


def from_contract(text_in: str) -> list[dict]:
    """Read one or several contract documents back into records `upsert` understands.

    It reads only what a contract may decide. Everything else — whether the connection exists, whether
    this person may use it, whether the relation can actually be read, whether the SQL only reads — is
    checked by the route, exactly as it is for a view published through the form. A YAML file is an
    input, not a permission.
    """
    import yaml

    try:
        docs = [d for d in yaml.safe_load_all(text_in or "") if d is not None]
    except yaml.YAMLError as exc:
        raise ContractError(f"Ce fichier n\u2019est pas un YAML lisible. {exc}".strip()[:300]) from exc
    if not docs:
        raise ContractError("Ce fichier ne contient aucun contrat.")
    out = []
    for n, doc in enumerate(docs, 1):
        where = f"Contrat {n} : " if len(docs) > 1 else ""
        if not isinstance(doc, dict):
            raise ContractError(f"{where}attendu un document YAML, pas {type(doc).__name__}.")
        src = doc.get("source") or {}
        view = doc.get("view") or {}
        if not isinstance(src, dict) or not isinstance(view, dict):
            raise ContractError(f"{where}« source » et « view » doivent être des sections.")
        schema = str(src.get("schema") or "").strip()
        obj = str(src.get("object") or "").strip()
        if not schema or not obj:
            # a contract written by hand may give the relation on the view instead
            rel = str(view.get("relation") or "").strip()
            if rel.count(".") == 1:
                schema, obj = (p.strip() for p in rel.split("."))
        if not schema or not obj:
            raise ContractError(f"{where}il manque le schéma et l\u2019objet (source.schema / source.object).")
        # `relation: null` is how a written or composed view exports; it is not a missing field.
        cols = doc.get("columns")
        if cols is not None and not isinstance(cols, list):
            raise ContractError(f"{where}« columns » doit être une liste.")
        limits = doc.get("limits") or {}
        if not isinstance(limits, dict):
            raise ContractError(f"{where}« limits » doit être une section.")
        audience = str(view.get("audience") or "team").strip().lower()
        if audience not in ("team", "clients"):
            raise ContractError(f"{where}« audience » vaut « team » ou « clients », pas « {audience} ».")
        composed = doc.get("compose")
        if composed is not None and not isinstance(composed, dict):
            raise ContractError(f"{where}« compose » doit être une section.")
        out.append({
            "compose": composed,
            "connection": (str(src.get("connection")).strip() if src.get("connection") else None),
            "database_id": src.get("database_id"),
            "schema_name": schema,
            "object_name": obj,
            "label": view.get("label"),
            "description": view.get("description"),
            "certified": bool(view.get("certified")),
            "domaine": view.get("domaine"),
            "thematique": view.get("thematique"),
            "audience": audience,
            "definition_sql": (doc.get("definition_sql") or "").strip() or None,
            "max_rows": limits.get("max_rows"),
            "deny_raw_over": limits.get("deny_raw_over"),
            "exportable": limits.get("exportable"),
            "columns": [c for c in (cols or []) if isinstance(c, dict)],
        })
    return out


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


def shared_reports() -> list[dict]:
    """The reports their author released. Who may actually open one still depends on its view, which the
    route checks: sharing a report never widens what the underlying data is open to."""
    rows = _session().execute(
        text(f"select * from {REPORTS} where shared order by updated_at desc")).fetchall()
    return [_report_to_dict(r) for r in rows]


def get_report_any(slug: str) -> dict | None:
    """One report whoever owns it, for a caller that has already established its own right to see it."""
    row = _session().execute(text(f"select * from {REPORTS} where slug = :s"), {"s": slug}).fetchone()
    return _report_to_dict(row) if row else None


def set_shared(slug: str, shared: bool, owner: str | None) -> bool:
    """Share a report, or take it back. `owner=None` is an administrator acting on anybody's."""
    session = _session()
    mine = "" if owner is None else " and owner = :o"
    args = {"s": slug, "v": bool(shared)}
    if owner is not None:
        args["o"] = owner
    done = session.execute(
        text(f"update {REPORTS} set shared = :v, updated_at = now() where slug = :s{mine}"), args).rowcount
    session.commit()
    return bool(done)


def delete_report(slug: str, owner: str) -> bool:
    session = _session()
    done = session.execute(
        text(f"delete from {REPORTS} where slug = :s and owner = :o"), {"s": slug, "o": owner}
    ).rowcount
    session.commit()
    if done:
        log.info("atelier: %s deleted report %s", owner, slug)
    return bool(done)


def delete_report_any(slug: str) -> bool:
    """Delete whoever's it is. The route checks the caller is an administrator before asking."""
    session = _session()
    done = session.execute(text(f"delete from {REPORTS} where slug = :s"), {"s": slug}).rowcount
    session.commit()
    return bool(done)


def report_counts() -> dict[str, int]:
    """How many saved reports read each view — what an administrator needs to know before withdrawing one."""
    rows = _session().execute(text(f"select view_id, count(*) from {REPORTS} group by view_id")).fetchall()
    return {r[0]: int(r[1]) for r in rows}
