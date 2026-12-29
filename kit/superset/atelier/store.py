"""Where a published view is recorded.

One table in Superset's own metadata database, created by this module and owned by it. It is NOT one of
Superset's tables and it is not in Superset's alembic history, so an upgrade can neither migrate it nor
collide with it — the price is that we create it ourselves, which is the cheaper side of that trade.

A published view is a DECISION: someone looked at a relation in a source and said "this, with these columns,
under these names, is what a client may read". The decision belongs beside the platform's other decisions,
so every row here can also be written out as a registry YAML (see `to_contract`).
"""

from __future__ import annotations

import re
import json
import logging
import time
from typing import Any

from sqlalchemy import text

from .access import clean_rights, clean_rows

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

#: The words a team files its work under, kept even while nothing uses them yet: a folder is made before
#: the first report goes in it. `kind` is one of LABEL_KINDS.
LABELS = "atelier_label"

LABELS_DDL = f"""
create table if not exists {LABELS} (
    kind text not null,
    name text not null,
    primary key (kind, name)
)
"""

LABEL_KINDS = ("domaine", "thematique", "dossier")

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
    # WHAT A REPORT IS, BESIDES ITS QUERY. A description and free tags so a growing list stays
    # navigable, and the two names a reader of someone else's report always asks for: who made it and
    # who touched it last. `owner` already holds the author; `updated_by` is the one that was missing,
    # because an administrator may change a report they do not own.
    f"alter table {REPORTS} add column if not exists description text",
    f"alter table {REPORTS} add column if not exists tags_json text",
    f"alter table {REPORTS} add column if not exists updated_by text",
    # An append-only trail of what happened to this report, newest last, kept to the most recent
    # entries. It lives on the row because it is only ever read with the row.
    f"alter table {REPORTS} add column if not exists history_json text",
    # A REPORT OF SEVERAL TABLES. `multi` marks one, so the single-table builder can leave it alone;
    # `views_json` lists every view it reads, so access is decided without unpacking its state.
    f"alter table {REPORTS} add column if not exists multi boolean not null default false",
    f"alter table {REPORTS} add column if not exists views_json text",
    # WHERE A REPORT IS FILED, and for one that came from SSRS, which file and what was lost on the way.
    f"alter table {REPORTS} add column if not exists folder text",
    f"alter table {REPORTS} add column if not exists origin_json text",
    # A query carried over from SSRS stays with its report unless somebody offers it to every report.
    f"alter table {TABLE} add column if not exists listed boolean not null default false",
    # WHO OPENS A REPORT AND WHICH LINES A VIEW SHOWS THEM, by role (access.py). Null: nothing was decided.
    f"alter table {REPORTS} add column if not exists access_json text",
    f"alter table {TABLE} add column if not exists rules_json text",
)

#: How many entries of a report's history are kept. A report edited every day for a year would
#: otherwise carry a few hundred kilobytes of its own past in every list query.
HISTORY_KEPT = 50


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

    for ddl, table in ((DDL, TABLE), (REPORTS_DDL, REPORTS), (LABELS_DDL, LABELS)):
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
    d["rules"] = json.loads(d.pop("rules_json", None) or "null")
    for key in ("created_at", "updated_at"):
        if d.get(key) is not None:
            d[key] = str(d[key])[:19]
    return d


def all_views(include_disabled: bool = False) -> list[dict]:
    # The queries carried over from SSRS are one per report: fifteen hundred of them would bury the
    # catalogue. They are reached through their report, or once somebody has chosen to offer one (`listed`).
    sql = f"select * from {TABLE} where (left(view_id, 6) <> 'rdl.q_' or listed)"
    if not include_disabled:
        sql += " and enabled"
    sql += " order by view_id"
    return [_row_to_dict(r) for r in _session().execute(text(sql)).fetchall()]


def get_view(view_id: str, include_disabled: bool = False) -> dict | None:
    """What a client may read: enabled views only. Only the console passes `include_disabled`."""
    only = "" if include_disabled else " and enabled"
    row = _session().execute(
        text(f"select * from {TABLE} where view_id = :v{only}"), {"v": view_id}
    ).fetchone()
    return _row_to_dict(row) if row else None


def view_heads() -> dict[str, dict]:
    """What a list of reports needs to know about views, all of them, without their columns or SQL."""
    rows = _session().execute(text(
        f"select view_id, label, audience, enabled, exportable, domaine, thematique, database_id from {TABLE}"))
    return {r.view_id: dict(r._mapping) for r in rows}


def catalogue() -> list[dict]:
    """Every view, imported queries included, as a line in the console: no column detail, no SQL."""
    out = []
    for r in _session().execute(text(
            f"""select view_id, database_id, schema_name, object_name, label, description, certified, row_estimate,
                       enabled, exportable, domaine, thematique, audience, created_by, listed, columns_json,
                       updated_at, rules_json from {TABLE} order by lower(coalesce(label, view_id))""")):
        d = dict(r._mapping)
        cols = json.loads(d.pop("columns_json") or "[]")
        d["columns"] = sum(1 for c in cols if not c.get("hidden"))
        d["imported"] = d["view_id"].startswith("rdl.q_")
        d["rules"] = json.loads(d.pop("rules_json") or "null")
        d["updated_at"] = str(d["updated_at"])[:19]
        out.append(d)
    return out


def offered(everything: bool) -> list[dict]:
    """What the data picker lists: enabled views, without columns or SQL. `everything` adds the queries that came from
    SSRS; `asks` says the query waits for the parameters of its own report, and cannot start another one."""
    only = "" if everything else "and (left(view_id, 6) <> 'rdl.q_' or listed)"
    return [dict(r._mapping) for r in _session().execute(text(
        f"""select view_id as id, label, description, certified, domaine, thematique, audience, database_id,
                   left(view_id, 6) = 'rdl.q_' as ssrs, coalesce(definition_sql, '') like '%{{{{%' as asks
            from {TABLE} where enabled {only} order by lower(coalesce(label, view_id))"""))]


