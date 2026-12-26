"""ONE REPORT, SEVERAL SOURCES.

A client's question rarely respects the boundary between two servers: availability lives on Oracle,
quality of experience on CEM, the reference list of sites on SQL Server. Today the Atelier compiles one
statement and sends it to one connection, so such a question cannot be asked at all.

WHAT WAS NOT CHOSEN, AND WHY.

* **Database links / FDW** (Oracle `database link`, SQL Server linked server, Postgres `postgres_fdw`).
  The join would be free and the planner would do the work. It also means a DBA creating objects and
  storing credentials on a production source that is not ours to change, and on .119 we have read-only
  accounts. Out of reach, not out of merit.
* **Copying both sides into this kit's Postgres** and joining there. Fast afterwards, and wrong here:
  the standing rule on .119 is that the Atelier caches, never copies, and a copy brings staleness,
  storage and a refresh job nobody asked for.
* **A query engine over the two results** (DuckDB and the like). It would let an analyst write arbitrary
  SQL across the sources, which is genuinely more powerful. It is also a second execution engine inside
  Superset's worker, with its own file access and its own parser, for a gain that the shape below mostly
  covers. If it is ever wanted, the capping and refusal rules written here are exactly what make it safe,
  so this is a step towards it rather than away from it.

WHAT THIS DOES.

A *composed view* names two or three published views and the key columns they share. At run time each
part is asked **its own database** for an already-grouped result at the shared grain — not raw rows — and
the parts are joined here, in the worker, by hash on the key.

That ordering is the whole trick. A paginated report's grain is small (region × day, site × month), so
each side returns thousands of rows rather than millions, the join is linear and finishes in
milliseconds, and the two source queries run side by side so the wall time is the slower one rather than
the sum. Each database still does its own aggregation, which is what it is good at.

WHAT IT REFUSES TO DO. If any part comes back at its cap, the answer is refused rather than returned.
A truncated side does not make a smaller join, it makes a WRONG one: rows that exist go missing, and the
totals computed over what is left are quietly false. There is no honest way to show that, so it is not
shown.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from .compiler import Refused

log = logging.getLogger("sharpsight.atelier")

MAX_PARTS = 3
PART_CAP = 50_000          # per part, before the join; a part that reaches it refuses the whole answer
JOIN_CAP = 100_000         # rows the join itself may produce

KINDS = {
    "enrich": "Compléter",     # the first part decides which rows exist; the others add columns
    "compare": "Comparer",     # only keys present in every part
    "union": "Empiler",        # the same shape from several sources, stacked
}


# ── the recipe ───────────────────────────────────────────────────────────────────────────────────────

def is_composed(view: dict | None) -> bool:
    return bool(view and view.get("compose"))


def check_recipe(recipe: dict, member: dict) -> dict:
    """Validate what an analyst asked for, against the views they actually hold.

    `member` maps view_id -> the published view. The caller has already filtered it to views this person
    may see, so a part naming anything else is reported as unknown rather than refused for a reason that
    tells them it exists.
    """
    if not isinstance(recipe, dict):
        raise Refused("Recette illisible.")
    kind = (recipe.get("kind") or "enrich").strip()
    if kind not in KINDS:
        raise Refused(f"« {kind} » n’est pas une façon de combiner (attendu : {', '.join(KINDS)}).")
    parts = recipe.get("parts") or []
    if not isinstance(parts, list) or not 2 <= len(parts) <= MAX_PARTS:
        raise Refused(f"Une vue composée combine de 2 à {MAX_PARTS} vues publiées.")

    seen_prefix, out = set(), []
    for n, part in enumerate(parts, 1):
        if not isinstance(part, dict):
            raise Refused(f"Partie {n} : attendu une section.")
        vid = str(part.get("view") or "").strip()
        src = member.get(vid)
        if not src:
            raise Refused(f"Partie {n} : « {vid or '(vide)'} » n’est pas une vue publiée que vous pouvez lire.")
        if is_composed(src):
            raise Refused(f"Partie {n} : « {src.get('label') or vid} » est déjà une vue composée. "
                          "Une composition ne se compose pas — reprenez ses sources.")
        prefix = str(part.get("prefix") or "").strip() or f"s{n}"
        if not prefix.replace("_", "").isalnum() or len(prefix) > 16:
            raise Refused(f"Partie {n} : le préfixe « {prefix} » doit être court, en lettres, chiffres et « _ ».")
        if prefix in seen_prefix:
            raise Refused(f"Le préfixe « {prefix} » est utilisé deux fois.")
        seen_prefix.add(prefix)

        keys = [str(k).strip() for k in (part.get("key") or []) if str(k).strip()]
        published = {c["name"] for c in src.get("columns", []) if not c.get("hidden")}
        for k in keys:
            if k not in published:
                raise Refused(f"Partie {n} : la colonne de liaison « {k} » n’est pas publiée dans "
                              f"« {src.get('label') or vid} ».")
        out.append({"view": vid, "prefix": prefix, "key": keys})

    if kind == "union":
        for p in out:
            p["key"] = []
    else:
        width = len(out[0]["key"])
        if not width:
            raise Refused("Choisissez au moins une colonne de liaison.")
        for p in out[1:]:
            if len(p["key"]) != width:
                raise Refused("Chaque partie doit lier le même nombre de colonnes, dans le même ordre.")
    return {"kind": kind, "parts": out}


def catalogue(recipe: dict, member: dict) -> list[dict]:
    """The columns a composed view publishes.

    The key columns appear once, under the FIRST part's names: they are the same value on both sides, and
    showing `cem__region` beside `ora__region` would be two columns of one fact. Everything else is
    prefixed, because `score` from two sources is two different numbers and a report that cannot tell
    them apart is worse than one that will not show them.
    """
    cols, first = [], recipe["parts"][0]
    if recipe["kind"] != "union":
        base = member[first["view"]]
        by_name = {c["name"]: c for c in base.get("columns", [])}
        for k in first["key"]:
            c = dict(by_name[k])
            c["part"] = first["prefix"]
            c["is_key"] = True
            c["aggs"] = []            # a key is what rows are grouped BY, never a measure
            cols.append(c)

    for part in recipe["parts"]:
        src = member[part["view"]]
        label = src.get("label") or part["view"]
        for c in src.get("columns", []):
            if c.get("hidden") or c["name"] in part["key"]:
                continue
            out = dict(c)
            out["name"] = f'{part["prefix"]}__{c["name"]}'
            out["source_name"] = c["name"]
            out["part"] = part["prefix"]
            out["is_key"] = False
            out["label"] = f'{c.get("label") or c["name"]} ({label})'
            cols.append(out)
    return cols


def owner_of(view: dict, member: dict, column: str) -> tuple[dict, str]:
    """Which published view actually holds a composed column, and what it is called there.

    The filter picker needs real values, and a composition has no connection to ask. A key is answered by
    the first part, since the key is the same value on every side.
    """
    recipe = view["compose"]
    first = recipe["parts"][0]
    if recipe["kind"] != "union" and column in first["key"]:
        return member[first["view"]], column
    prefix = _part_of(column, recipe)
    if not prefix:
        raise Refused(f"La colonne « {column} » n’appartient à aucune des vues combinées.")
    part = next(p for p in recipe["parts"] if p["prefix"] == prefix)
    return member[part["view"]], column.split("__", 1)[1]


def _part_of(name: str, recipe: dict) -> str | None:
    head = name.split("__", 1)[0]
    return head if any(p["prefix"] == head for p in recipe["parts"]) else None


# ── running it ───────────────────────────────────────────────────────────────────────────────────────

def _share_out(recipe: dict, member: dict, columns: list, filters: list) -> dict:
    """Decide what each part is asked for.

    A filter belongs to the part that owns its column and is sent THERE, into that part's `where`. Applied
    after the join instead, it would be applied to rows that survived the cap — and the cap would have
    been spent on rows the filter was going to drop anyway.
    """
    plan = {p["prefix"]: {"part": p, "columns": [], "filters": [], "asked": []} for p in recipe["parts"]}
    keys = {p["prefix"]: p["key"] for p in recipe["parts"]}
    first = recipe["parts"][0]["prefix"]

    # every part is always asked for its own keys, whether or not the report shows them
    for prefix, part_keys in keys.items():
        for k in part_keys:
            plan[prefix]["columns"].append({"name": k})

    for item in columns:
        name = item.get("name") or ""
        if recipe["kind"] != "union" and name in keys[first]:
            plan[first]["asked"].append({"out": name, "prefix": first, "src": name, "agg": "none"})
            continue
        prefix = _part_of(name, recipe)
        if not prefix:
            raise Refused(f"La colonne « {name} » n’appartient à aucune des vues combinées.")
        src = name.split("__", 1)[1]
        agg = item.get("agg") or "none"
        plan[prefix]["columns"].append({"name": src, "agg": agg})
        plan[prefix]["asked"].append({"out": name, "prefix": prefix, "src": src, "agg": agg})

    for f in filters:
        name = f.get("name") or ""        # the compiler's own key for a filter's column
        if recipe["kind"] != "union" and name in keys[first]:
            pos = keys[first].index(name)
            for prefix, part_keys in keys.items():
                # a filter on the join key is true of every side, so every side gets it: it shrinks
                # each result before the join rather than after it
                g = dict(f)
                g["name"] = part_keys[pos]
                plan[prefix]["filters"].append(g)
            continue
        prefix = _part_of(name, recipe)
        if not prefix:
            raise Refused(f"Le filtre porte sur « {name} », qui n’appartient à aucune des vues combinées.")
        g = dict(f)
        g["name"] = name.split("__", 1)[1]
        plan[prefix]["filters"].append(g)
    return plan


def _dedupe(cols: list) -> list:
    out, seen = [], set()
    for c in cols:
        token = (c["name"], c.get("agg") or "none")
        if token in seen:
            continue
        seen.add(token)
        out.append(c)
    return out


def run(view: dict, member: dict, columns: list, filters: list, sort, limit: int, fetch_part) -> dict:
    """Ask each part its own database, then join here.

    `fetch_part(src_view, columns, filters, cap)` runs ONE part and answers
    `{names, rows, ms, cut}`. The caller supplies it because the parts are fetched on worker threads and
    whatever those threads need — Flask's application context, here — is the route's business, not this
    module's. It also lets a test drive the join with no database at all.
    """
    recipe = view["compose"]
    plan = _share_out(recipe, member, columns, filters)
    cap = max(1, min(int(limit or view["max_rows"]), int(view["max_rows"])))

    def fetch(prefix: str):
        job = plan[prefix]
        src = member[job["part"]["view"]]
        part_cap = min(PART_CAP, int(src.get("max_rows") or PART_CAP))
        got = fetch_part(src, _dedupe(job["columns"]), job["filters"], part_cap)
        return {"prefix": prefix, "label": src.get("label") or job["part"]["view"], **got}

    with ThreadPoolExecutor(max_workers=MAX_PARTS) as pool:
        results = list(pool.map(fetch, list(plan)))
    got = {r["prefix"]: r for r in results}

    for r in results:
        if r["cut"]:
            raise Refused(
                f"« {r['label'] } » renvoie plus de {PART_CAP:,} lignes avant la combinaison. "
                "Le résultat serait faux, pas seulement incomplet : filtrez davantage, ou "
                "regroupez cette vue plus haut.".replace(",", " "))

    rows, truncated = (_stack if recipe["kind"] == "union" else _join)(recipe, plan, got, cap)
    names = [item["out"] for item in sum((plan[p]["asked"] for p in plan), [])]
    # keep the caller's column order, not the order the parts were asked in
    order = [c.get("name") for c in columns]
    index = {n: i for i, n in enumerate(names)}
    names = [n for n in order if n in index]
    rows = [[r[index[n]] for n in names] for r in rows]
    return {
        "names": names,
        "rows": rows,
        "truncated": truncated,
        "ms": max((r["ms"] for r in results), default=0),
        "parts": [{"label": r["label"], "rows": len(r["rows"]), "ms": r["ms"]} for r in results],
    }


def _as_map(result: dict, plan_entry: dict, key_names: list) -> tuple[dict, list]:
    """One part's rows, indexed by its key tuple, plus the order its asked-for columns come back in."""
    pos = {n: i for i, n in enumerate(result["names"])}
    key_at = [pos[k] for k in key_names]
    out = {}
    for row in result["rows"]:
        out.setdefault(tuple(row[i] for i in key_at), row)
    return out, pos


