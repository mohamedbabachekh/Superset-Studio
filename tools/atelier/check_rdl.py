"""What an SSRS table shows, worked out by hand, against what its import shows.

Every table below is written as SSRS writes it, imported by `rdl.parse`, asked through the real compiler on a
throwaway SQLite table, and finished by `calc`. The expected figures were computed on paper from DATA.

Run inside the kit:  docker exec -i <container> /app/.venv/bin/python - < tools/atelier/check_rdl.py
"""
import sys

sys.path.insert(0, "/app/pythonpath")
from sqlalchemy import create_engine, text  # noqa: E402

from atelier import calc, exporters, rdl, store  # noqa: E402
from atelier.compiler import Refused, _readable, compile_query  # noqa: E402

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


def box(value, form="", fill="", ink=""):
    style = f"<Style><Format>{form}</Format><Color>{esc(ink)}</Color></Style>" if form or ink else ""
    back = f"<Style><Border><Color>=Nothing</Color></Border><BackgroundColor>{esc(fill)}</BackgroundColor></Style>" if fill else ""
    return f"<CellContents><Textbox Name='x'><Paragraphs><Paragraph><TextRuns><TextRun><Value>{esc(value)}</Value>{style}</TextRun></TextRuns></Paragraph></Paragraphs>{back}</Textbox></CellContents>"


def member(head=None, on=None, sort="", filters="", inner="", detail=False):
    g = ""
    if on is not None or detail:
        ge = f"<GroupExpressions><GroupExpression>{esc(on)}</GroupExpression></GroupExpressions>" if on else ""
        g = f"<Group Name='g{abs(hash(on)) % 999}'>{ge}{filters}</Group>"
    h = f"<TablixHeader><Size>1cm</Size>{box(*(head if isinstance(head, tuple) else (head,)))}</TablixHeader>" if head is not None else ""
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


def show(item, view=(NAMES, "select * from t"), code=""):
    """The block of one item, and what it shows: headings, lines, totals."""
    fields = "".join(f"<Field Name='{n}'><DataField>{n}</DataField><TypeName>System.{'Double' if n in ('rate', 'prev') else 'Int32' if n in ('rn', 'week') else 'String'}</TypeName></Field>" for n in NAMES)
    fields += "<Field Name='twice'><Value>=Fields!rate.Value * 2</Value></Field>"
    src = ("<Report><DataSources><DataSource Name='S'><DataSourceReference>S</DataSourceReference></DataSource></DataSources><DataSets>"
           f"<DataSet Name='D'><Query><DataSourceName>S</DataSourceName><CommandText>select * from t</CommandText></Query><Fields>{fields}</Fields></DataSet>"
           "<DataSet Name='O'><Query><DataSourceName>S</DataSourceName><CommandText>select * from o</CommandText></Query><Fields>"
           "<Field Name='town'><DataField>town</DataField><TypeName>System.String</TypeName></Field><Field Name='cap'><DataField>cap</DataField><TypeName>System.Double</TypeName></Field></Fields></DataSet>"
           f"</DataSets><Body><ReportItems>{item}</ReportItems></Body><Code>{code}</Code></Report>")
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
    b.update(heads=heads, rows=rows, totals=totals, said=t.heads, table=t, paint=t.paint)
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


def chart_of(on, label, y, series="", kind="<Type>Column</Type>", names=("",)):
    cat = f"<ChartMember><Group Name='c'><GroupExpressions><GroupExpression>{esc(on)}</GroupExpression></GroupExpressions></Group><Label>{esc(label)}</Label></ChartMember>" if on else "<ChartMember><Label/></ChartMember>"
    ser = series or "".join(f"<ChartMember><Label>{n}</Label></ChartMember>" for n in names)
    return (f"<Chart Name='C'><ChartCategoryHierarchy><ChartMembers>{cat}</ChartMembers></ChartCategoryHierarchy><ChartSeriesHierarchy><ChartMembers>{ser}</ChartMembers></ChartSeriesHierarchy><ChartData><ChartSeriesCollection>"
            + "".join(f"<ChartSeries Name='r'><ChartDataPoints><ChartDataPoint><ChartDataPointValues><Y>{esc(v)}</Y></ChartDataPointValues></ChartDataPoint></ChartDataPoints>{kind}</ChartSeries>" for v in y)
            + "</ChartSeriesCollection></ChartData><DataSetName>D</DataSetName></Chart>")