def change_views(view_ids: list, **fields) -> int:
    """File, open, offer or withdraw several views at once. Only these columns, whatever is asked."""
    allowed = {k: v for k, v in fields.items() if k in ("domaine", "thematique", "audience", "listed", "enabled")}
    if not allowed or not view_ids:
        return 0
    session = _session()
    done = session.execute(
        text(f"update {TABLE} set {', '.join(f'{k} = :{k}' for k in allowed)}, updated_at = now() "
             "where view_id = any(:ids)"), {**allowed, "ids": list(view_ids)}).rowcount
    session.commit()
    return done


def set_rules(view_id: str, rules: dict | None) -> None:
    """Which lines each role sees in a view. Checked before it comes here (access.clean_rows)."""
    session = _session()
    session.execute(text(f"update {TABLE} set rules_json = :r, updated_at = now() where view_id = :v"),
                    {"r": json.dumps(rules, ensure_ascii=False) if rules else None, "v": view_id})
    session.commit()


def set_access(slug: str, rights: dict | None) -> None:
    """Which roles open a report. Like sharing, it is not an edit: `updated_at` keeps its meaning."""
    session = _session()
    session.execute(text(f"update {REPORTS} set access_json = :a where slug = :s"),
                    {"a": None if rights is None else json.dumps(rights, ensure_ascii=False), "s": slug})
    session.commit()


def granted() -> list[tuple[dict, list]]:
    """Every report whose roles were decided: (its rights, the views it reads, down to the parts of a combined one)."""
    rows = _session().execute(text(
        f"select access_json, views_json, view_id from {REPORTS} where access_json is not null")).fetchall()
    if not rows:
        return []
    parts = {v: [p["view"] for p in json.loads(c).get("parts") or [] if p.get("view")] for v, c in _session().execute(text(
        f"select view_id, compose_json from {TABLE} where compose_json is not null"))}
    out = []
    for a, v, first in rows:
        views = json.loads(v or "null") or [first]
        out.append((json.loads(a), views + [x for y in views for x in parts.get(y, ())]))
    return out


def delete_view(view_id: str) -> bool:
    session = _session()
    done = session.execute(text(f"delete from {TABLE} where view_id = :v and not enabled"), {"v": view_id}).rowcount
    session.commit()
    return bool(done)


# ── domains, themes, folders ─────────────────────────────────────────────────────────────────────────
def labels() -> dict[str, list[dict]]:
    """Every word of each kind, prepared or merely in use, with how many things carry it. A folder counts
    what is in it and below, and exists as soon as one of its sub-folders does."""
    session, out = _session(), {k: {} for k in LABEL_KINDS}
    for kind, name in session.execute(text(f"select kind, name from {LABELS}")):
        out.setdefault(kind, {})[name] = 0
    for kind in ("domaine", "thematique"):
        for name, n in session.execute(text(
                f"select {kind}, count(*) from {TABLE} where coalesce({kind}, '') <> '' group by 1")):
            out[kind][name] = int(n)
    for name in list(out["dossier"]):
        parts = name.split("/")
        for i in range(1, len(parts)):
            out["dossier"].setdefault("/".join(parts[:i]), 0)
    for folder, n in session.execute(text(
            f"select folder, count(*) from {REPORTS} where coalesce(folder, '') <> '' group by 1")):
        parts = folder.split("/")
        for i in range(1, len(parts) + 1):
            at = "/".join(parts[:i])
            out["dossier"][at] = out["dossier"].get(at, 0) + int(n)
    return {k: [{"name": n, "used": u} for n, u in sorted(v.items(), key=lambda x: x[0].lower())]
            for k, v in out.items() if k in LABEL_KINDS}


def clean_label(kind: str, value) -> str | None:
    return clean_folder(value) if kind == "dossier" else (" ".join(str(value or "").split())[:60] or None)


def add_label(kind: str, name: str) -> None:
    session = _session()
    session.execute(text(f"insert into {LABELS} values (:k, :n) on conflict do nothing"), {"k": kind, "n": name})
    session.commit()


def rename_label(kind: str, name: str, to: str | None) -> int:
    """Give a word another name everywhere it is used, or none. Renaming to a word that exists merges the
    two. A folder takes its sub-folders along; removed, its reports go up one level."""
    session = _session()
    if kind == "dossier":
        base = to if to is not None else "/".join(name.split("/")[:-1])
        args = {"o": name, "n": base, "len": len(name)}
        moved = "nullif(ltrim(cast(:n as text) || substr({c}, :len + 1), '/'), '')"
        here = "({c} = :o or left({c}, :len + 1) = cast(:o as text) || '/')"
        done = session.execute(text(f"update {REPORTS} set folder = {moved.format(c='folder')} "
                                    f"where {here.format(c='folder')}"), args).rowcount
        old = [r[0] for r in session.execute(text(f"select name from {LABELS} where kind = 'dossier' and "
                                                  + here.format(c="name")), args)]
        fresh = [(base + o[len(name):]).lstrip("/") for o in old]
    else:
        done = session.execute(text(f"update {TABLE} set {kind} = :n where {kind} = :o"),
                               {"o": name, "n": to}).rowcount
        old, fresh = [name], [to or ""]
    session.execute(text(f"delete from {LABELS} where kind = :k and name = any(:o)"), {"k": kind, "o": old + [name]})
    for n in {f for f in fresh + [to or ""] if f}:
        session.execute(text(f"insert into {LABELS} values (:k, :n) on conflict do nothing"), {"k": kind, "n": n})
    session.commit()
    return done