def _join(recipe: dict, plan: dict, got: dict, cap: int) -> tuple[list, bool]:
    parts = recipe["parts"]
    first = parts[0]
    base = got[first["prefix"]]
    base_pos = {n: i for i, n in enumerate(base["names"])}
    base_key_at = [base_pos[k] for k in first["key"]]

    others = []
    for part in parts[1:]:
        res = got[part["prefix"]]
        mapped, pos = _as_map(res, plan[part["prefix"]], part["key"])
        others.append((part, mapped, pos))

    # A FILTER MEANS « SHOW ME THESE ROWS », ALSO WHEN IT NAMES THE OTHER SIDE.
    #
    # « Compléter » is a left join: the first part decides which rows exist. Filter a column of the
    # SECOND part and plain SQL keeps every row and blanks the columns that did not match — the trap
    # every analyst meets once, where `where cem.score > 9` returns as many lines as no filter at all.
    # Nobody asking that question wants the non-matching rows back with empty cells, so a part that
    # carries a filter must match: for that part, and only while it is filtered, the join is inner.
    inner_always = recipe["kind"] == "compare"
    required = {p["prefix"] for p in parts if plan[p["prefix"]]["filters"]}
    asked = sum((plan[p["prefix"]]["asked"] for p in parts), [])
    rows, truncated = [], False
    for row in base["rows"]:
        key = tuple(row[i] for i in base_key_at)
        picked = []
        miss = False
        for part, mapped, _pos in others:
            hit = mapped.get(key)
            if hit is None and (inner_always or part["prefix"] in required):
                miss = True
                break
            picked.append(hit)
        if miss:
            continue
        line = []
        for item in asked:
            if item["prefix"] == first["prefix"]:
                line.append(row[base_pos[item["src"]]])
                continue
            n = [p["prefix"] for p in parts[1:]].index(item["prefix"])
            hit, pos = picked[n], others[n][2]
            line.append(None if hit is None else hit[pos[item["src"]]])
        rows.append(line)
        if len(rows) >= cap:
            truncated = True
            break
    return rows, truncated


