"""Turning a client's choices into one bounded statement.

WHAT MAKES THIS SAFE IS NOT ESCAPING. Nothing the browser sends ever becomes SQL text:

  * a column name must match, by equality, a column of the published view's own configuration. An unknown
    name is refused; it is never escaped and passed on.
  * an aggregate must appear in that column's own `aggs` list. `sum` over a MOS score is refused because
    the configuration does not offer it, not because somebody remembered to check.
  * every filter VALUE travels as a bound parameter. Identifiers come from the configuration, values from
    the driver. A list of values travels as an EXPANDING parameter, which SQLAlchemy renders as one bound
    placeholder per element — never as a string we joined ourselves.
  * the row cap is min(asked, the view's cap, the platform ceiling) and lands in the SQL, not in Python.

The statement is therefore assembled from a closed vocabulary, and there is no path by which a client
string becomes part of the query text.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache

log = logging.getLogger("sharpsight.atelier")

AGGREGATES = {"sum", "avg", "min", "max", "count", "count_distinct"}

#: operator → (SQL, how many values it needs)
OPERATORS: dict[str, tuple[str, int]] = {
    "=": ("=", 1),
    "!=": ("<>", 1),
    ">": (">", 1),
    ">=": (">=", 1),
    "<": ("<", 1),
    "<=": ("<=", 1),
    "~": ("like", 1),            # contains — the value is wrapped in % here, not by the client
    "^": ("like", 1),            # starts with
    "in": ("in", -1),            # a list, expanded by the driver
    "nin": ("not in", -1),
    "between": ("between", 2),
    "null": ("is null", 0),
    "notnull": ("is not null", 0),
}

HARD_MAX_ROWS = 10000      # policies.yaml: sql.max_rows; wins over anything a view asks for
IMPORTED_MAX_ROWS = 50000      # a table carried over from SSRS, which had no limit: a cross-table reads many lines
IMPORTED_MAX_CELLS = 1000000   # … as long as they fit in memory: a very wide table reads fewer lines
HARD_TIMEOUT_MS = 30000
MAX_IN_VALUES = 200        # a filter, not a smuggled table
MAX_COLUMNS = 25
IMPORTED_MAX_COLUMNS = 250     # a table carried over from SSRS is as wide as its author made it
MAX_SQL = 20000
IMPORTED_MAX_SQL = 100000      # the longest query among the 756 reports is 77 533 characters


def is_imported(view) -> bool:
    """A view that carries one RDL's query. The name says it, so it survives an export and an import;
    it is kept out of the catalogue, and it runs as the report ran it (see `compile_query`)."""
    return str((view or {}).get("view_id") or "").startswith("rdl.q_")


def most_rows(view, limit=None, width: int = 1) -> int:
    """How many lines a table of `width` columns may read. On an imported table 10 000, which is what the import
    writes, means « everything »; a lower figure, on the table or on the view, was chosen and stands."""
    own = int((view or {}).get("max_rows") or HARD_MAX_ROWS)
    most = min(own, HARD_MAX_ROWS)
    if is_imported(view) and own >= HARD_MAX_ROWS:
        most = max(HARD_MAX_ROWS, min(IMPORTED_MAX_ROWS, IMPORTED_MAX_CELLS // max(1, width)))
    asked = int(limit or most)
    return max(1, most if asked >= HARD_MAX_ROWS else min(asked, most))


def said_rows(n: int) -> str:
    return f"{n:,}".replace(",", "\u202f")


class Refused(Exception):
    """Cannot be compiled. Carries a message the client can act on, in French."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Compiled:
    """One statement, ready to run, with everything the caller needs to describe it afterwards.

    `expanding` names the parameters that hold a list. They cannot be bound like the others: SQLAlchemy
    has to know in advance, or psycopg2 renders a Python list as an ARRAY literal and `col in :p` becomes
    a type error. `statement()` applies that, so no caller has to remember.
    """

    sql: str
    params: dict
    grouped: bool
    cap: int
    expanding: list = field(default_factory=list)
    measures: list = field(default_factory=list)      # (index, name, agg) of every aggregated column
    dimensions: list = field(default_factory=list)    # (index, name) of every grouping column

    def statement(self):
        from sqlalchemy import bindparam, text

        stmt = text(self.sql)
        if self.expanding:
            stmt = stmt.bindparams(*[bindparam(k, expanding=True) for k in self.expanding])
        return stmt