def move_reports(slugs: list, folder: str | None, owner: str | None) -> int:
    session = _session()
    done = session.execute(text(f"update {REPORTS} set folder = :f where slug = any(:s)"
                                + ("" if owner is None else " and owner = :o")),
                           {"f": folder, "s": list(slugs), **({} if owner is None else {"o": owner})}).rowcount
    session.commit()
    return done


def put_imported_view(record: dict, username: str) -> None:
    """Store one RDL query. Two reports sharing a query share the row, so columns are added, not replaced,
    and a definition somebody corrected since is left as they corrected it."""
    session = _session()
    known = get_view(record["view_id"], include_disabled=True)
    if known:
        have = {c["name"] for c in known["columns"]}
        extra = [c for c in record["columns"] if c["name"] not in have]
        if extra:
            session.execute(text(f"update {TABLE} set columns_json = :c, updated_at = now() where view_id = :v"),
                            {"c": json.dumps(known["columns"] + extra, ensure_ascii=False), "v": record["view_id"]})
        return
    session.execute(text(f"""
        insert into {TABLE} (view_id, database_id, schema_name, object_name, label, columns_json,
                             definition_sql, audience, domaine, max_rows, created_by)
        values (:view_id, :database_id, 'rdl', :object_name, :label, :columns, :sql, 'team', :domaine, 10000, :who)
        on conflict (view_id) do nothing"""), {
        "view_id": record["view_id"], "database_id": record["database_id"],
        "object_name": record["view_id"].split(".", 1)[1], "label": record["label"][:200],
        "columns": json.dumps(record["columns"], ensure_ascii=False), "sql": record["sql"],
        "domaine": record.get("domaine"), "who": username})


def put_imported_report(slug: str, name: str, who: str, state: dict, folder: str, origin: dict, about: str = "") -> None:
    """File one imported report. Importing it again refreshes its content and keeps its author, title,
    folder, description, tags and sharing: those were decided here, not in the RDL."""
    session = _session()
    views = views_of_state(state)
    session.execute(text(f"""
        insert into {REPORTS} (slug, name, owner, view_id, state_json, updated_by, multi, views_json, folder, origin_json, description)
        values (:slug, :name, :who, :view, :state, :who, true, :views, :folder, :origin, :about)
        on conflict (slug) do update set view_id = excluded.view_id, state_json = excluded.state_json,
            views_json = excluded.views_json, origin_json = excluded.origin_json,
            description = coalesce(nullif({REPORTS}.description, ''), excluded.description),
            updated_by = excluded.updated_by, updated_at = now()"""), {
        "slug": slug, "name": name[:200], "who": who, "view": (views or [""])[0],
        "state": json.dumps(state, ensure_ascii=False), "views": json.dumps(views),
        "folder": folder or None, "about": about or None, "origin": json.dumps(origin, ensure_ascii=False)})
    session.commit()
    note_history(slug, who, "importé", "RDL")


def views_of_state(state: dict) -> list[str]:
    """Every view a report reads, in the order of its tables; then those its parameters take their choices from."""
    from .params import views_of
    if state.get("blocks"):
        found = [b["view"] for b in state["blocks"] if b.get("view")]
        found += [c["lookup"]["view"] for b in state["blocks"] for c in b.get("columns") or []
                  if isinstance(c.get("lookup"), dict) and c["lookup"].get("view")]
        return list(dict.fromkeys(found + views_of(state.get("params"))))
    found = [state["view"]] if state.get("view") else []
    return list(dict.fromkeys(found + [c["lookup"]["view"] for c in state.get("columns") or []
                                       if isinstance(c.get("lookup"), dict) and c["lookup"].get("view")]))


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


def tidy_text(sql: str) -> str:
    """SQL as a file can show it. YAML writes a block of text readably only without tabs and without spaces
    at the ends of lines; with either, it falls back to one long quoted string nobody can edit."""
    lines = str(sql or "").replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).split("\n")
    return "\n".join(re.sub(r"[ \u00a0\u200b\ufeff]+$", "", x).replace("\u00a0", " ").replace("\ufeff", "") for x in lines)


class LiteralText(str):
    """A multi-line SQL body belongs in a block scalar, not in one escaped line."""


_DUMPER = None


def _yaml():
    """PyYAML plus the one dumper every file here is written with, built once.

    Built once and cached, because the representer is registered ON the dumper class: a dumper made
    fresh on each call does not know the `LiteralText` instance a previous call produced, and every
    export with a SQL body in it dies with « cannot represent an object ».

    Aliases are off because a bundle repeats the same column dict in several places. With anchors on,
    PyYAML writes `&id001` / `*id001` and the file stops being something anyone would edit by hand.
    """
    global _DUMPER
    import yaml

    if _DUMPER is None:
        def made(base):
            class Dumper(base):
                def ignore_aliases(self, data):
                    return True

            Dumper.add_representer(
                LiteralText,
                lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", str(v), style="|"),
            )
            return Dumper

        # The C one is ten times faster, and gives up on a readable block as soon as it holds an emoji.
        _DUMPER = made(getattr(yaml, "CSafeDumper", yaml.SafeDumper)), made(yaml.SafeDumper)
    return yaml, _DUMPER, LiteralText


def _dump(doc: dict) -> str:
    yaml, (fast, plain), _ = _yaml()
    emoji = re.search("[\U00010000-\U0010ffff]", json.dumps(doc, ensure_ascii=False, default=str))
    return yaml.dump(doc, Dumper=plain if emoji else fast, allow_unicode=True, sort_keys=False, default_flow_style=False)