NB = "Public Function Nb(ByVal items As Object()) As Integer\nIf items Is Nothing Then Return 0\nReturn items.Length\nEnd Function"
SET = '=Code.Nb(LookupSet(Fields!city.Value, Fields!town.Value, Fields!cap.Value, "O"))'
b = show(chart_of(f("city"), f("city"), [SET]), code=NB)          # O holds Casa twice, Fes once
ok("the lines found in another query are counted, none is 0", b["rows"] == [["Agadir", 0], ["Casa", 2], ["Fes", 1], ["Rabat", 0]] and not b["notes"], (b["rows"], b["notes"]))
look = next(c for c in b["columns"] if c.get("lookup"))
look["lookup"]["filters"] = [{"name": "cap", "op": ">", "value": "5"}]
ok("a count and its filters survive the builder and the file", store._read_column(look)["lookup"] == look["lookup"], store._read_column(look))
b = show(chart_of(f("city"), f("city"), [SET]), code=NB.replace("items.Length", "items.Length + 1"))
ok("another function than a count is not taken for one", bool(b["notes"]), b["notes"])

b = show(chart_of(f("day"), '=Format(CDate(Fields!day.Value), "dd/MM")', ["=Sum(Fields!rate.Value)"]))
ok("the axis reads as the label says, in the order of the days, and the database still groups", b["rows"] == [["01/01", 210], ["02/01", 199]] and "group" not in b, (b["rows"], b.get("group")))
zone = f"<ChartMember><Group Name='s'><GroupExpressions><GroupExpression>{f('zone')}</GroupExpression></GroupExpressions></Group><Label>=First(Fields!grp.Value)</Label></ChartMember>"
b = show(chart_of(f("day"), '=Left(Fields!day.Value, 7)', ["=Sum(Fields!rate.Value)"], zone))
# both days read 2026-01, both zones start with HW: 4 different sums, none may hide another
ok("two groups that read the same stay two", b["heads"][1:] == ["HW", "HW"] and b["rows"] == [["2026-01", 140, 70], ["2026-01", 139, 60]], (b["heads"], b["rows"]))
ok("and so in a saved report", store._read_pivot(b["pivot"], [c["name"] for c in b["columns"]]) == b["pivot"], b["pivot"])

b = show(chart_of("", "", ["=Sum(Fields!rate.Value)", "=Sum(Fields!prev.Value)"], kind="<Type>Shape</Type><Subtype>Pyramid</Subtype>", names=("Taux", "Avant")))
ok("a pyramid is a pyramid", b["chart"]["type"] == "pyramid" and b["rows"] == [[409, 450]] and not b["notes"], (b["chart"], b["rows"]))

words = ("<Textbox Name='CardTitle'><Paragraphs><Paragraph><TextRuns><TextRun><Value>Contrôle</Value><Style><FontSize>20pt</FontSize></Style></TextRun></TextRuns></Paragraph></Paragraphs></Textbox>"
         "<Textbox Name='CardResult'><Paragraphs>" + "".join(f"<Paragraph><TextRuns><TextRun><Value>{esc(v)}</Value></TextRun></TextRuns></Paragraph>" for v in
         ('=IIF(First(Fields!rn.Value, "D") = 2, "bon", "mauvais")', '=First(Fields!city.Value, "D")')) + "</Paragraphs></Textbox>")
b = show(words)
ok("a report of text boxes shows what they show, on one line", b["rows"] == [["bon", "Casa"]] and b["title"] == "Contrôle", (b["title"], b["rows"], b["notes"]))
b = show("<Textbox Name='T'><Paragraphs/></Textbox>")
ok("a report with an empty page shows what its queries return", b["title"] == "D" and len(b["rows"]) == 7 and len(b["heads"]) == 8, (b["title"], b["heads"]))

ok("WHERE written twice is once, and not in a text or a comment", rdl._one_where("select 'where where' -- where where\nfrom t WHERE  where a = 1") == "select 'where where' -- where where\nfrom t WHERE a = 1")
J = "select * from t c PARTITION BY (c.a, c.b)\nRIGHT OUTER JOIN g ON c.a = g.a"
ok("the check reads an Oracle partitioned join without its words", _readable(J, "oracle").split() == J.replace("PARTITION BY (c.a, c.b)", "").split() and len(_readable(J, "oracle")) == len(J))
for what, sql in (("a function", "t PARTITION BY (f(a)) RIGHT JOIN g"), ("a query", "t PARTITION BY (select 1) LEFT JOIN g"), ("a text", "'PARTITION BY (a) LEFT JOIN'"),
                  ("a window", "sum(x) over (PARTITION BY (a))"), ("a comment", "-- PARTITION BY (a) LEFT JOIN\n")):
    ok(f"{what} in its place is left for the check to judge", _readable(sql, "oracle") == sql)
kept = _readable("-- x\nt PARTITION BY (a\n) LEFT JOIN g", "oracle")
ok("no line break goes, so nothing slides into a comment", kept.count("\n") == 2, kept)
ok("elsewhere than Oracle nothing changes", _readable(J, "hive") == J)