def _answered(view: dict, done: Compiled) -> Compiled:
    """The answers of the reader, bound beside the values of the filters (see params.py)."""
    if view.get("binds"):
        done.sql = re.sub(r"\bATLR(\d+)V\b", r":atlr\1v", done.sql)
        done.params = done.params | view["binds"]
    return done


def _catalog(view: dict) -> dict:
    return {c["name"]: c for c in view.get("columns", []) if not c.get("hidden")}


def _row_limit(backend: str, cap: int) -> tuple[str, str]:
    """THE ROW CAP IS NOT `LIMIT` EVERYWHERE. This kit connects to SQL Server and Oracle as well as
    Postgres, and `limit N` is a syntax error on both. The cap is an integer we computed, never a client
    value, so placing it in the text is safe — but it has to be the right text."""
    if backend in ("mssql", "sybase"):
        return f"top ({cap}) ", ""
    if backend == "oracle":
        return "", f"\nfetch first {cap} rows only"
    return "", f"\nlimit {cap}"                # postgresql, mysql, sqlite, hive, and the rest


def _where(view: dict, engine, catalog: dict, filters: list) -> tuple[list, dict, list]:
    from . import sources

    where: list[str] = []
    params: dict = {}
    expanding: list[str] = []

    for i, flt in enumerate(filters or []):
        name = flt.get("name")
        if name not in catalog:
            raise Refused(f"Filtre sur une colonne non publiée : « {name} ».")
        op = flt.get("op", "=")
        if op not in OPERATORS:
            raise Refused(f"Opérateur non reconnu : « {op} ».")
        sql_op, arity = OPERATORS[op]
        q = sources.quote(engine, name)
        is_number = catalog[name].get("type") == "number"
        backend = getattr(engine.dialect, "name", "")
        moment = catalog[name].get("type") == "date"
        dated = moment and backend == "oracle"

        def cast(raw, col=name, numeric=is_number):
            if numeric:
                try:
                    return float(raw)
                except (TypeError, ValueError):
                    raise Refused(f"« {raw} » n’est pas un nombre, et « {col} » en attend un.") from None
            if dated and re.match(r"\d{4}-\d\d-\d\d", str(raw)):          # Oracle compares a date with a date, never with text
                return dt.datetime.fromisoformat(str(raw).strip()[:19])
            if moment and re.match(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d", str(raw)):
                # with an hour: a real date and time, whatever the server's own way of writing dates. The CEM compares text.
                said = str(raw).strip()[:19].replace("T", " ")
                return said if backend in ("hive", "yacht", "sparksql", "databricks", "sqlite") else dt.datetime.fromisoformat(said)
            return str(raw)

        if arity == 0:                                   # is null / is not null take no value at all
            where.append(f"{q} {sql_op}")
            continue

        raw = flt.get("value")
        if isinstance(raw, dict):                         # compared with another column of the same line
            other = raw.get("column")
            if other not in catalog:
                raise Refused(f"Filtre sur une colonne non publiée : « {other} ».")
            if op not in ("=", "!=", ">", ">=", "<", "<="):
                raise Refused(f"« {op} » ne compare pas deux colonnes.")
            where.append(f"{q} {sql_op} {sources.quote(engine, other)}")
            continue
        values = raw if isinstance(raw, list) else [raw]
        values = [v for v in values if v is not None and str(v).strip() != ""]
        if not values:
            continue                                      # an empty filter is not a filter

        if arity == 2:                                    # between
            if len(values) != 2:
                raise Refused(f"« entre » demande deux valeurs pour « {name} ».")
            a, b = f"p{i}a", f"p{i}b"
            params[a], params[b] = cast(values[0]), cast(values[1])
            where.append(f"{q} between :{a} and :{b}")
            continue

        if arity == -1:                                   # in / not in
            if len(values) > MAX_IN_VALUES:
                raise Refused(
                    f"« {name} » : {len(values)} valeurs choisies, {MAX_IN_VALUES} au maximum."
                )
            key = f"p{i}"
            params[key] = [cast(v) for v in values]
            expanding.append(key)
            where.append(f"{q} {sql_op} :{key}")
            continue

        key = f"p{i}"                                     # the one-value operators
        if op == "~":
            where.append(f"lower({as_text(engine, q)}) like lower(:{key})")
            params[key] = f"%{values[0]}%"
        elif op == "^":
            where.append(f"lower({as_text(engine, q)}) like lower(:{key})")
            params[key] = f"{values[0]}%"
        else:
            params[key] = cast(values[0])
            where.append(f"{q} {sql_op} :{key}")

    return where, params, expanding


def as_text(engine, expr: str) -> str:
    """`expr` as text, spelled the way THIS backend spells it.

    `cast(x as varchar)` is an Oracle syntax error — ORA-00906, varchar needs a length there — and on
    SQL Server a bare `varchar` is one character in a cast and thirty in some other contexts, so a
    region name would be compared by its first letter. Each backend gets the form that is right for it.
    """
    backend = getattr(engine.dialect, "name", "")
    if backend == "oracle":
        return f"to_char({expr})"
    if backend == "mssql":
        return f"cast({expr} as nvarchar(4000))"
    return f"cast({expr} as varchar)"


def escape_binds(sql: str) -> str:
    """`'HH:00'` in a definition is text, and SQLAlchemy reads `:00` as a parameter nobody supplied. A
    definition never takes a parameter, so every colon that looks like one is escaped."""
    return re.sub(r"(?<![:\w\\]):(?=\w+(?!:))", r"\\:", sql)


@lru_cache(maxsize=512)
def hoist_tsql(sql: str) -> tuple[str, str, tuple]:
    """SQL Server refuses a derived table that starts with WITH or ends with ORDER BY, and most of the
    reports written for it do one or the other. The WITH goes in front of our own select; the ORDER BY is
    lifted out and handed back as (column, direction), to be applied outside. An ORDER BY that decides
    WHICH rows come back (TOP, OFFSET) is legal where it is and stays."""
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read="tsql")
    except Exception as exc:  # noqa: BLE001
        raise Refused("Cette requête SQL Server ne peut pas être reprise telle quelle.") from exc
    if not isinstance(tree, exp.Query):
        raise Refused("Cette requête commence par une affectation (SET, DECLARE). Elle est à réécrire en un seul SELECT.")
    names = {str(s.alias_or_name).lower(): s.alias_or_name for s in tree.selects}
    # In `a UNION ALL b ORDER BY x` the order belongs to the whole, and the parser files it under `b`.
    # (An ORDER BY inside parentheses is that branch's own, and is not reached here.)
    holder = tree
    while holder.args.get("order") is None and isinstance(holder, exp.SetOperation):
        holder = holder.expression
    order = holder.args.get("order")
    lifted = []
    if order is not None and not holder.args.get("limit") and not holder.args.get("offset"):
        by_place = [s.alias_or_name for s in tree.selects]
        for item in order.expressions:
            key = item.this
            if isinstance(key, exp.Literal) and key.is_int and 0 < int(key.this) <= len(by_place):
                name = by_place[int(key.this) - 1]
            else:
                name = names.get(str(key.name).lower()) if isinstance(key, exp.Column) else None
            if name:
                lifted.append((name, "desc" if item.args.get("desc") else "asc"))
        holder.set("order", None)
    with_key = "with_" if tree.args.get("with_") else "with"
    ctes = tree.args.get(with_key)
    prefix = ""
    if ctes is not None:
        prefix = ctes.sql(dialect="tsql") + "\n"
        tree.set(with_key, None)
    if not prefix and order is None:
        return "", sql, ()                       # nothing to move: the author's own text, untouched
    return prefix, tree.sql(dialect="tsql"), tuple(lifted)