def _plain(value):
    """Everything a hand-edited YAML can turn into a Python object, back to something json can hold.

    An unquoted `2026-07-27` in a filter loads as `datetime.date`, and `json.dumps` then dies on the
    state — which is how a file somebody edited in a text editor takes a report down. Dates become the
    ISO text they were written as, and anything else unexpected becomes its own text.
    """
    import datetime as _dt

    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def contract_doc(view: dict, connection: str | None = None) -> dict:
    """The same decision, as a registry YAML. The console offers it so a published view can be committed
    beside the platform's other governed files instead of living only in a table.

    `connection` is the Superset connection's NAME. It is written into the document, not only into the
    comment header, because a contract exported here and imported on another Superset has no use for a
    numeric id: ids differ per instance, names are what a team agrees on. `from_contract` resolves by
    name and falls back to the id only as a hint.
    """
    _, _, LiteralText = _yaml()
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
        doc["definition_sql"] = LiteralText(tidy_text(sql) + "\n")
    if view.get("rules"):
        doc["rows"] = view["rules"]
    if view.get("compose"):
        # A composition has no relation and no SQL of its own: what it IS, is the recipe. Exporting it
        # without this would produce a file that imports as a view reading nothing.
        doc["view"]["relation"] = None
        doc["compose"] = view["compose"]
    return doc


def to_contract(view: dict, connection: str | None = None) -> str:
    """One published view as a registry YAML, with the header comment a reader wants."""
    header = (
        f"# Published view, exported from the Atelier console on "
        f"{time.strftime('%Y-%m-%d')}.\n"
        f"# Source: database #{view['database_id']} · {view['schema_name']}.{view['object_name']}\n"
    )
    return header + _dump(contract_doc(view, connection))


# ── a report as a file ───────────────────────────────────────────────────────────────────────────────
#
# A view contract says what data exists. A BUNDLE says what somebody made of it: the report, with its
# columns, its filters, its wording and its sort, together with every view contract it needs to run —
# a composition's parts included. That is the whole point: the file is self-contained, so an admin on
# another Superset imports it and the report runs, instead of importing a report that points at
# nothing.
#
# What a bundle deliberately does NOT carry: a connection's address or credentials (only its name and
# kind, so a reader knows what to point it at), who owned the report, and who it was shared with.
# Ownership and sharing are decisions of the instance that receives the file, never of the file.

BUNDLE_VERSION = 1


def _doc_column(c: dict) -> dict:
    """One column as a file says it. A calculated one has a formula where the others have a calculation."""
    out = {"name": c.get("name")}
    if c.get("label"):
        out["label"] = c["label"]
    if c.get("formula"):
        out["formula"] = c["formula"]
    elif c.get("lookup"):
        out["lookup"] = c["lookup"]
    else:
        out["agg"] = c.get("agg") or "none"
    for key in ("total", "head", "fill", "ink"):           # `fill` and `ink`: its colour rules
        if c.get(key):
            out[key] = c[key]
    if c.get("dec") is not None:
        out["decimals"] = c["dec"]
    for key, said in _MARKS.items():
        if c.get(key):
            out[said] = True
    return out


#: what a column can be marked with: here → in a file
_MARKS = {"bar": "bars", "pct": "percent", "hidden": "hidden", "zero": "empty_is_zero"}


def _read_column(c: dict) -> dict:
    out = {"name": str(c.get("name")), "agg": "none" if c.get("formula") or c.get("lookup") else str(c.get("agg") or "none")}
    if c.get("label"):
        out["label"] = " ".join(str(c["label"]).split())[:200]
    if c.get("formula"):
        out["formula"] = str(c["formula"])
    elif isinstance(c.get("lookup"), dict):
        out["lookup"] = {k: str(c["lookup"][k]) for k in ("view", "key", "match", "value") if c["lookup"].get(k)}
        if c["lookup"].get("count") is True:
            out["lookup"]["count"] = True
        if isinstance(c["lookup"].get("filters"), list) and c["lookup"]["filters"]:
            out["lookup"]["filters"] = _plain([{k: f.get(k) for k in ("name", "op", "value")} for f in c["lookup"]["filters"]
                                               if isinstance(f, dict) and f.get("name")])
    for key in ("total", "head", "fill", "ink"):
        if c.get(key):
            out[key] = str(c[key])
    if isinstance(c.get("decimals"), int):
        out["dec"] = max(0, min(c["decimals"], 4))
    for key, said in _MARKS.items():
        if c.get(said) is True and (key != "zero" or c.get("formula")):
            out[key] = True
    return out


def _read_pivot(pivot: dict, names) -> dict:
    """The layout of a cross-table, on the columns the table still has."""
    out = {k: [str(n) for n in pivot.get(k) or [] if n in names] for k in ("rows", "cols", "values")}
    on = {k: got for k in ("rows_on", "cols_on") if (got := [str(n) for n in pivot.get(k) or [] if n in names])}       # what tells two alike headings apart
    side = [str(n) for n in pivot.get("side") or [] if n in names]                    # after the crossed part, once per line
    by = [{"name": str(s["name"]), "dir": "desc" if s.get("dir") == "desc" else "asc"}   # the order of the headings
          for s in pivot.get("by") or [] if isinstance(s, dict) and s.get("name") in names]
    stack = {"stack": True, "head": str(pivot.get("head") or "")} if pivot.get("stack") else {}       # one figure per line
    return out | on | ({"side": side} if side else {}) | ({"by": by} if by else {}) | stack


CHARTS = ("line", "area", "column", "bar", "pie", "pyramid", "funnel")


def _read_chart(chart, names) -> dict | None:
    if not isinstance(chart, dict) or chart.get("type") not in CHARTS:
        return None
    lines = [str(n) for n in chart.get("lines") or [] if n in names]                  # drawn as lines over the columns
    axis = [str(n) for n in chart.get("x") or [] if n in names]
    return {"type": chart["type"], "x": axis} | ({"points": True} if chart.get("points") else {}) | ({"stacked": True} if chart.get("stacked") else {}) | ({"lines": lines} if lines else {})

