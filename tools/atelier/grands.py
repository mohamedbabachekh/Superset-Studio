"""Long SSRS tables, end to end: a cross-table over 18,000 lines opens whole. With GRANDS_TOUT=1, one over 50,000 is cut and
says so: keep that for a machine with a few GB free, it brought a laptop down (2026-12-28).

Also: the days without a reading wear what the author's rule says of an empty cell, and a figure the source sends as
text comes out as a number, on the page and in the workbook. Runs on the host, needs openpyxl and pyyaml:
  DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… python tools/atelier/grands.py
"""
import http.cookiejar
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import openpyxl
import yaml

BASE, bad = "http://127.0.0.1:3002", 0
web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def ok(what, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {str(extra)[:600]}"), flush=True)


page = web.open(BASE + "/login/", timeout=60).read().decode()
web.open(BASE + "/login/", urllib.parse.urlencode({
    "username": os.environ["DEVKIT_ADMIN_USER"], "password": os.environ["DEVKIT_ADMIN_PASSWORD"],
    "csrf_token": re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page)[1]}).encode(), timeout=60).read()
TOKEN = re.search(r'id="csrf_token"[^>]*value="([^"]+)"', web.open(BASE + "/sharpsight/atelier/", timeout=60).read().decode())[1]


def api(method, path, body=None, form=False):
    data = None if body is None else (urllib.parse.urlencode(dict(body, csrf_token=TOKEN)) if form else json.dumps(body)).encode()
    q = urllib.request.Request(BASE + "/sharpsight/atelier/api/" + path, data, {
        "Content-Type": "application/x-www-form-urlencoded" if form else "application/json", "X-CSRFToken": TOKEN, "Referer": BASE + "/"}, method=method)
    try:
        raw = web.open(q, timeout=240).read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def box(value, style=""):
    return f"<CellContents><Textbox Name='x'><Paragraphs><Paragraph><TextRuns><TextRun><Value>{value}</Value></TextRun></TextRuns></Paragraph></Paragraphs>{style}</Textbox></CellContents>"


def rdl(links):
    """Seven days for each link; one link in ten has no reading on the first day."""
    head = lambda f: f"<TablixHeader><Size>1cm</Size>{box(f'=Fields!{f}.Value')}</TablixHeader>"  # noqa: E731
    group = lambda f, inner: f"<TablixMember><Group Name='g{f}'><GroupExpressions><GroupExpression>=Fields!{f}.Value</GroupExpression></GroupExpressions></Group>{head(f)}{inner}</TablixMember>"  # noqa: E731
    rule = ('=IIf(IsNothing(Max(Fields!charge.Value)), "#EEF2F7", IIf(Max(Fields!charge.Value) &gt;= 95, "Red", "Green"))')
    fields = "".join(f"<Field Name='{n}'><DataField>{n}</DataField><rd:TypeName>System.{t}</rd:TypeName></Field>"
                     for n, t in (("lien", "String"), ("bande", "Decimal"), ("jour", "DateTime"), ("charge", "Decimal")))
    return f"""<?xml version='1.0' encoding='utf-8'?>
<Report xmlns='http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition' xmlns:rd='http://schemas.microsoft.com/SQLServer/reporting/reportdesigner'>
<DataSources><DataSource Name='S'><DataSourceReference>/ESSAI_ECARTS</DataSourceReference></DataSource></DataSources>
<DataSets><DataSet Name='D'><Query><DataSourceName>S</DataSourceName><CommandText>select lpad(n::text, 5, '0') as lien, (n * 1000)::text as bande, d::date as jour, (n * 7 + extract(day from d)::int) % 100 as charge
from generate_series(1, {links}) as n cross join generate_series(timestamp '2026-12-21', timestamp '2026-12-27', interval '1 day') as d
where not (n % 10 = 0 and d = timestamp '2026-12-21')</CommandText></Query><Fields>{fields}</Fields></DataSet></DataSets>
<ReportSections><ReportSection><Body><ReportItems><Tablix Name='T'><TablixBody><TablixRows><TablixRow><TablixCells><TablixCell>{box("=Max(Fields!charge.Value)", f"<Style><BackgroundColor>{rule}</BackgroundColor></Style>")}</TablixCell></TablixCells></TablixRow></TablixRows></TablixBody>
<TablixColumnHierarchy><TablixMembers>{group("jour", "")}</TablixMembers></TablixColumnHierarchy>
<TablixRowHierarchy><TablixMembers>{group("lien", "<TablixMembers>" + group("bande", "") + "</TablixMembers>")}</TablixMembers></TablixRowHierarchy>
<DataSetName>D</DataSetName><Top>1cm</Top><Left>1cm</Left></Tablix></ReportItems></Body></ReportSection></ReportSections></Report>"""