def _rows(view: dict, engine, where: list, params: dict, expanding: list) -> None:
    """The lines this reader may see (access.py), beside whatever they asked for. Every statement on a view passes here."""
    from . import access, sources

    if not view.get("rules"):
        return
    more = access.where(view, sources.quote(engine, view["rules"]["column"]))
    where += more[0]
    params.update(more[1])
    expanding += more[2]


def relation_of(view: dict, engine) -> str:
    """What a query reads FROM: a quoted schema.object, or an analyst's SELECT as a derived table.

    Nothing is ever created in the source. A view somebody wrote in the Atelier is stored here and
    wrapped in parentheses at query time, so withdrawing it withdraws it everywhere at once and the
    source database never carries an object we put there.
    """
    from . import sources

    sql = (view.get("definition_sql") or "").strip().rstrip(";").strip()
    if sql:
        # Oracle has no AS before a table alias: `(...) as t` is ORA-00933. Every other backend here
        # accepts the bare alias too, so the bare one is what we write everywhere.
        if "{{" in sql:
            raise Refused("Ces données attendent des paramètres. Elles se lisent depuis un rapport qui les demande.", 422)
        return f"(\n{escape_binds(sql)}\n) ss_src"
    return f'{sources.quote(engine, view["schema_name"])}.{sources.quote(engine, view["object_name"])}'