def fit_block(old: dict, state: dict, title: str, view: dict) -> dict:
    """One table of a report, as the builder left it. What the builder does not show is kept: the layout
    of a cross-table takes in the new columns and lets go of the removed ones."""
    kinds = {c["name"]: c for c in view.get("columns") or []}
    columns = []
    for c in state.get("columns") or []:
        c = _read_column(dict(c, decimals=c.get("dec"), **{said: c.get(key) for key, said in _MARKS.items()}))
        c.setdefault("label", (kinds.get(c["name"]) or {}).get("label") or c["name"])
        columns.append(c)
    names, before = [c["name"] for c in columns], {c.get("name") for c in old.get("columns") or []}
    pivot = old.get("pivot") if old.get("view") == state.get("view") else None
    if pivot:
        pivot = _read_pivot(pivot, names)
        for c in columns:
            if c["name"] not in before and not c.get("hidden"):
                figure = c.get("formula") or c["agg"] != "none" or (kinds.get(c["name"]) or {}).get("type") == "number"
                pivot["values" if figure else "rows"].append(c["name"])
        if not pivot["values"] or not (pivot.get("stack") or (pivot["rows"] and pivot["cols"])):
            pivot = None                   # nothing left to cross: the table is shown as lines
    group = state.get("group") if isinstance(state.get("group"), list) else None
    extra = {} if group is None else {"group": [g for g in group if g in names]}
    chart = _read_chart(state.get("chart"), names)
    if chart:
        extra["chart"] = chart
    made = [f"« {c['label']} »" for c in columns if c.get("formula")]
    notes = [n for n in old.get("notes") or [] if not (" calculé" in n and any(m in n for m in made))]
    return {"title": title or old.get("title") or "Tableau", "view": state.get("view"), "columns": columns,
            "filters": _plain([{"name": f.get("name"), "op": f.get("op"), "value": f.get("value")}
                               | ({"over": f["over"]} if f.get("over") else {}) for f in state.get("filters") or [] if f.get("name")]),
            "sort": [{"name": s["name"], "dir": "desc" if s.get("dir") == "desc" else "asc"}
                     for s in state.get("sort") or [] if s.get("name") in names],
            "limit": int(state.get("limit") or 10000), "pivot": pivot, **extra, "notes": notes, "problem": None}


def change_blocks(slug: str, blocks: list, by: str, was: str, said: str) -> str | None:
    """Write the tables of a report, unless it changed since `was`. Answers its new date, or nothing."""
    session, state = _session(), dict((get_report_any(slug) or {}).get("state") or {}, blocks=blocks)
    views = views_of_state(state)
    done = session.execute(text(f"""
        update {REPORTS} set state_json = :st, views_json = :v, view_id = :first, updated_by = :by, updated_at = now()
        where slug = :s and left(cast(updated_at as text), 19) = :was"""), {
        "st": json.dumps(state, ensure_ascii=False), "v": json.dumps(views), "first": (views or [""])[0],
        "by": by, "s": slug, "was": was}).rowcount
    session.commit()
    if not done:
        return None
    file_report(slug, state)
    note_history(slug, by, "modifié", said)
    return get_report_any(slug)["updated_at"]


def _rights_doc(report: dict) -> dict:
    return {} if report.get("access") is None else {"access": report["access"]}


def report_doc(report: dict) -> dict:
    """One saved report as named fields. Not the stored state blob: that is an internal shape, and a
    file somebody is expected to open and edit has to say what each line means."""
    st = report.get("state") or {}
    if "blocks" in st:
        return {"id": report.get("slug"), "name": report.get("name"), "folder": report.get("folder") or None, **_rights_doc(report),
                "description": report.get("description") or None, "tags": report.get("tags") or [],
                **({"parameters": [{k: v for k, v in p.items() if not (k == "label" and v == p["name"])} for p in st["params"]]}
                   if st.get("params") else {}),
                "blocks": [{k: v for k, v in {
                    "title": b.get("title"), "data": b.get("view"), "columns": [_doc_column(c) for c in b.get("columns") or []],
                    "filters": b.get("filters"), "sort": b.get("sort"), "limit": b.get("limit"),
                    "group": b.get("group"), "pivot": b.get("pivot"), "chart": b.get("chart"), "notes": b.get("notes"), "problem": b.get("problem"),
                    "sql": LiteralText(tidy_text(b["sql"])) if b.get("sql") else None}.items() if v or (k == "group" and v == [])}
                    for b in st["blocks"]]}
    sort = st.get("sort")
    sort = sort if isinstance(sort, list) else ([sort] if sort else [])
    return {
        "id": report.get("slug"),
        "name": report.get("name"),
        "folder": report.get("folder") or None,
        **_rights_doc(report),
        "description": report.get("description") or None,
        "tags": report.get("tags") or [],
        "data": report.get("view_id"),
        "columns": [_doc_column(c) for c in (st.get("columns") or []) if c.get("name")],
        "filters": [_plain({"name": f.get("name"), "op": f.get("op"), "value": f.get("value")})
                    for f in (st.get("filters") or []) if f.get("name")],
        "sort": [{"name": o.get("name"), "dir": o.get("dir") or "asc"}
                 for o in sort if isinstance(o, dict) and o.get("name")],
        "limit": st.get("limit") or 1000,
        "totals": st.get("totals") is not False,
        "display": {"density": "tight" if st.get("dens") == "tight" else "normal"},
    }


