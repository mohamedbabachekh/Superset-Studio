"""What an SSRS table shows, worked out by hand, against what its import shows.

Every table below is written as SSRS writes it, imported by `rdl.parse`, asked through the real compiler on a
throwaway SQLite table, and finished by `calc`. The expected figures were computed on paper from DATA.

Run inside the kit:  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_rdl.py
"""
import sys

sys.path.insert(0, "/app/pythonpath")
from sqlalchemy import create_engine, text  # noqa: E402

from atelier import calc, exporters, rdl  # noqa: E402
from atelier.compiler import Refused, compile_query  # noqa: E402

#        city     zone     day           rate  prev  rn  week  grp
DATA = [("Casa",  "Nord", "2026-01-01", 90.0, 80.0, 2, 1, "HW"),
        ("Casa",  "Nord", "2026-01-02", 99.0, 90.0, 1, 2, "HW"),
        ("Rabat", "Nord", "2026-01-01", 50.0, 40.0, 2, 1, "SW"),
        ("Rabat", "Nord", "2026-01-02", 40.0, 50.0, 1, 2, "SW"),
        ("Agadir", "Sud", "2026-01-01", 70.0, 70.0, 2, 1, "HW"),
        ("Agadir", "Sud", "2026-01-02", None, 70.0, 1, 2, "HW"),
        ("Fes",    "Sud", "2026-01-02", 60.0, 50.0, 1, 2, "SW")]
NAMES = "city zone day rate prev rn week grp".split()
OTHER = [("Casa", 7.0), ("Fes", 3.0), ("Casa", 100.0)]
engine = create_engine("sqlite://", poolclass=__import__("sqlalchemy.pool", fromlist=["StaticPool"]).StaticPool,
                       connect_args={"check_same_thread": False})
with engine.begin() as c:
    c.execute(text("create table t (city text, zone text, day text, rate real, prev real, rn int, week int, grp text)"))
    c.execute(text("create table o (town text, cap real)"))
    for r in DATA:
        c.execute(text("insert into t values (:a,:b,:c,:d,:e,:f,:g,:h)"), dict(zip("abcdefgh", r)))
    for r in OTHER:
        c.execute(text("insert into o values (:a,:b)"), dict(zip("ab", r)))

bad = 0


