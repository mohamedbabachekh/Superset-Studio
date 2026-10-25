"""SharpSight's own memory of BI projects: runs, versions, the BI engine's ids, lineage.

A STAND-IN for the platform's database. In the target architecture these tables live in SharpSight's
PostgreSQL behind the portal; here they are one SQLite file in the service's volume, with the same content,
so the control plane's knowledge survives a Superset that is wiped, upgraded or replaced.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import types
import typing
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, TypeVar

from pydantic import BaseModel

from .models import ProjectVersion, RunRecord

_log = logging.getLogger(__name__)

# The shape of what this store writes. Every record and project body it saves carries it; one read without it
# was written before it was stamped, and reads as 0. Whoever changes a shape raises it, and says here what a
# record of the older number means.
SCHEMA_VERSION = 1

# What a record's own validator consumes before its fields are checked: kept, so the record is read as it
# meant. `state` and `review_status` are what a version had before the ten gates (models.ProjectVersion).
_READ_ALSO: dict[type, frozenset[str]] = {ProjectVersion: frozenset({"state", "review_status"})}

Record = TypeVar("Record", bound=BaseModel)


def _record_type(annotation: Any) -> tuple[Optional[type[BaseModel]], str]:
    """The record type a field holds, and how: itself ("one"), a list of them ("list"), a mapping of name to
    one ("map") — or (None, "") for a field that holds no record."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, "one"
    origin, arguments = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is list and arguments:
        inner, how = _record_type(arguments[0])
        return (inner, "list") if how == "one" else (None, "")
    if origin is dict and len(arguments) == 2:
        inner, how = _record_type(arguments[1])
        return (inner, "map") if how == "one" else (None, "")
    if origin in (typing.Union, types.UnionType):
        held = [_record_type(a) for a in arguments if a is not type(None)]
        return held[0] if len(held) == 1 else (None, "")
    return None, ""


class ProjectUnreadable(Exception):
    def __init__(self, project_id: str, why: str):
        super().__init__(f"project {project_id} cannot be read: {why}")
        self.project_id, self.why = project_id, why