def read_report_doc(doc, where: str = "") -> dict:
    """The same fields back, as something `save_report` understands.

    No owner, no sharing, no audience: those belong to the instance doing the importing. The roles (`access`)
    are read, because they are decided in the dev kit; the route applies them for an administrator only.
    """
    if not isinstance(doc, dict):
        raise ContractError(f"{where}attendu une section par rapport, pas {type(doc).__name__}.")
    name = " ".join(str(doc.get("name") or "").split())[:200]
    if doc.get("blocks") is not None:
        return {**_read_blocks_doc(doc, name or "Rapport", where), **_folder_of(doc), **_access_of(doc, where)}
    view_id = str(doc.get("data") or doc.get("view") or "").strip()
    if not view_id:
        raise ContractError(f"{where}il manque « data » : le rapport ne dit pas quelles données il lit.")
    for key in ("columns", "filters", "sort", "tags"):
        if doc.get(key) is not None and not isinstance(doc.get(key), list):
            raise ContractError(f"{where}« {key} » doit être une liste.")
    display = doc.get("display") or {}
    if not isinstance(display, dict):
        raise ContractError(f"{where}« display » doit être une section.")
    limit = doc.get("limit")
    limit = int(limit) if isinstance(limit, int) and limit > 0 else 1000
    state = {
        "view": view_id,
        "columns": [_read_column(c) for c in (doc.get("columns") or []) if isinstance(c, dict) and c.get("name")],
        "filters": [_plain({"name": str(f.get("name")), "op": str(f.get("op") or "="),
                            "value": f.get("value")} | ({"over": f["over"]} if f.get("over") else {}))
                    for f in (doc.get("filters") or []) if isinstance(f, dict) and f.get("name")],
        "sort": [{"name": str(o.get("name")), "dir": "desc" if o.get("dir") == "desc" else "asc"}
                 for o in (doc.get("sort") or []) if isinstance(o, dict) and o.get("name")],
        "limit": limit,
        "totals": doc.get("totals") is not False,
        "dens": "tight" if display.get("density") == "tight" else "",
        "name": name or "Rapport",
    }
    return {
        "slug": (str(doc.get("id")).strip() or None) if doc.get("id") else None,
        "name": name or "Rapport",
        "description": (str(doc.get("description")).strip() or None) if doc.get("description") else None,
        "tags": clean_tags(doc.get("tags")),
        "view_id": view_id,
        "state": state,
        **_folder_of(doc),
        **_access_of(doc, where),
    }


def clean_folder(value) -> str | None:
    """« A / B » as the list files it. Empty means no folder."""
    parts = [" ".join(p.split())[:80] for p in str(value or "").replace("\\", "/").split("/")]
    return "/".join(p for p in parts if p and p not in (".", ".."))[:400] or None


def _folder_of(doc: dict) -> dict:
    """A file that does not mention a folder does not move the report."""
    return {"folder": clean_folder(doc["folder"])} if "folder" in doc else {}


def _access_of(doc: dict, where: str = "") -> dict:
    """A file that says nothing of the roles leaves them as they are."""
    return {"access": _roles_said(clean_rights, doc["access"], where)} if doc.get("access") is not None else {}


def _roles_said(read, raw, where: str):
    from .compiler import Refused
    try:
        return read(raw)
    except Refused as exc:
        raise ContractError(f"{where}{exc.message}") from exc


def _read_blocks_doc(doc: dict, name: str, where: str) -> dict:
    """A report of several tables. Each table is read by the rules of a one-table report, so a mistake in
    the third is refused in the same words, with the table named."""
    raw = doc["blocks"]
    if not isinstance(raw, list) or len(raw) > 200:
        raise ContractError(f"{where}« blocks » doit être une liste de 200 tableaux au maximum.")
    blocks = []
    for n, b in enumerate(raw, 1):
        at = f"{where}tableau {n} : "
        if not isinstance(b, dict):
            raise ContractError(f"{at}attendu une section.")
        title = " ".join(str(b.get("title") or f"Tableau {n}").split())[:120]
        if not (b.get("data") or b.get("view")):
            blocks.append({"title": title, "view": None, "columns": [], "notes": [],
                           "problem": str(b.get("problem") or "Ce tableau ne dit pas quelles données il lit."),
                           "sql": str(b.get("sql") or "")})
            continue
        one = read_report_doc({k: v for k, v in b.items() if k != "blocks"}, at)["state"]
        labels = {str(c.get("name")): str(c.get("label") or c.get("name"))
                  for c in (b.get("columns") or []) if isinstance(c, dict)}
        pivot = b.get("pivot")
        if pivot is not None:
            shown = {c["name"] for c in one["columns"]}
            if not isinstance(pivot, dict) or any(
                    not isinstance(pivot.get(k), list) or not set(map(str, pivot[k])) <= shown
                    for k in ("rows", "cols", "values")):
                raise ContractError(f"{at}« pivot » doit citer des colonnes de ce tableau (rows, cols, values).")
        names = {c["name"] for c in one["columns"]}
        extra = {}
        if b.get("group") is not None:
            if not isinstance(b["group"], list) or not set(map(str, b["group"])) <= names:
                raise ContractError(f"{at}« group » doit citer des colonnes de ce tableau.")
            extra["group"] = [str(g) for g in b["group"]]
        if b.get("chart") is not None:
            extra["chart"] = _read_chart(b["chart"], names)
            if not extra["chart"]:
                raise ContractError(f"{at}« chart » attend un type : {', '.join(CHARTS)}.")
        if pivot is not None:
            pivot = _read_pivot(pivot, names)
        blocks.append({"title": title, "view": one["view"], **extra, "limit": one["limit"], "sort": one["sort"],
                       "filters": one["filters"], "pivot": pivot, "problem": None,
                       "notes": [str(x) for x in (b.get("notes") or [])],
                       "columns": [dict(c, label=labels.get(c["name"], c["name"])) for c in one["columns"]]})
    from . import params
    from .compiler import Refused
    try:
        asked = params.read(_plain(doc.get("parameters")), where)
    except Refused as exc:
        raise ContractError(exc.message) from exc
    first = next((b["view"] for b in blocks if b["view"]), "")
    return {"slug": (str(doc.get("id")).strip() or None) if doc.get("id") else None, "name": name,
            "description": (str(doc.get("description")).strip() or None) if doc.get("description") else None,
            "tags": clean_tags(doc.get("tags")), "view_id": first, "state": {"blocks": blocks} | ({"params": asked} if asked else {})}