def _stack(recipe: dict, plan: dict, got: dict, cap: int) -> tuple[list, bool]:
    """« Empiler » : the same question asked of several sources, one under the other. Each part fills its
    own columns and leaves the others empty, so a reader can always see which source a line came from."""
    asked = sum((plan[p["prefix"]]["asked"] for p in recipe["parts"]), [])
    rows, truncated = [], False
    for part in recipe["parts"]:
        res = got[part["prefix"]]
        pos = {n: i for i, n in enumerate(res["names"])}
        for row in res["rows"]:
            rows.append([row[pos[i["src"]]] if i["prefix"] == part["prefix"] else None for i in asked])
            if len(rows) >= cap:
                truncated = True
                return rows, truncated
    return rows, truncated


def _number(value):
    """A database answers a sum as Decimal, a date as datetime and a boolean as bool. Only the first is a
    number to total; `isinstance(v, (int, float))` says yes to True and no to Decimal, which is exactly
    backwards, and the first version of this returned null totals on every composed report because of it."""
    import datetime as _dt
    import decimal as _dec

    if isinstance(value, bool) or isinstance(value, (_dt.date, _dt.time, _dt.timedelta)):
        return None
    if isinstance(value, _dec.Decimal):
        return float(value)
    return value if isinstance(value, (int, float)) else None


def totals(view: dict, names: list, rows: list, columns: list) -> list:
    """Totals over the joined rows.

    Everywhere else the Atelier asks the database for its totals, because a total added up in the browser
    totals the page and calls it the whole. Here no single database can see the whole, so the sum is done
    on the joined rows — which is honest only because a part that hit its cap has already refused the
    answer, and a join that hit its own cap says so. An average is averaged, never summed.
    """
    index = {n: i for i, n in enumerate(names)}
    out = []
    for c in columns:
        name, agg = c.get("name"), (c.get("agg") or "none")
        if agg == "none" or name not in index:
            out.append(None)
            continue
        seen = [r[index[name]] for r in rows if r[index[name]] is not None]
        numbers = [_number(v) for v in seen]
        numbers = [v for v in numbers if v is not None]
        if agg in ("count", "count_distinct"):
            out.append(len({*seen}) if agg == "count_distinct" else len(seen))
        elif not numbers:
            out.append(None)
        elif agg == "sum":
            out.append(sum(numbers))
        elif agg == "avg":
            out.append(sum(numbers) / len(numbers))
        elif agg == "min":
            out.append(min(numbers))
        elif agg == "max":
            out.append(max(numbers))
        else:
            out.append(None)
    return out