view = {"view_id": "rdl.q_x", "columns": [{"name": "a", "type": "number", "aggs": ["sum"]}, {"name": "k", "type": "string", "aggs": []}], "max_rows": 10000}
t = calc.Table(view, [{"name": "k"}, {"name": "a", "agg": "sum"}], group=["k"])
try:
    t.finish([["x", 1]], None, True)
    ok("a sum over cut lines is refused", False)
except Refused as exc:
    ok("a sum over cut lines is refused", "plus de 50\u202f000" in exc.message, exc.message)

# ── colours ──
GOLD, LIME, RED, DARK = "#ffd700", "#00ff00", "#ff0000", "#1b2733"


def fills(b, col):
    """What each line shows first, and the colour of its cell under heading `col`."""
    at = [c.get("label") for c in b["table"].shown].index(col)
    return [(r[0], (b["paint"].at(n, at) if b["paint"] else None) or None) for n, r in enumerate(b["rows"])]


RATE = '=IIf(Fields!rate.Value < 60, "Gold", IIf(Fields!rate.Value > 95, "Lime", "Transparent"))'
b = show(tablix([["Ville", "Taux"], [f("city"), (f("rate"), "", RATE)]], STATIC + member(detail=True), STATIC * 2))
ok("a background that follows its value; nothing counts for 0, as in SSRS", [x[1] and x[1][0] for x in fills(b, "Taux")] ==
   [None, LIME, GOLD, GOLD, None, GOLD, None] and not b["notes"] and len(b["columns"]) == 2, fills(b, "Taux"))
ok("the text on it can be read", all(x[1] is None or x[1][1] == DARK for x in fills(b, "Taux")), fills(b, "Taux"))

b = show(tablix([["Ville", "Taux"], [f("city"), (f("rate"), "", '=IIf(Fields!prev.Value = 50, "#F00", "White")', '=IIf(Fields!zone.Value Like "Su*", "Navy", "Black")')]],
                STATIC + member(detail=True), STATIC * 2))
ok("a rule on columns the table does not show: read beside, not added", [x[1] for x in fills(b, "Taux")] ==
   [None, None, None, (RED, "#000000"), (None, "#000080"), (None, "#000080"), (RED, "#000080")] and len(b["columns"]) == 2, fills(b, "Taux"))
ok("and the lines keep their two cells", all(len(r) == 2 for r in b["rows"]), b["rows"])

SUM, AVG = "=Sum(Fields!rate.Value)", '=IIf(Avg(Fields!rate.Value) < 65, "Red", "None")'
b = show(tablix([["Ville", "Total"], [f("city"), (SUM, "", AVG)]], STATIC + member(None, f("city")), STATIC * 2))
ok("a table the database groups stays one", "group" not in b and b["columns"][1]["agg"] == "sum", b["columns"])
ok("the colour of an average over a sum", dict((c, x and x[0]) for c, x in fills(b, "Total")) == {"Casa": None, "Rabat": RED, "Agadir": None, "Fes": RED}, fills(b, "Total"))
FIRST = '=IIf(Fields!prev.Value < 60, "Red", "None")'
b = show(tablix([["Ville", "Jour", "Total"], [f("city"), f("day"), (SUM, "", FIRST)]], STATIC + member(None, f("city"), inner=member(None, f("day"))), STATIC * 3))
ok("« the first value » when there is only one", "group" not in b and [x and x[0] for _c, x in fills(b, "Total")].count(RED) == 3 and not b["paint"].lost, fills(b, "Total"))
b = show(tablix([["Ville", "Total"], [f("city"), (SUM, "", FIRST)]], STATIC + member(None, f("city")), STATIC * 2))
ok("and no colour at all when there are several", b["paint"].lost == ["Total"] and not b["paint"].cols and len(b["rows"]) == 4, b["paint"].doc())

b = show(tablix([[(SUM, "", '=IIf(Sum(Fields!rate.Value) < 60, "Gold", "Lime")'), (SUM, "", '=IIf(Sum(Fields!rate.Value) < 100, "Red", "None")')]],
                member((f("city"), "", '=IIf(Fields!zone.Value = "Sud", "Gold", "None")'), f("city")), member("Jour", f("day")) + STATIC, corner=["Ville"]))
t = b["table"]
seen = {t.shown[at]["label"]: {b["paint"].pairs[n][0] for n in cells if n is not None} for at, cells in b["paint"].cols.items()}
ok("a crossed table: the figures, the heading and the fixed column each by their own rule", set().union(*seen.values()) == {GOLD, LIME, RED} and not b["paint"].lost, seen)