#: `select ... into newt from t` CREATES A TABLE in PostgreSQL, and Superset's parser reports it as
#: read-only (measured 2026-12-26 against this build). Wrapping the definition as a derived table already
#: makes it a syntax error rather than a write, but a hole we know about is one we close where we can see
#: it, not one we leave to a property of the wrapper.
_SELECT_INTO = re.compile(r"(?is)\bselect\b(?:(?!\bfrom\b).)*?\binto\b")


_PARTITIONED = re.compile(r"\bPARTITION\s+BY\s*\(\s*[A-Za-z][\w$#.]*(?:\s*,\s*[A-Za-z][\w$#.]*)*\s*\)(?=\s*(?:LEFT|RIGHT)\s+(?:OUTER\s+)?JOIN\b)", re.I)


def _readable(sql: str, backend: str) -> str:
    """Oracle's partitioned join, `t PARTITION BY (a, b) RIGHT OUTER JOIN …`, is one the parser does not know.
    It reads a copy without those words; the query that runs keeps them. Only plain column names go, outside
    quotes and comments, and each character leaves a space or its line break: nothing else can hide there."""
    if backend != "oracle":
        return sql
    from .params import _scan
    code = _scan(backend).sub(lambda m: "\0" * len(m[0]), sql)
    for m in _PARTITIONED.finditer(code):
        sql = sql[:m.start()] + re.sub(r"\S", " ", m[0]) + sql[m.end():]
    return sql


def check_definition(sql: str, backend: str = "postgresql", max_length: int = MAX_SQL) -> str:
    """Accept one read-only statement, or say why not.

    The check is Superset's own parser, not a regular expression of ours: it is the thing that already
    decides whether a statement mutates, it is kept up to date with the dialects, and a hand-rolled
    keyword list is the classic way to wave through `select ... into`, a CTE that writes, or a second
    statement after a semicolon. If the parser cannot be reached we refuse rather than guess.
    """
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        raise Refused("Écrivez une requête SELECT.")
    if len(sql) > max_length:
        raise Refused(f"Cette requête est trop longue ({max_length:,} caractères au maximum).".replace(",", "\u202f"))
    from .params import sample
    said, sql = sql, _readable(sample(sql, backend), backend)              # the parser reads the query with its parameters answered
    try:
        from superset.sql.parse import SQLScript
    except Exception as exc:  # noqa: BLE001
        log.warning("atelier: Superset's SQL parser is unavailable: %s", exc)
        raise Refused("La requête ne peut pas être vérifiée pour l\u2019instant. Réessayez plus tard.", 503)
    try:
        script = SQLScript(sql, engine=backend or "postgresql")
    except Exception as exc:  # noqa: BLE001
        raise Refused(f"Cette requête ne peut pas être analysée. {exc}".strip()[:300])
    if len(script.statements) != 1:
        raise Refused("Une seule instruction SELECT, sans point-virgule au milieu.")
    if script.has_mutation() or _SELECT_INTO.search(sql):
        raise Refused("Seule une requête de lecture est acceptée : pas d\u2019insert, d\u2019update, "
                      "de delete, de create ni de select into.")
    _refuse_banned(script, backend or "postgresql")
    return said


def _refuse_banned(script, backend: str) -> None:
    """Superset keeps two per-dialect lists of things that read the server rather than the data —
    `pg_read_file`, `xp_cmdshell`, `version()`, and the catalog tables that hold roles and passwords. A
    definition is written by an analyst and then read by clients, so it is held to the lists SQL Lab is.

    As everywhere else in this check, a list that cannot be read or a statement that cannot be inspected
    is a refusal, not a pass: the whole point of the check is that it does not guess.
    """
    try:
        from flask import current_app
        config = current_app.config
        functions = (config.get("DISALLOWED_SQL_FUNCTIONS") or {}).get(backend) or set()
        tables = (config.get("DISALLOWED_SQL_TABLES") or {}).get(backend) or set()
    except Exception as exc:  # noqa: BLE001
        log.warning("atelier: Superset's disallowed-SQL lists are unreachable: %s", exc)
        raise Refused("La requête ne peut pas être vérifiée pour l\u2019instant. Réessayez plus tard.", 503)
    for statement in script.statements:
        try:
            bad_fn = bool(functions) and statement.check_functions_present(functions)
            bad_tb = bool(tables) and statement.check_tables_present(tables)
        except Exception as exc:  # noqa: BLE001
            log.warning("atelier: a definition could not be inspected: %s", exc)
            raise Refused("Cette requête ne peut pas être vérifiée. Simplifiez-la.", 400)
        if bad_fn:
            raise Refused("Cette requête appelle une fonction que Superset interdit "
                          "(lecture du serveur, de la session ou de fichiers).")
        if bad_tb:
            raise Refused("Cette requête lit une table système que Superset interdit.")