def to_bundle(reports: list[dict], views: list[dict], connections: dict) -> str:
    """One file holding reports, every view they read, and the names of the connections behind them.

    `connections` maps a database id to `(name, kind)`. Only those two travel: a bundle is meant to be
    committed and mailed around, and an address or a password in it would be a credential leak with a
    YAML extension.
    """
    doc = {
        # 2 only when a report has several tables: a file an older console can read stays readable there.
        # 3 when roles are in it: an older console would drop them in silence, and must refuse the file.
        "bundle": 3 if any(r.get("access") is not None for r in reports) or any(v.get("rules") for v in views)
        else 2 if any((r.get("state") or {}).get("blocks") for r in reports) else BUNDLE_VERSION,
        "exported": time.strftime("%Y-%m-%d"),
        "connections": [{"name": n, "type": k}
                        for n, k in sorted({(n, k) for n, k in connections.values()})],
        "reports": [report_doc(r) for r in reports],
        "views": [contract_doc(v, (connections.get(v["database_id"]) or (None, None))[0])
                  for v in views],
    }
    header = (
        f"# Rapports exportés de l\u2019Atelier le {time.strftime('%Y-%m-%d')}.\n"
        f"# {len(doc['reports'])} rapport(s), {len(doc['views'])} vue(s). Tout ce qu\u2019il faut pour "
        f"les rejouer ailleurs.\n"
        f"# Ce fichier ne contient aucune adresse de base ni aucun mot de passe.\n"
    )
    return header + _dump(doc)


def from_bundle(text_in: str) -> dict:
    """Read a bundle into the view records and report records the route will check and write.

    A plain view contract is still accepted here, so one import button reads both kinds of file.
    """
    import yaml

    try:
        docs = [d for d in yaml.safe_load_all(text_in or "") if d is not None]
    except yaml.YAMLError as exc:
        raise ContractError(f"Ce fichier n\u2019est pas un YAML lisible. {exc}".strip()[:300]) from exc
    return from_docs(docs)


def from_docs(docs: list) -> dict:
    """The same, once the YAML is read."""
    if not docs:
        raise ContractError("Ce fichier est vide.")

    bundles = [d for d in docs if isinstance(d, dict) and "bundle" in d]
    if not bundles:
        # not a bundle: read it as one or more view contracts, so the same button takes both
        return {"views": read_contract_docs(docs), "reports": []}
    if len(bundles) != len(docs):
        raise ContractError("Ce fichier mélange un bundle et des contrats isolés. "
                            "Exportez-le à nouveau depuis la console.")

    views, reports = [], []
    for bundle in bundles:
        version = bundle.get("bundle")
        if version not in (BUNDLE_VERSION, 2, 3):
            raise ContractError(f"Ce fichier est en version {version}, et cette console lit la "
                                f"version {BUNDLE_VERSION}.")
        raw_views = bundle.get("views") or []
        raw_reports = bundle.get("reports") or []
        if not isinstance(raw_views, list) or not isinstance(raw_reports, list):
            raise ContractError("« views » et « reports » doivent être des listes.")
        views.extend(read_contract_docs(raw_views) if raw_views else [])
        for n, doc in enumerate(raw_reports, 1):
            reports.append(read_report_doc(doc, f"Rapport {n} : " if len(raw_reports) > 1 else ""))
    if not views and not reports:
        raise ContractError("Ce fichier ne contient ni vue ni rapport.")
    return {"views": views, "reports": reports}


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
    return read_contract_docs(docs)


def read_contract_docs(docs: list) -> list[dict]:
    """The same reading, from documents already parsed — so a bundle can hand over its `views:` section
    without writing it back out to text first."""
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
            **({"rules": _roles_said(clean_rows, doc["rows"], where)} if doc.get("rows") else {}),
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
    d["state"] = json.loads(d.pop("state_json", None) or "{}")
    d["origin"] = json.loads(d.pop("origin_json", None) or "null")
    d["views"] = json.loads(d.pop("views_json", None) or "null") or ([d["view_id"]] if d.get("view_id") else [])
    d["tags"] = json.loads(d.pop("tags_json", None) or "[]")
    d["access"] = json.loads(d.pop("access_json", None) or "null")
    d["history"] = json.loads(d.pop("history_json", None) or "[]")
    d["updated_by"] = d.get("updated_by") or d.get("owner")
    for key in ("created_at", "updated_at"):
        if d.get(key) is not None:
            d[key] = str(d[key])[:19]
    return d


def clean_tags(value) -> list[str]:
    """Free labels, deduplicated, trimmed and capped. They sort and filter a list; none of them is a
    permission, so nothing here decides who may read anything."""
    out = []
    for t in (value or [])[:20]:
        label = " ".join(str(t).split())[:250]           # as long as Superset allows its own
        if label and label not in out:
            out.append(label)
    return out


def note_history(slug: str, who: str, action: str, detail: str = "") -> None:
    """Append one line to a report's trail. Sharing and renaming are events a reader asks about later,
    and `updated_at` alone cannot answer « who » or « what »."""
    session = _session()
    row = session.execute(text(f"select history_json from {REPORTS} where slug = :s"),
                          {"s": slug}).fetchone()
    if row is None:
        return
    past = json.loads((row._mapping.get("history_json") if hasattr(row, "_mapping") else row[0]) or "[]")
    past.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "who": who,
                 "action": action, "detail": detail or None})
    session.execute(text(f"update {REPORTS} set history_json = :h where slug = :s"),
                    {"h": json.dumps(past[-HISTORY_KEPT:], ensure_ascii=False), "s": slug})
    session.commit()