_SCHEMA = """
create table if not exists projects (project_id text primary key, body text not null, updated_at text not null);
create table if not exists versions (project_id text not null, version text not null, body text not null,
                                     created_at text not null, primary key (project_id, version));
create table if not exists runs (id text primary key, project_id text, body text not null, started_at text not null);
create table if not exists lineage (environment text not null, unique_id text not null, name text not null,
                                    body text not null, primary key (environment, unique_id));
"""


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # the keys a stored record carried and this engine does not know, each named once in the log: the
        # versions are read on every call to /projects, and one warning per key says what there is to say
        self._warned: set[tuple[str, str]] = set()
        # the projects whose body could not be read, and why — /health counts them. One broken record is left
        # out where projects are listed; it must not take the list down with it.
        self.unreadable: dict[str, str] = {}
        with self._connect() as db:
            db.executescript(_SCHEMA)

    # ── reading a stored record ─────────────────────────────────────────────────────────────────────────────
    # A REQUEST is read strictly (main.py): a key nobody defined is refused. A STORED record is not. It was
    # written by this engine, by an older one, or by a branch that was tried and paused; a field this version
    # does not know must not make it unreadable — one such field answered 500 on /projects and took the
    # Studio's lists down with it. The key is dropped and the log names it. The models stay strict for what
    # the engine BUILDS, which is where an unknown key is a mistake.
    def _prune(self, model: type[BaseModel], data: Any, where: str) -> Any:
        if not isinstance(data, dict):
            return data
        known = set(model.model_fields) | _READ_ALSO.get(model, frozenset())
        dropped = sorted(key for key in data if key not in known)
        fresh = [key for key in dropped if (where, key) not in self._warned]
        if fresh:
            self._warned.update((where, key) for key in fresh)
            _log.warning("a stored %s carries %s, which this engine does not know: ignored", where,
                         ", ".join(repr(key) for key in fresh))
        kept: dict[str, Any] = {}
        for key, value in data.items():
            if key in dropped:
                continue
            field = model.model_fields.get(key)
            inner, how = _record_type(field.annotation) if field is not None else (None, "")
            if inner is None:
                kept[key] = value
            elif how == "list" and isinstance(value, list):
                kept[key] = [self._prune(inner, item, f"{where}.{key}") for item in value]
            elif how == "map" and isinstance(value, dict):
                kept[key] = {name: self._prune(inner, item, f"{where}.{key}") for name, item in value.items()}
            else:
                kept[key] = self._prune(inner, value, f"{where}.{key}")
        return kept

    def _read(self, model: type[Record], text: str) -> Record:
        return model.model_validate(self._prune(model, json.loads(text), model.__name__))

    @staticmethod
    def _stamped(record: BaseModel) -> str:
        return record.model_copy(update={"schema_version": SCHEMA_VERSION}).model_dump_json()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    # ── projects ────────────────────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _project_body(project_id: str, text: str) -> dict[str, Any]:
        """A project's body, or ProjectUnreadable. A body is a document many parts of the engine add to, so
        its keys are not pruned here: what makes one unusable is not being a document of that project."""
        try:
            body = json.loads(text)
        except ValueError as exc:
            raise ProjectUnreadable(project_id, f"its body is not JSON ({exc})") from exc
        if not isinstance(body, dict):
            raise ProjectUnreadable(project_id, f"its body is a {type(body).__name__}, not a document")
        if body.get("project_id") != project_id:
            raise ProjectUnreadable(project_id, f"its body names project {body.get('project_id')!r}")
        body.setdefault("schema_version", 0)
        return body

    def get_project(self, project_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            row = db.execute("select body from projects where project_id = ?", (project_id,)).fetchone()
        return self._project_body(project_id, row["body"]) if row else None

    def save_project(self, project_id: str, body: dict[str, Any], updated_at: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("insert into projects values (?, ?, ?) on conflict(project_id) do update set "
                       "body = excluded.body, updated_at = excluded.updated_at",
                       (project_id, json.dumps({**body, "schema_version": SCHEMA_VERSION}, ensure_ascii=False),
                        updated_at))
        self.unreadable.pop(project_id, None)

    def delete_project(self, project_id: str) -> None:
        """The project and its versions. Its runs stay: what was attempted is history, not state."""
        with self._lock, self._connect() as db:
            db.execute("delete from versions where project_id = ?", (project_id,))
            db.execute("delete from projects where project_id = ?", (project_id,))
        self.unreadable.pop(project_id, None)

    def list_projects(self) -> list[dict[str, Any]]:
        """Every project whose body can be read. One that cannot is left out, logged, and kept in
        `unreadable` for /health to count — rather than failing the whole list."""
        with self._connect() as db:
            rows = db.execute("select project_id, body from projects order by updated_at desc").fetchall()
        found = []
        for row in rows:
            try:
                found.append(self._project_body(row["project_id"], row["body"]))
            except ProjectUnreadable as exc:
                self.mark_unreadable(row["project_id"], exc.why)
        return found

    def mark_unreadable(self, project_id: str, why: str) -> None:
        """Note a project that could not be read, logged once for each reason it gives."""
        if self.unreadable.get(project_id) != why:
            _log.warning("project %s is left out: %s", project_id, why)
        self.unreadable[project_id] = why

    # ── versions ────────────────────────────────────────────────────────────────────────────────────────────
    def save_version(self, version: ProjectVersion) -> None:
        with self._lock, self._connect() as db:
            db.execute("insert into versions values (?, ?, ?, ?) on conflict(project_id, version) do update set "
                       "body = excluded.body",
                       (version.project_id, version.version, self._stamped(version), version.created_at))

    def get_version(self, project_id: str, version: str) -> Optional[ProjectVersion]:
        with self._connect() as db:
            row = db.execute("select body from versions where project_id = ? and version = ?",
                             (project_id, version)).fetchone()
        return self._read(ProjectVersion, row["body"]) if row else None

    def list_versions(self, project_id: str) -> list[ProjectVersion]:
        with self._connect() as db:
            rows = db.execute("select body from versions where project_id = ?", (project_id,)).fetchall()
        versions = [self._read(ProjectVersion, r["body"]) for r in rows]
        return sorted(versions, key=lambda v: version_key(v.version))

    def latest_version(self, project_id: str) -> Optional[ProjectVersion]:
        versions = self.list_versions(project_id)
        return versions[-1] if versions else None

    # ── runs ────────────────────────────────────────────────────────────────────────────────────────────────
    def save_run(self, run: RunRecord) -> None:
        with self._lock, self._connect() as db:
            db.execute("insert into runs values (?, ?, ?, ?) on conflict(id) do update set "
                       "body = excluded.body, project_id = excluded.project_id",
                       (run.id, run.project_id, self._stamped(run), run.started_at))

    def get_run(self, run_id: str) -> Optional[RunRecord]:
        with self._connect() as db:
            row = db.execute("select body from runs where id = ?", (run_id,)).fetchone()
        return self._read(RunRecord, row["body"]) if row else None

    def list_runs(self, project_id: Optional[str] = None, limit: int = 20) -> list[RunRecord]:
        with self._connect() as db:
            if project_id:
                rows = db.execute("select body from runs where project_id = ? order by started_at desc limit ?",
                                  (project_id, limit)).fetchall()
            else:
                rows = db.execute("select body from runs order by started_at desc limit ?", (limit,)).fetchall()
        return [self._read(RunRecord, r["body"]) for r in rows]

    # ── lineage ─────────────────────────────────────────────────────────────────────────────────────────────
    def save_lineage(self, nodes: list[dict[str, Any]]) -> None:
        with self._lock, self._connect() as db:
            for node in nodes:
                db.execute("insert into lineage values (?, ?, ?, ?) on conflict(environment, unique_id) do update "
                           "set body = excluded.body, name = excluded.name",
                           (node["environment"], node["unique_id"], node["name"],
                            json.dumps(node, ensure_ascii=False)))

    def list_lineage(self) -> list[dict[str, Any]]:
        """Every table node the engine was told of, with what each is built from. Nothing adds to it since
        the table builder left the kit; the lineage route still reads it, and shows a dataset's own record."""
        with self._connect() as db:
            rows = db.execute("select body from lineage order by environment desc, name").fetchall()
        return [json.loads(r["body"]) for r in rows]

    def lineage_for(self, model_name: str) -> Optional[dict[str, Any]]:
        """A model's own record: the production build's when it knows the model, the workspace's otherwise."""
        with self._connect() as db:
            rows = db.execute("select body from lineage where name = ? order by environment desc",
                              (model_name,)).fetchall()
        return json.loads(rows[0]["body"]) if rows else None

    def lineage_by_id(self, unique_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("select body from lineage where unique_id = ? order by environment desc",
                              (unique_id,)).fetchall()
        return json.loads(rows[0]["body"]) if rows else None