def compile_query(view: dict, engine, columns: list, filters: list, sort=None, limit: int = 0) -> Compiled:
    """Build the statement a run or an export executes. `engine` is used only to quote identifiers and to
    name the backend; nothing is sent over it here.

    `sort` may be a single {name, dir} or a list of them — the builder sorts on several columns now, and
    an older saved report still carries one.
    """
    from . import sources

    catalog = _catalog(view)
    if not columns:
        raise Refused("Aucune colonne choisie.")
    imported = is_imported(view)
    widest = IMPORTED_MAX_COLUMNS if imported else MAX_COLUMNS
    if len(columns) > widest:
        raise Refused(f"{widest} colonnes au maximum dans un rapport.")

    relation, prefix, own_order = relation_of(view, engine), "", []
    if imported and getattr(engine.dialect, "name", "") == "mssql":
        prefix, body, own_order = hoist_tsql((view.get("definition_sql") or "").strip().rstrip(";"))
        relation = f"(\n{escape_binds(body)}\n) ss_src"
        prefix = escape_binds(prefix)

    select, group, seen = [], [], set()
    measures, dimensions = [], []
    for idx, item in enumerate(columns):
        # `of`: a second figure of a column that is already there, under a name of its own (what a colour reads)
        name, said = item.get("of") or item.get("name"), item.get("name")
        if name not in catalog:
            raise Refused(f"La colonne « {name} » n’est pas publiée dans cette vue.")
        if said in seen:
            raise Refused(f"La colonne « {name} » est choisie deux fois.")
        seen.add(said)
        q = sources.quote(engine, name)
        agg = item.get("agg") or "none"
        if agg == "none":
            select.append(q)
            group.append(q)
            dimensions.append((idx, name))
        else:
            allowed = catalog[name].get("aggs") or []
            if agg not in AGGREGATES or agg not in allowed:
                offered = ", ".join(allowed) or "aucun"
                raise Refused(
                    f"Le calcul « {agg} » n’est pas proposé pour « {name} » (proposés : {offered})."
                )
            expr = f"count(distinct {q})" if agg == "count_distinct" else f"{agg}({q})"
            select.append(f"{expr} as {sources.quote(engine, said)}")
            measures.append((idx, name, agg))

    # Text and date columns alone are asked for as a list of values ("which regions?"), so they are grouped
    # too: without it, one column over a daily view comes back as thousands of identical rows.
    raw_numbers = any(catalog[n].get("type") == "number" for _i, n in dimensions)
    # An imported query already returns the lines its author wanted, in the order they wanted them:
    # folding them together or sorting them again would show a different report.
    grouped = bool(measures) or (not raw_numbers and not imported)
    where, params, expanding = _where(view, engine, catalog, filters)
    _rows(view, engine, where, params, expanding)

    # A detailed extract over a very large relation is a full scan, asked for politely through a supported
    # interface. Refuse it, and say what to do instead.
    ceiling = view.get("deny_raw_over")
    estimate = view.get("row_estimate")
    # A filter does NOT buy an exemption here: `where region is not null` filters nothing, and the scan
    # is the same size. The ceiling is about the relation, so only an aggregate lifts it.
    if not grouped and ceiling and estimate and int(estimate) > int(ceiling):
        pretty = f"{int(estimate):,}".replace(",", "\u202f")
        raise Refused(
            f"Cette vue est trop volumineuse pour un extrait détaillé (~{pretty} lignes). "
            "Choisissez un calcul (somme, moyenne…) pour au moins une colonne numérique et "
            "retirez les valeurs détaillées."
        )

    cap = most_rows(view, limit, len(columns))

    backend = getattr(engine.dialect, "name", "postgresql")
    top, tail = _row_limit(backend, cap + 1)      # one more than shown: the only way to KNOW it was cut

    sql = f"{prefix}select {top}\n  " + ",\n  ".join(select) + f"\nfrom {relation}"
    if where:
        sql += "\nwhere " + "\n  and ".join(where)
    if grouped and group:
        sql += "\ngroup by " + ", ".join(group)

    orders = []
    for s in (sort if isinstance(sort, list) else [sort] if sort else []):
        if not s or s.get("name") not in seen:       # sorting on a column that is not shown is an SQL error
            continue
        direction = "desc" if str(s.get("dir", "asc")).lower() == "desc" else "asc"
        orders.append(f"{sources.quote(engine, s['name'])} {direction}")
    if not orders and not measures:
        # The author may sort on a column the table does not show; ungrouped, it is still there to sort on.
        orders = [f"{sources.quote(engine, n)} {d}" for n, d in own_order if n in seen or not grouped]
    if orders:
        sql += "\norder by " + ", ".join(orders)
    elif imported and not measures:
        pass
    elif group and (grouped or estimate):
        # "The first 1 000 rows" means nothing without an order: left to itself the database returns them
        # shuffled, and differently each time. Follow the columns as the reader laid them out. A detailed
        # extract is sorted only when its size is known, since the ceiling above then bounds the sort.
        sql += "\norder by " + ", ".join(group)
    elif backend == "oracle":
        # Oracle's row-limiting clause needs a deterministic order to mean anything at all.
        sql += f"\norder by {select[0].split(' as ')[0]}"
    sql += tail

    return _answered(view, Compiled(sql=sql, params=params, grouped=grouped, cap=cap, expanding=expanding,
                                    measures=measures, dimensions=dimensions))