b = show(tablix([["Ville", "Taux"], [(f("city"), "", '=IIf(RowNumber(Nothing) Mod 2 = 0, "#EEEEEE", "White")'), f("rate")]], STATIC + member(detail=True), STATIC * 2))
ok("one line in two is left to the table's own style, without a note", b["paint"] is None and not b["notes"], b["notes"])
b = show(tablix([[("Ville", "", '=IIf(Fields!rn.Value = 1, "Red", "None")'), "Taux"], [f("city"), f("rate")]], STATIC + member(detail=True), STATIC * 2))
ok("a coloured heading is said not to be carried", b["paint"] is None and any("couleur" in n for n in b["notes"]), b["notes"])
b = show(tablix([["Ville", "Taux"], [f("city"), (f("rate"), "", '=Code.Shade(1)')]], STATIC + member(detail=True), STATIC * 2))
ok("so is a rule no formula says", any(n.startswith("La couleur de « Taux »") for n in b["notes"]), b["notes"])

from atelier.colours import colour, pair  # noqa: E402
ok("only a colour gets out", [colour(x) for x in ("Gold", " #Fff ", "red;background:url(x)", "url(x)", "#12345", 5, None, "None")] == [GOLD, "#ffffff"] + [None] * 6)
ok("white text on yellow becomes readable", pair("Yellow", "White") == ("#ffff00", DARK) and pair("Navy", None) == ("#000080", "#ffffff"))
c = {"name": "rate", "agg": "none", "label": "Taux", "fill": 'SI([rate] < 60; "Gold")', "ink": '"Red"'}
ok("a file keeps the rules", store._read_column(store._doc_column(c)) == c, store._read_column(store._doc_column(c)))
view = {"view_id": "rdl.q_x", "columns": [{"name": "a", "type": "number", "aggs": ["sum"]}], "max_rows": 10000}
t = calc.Table(view, [{"name": "a", "fill": 'SI([a] < MOYENNE([a]; TOUT); "Red")'}])
t.finish([[1], [5]], None, True)
ok("a colour that reads every line has none once lines were cut", t.paint.lost == ["a"] and not t.paint.cols)
t = calc.Table(view, [{"name": "a", "fill": "SI([gone] < 5; \"Red\")"}])
ok("a broken rule leaves the table standing", t.finish([[1]])[0] == [[1]] and t.paint.lost == ["a"] and "Couleur de" in t.why)

# ── what an SSRS table may read, its empty cells, its figures sent as text ──
from atelier.compiler import most_rows  # noqa: E402
ok("50 000 lines for an SSRS table, fewer if it is very wide or if somebody chose fewer", [
    most_rows(view), most_rows(view, 10000, 10), most_rows(view, 1000), most_rows(view, 10000, 50), most_rows(view, 10000, 250),
    most_rows(dict(view, max_rows=5000), 10000)] == [50000, 50000, 1000, 20000, 10000, 5000])
ok("10 000 for any other", [most_rows({"view_id": "bi.x", "max_rows": m}, n) for m, n in ((10000, 10000), (90000, 50000), (500, None))] == [10000, 10000, 500])
view = {"view_id": "rdl.q_x", "max_rows": 10000, "columns": [{"name": n, "type": t, "aggs": ["max"]} for n, t in (("l", "string"), ("d", "number"), ("v", "number"), ("w", "number"))]}
cols = [{"name": "l"}, {"name": "d"}, {"name": "v", "fill": 'SI(VIDE([v]); "Silver"; SI([v] < 5; "Lime"))'}, {"name": "w", "fill": 'SI([w] < 5; "Lime")'}]
cross = {"rows": ["l"], "cols": ["d"], "values": ["v", "w"]}
t = calc.Table(view, cols, pivot=cross)
rows, _t, _c = t.finish([["01", "2026", "7", "1"], ["01", "2027", "3", "1.50"], ["02", "2026", ".5", "1"]])
ok("figures sent as text become numbers, codes and headings stay", rows == [["01", "2026", 7, "1"], ["01", "2027", 3, "1.50"], ["02", "2026", .5, "1"]], rows)
ok("an empty cell wears what its rule says of an empty one, nothing otherwise", t.paint.empty == {2: ("#c0c0c0", DARK)} and t.paint.doc()["empty"], t.paint.empty)
_h, out, _s, came = exporters._crossed(t.shown, rows, cross)
ok("found again in the crossed layout", out[1] == ["02", .5, "1", None, None] and [t.paint.at(*x) for x in came[1][3:]] == [("#c0c0c0", DARK), None], came)
rows = [[v] for v in ("0042", "1")]
calc.as_figures(rows, 0)
ok("one code keeps the whole column as text", rows == [["0042"], ["1"]])
ok("no line, no crash", calc.Table(view, cols, pivot=cross).finish([])[0] == [])
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