LINKS = 2600
LINES = LINKS * 7 - LINKS // 10
db = next(v for v in api("GET", "published")["views"] if (v.get("view_id") or v.get("id")) == "rapports.v_qualite_region_jour")["database_id"]
got = api("POST", "rdl/import", {"files": [{"path": "Contrôle/Essai long.rdl", "xml": rdl(LINKS)}, {"path": "Contrôle/Essai trop long.rdl", "xml": rdl(7300)}],
                                 "sources": {"ESSAI_ECARTS": db}})["files"]
try:
    ok("both come over", [g["status"] for g in got] == ["ok", "ok"], got)
    long, over = (api("GET", "reports/" + g["slug"])["state"]["blocks"][0] for g in got)
    began = time.time()
    r = api("POST", "run", long)
    print(f"     {LINES} lines in {time.time() - began:.1f} s")
    ok("every line is there", len(r.get("rows", [])) == LINES and not r["truncated"] and r["cap"] == 50000, r.get("error") or (len(r["rows"]), r["cap"]))
    at = {n: i for i, n in enumerate(r["columns"])}
    ok("a figure sent as text is a number, a code is not", all(isinstance(x[at["bande"]], int) and isinstance(x[at["lien"]], str) for x in r["rows"]), r["rows"][0])
    ok("the page is told what an empty cell wears", [p[0] for p in r["paint"]["empty"].values()] == ["#eef2f7"], r["paint"]["empty"])
    few = api("POST", "run", dict(long, columns=[c for c in long["columns"] if not c.get("agg") or c["agg"] == "none"], pivot=None, group=None, limit=1000))
    ok("a lower limit still counts", len(few.get("rows", [])) == 1000 and few["truncated"] and few["cap"] == 1000, few.get("error") or few.get("cap"))
    # a choice made in the database, and a search the reader may leave empty
    doc = yaml.safe_load(api("GET", f"reports/{got[0]['slug']}/bundle"))
    doc["reports"][0]["parameters"] = [
        {"name": "Liens", "type": "text", "multi": True, "options": ["00001", "00002", "00010"], "default": ['"00001"', '"00010"']},
        {"name": "Recherche", "type": "text", "optional": True}]
    doc["reports"][0]["blocks"][0]["filters"] = [{"name": "lien", "op": "in", "value": {"formula": 'PARAMETRE("Liens")'}},
                                                 {"name": "lien", "op": "~", "value": {"formula": 'PARAMETRE("Recherche")'}}]
    api("POST", "reports/import", {"yaml": yaml.safe_dump(doc, allow_unicode=True), "replace": True})
    chosen = api("GET", "reports/" + got[0]["slug"])["state"]["blocks"][0]
    seen = lambda given: sorted({x[0] for x in api("POST", "run", dict(chosen, of=got[0]["slug"], given=given)).get("rows", [])})  # noqa: E731
    ok("the usual choice, the search left empty", seen({}) == ["00001", "00010"], seen({}))
    ok("other choices and a search", seen({"Liens": ["00001", "00002", "00010"], "Recherche": "010"}) == ["00010"], seen({"Recherche": "010"}))
    back = api("POST", "reports/import", {"yaml": yaml.safe_dump(dict(doc, reports=[dict(doc["reports"][0], parameters=[], blocks=[dict(doc["reports"][0]["blocks"][0], filters=[])])]), allow_unicode=True), "replace": True})
    ok("and without the questions, whole again", back.get("written") and not api("GET", "reports/" + got[0]["slug"])["state"].get("params"), back)
    if os.environ.get("GRANDS_TOUT"):
        cut = api("POST", "run", over)
        ok("past 50 000 it is cut, and says so", len(cut.get("rows", [])) == 50000 and cut["truncated"] and cut["cap"] == 50000, cut.get("error") or cut.get("cap"))
    out = api("POST", "export", {"format": "xlsx", "state": json.dumps({"report": got[0]["slug"]})}, form=True)
    lines = list(openpyxl.load_workbook(io.BytesIO(out)).worksheets[1].iter_rows(min_row=2))
    ok("Excel has every link", len(lines) == LINKS, len(lines))
    want = lambda v: "eef2f7" if v is None else "ff0000" if v >= 95 else "008000"  # noqa: E731
    ok("Excel: each cell by its own figure, empty ones included", all(
        (c.fill.fgColor.rgb[-6:].lower() if c.fill.fill_type else None) == want(c.value) for x in lines for c in x[2:9])
        and sum(c.value is None for x in lines for c in x[2:9]) == LINKS // 10)
    ok("Excel: the text figure adds up", sum(x[1].value for x in lines) == 1000 * LINKS * (LINKS + 1) // 2 and lines[0][0].value == "00001", [c.value for c in lines[0]])
    alone = api("POST", "export", {"format": "csv", "state": json.dumps(dict(long, name="Essai"))}, form=True)
    ok("the table alone, as CSV, is complete", isinstance(alone, bytes) and alone.count(b"\n") >= LINES and "limité aux" not in alone.decode("utf8"), alone[-300:] if isinstance(alone, bytes) else alone)
finally:
    for g in got:
        if g.get("slug"):
            api("DELETE", "reports/" + g["slug"])
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
