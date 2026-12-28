"""What a report asks its reader, and where the answers go in its queries.

Expected statements and rows are written by hand. Real rows come from a throwaway SQLite table.

Run inside the kit:  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_params.py
"""
import datetime as dt
import sys

sys.path.insert(0, "/app/pythonpath")
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from atelier import calc, params, rdl, store  # noqa: E402
from atelier.compiler import Refused, check_definition, compile_query  # noqa: E402

bad = 0


def ok(what, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {extra}"))


def refused(what, work, words):
    try:
        got = work()
        ok(what, False, got)
    except Refused as exc:
        ok(what, words in exc.message, exc.message)


Q = params.read([{"name": "Jour", "type": "date", "default": ['DATE(2026; 3; 31)']},
                 {"name": "Veille", "type": "date", "hidden": True, "default": ['AJOUTJOURS(PARAMETRE("Jour"); -1)']},
                 {"name": "Zones", "type": "text", "multi": True, "default": ['"Nord"', '"Sud"']},
                 {"name": "Nom", "type": "text", "optional": True},
                 {"name": "Seuil", "type": "number", "default": ["10"]}])
g = params.Given(Q)
ok("a default that reads another", g.values["veille"] == "2026-03-30T00:00:00", g.values)
ok("it follows the answer", params.Given(Q, {"Jour": "2026-03-01"}).values["veille"] == "2026-02-28T00:00:00")
ok("a hidden one is never the reader's", params.Given(Q, {"Veille": "1999-01-01"}).values["veille"] == "2026-03-30T00:00:00")
ok("a date typed the French way", params.Given(Q, {"Jour": "05/04/2026 20:15"}).values["jour"] == "2026-04-05T20:15:00")
refused("not a date", lambda: params.Given(Q, {"Jour": "demain"}), "attend une date")
refused("not a number", lambda: params.Given(Q, {"Seuil": "1 or 1=1"}), "attend un nombre")
refused("too many values", lambda: params.Given(Q, {"Zones": ["x%d" % i for i in range(1001)]}), "1000 valeurs")

fill = lambda sql, sent=None, back="postgresql": params.Given(Q, sent).fill(sql, back)  # noqa: E731
sql, binds = fill('select * from t where j = {{ PARAMETRE("Jour") }} and z in ({{ PARAMETRE("Zones") }}) and n > {{ PARAMETRE("Seuil") }}')
ok("a date and texts are bound, a number is written", sql == "select * from t where j = ATLR0V and z in (ATLR1V, ATLR2V) and n > 10"
   and binds == {"atlr0v": dt.datetime(2026, 3, 31), "atlr1v": "Nord", "atlr2v": "Sud"}, (sql, binds))
EVIL = "x' or '1'='1'; drop table t; --"
sql, binds = fill("select 1 where a = '{{ PARAMETRE(\"Nom\") }}' and b = {{ PARAMETRE(\"Nom\") }} and c like '%{{ PARAMETRE(\"Nom\") }}%'", {"Nom": EVIL})
ok("what a reader types never becomes SQL", sql == "select 1 where a = ATLR0V and b = ATLR0V and c like ATLR1V"
   and list(binds.values()) == [EVIL, f"%{EVIL}%"], (sql, binds))
refused("nor a name between double quotes", lambda: fill('select "{{ PARAMETRE("Nom") }}" from t', {"Nom": 'a" from u --'}), "interdit")
refused("nor the end of a table name", lambda: fill('select * from t_{{ PARAMETRE("Nom") }}', {"Nom": "a; drop"}), "nombre entier")
refused("nor text beside a backslash on Hive", lambda: fill("select '\\n{{ PARAMETRE(\"Nom\") }}'", {"Nom": "' or 1"}, "hive"), "barre oblique")
ok("on Hive an escaped quote does not open a hole", "drop" not in fill("select 'l\\'eau', '{{ PARAMETRE(\"Nom\") }}'", {"Nom": EVIL}, "hive")[0])
ok("digits are written in place", fill("select * from t_1day_{{ ECARTJOURS(DATE(1970; 1; 1); PARAMETRE(\"Jour\")) }} where d = '{{ TEXTE(PARAMETRE(\"Jour\"); \"yyyyMMdd\") }}' and e = DATE '{{ TEXTE(PARAMETRE(\"Jour\"); \"yyyy-MM-dd\") }}'")
   == ("select * from t_1day_20543 where d = '20260331' and e = DATE '2026-03-31'", {}), fill("select * from t_1day_{{ ECARTJOURS(DATE(1970; 1; 1); PARAMETRE(\"Jour\")) }}"))
ok("a marker in a comment asks nothing", fill('select 1 -- {{ PARAMETRE("Rien") }}')[0].strip() == "select 1 --")
refused("a parameter the report does not have", lambda: fill('select {{ PARAMETRE("Rien") }}'), "ne demande pas")
refused("a required answer that is missing", lambda: params.Given(params.read([{"name": "J", "label": "Jour", "type": "date"}])).view({"definition_sql": '{{ PARAMETRE("J") }}'}), "Renseignez « Jour »")

from flask import Flask  # noqa: E402

app = Flask("check")
app.config.from_object("superset.config")          # the functions and tables Superset itself forbids
app.app_context().push()
for back, sql in (("oracle", 'select a from t where d >= {{ PARAMETRE("Jour") }}'), ("mssql", 'select a from [t] where d = {{ PARAMETRE("Jour") }}'),
                  ("hive", 'select a from db.t_1day_{{ PARAMETRE("Seuil") }} where 2g_x > 1'), ("postgresql", "select a from t where x = '{{ PARAMETRE(\"Nom\") }}'")):
    ok(f"the guard reads it as it will be: {back}", check_definition(sql, back) == sql)
for sql in ('delete from t where a = {{ PARAMETRE("Nom") }}', 'select 1; drop table t -- {{ PARAMETRE("Nom") }}'):
    try:
        check_definition(sql, "postgresql")
        ok("a write is refused with markers as without", False, sql)
    except Refused:
        ok("a write is refused with markers as without", True)

# ── a real query ──
engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
with engine.begin() as c:
    c.execute(text("create table t (city text, zone text, day text, rate real)"))
    for r in [("Casa", "Nord", "2026-03-31", 90.0), ("Fes", "Sud", "2026-03-31", 60.0), ("Casa", "Nord", "2026-03-30", 30.0), ("L'Oasis", "Est", "2026-03-31", 5.0)]:
        c.execute(text("insert into t values (:a,:b,:c,:d)"), dict(zip("abcd", r)))
COLS = [{"name": n, "type": k, "aggs": []} for n, k in (("city", "string"), ("zone", "string"), ("day", "string"), ("rate", "number"))]
VIEW = {"view_id": "rdl.q_x", "columns": COLS, "max_rows": 1000, "definition_sql": "select * from t where day = '{{ TEXTE(PARAMETRE(\"Jour\"); \"yyyy-MM-dd\") }}'"}


def run(view, spec, given):
    view, table = given.view(view, "sqlite"), calc.of(view, given.spec(spec))
    q = compile_query(view, engine, table.base, table.filters, table.sort, table.limit)
    with engine.connect() as c:
        return table.finish([list(r) for r in c.execute(q.statement(), q.params)], None, False)[0]


SPEC = {"columns": [{"name": "city", "agg": "none"}, {"name": "rate", "agg": "none"}, {"name": "vs", "agg": "none", "formula": '[rate] - PARAMETRE("Seuil")'}],
        "filters": [{"name": "zone", "op": "in", "value": [{"formula": 'PARAMETRE("Zones")'}]}], "sort": [{"name": "city", "dir": "asc"}]}
ok("the day in the query, a list in a filter, a number in a formula", run(VIEW, SPEC, params.Given(Q)) == [["Casa", 90, 80], ["Fes", 60, 50]], run(VIEW, SPEC, params.Given(Q)))
ok("another day, other answers", run(VIEW, SPEC, params.Given(Q, {"Jour": "2026-03-30", "Seuil": "20"})) == [["Casa", 30, 10]])
ok("text with a quote is found, not executed", run(dict(VIEW, definition_sql="select * from t where city = '{{ PARAMETRE(\"Nom\") }}'"), dict(SPEC, filters=[]),
                                                   params.Given(Q, {"Nom": "L'Oasis"})) == [["L'Oasis", 5, -5]])
refused("a query that waits, opened without its report", lambda: compile_query(VIEW, engine, [{"name": "city", "agg": "none"}], [], None, 10), "attendent des paramètres")
other = params.read([{"name": "Jour", "type": "date", "default": ["DATE(2026; 3; 30)"]}, {"name": "Zones", "type": "text", "multi": True, "default": ['"Nord"']}, {"name": "Seuil", "type": "number", "default": ["0"]}])
ok("two reports on one query, each with its own usual day", run(VIEW, SPEC, params.Given(other)) == [["Casa", 30, 30]])

EMPTY = dict(SPEC, filters=[{"name": "city", "op": "=", "value": {"formula": 'PARAMETRE("Nom")'}}])
ok("an optional answer left empty is not the end of the filter", run(VIEW, EMPTY, params.Given(Q)) == [] and len(run(VIEW, EMPTY, params.Given(Q, {"Nom": "Fes"}))) == 1, run(VIEW, EMPTY, params.Given(Q)))
refused("nor when it compares", lambda: run(VIEW, dict(SPEC, filters=[{"name": "rate", "op": ">", "value": {"formula": 'PARAMETRE("Nom")'}}]), params.Given(Q)), "laissé vide")
ok("the order a query ends on", params.order_of("select a, b from t\norder by B desc, a", ["a", "b"]) == [{"name": "b", "dir": "desc"}, {"name": "a", "dir": "asc"}]
   and params.order_of("select a from t order by z desc", ["a"]) == [] and params.order_of("select max(a) over (order by a) from t", ["a"]) == [])

# ── choices and defaults read in a view ──
asked = params.read([{"name": "Z", "type": "text", "multi": True, "options": {"view": "v", "value": "zone"}, "default": {"view": "v", "value": "zone"}}])
g = params.Given(asked, None, lambda view, names, given: [["Nord"], ["Sud"], ["Nord"], [None]], choices=True)
ok("choices from a query, each once", [o["value"] for o in g.choices["z"]] == ["Nord", "Sud"] and g.values["z"] == ["Nord", "Sud"], g.choices)


def down(*_a):
    raise Refused("La base ne répond pas.", 503)


g = params.Given(asked, {"Z": ["Nord"]}, down, choices=True)
ok("choices that cannot be read leave the answer to be typed", g.values["z"] == ["Nord"] and not g.missing and g.asked()[0]["trouble"] == "La base ne répond pas.", g.asked())
refused("a hidden one that cannot be read says why", params.Given([dict(asked[0], hidden=True)], None, down).need, "ne répond pas")
refused("a choice that is not in the list", lambda: params.Given(params.read([{"name": "A", "options": ["x", "y"]}]), {"A": "z"}), "n’est pas un choix")

# ── from an RDL ──
NS = "<Report xmlns='http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition'>"


def report(query, asks, extra=""):
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    x = (NS + "<DataSources><DataSource Name='S'><DataSourceReference>/S</DataSourceReference></DataSource></DataSources><DataSets><DataSet Name='D'><Query><DataSourceName>S</DataSourceName>"
         f"<CommandText>{esc(query)}</CommandText>{extra}</Query><Fields><Field Name='a'><DataField>a</DataField></Field></Fields></DataSet></DataSets>"
         "<Body><ReportItems><Tablix Name='T'><TablixBody><TablixColumns><TablixColumn/></TablixColumns><TablixRows><TablixRow><TablixCells><TablixCell><CellContents><Textbox Name='x'><Paragraphs><Paragraph><TextRuns><TextRun><Value>=Fields!a.Value</Value></TextRun></TextRuns></Paragraph></Paragraphs></Textbox></CellContents></TablixCell></TablixCells></TablixRow></TablixRows></TablixBody>"
         "<TablixColumnHierarchy><TablixMembers><TablixMember/></TablixMembers></TablixColumnHierarchy><TablixRowHierarchy><TablixMembers><TablixMember><Group Name='g'/></TablixMember></TablixMembers></TablixRowHierarchy><DataSetName>D</DataSetName></Tablix></ReportItems></Body>"
         "<ReportParameters>" + "".join(f"<ReportParameter Name='{n}'><DataType>{k}</DataType>{esc(d) and '<DefaultValue><Values><Value>' + esc(d) + '</Value></Values></DefaultValue>'}<Prompt>{n}</Prompt></ReportParameter>" for n, k, d in asks) + "</ReportParameters></Report>")
    return rdl.parse(x.encode(), "Essai.rdl")


r = report('="select a from t_" & CStr(DateDiff("d", DateSerial(2024, 2, 21), CDate(Parameters!J.Value)) + 19773) & " where b = \'" & Format(Parameters!J.Value, "yyyyMMdd") & "\'"',
           [("J", "DateTime", '=DateAdd("d", -1, Today())')])
sql, binds = params.Given(params.read(r["params"]), {"J": "2024-02-23"}).fill(r["datasets"]["D"]["sql"], "hive")
ok("a query written by a formula", (" ".join(sql.split()), binds) == ("select a from t_19775 where b = '20240223'", {}), (sql, r["blocks"][0]["problem"]))
r = report("select a from t where d = TO_DATE(:JOUR, 'DD/MM/YYYY') and s = :S", [("J", "DateTime", ""), ("S", "String", "")],
           "<QueryParameters><QueryParameter Name=':JOUR'><Value>=Parameters!J.Value</Value></QueryParameter><QueryParameter Name=':S'><Value>=Parameters!S.Value</Value></QueryParameter></QueryParameters>")
sql, binds = params.Given(params.read(r["params"]), {"J": "2026-01-09", "S": EVIL}).fill(r["datasets"]["D"]["sql"], "oracle")
ok("a query with its own parameters, on Oracle", sql.endswith("TO_DATE(ATLR0V, 'DD/MM/YYYY') and s = ATLR1V") and list(binds.values()) == ["09/01/2026", EVIL], (sql, binds))
r = report('="select a from t where " & Parameters!W.Value', [("W", "String", "")])
ok("a reader's text used as a piece of the query is not carried over", "morceau de la requête" in (r["blocks"][0]["problem"] or ""), r["blocks"][0]["problem"])
ok("integer division, as VB does it", calc._value(params._formula("QUOTIENT(20260912; 10000)", {})(calc._plain_line({}))) == 2026)

one = rdl._one_select
ok("a value set first is written where it is read", one("-- x\nDECLARE @a date = CAST(GETDATE() AS date);\nDECLARE @b date = DATEADD(day, -1, @a);\nSELECT '@b', d FROM t WHERE d >= @b -- @a")
   == "SELECT '@b', d FROM t WHERE d >= CAST(DATEADD(day, -1, CAST(CAST(GETDATE() AS date) AS date)) AS date) -- @a")
ok("the first day of the week goes when nothing depends on it", one("SET DATEFIRST 1;\n;WITH a AS (SELECT (DATEPART(WEEKDAY, GETDATE()) + @@DATEFIRST - 2) % 7 AS n) SELECT n FROM a").startswith("WITH a AS"))
for sql in ("SET DATEFIRST 7; SELECT DATEPART(dw, d) FROM t", "DECLARE @a int = 1, @b int = 2; SELECT @a", "EXEC p; SELECT 1", "-- a note\nSELECT 1"):
    ok("left as it is: " + sql.split("\n")[0], one(sql) == sql, one(sql))
try:
    check_definition(one("DECLARE @a int = 1; DELETE FROM t WHERE a = @a"), "mssql")
    ok("a write behind a DECLARE is still refused", False)
except Refused:
    ok("a write behind a DECLARE is still refused", True)

doc = store.read_report_doc(store.report_doc({"slug": "x", "name": "N", "state": {"params": Q, "blocks": [dict(SPEC, title="T", view="rdl.q_x")]}}))
ok("a file says it all, and is read back the same", doc["state"]["params"] == Q and doc["state"]["blocks"][0]["filters"] == SPEC["filters"], doc["state"])
try:
    store.read_report_doc({"name": "N", "blocks": [], "parameters": [{"name": "a b"}]})
    ok("a mistake in a file is named", False)
except store.ContractError as exc:
    ok("a mistake in a file is named", "un nom fait de" in str(exc), exc)
find = params.read([{"name": "Lien", "optional": True}, {"name": "Seuil", "type": "number", "optional": True}])
seek = lambda op, name="Lien": {"filters": [{"name": "l", "op": op, "value": {"formula": f'PARAMETRE("{name}")'}}]}  # noqa: E731
ok("a search left empty filters nothing, a filled one does", params.Given(find).spec(seek("~"))["filters"] == [] and params.Given(find, {"Lien": "CAS"}).spec(seek("~"))["filters"] == [{"name": "l", "op": "~", "value": "CAS"}])
try:
    params.Given(find).spec(seek(">", "Seuil"))
    ok("a threshold left empty is still refused", False)
except Refused:
    ok("a threshold left empty is still refused", True)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