def compile_totals(view: dict, engine, columns: list, filters: list) -> Compiled | None:
    """The same measures over the same filters, with no `group by`: one row, the true total.

    A total added up in the browser is wrong twice over. It is wrong when the result was cut at the cap,
    because it totals the page and calls it the whole; and an average of averages is wrong even when
    nothing was cut. So the total is a question for the database, asked once, beside the main one.
    """
    catalog = _catalog(view)
    aggregated = [c for c in columns if (c.get("agg") or "none") != "none"]
    if not aggregated:
        return None

    from . import sources

    relation = relation_of(view, engine)
    select, measures = [], []
    for idx, item in enumerate(columns):
        agg = item.get("agg") or "none"
        name = item.get("name")
        if agg == "none" or name not in catalog:
            continue
        allowed = catalog[name].get("aggs") or []
        if agg not in allowed:
            raise Refused(f"Le calcul « {agg} » n’est pas proposé pour « {name} ».")
        q = sources.quote(engine, name)
        expr = f"count(distinct {q})" if agg == "count_distinct" else f"{agg}({q})"
        select.append(f"{expr} as {q}")
        measures.append((idx, name, agg))

    where, params, expanding = _where(view, engine, catalog, filters)
    _rows(view, engine, where, params, expanding)
    sql = "select\n  " + ",\n  ".join(select) + f"\nfrom {relation}"
    if where:
        sql += "\nwhere " + "\n  and ".join(where)
    return _answered(view, Compiled(sql=sql, params=params, grouped=False, cap=1, expanding=expanding,
                                    measures=measures, dimensions=[]))


def compile_values(view: dict, engine, column: str, search: str | None, limit: int = 200) -> Compiled:
    """The distinct values of one published column, for the filter picker.

    This exists because of a trap we measured: the regions in this data carry the OLD administrative
    names, so a filter typed from today's map returns nothing at all, with no error and no clue. Offering
    the values that are actually there turns a silent empty result into a visible choice.
    """
    from . import sources

    catalog = _catalog(view)
    if column not in catalog:
        raise Refused(f"La colonne « {column} » n’est pas publiée dans cette vue.")

    q = sources.quote(engine, column)
    relation = relation_of(view, engine)
    where, params, expanding = [f"{q} is not null"], {}, []
    _rows(view, engine, where, params, expanding)
    sql = f"select distinct {q}\nfrom {relation}\nwhere " + "\n  and ".join(where)
    if search:
        params["s"] = f"%{search}%"
        sql += f"\n  and {as_text(engine, q)} ilike :s" if \
            getattr(engine.dialect, "name", "") == "postgresql" else \
            f"\n  and lower({as_text(engine, q)}) like lower(:s)"
    sql += f"\norder by {q}"

    cap = max(1, min(int(limit or 200), 500))
    backend = getattr(engine.dialect, "name", "postgresql")
    top, tail = _row_limit(backend, cap + 1)
    if top:                                   # SQL Server puts its cap right after `select`
        sql = sql.replace("select distinct", f"select distinct {top}", 1)
    sql += tail
    return _answered(view, Compiled(sql=sql, params=params, grouped=False, cap=cap, expanding=expanding))