def ok(what, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {extra!r}"))


# ── writing an RDL ──
def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def box(value, form=""):
    style = f"<Style><Format>{form}</Format></Style>" if form else ""
    return f"<CellContents><Textbox Name='x'><Paragraphs><Paragraph><TextRuns><TextRun><Value>{esc(value)}</Value>{style}</TextRun></TextRuns></Paragraph></Paragraphs></Textbox></CellContents>"


def member(head=None, on=None, sort="", filters="", inner="", detail=False):
    g = ""
    if on is not None or detail:
        ge = f"<GroupExpressions><GroupExpression>{esc(on)}</GroupExpression></GroupExpressions>" if on else ""
        g = f"<Group Name='g{abs(hash(on)) % 999}'>{ge}{filters}</Group>"
    h = f"<TablixHeader><Size>1cm</Size>{box(head)}</TablixHeader>" if head is not None else ""
    return f"<TablixMember>{g}{sort}{h}{'<TablixMembers>' + inner + '</TablixMembers>' if inner else ''}</TablixMember>"


def filt(expr, op, *values):
    v = "".join(f"<FilterValue>{esc(x)}</FilterValue>" for x in values)
    return f"<Filters><Filter><FilterExpression>{esc(expr)}</FilterExpression><Operator>{op}</Operator><FilterValues>{v}</FilterValues></Filter></Filters>"


def sort(*items):
    return "<SortExpressions>" + "".join(f"<SortExpression><Value>{esc(v)}</Value>{'<Direction>Descending</Direction>' if d else ''}</SortExpression>"
                                         for v, d in items) + "</SortExpressions>"


def tablix(rows, down, across, corner=(), extra=""):
    body = "".join("<TablixRow><TablixCells>" + "".join(f"<TablixCell>{box(*(c if isinstance(c, tuple) else (c,)))}</TablixCell>" for c in r)
                   + "</TablixCells></TablixRow>" for r in rows)
    top = "<TablixCorner><TablixCornerRows><TablixCornerRow>" + "".join(f"<TablixCornerCell>{box(c)}</TablixCornerCell>" for c in corner) \
        + "</TablixCornerRow></TablixCornerRows></TablixCorner>" if corner else ""
    return (f"<Tablix Name='T'>{top}<TablixBody><TablixRows>{body}</TablixRows></TablixBody><TablixColumnHierarchy><TablixMembers>{across}"
            f"</TablixMembers></TablixColumnHierarchy><TablixRowHierarchy><TablixMembers>{down}</TablixMembers></TablixRowHierarchy>"
            f"<DataSetName>D</DataSetName>{extra}</Tablix>")


def f(name):
    return f"=Fields!{name}.Value"


def show(item, view=(NAMES, "select * from t")):
    """The block of one item, and what it shows: headings, lines, totals."""
    fields = "".join(f"<Field Name='{n}'><DataField>{n}</DataField><TypeName>System.{'Double' if n in ('rate', 'prev') else 'Int32' if n in ('rn', 'week') else 'String'}</TypeName></Field>" for n in NAMES)
    fields += "<Field Name='twice'><Value>=Fields!rate.Value * 2</Value></Field>"
    src = ("<Report><DataSources><DataSource Name='S'><DataSourceReference>S</DataSourceReference></DataSource></DataSources><DataSets>"
           f"<DataSet Name='D'><Query><DataSourceName>S</DataSourceName><CommandText>select * from t</CommandText></Query><Fields>{fields}</Fields></DataSet>"
           "<DataSet Name='O'><Query><DataSourceName>S</DataSourceName><CommandText>select * from o</CommandText></Query><Fields>"
           "<Field Name='town'><DataField>town</DataField><TypeName>System.String</TypeName></Field><Field Name='cap'><DataField>cap</DataField><TypeName>System.Double</TypeName></Field></Fields></DataSet>"
           f"</DataSets><Body><ReportItems>{item}</ReportItems></Body></Report>")
    r = rdl.parse(src.encode(), "x.rdl")
    b, views = r["blocks"][0], {n: {"view_id": f"rdl.q_{n}", "columns": d["columns"], "definition_sql": d["sql"], "max_rows": 10000}
                                for n, d in r["datasets"].items()}
    for col in b["columns"]:
        if col.get("lookup"):
            col["lookup"]["view"] = col["lookup"].pop("dataset")

    def ask(v, columns, filters, order, limit):
        q = compile_query(v, engine, columns, filters, order, limit)
        with engine.connect() as c:
            return [list(x) for x in c.execute(q.statement(), q.params).fetchall()]
    t = calc.of(views["D"], b)
    for o in t.others:
        o.give(ask(views[o.view], o.columns, [], None, 10000), False)
    rows, totals, _ = t.finish(ask(views["D"], t.base, t.filters, t.sort, t.limit))
    heads = [c.get("label") for c in t.shown]
    if b["pivot"]:
        heads, rows, _s = exporters.cross(t.shown, rows, b["pivot"])
    b.update(heads=heads, rows=rows, totals=totals, said=t.heads)
    return b


GROW = "=IIf(Fields!rn.Value = 1 And Not IsNothing(Fields!prev.Value) And Fields!prev.Value <> 0, (CDec(Fields!rate.Value) - CDec(Fields!prev.Value)) / Fields!prev.Value, 0)"
STATIC = "<TablixMember/>"
RN = sort((f("rn"), False))

b = show(tablix([["Ville", "Évol"], [f("city"), (GROW, "0.00%")]], STATIC + member(detail=True), STATIC * 2, extra=filt(f("rn"), "Equal", "1") + sort((f("city"), False))))
# Agadir has no rate: SSRS reads nothing as 0, so (0-70)/70 = -1
ok("a growth column, filtered and sorted on a hidden column", [(r[0], round(r[1], 4)) for r in b["rows"]] ==
   [("Agadir", -1), ("Casa", .1), ("Fes", .2), ("Rabat", -.2)] and not b["notes"], b["rows"])
ok("its format is a percentage of two decimals", b["columns"][-1].get("pct") and b["columns"][-1]["dec"] == 2, b["columns"])

b = show(tablix([[(f("rate").replace("=Fields", "=Avg(Fields") + ")", "N1"), GROW]],
                member(f("zone"), f("city"), inner=member(f("city"))),
                member(f("day"), f("day"), sort(((f("day")), False))) + member("VAR"), corner=["Zone", "Ville"], extra=RN))
ok("a matrix keeps both heading columns, and its fixed column once, after the days",
   b["heads"] == ["Zone", "Ville", "01/01/2026", "02/01/2026", "VAR"] or b["heads"] == ["Zone", "Ville", "2026-01-01", "2026-01-02", "VAR"], b["heads"])
got = {r[1]: (r[0], r[2], r[3], round(r[4], 4)) for r in b["rows"]}
ok("each figure of that matrix", got == {"Casa": ("Nord", 90, 99, .1), "Rabat": ("Nord", 50, 40, -.2), "Agadir": ("Sud", 70, None, -1),
                                         "Fes": ("Sud", None, 60, .2)}, got)

b = show(tablix([["=Avg(Fields!rate.Value)", "=Max(Fields!rate.Value)", "=Sum(Fields!rate.Value) / Sum(Fields!rate.Value, \"D\")", f("day")]],
                member(f("zone"), f("zone"), sort((f("zone"), False))), STATIC * 4, extra=sort((f("day"), True))))
# Nord: (90+99+50+40)/4 = 69.75, max 99, 279/409; Sud: (70+60)/2 = 65, max 70, 130/409; first day after the descending sort: 02/01
ok("two sums of one column, a share of the whole, the first value of the group", [(r[0], r[1], r[2], round(r[3], 5), r[4]) for r in b["rows"]] ==
   [("Nord", 69.75, 99, round(279 / 409, 5), "2026-01-02"), ("Sud", 65, 70, round(130 / 409, 5), "2026-01-02")], b["rows"])

b = show(tablix([["=Avg(Fields!rate.Value)"]], member(f("zone"), f("zone")), STATIC, extra=filt(f("grp"), "Equal", "HW")))
ok("a filter acts before the average", sorted(b["rows"]) == [["Nord", 94.5], ["Sud", 70]] and "group" not in b, b["rows"])

b = show(tablix([["=Sum(Fields!rate.Value)", "=Sum(Fields!rate.Value) / Sum(Fields!rate.Value, \"D\")"]], member(f("zone"), f("zone")), STATIC * 2,
                extra=filt(f("grp"), "Equal", "HW")))
ok("a share of the whole ignores the filter of the table", [round(r[2], 5) for r in sorted(b["rows"])] == [round(189 / 409, 5), round(70 / 409, 5)], b["rows"])

b = show(tablix([[f("city"), f("prev")]], member(detail=True), STATIC * 2, extra=filt(f("prev"), "BottomN", "3") + sort((f("prev"), False), (f("city"), False))))
ok("the 3 lowest keep the equals of the third", [r[0] for r in b["rows"]] == ["Rabat", "Fes", "Rabat"] and [r[1] for r in b["rows"]] == [40, 50, 50], b["rows"])

b = show(tablix([["=RowNumber(Nothing)", f("city")]], member(detail=True), STATIC * 2, extra=filt(f("rn"), "Equal", "1") + sort((f("rate"), True))))
ok("lines are numbered after the filter and the sort", b["rows"] == [[1, "Casa"], [2, "Fes"], [3, "Rabat"], [4, "Agadir"]] and b["heads"][0] == "N°", b["rows"])

b = show(tablix([[f("city")]], member(detail=True), STATIC, extra=filt("=IIF(Fields!week.Value = Fields!rn.Value, 1, 0)", "Equal", "1")))
ok("two columns compared by the database", b["rows"] == [] and b["filters"][0]["value"] == {"column": "rn"}, b)

b = show(tablix([["=Sum(Fields!rate.Value)"]], member(f("city"), f("city"), sort((f("city"), False)), filt(f("week"), "Equal", '=Max(Fields!week.Value,"D")')), STATIC))
# SSRS keeps or drops the group instance, whose bare fields are those of its first line: this one is judged on the first line of each group: Casa, Rabat and Agadir start in week 1, Fes in week 2
ok("a filter on a group judges its first line", b["rows"] == [["Fes", 60]], b["rows"])

b = show(tablix([["=Sum(Fields!rate.Value)"]], member(f("week"), f("week"), "", filt(f("week"), "Equal", '=Max(Fields!week.Value,"D")')), STATIC))
ok("the last week only", b["rows"] == [[2, 199]], b["rows"])

b = show(tablix([["=Max(Fields!rate.Value)", "=Max(Fields!rate.Value)"]], member(f("city"), f("city")),
                member(f("week"), f("week"), "", filt(f("week"), "Equal", "2")) + member("Max"), corner=["Ville"]))
ok("a filter on the headings leaves the fixed column alone", {r[0]: r[1:] for r in b["rows"]}["Rabat"] == [40, 50], b["rows"])

b = show(tablix([[f("city"), "=Lookup(Fields!city.Value, Fields!town.Value, Fields!cap.Value, \"O\")", "=Sum(Fields!cap.Value, \"O\")", f("twice")]],
                member(detail=True), STATIC * 4, extra=filt(f("rn"), "Equal", "1") + sort((f("city"), False))))
ok("a value looked up in another query, a total of it, a field the report computes",
   b["rows"] == [["Agadir", None, 110, 0], ["Casa", 7, 110, 198], ["Fes", 3, 110, 120], ["Rabat", None, 110, 80]], b["rows"])

b = show(tablix([["Ville", "Taux"], [f("city"), f("rate")], ["TOTAL", "=Sum(Fields!rate.Value)"]], STATIC + member(detail=True) + STATIC, STATIC * 2,
                extra=filt(f("rn"), "Equal", "1")))
ok("the total line", b["totals"] == [None, 199] and not b["notes"], b["totals"])

b = show(tablix([["=Sum(Fields!rate.Value)"], ["=Max(Fields!prev.Value)"]], member("Somme") + member("Pic"), member(f("day"), f("day")), corner=[""]))
ok("one figure per line, days across", b["rows"] == [["Somme", 210, 199], ["Pic", 80, 90]], (b["heads"], b["rows"]))

b = show(tablix([['="S-1 " & First(Fields!grp.Value, "D")'], [f("rate")]], STATIC + member(detail=True), STATIC))
ok("a heading that carries a value", b["said"] == {"rate": "S-1 HW"} and b["columns"][0]["label"] == "S-1", b["said"])

b = show(tablix([['=IIF(Fields!rate.Value < Fields!prev.Value, "Degradation", "Stable")', '=Format(CDate(Fields!day.Value), "dd/MM")', '=Format(Fields!rate.Value, "N1") & " %"']],
                member(detail=True), STATIC * 3, extra=filt(f("city"), "Equal", "Agadir") + sort((f("day"), False))))
ok("words, dates and figures written out", b["rows"] == [["Stable", "01/01", "70,0 %"], ["Degradation", "02/01", " %"]], b["rows"])

chart = ("<Chart Name='C'><ChartCategoryHierarchy><ChartMembers><ChartMember><Group Name='c'><GroupExpressions><GroupExpression>=Fields!day.Value</GroupExpression></GroupExpressions></Group></ChartMember></ChartMembers></ChartCategoryHierarchy>"
         "<ChartSeriesHierarchy><ChartMembers><ChartMember><Group Name='s'><GroupExpressions><GroupExpression>=Fields!zone.Value</GroupExpression></GroupExpressions></Group></ChartMember></ChartMembers></ChartSeriesHierarchy>"
         "<ChartData><ChartSeriesCollection><ChartSeries Name='r'><ChartDataPoints><ChartDataPoint><ChartDataPointValues><Y>=Avg(Fields!rate.Value)</Y></ChartDataPointValues></ChartDataPoint></ChartDataPoints><Type>Line</Type></ChartSeries></ChartSeriesCollection></ChartData><DataSetName>D</DataSetName></Chart>")
b = show(chart)
ok("a chart: its axis, its series, its points", b["chart"] == {"type": "line", "x": ["day"]} and b["heads"][1:] == ["Nord", "Sud"] and [r[1:] for r in b["rows"]] == [[70, 70], [69.5, 60]], (b["heads"], b["rows"]))

b = show(tablix([["=Code.Show(Fields!rate.Value)", f("city"), "=Parameters!P.Value & Fields!city.Value"]], member(detail=True), STATIC * 3))
ok("what cannot be said is said to be missing", len(b["notes"]) == 2 and "code VB" in b["notes"][0] and "ne demande pas" in b["notes"][1], b["notes"])

view = {"view_id": "rdl.q_x", "columns": [{"name": "a", "type": "number", "aggs": ["sum"]}, {"name": "k", "type": "string", "aggs": []}], "max_rows": 10000}
t = calc.Table(view, [{"name": "k"}, {"name": "a", "agg": "sum"}], group=["k"])
try:
    t.finish([["x", 1]], None, True)
    ok("a sum over cut lines is refused", False)
except Refused as exc:
    ok("a sum over cut lines is refused", "plus de 10000" in exc.message, exc.message)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
