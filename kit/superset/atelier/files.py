"""REPORTS AS A FOLDER OF FILES, one YAML per report and one per view, to be edited like code.

The single-file bundle is made to be mailed: it holds everything, so nobody edits it for long. This is the
other shape, the one Superset uses for its own dashboards and charts: a folder you open in an editor, change
one file of, and send back. Both carry the same fields and go through the same import.

Nothing in a file changes with the day it was written: two exports of an unchanged report are the same text,
which is what lets a tool say « somebody changed this since you took it ».
"""
from __future__ import annotations

import io
import re
import zipfile

from . import store

#: What one import may weigh once unpacked. A zip can claim to be small and unpack to anything.
MAX_FILES, MAX_BYTES = 6000, 40 * 1024 * 1024


def _safe(name: str, longest: int = 80) -> str:
    """A name Windows accepts as a file: no reserved character, no trailing dot or space."""
    out = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", str(name or ""))
    out = " ".join(out.split())[:longest].strip(" .")
    return out if out and not re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)", out) else f"_{out}"


def report_paths(heads: list[dict]) -> dict[str, str]:
    """Where each report goes. Two reports of the same name in the same folder keep their id in the name.
    Decided over every report the caller may see, so taking one or taking all gives the same path."""
    wanted: dict[str, list] = {}
    for r in heads:
        folder = "/".join(_safe(p) for p in (r.get("folder") or "").split("/") if p.strip())
        base = "rapports/" + (folder + "/" if folder else "") + _safe(r["name"])
        wanted.setdefault(base.lower(), []).append((base, r["slug"]))
    return {slug: f"{base}{f' ({slug[-8:]})' if len(same) > 1 else ''}.yaml"
            for same in wanted.values() for base, slug in same}


def view_path(view: dict) -> str:
    vid = view["view_id"]
    if vid.startswith("rdl.q_"):
        return f"vues/rdl/{_safe(view.get('label') or 'requete', 90)}-{vid[6:14]}.yaml"
    return f"vues/{_safe(vid, 120)}.yaml"


def report_file(report: dict, paths: dict[str, str]) -> str:
    """`paths` says which file holds each view, so the SQL behind a table is one click away."""
    page = "lire/" if report.get("multi") else "?rapport="
    head = [f"# Rapport : /sharpsight/atelier/{page}{report['slug']}"]
    head += [f"# Données {v} : {paths[v]}" for v in report.get("views") or [] if v in paths]
    return "\n".join(head) + "\n" + store._dump({"rapport": 1, **store.report_doc(report)})


def view_file(view: dict, connection: str | None) -> str:
    doc = store.contract_doc(view, connection)
    doc["view"].pop("rows", None)                  # a measurement of this instance, not something to edit
    return "# Vue : les données d’un ou plusieurs rapports. Le SQL est dans definition_sql.\n" + store._dump(doc)


def to_zip(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(files):
            z.writestr(path, files[path].encode("utf-8"))
    return out.getvalue()


def from_zip(data: bytes) -> dict[str, str]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        found = [i for i in z.infolist() if not i.is_dir() and re.search(r"(?i)\.ya?ml$", i.filename)
                 and "__MACOSX" not in i.filename]
        if len(found) > MAX_FILES or sum(i.file_size for i in found) > MAX_BYTES:
            raise store.ContractError("Cette archive est trop grosse (6 000 fichiers et 40 Mo au maximum).")
        return {i.filename: z.read(i).decode("utf-8-sig") for i in found}
    except (zipfile.BadZipFile, UnicodeDecodeError, RuntimeError, NotImplementedError) as exc:
        raise store.ContractError("Cette archive n’est pas un zip lisible.") from exc


def read(files: dict[str, str]) -> dict:
    """Every report and view the files hold, each remembering its file. A file that cannot be read stops
    the import with its name: half a folder imported in silence is worse than none."""
    import yaml

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    out = {"views": [], "reports": []}
    for path, body in files.items():
        where = f"{path} : " if path else ""
        try:
            docs = [d for d in yaml.load_all(body or "", Loader=loader) if d is not None]
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            at = f"ligne {mark.line + 1}, " if mark else ""
            raise store.ContractError(f"{where}{at}YAML illisible ({getattr(exc, 'problem', None) or 'syntaxe'}).") from exc
        try:
            if docs and all(isinstance(d, dict) and "rapport" in d for d in docs):
                got = {"views": [], "reports": [store.read_report_doc(d) for d in docs]}
            else:
                got = store.from_docs(docs)
        except store.ContractError as exc:
            raise store.ContractError(f"{where}{exc}") from exc
        for kind in out:
            out[kind] += [dict(rec, file=path) for rec in got[kind]]
    if not out["views"] and not out["reports"]:
        raise store.ContractError("Aucun rapport ni aucune vue dans ce fichier.")
    return out


def same_view(rec: dict, known: dict, connection: str | None) -> bool:
    """Whether a file says what is already stored. Compared as the importer reads it, not as text, so
    comments, quoting and key order do not count as changes."""
    def core(r: dict) -> dict:
        r = {k: v for k, v in r.items() if k not in ("file", "database_id" if r.get("connection") else "connection")}
        r["columns"] = [{k: v for k, v in c.items() if v not in (None, "", [], False)} for c in r["columns"]]
        r["definition_sql"] = store.tidy_text(r.get("definition_sql")).strip()
        return r
    now = store.read_contract_docs([store.contract_doc(known, connection)])[0]
    if "rules" not in rec:
        now.pop("rules", None)
    return core(rec) == core(now)


def same_report(rec: dict, known: dict) -> bool:
    now = store.read_report_doc(store.report_doc(known))
    for key in ("folder", "access"):               # not in the file: left as it is, so not a change
        if key not in rec:
            now.pop(key, None)
    return {k: v for k, v in rec.items() if k != "file"} == now