def last_rdl_sources() -> dict:
    """Which connection each RDL source was tied to, as last imported, so it is chosen once."""
    out: dict = {}
    for (raw,) in _session().execute(text(
            f"select origin_json from {REPORTS} where origin_json is not null order by updated_at")):
        out.update({k: v for k, v in (json.loads(raw).get("sources") or {}).items() if v})
    return out


def report_heads() -> list[dict]:
    """Every report as a line in a list: no state, no trail. With 756 of them, those two are the weight."""
    rows = _session().execute(text(
        f"""select slug, name, owner, view_id, views_json, description, tags_json, updated_by, created_at,
                   updated_at, shared, multi, folder, origin_json, access_json from {REPORTS} order by updated_at desc"""))
    out = []
    for row in rows:
        d = _report_to_dict(row)
        for key in ("state", "history"):
            d.pop(key, None)
        origin = d.pop("origin") or {}
        d["status"], d["problems"] = origin.get("status"), origin.get("problems") or 0
        d["tables"] = origin.get("tables")
        out.append(d)
    return out


def reports_for(owner: str) -> list[dict]:
    rows = _session().execute(
        text(f"select * from {REPORTS} where owner = :o order by updated_at desc"), {"o": owner}
    ).fetchall()
    return [_report_to_dict(r) for r in rows]


def all_reports(single: bool = False) -> list[dict]:
    """Everybody's reports. The route checks the caller may publish before asking for this."""
    rows = _session().execute(text(f"select * from {REPORTS}{' where not multi' if single else ''} order by updated_at desc")).fetchall()
    return [_report_to_dict(r) for r in rows]


def get_report(slug: str, owner: str | None) -> dict | None:
    """One report. `owner=None` means whoever's it is, and is for an administrator only."""
    mine = "" if owner is None else " and owner = :o"
    row = _session().execute(
        text(f"select * from {REPORTS} where slug = :s{mine}"),
        {"s": slug} if owner is None else {"s": slug, "o": owner},
    ).fetchone()
    return _report_to_dict(row) if row else None


def save_report(slug: str | None, name: str, owner: str, view_id: str, state: dict,
                description: str | None = None, tags=None, by: str | None = None) -> dict:
    """Create a report, or replace the one this person owns under that slug.

    The owner is part of the key on purpose: a slug guessed from someone else's URL updates nothing.
    `owner` is therefore WHOSE the report is, not who is saving: an administrator replacing somebody
    else's report passes that person's name here and their own as `by`, so the row keeps its author
    and the trail still says who actually changed it.
    """
    session = _session()
    new_row = not slug
    slug = slug or f"r{int(time.time() * 1000):x}"
    params = {
        "slug": slug, "name": name or "Rapport", "owner": owner, "view_id": view_id,
        "state_json": json.dumps(_plain(state or {}), ensure_ascii=False),
        "description": (description or None),
        "tags_json": json.dumps(clean_tags(tags), ensure_ascii=False),
        "by": by or owner,
        "multi": "blocks" in (state or {}), "views": json.dumps(views_of_state(state or {})),
    }
    session.execute(text(f"""
        insert into {REPORTS} (slug, name, owner, view_id, state_json, description, tags_json,
                               updated_by, created_at, updated_at, multi, views_json)
        values (:slug, :name, :owner, :view_id, :state_json, :description, :tags_json,
                :by, now(), now(), :multi, :views)
        on conflict (slug) do update set
            name = excluded.name, view_id = excluded.view_id, state_json = excluded.state_json,
            description = excluded.description, tags_json = excluded.tags_json,
            updated_by = excluded.updated_by, updated_at = now(),
            multi = excluded.multi, views_json = excluded.views_json
        where {REPORTS}.owner = excluded.owner
    """), params)
    session.commit()
    saved = get_report(slug, owner)
    if saved is None:                    # the slug exists, but it is somebody else's
        raise PermissionError("Ce rapport appartient à quelqu’un d’autre.")
    note_history(slug, params["by"], "créé" if new_row else "modifié", name or None)
    log.info("atelier: %s saved report %s (%s)", params["by"], slug, view_id)
    return get_report(slug, owner) or saved


def file_report(slug: str, state: dict, **where) -> None:
    """What the list shows about a report besides its content: its folder when the caller names one, and
    for several tables how many there are and how many still cannot run. A table repaired by hand stops
    being counted as broken; one imported from SSRS keeps the trace of where it came from."""
    session = _session()
    if "folder" in where:
        session.execute(text(f"update {REPORTS} set folder = :f where slug = :s"),
                        {"f": clean_folder(where["folder"]), "s": slug})
    blocks = (state or {}).get("blocks")
    if blocks is not None:
        from .rdl import status_of

        raw = session.execute(text(f"select origin_json from {REPORTS} where slug = :s"), {"s": slug}).scalar()
        origin = json.loads(raw or "null") or {"from": "fichier"}
        origin.update(tables=len(blocks), problems=sum(1 for b in blocks if b.get("problem")))
        if origin["from"] == "rdl":
            origin["edited"] = True          # an RDL imported again leaves this one alone
            origin["status"] = status_of(blocks, origin.get("notes") or [])
        session.execute(text(f"update {REPORTS} set origin_json = :o where slug = :s"),
                        {"o": json.dumps(origin, ensure_ascii=False), "s": slug})
    session.commit()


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
    # Sharing is not editing. Bumping `updated_at` here made « modifié le » point at the moment
    # somebody flicked the share switch, which is the one question that column is asked.
    done = session.execute(
        text(f"update {REPORTS} set shared = :v where slug = :s{mine}"), args).rowcount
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
    out: dict[str, int] = {}
    for vid, many in _session().execute(text(f"select view_id, views_json from {REPORTS}")):
        for v in set(json.loads(many or "null") or [vid]):
            out[v] = out.get(v, 0) + 1
    return out
