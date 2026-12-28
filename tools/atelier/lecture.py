"""The reports' cache, end to end, on a report whose query answers something new each time it really runs.

Read twice, read by somebody else, asked again by them, exported, and read again the next day. Host, needs openpyxl
and pyyaml:  DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… python tools/atelier/lecture.py
"""
import http.cookiejar
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import openpyxl
import yaml

BASE, BOX, bad = "http://127.0.0.1:3002", "sharpsight-superset-devkit-superset-devkit-1", 0


def ok(what, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {str(extra)[:600]}"), flush=True)


def box(code):
    out = subprocess.run(["docker", "exec", BOX, "/app/.venv/bin/python", "-c", code], capture_output=True, text=True, encoding="utf8", timeout=60)
    if out.returncode:
        raise RuntimeError(out.stderr[-600:])


class Person:
    def __init__(self, name, word):
        self.web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        page = self.web.open(BASE + "/login/", timeout=60).read().decode()
        self.web.open(BASE + "/login/", urllib.parse.urlencode({"username": name, "password": word, "csrf_token": re.search(
            r'name="csrf_token"[^>]*value="([^"]+)"', page)[1]}).encode(), timeout=60).read()
        self.token = re.search(r'id="csrf_token"[^>]*value="([^"]+)"', self.page("/sharpsight/atelier/"))[1]

    def page(self, path):
        return self.web.open(BASE + path, timeout=60).read().decode()

    def __call__(self, method, path, body=None, form=False):
        data = None if body is None else (urllib.parse.urlencode(dict(body, csrf_token=self.token)) if form else json.dumps(body)).encode()
        q = urllib.request.Request(BASE + "/sharpsight/atelier/api/" + path, data, {"X-CSRFToken": self.token, "Referer": BASE + "/",
                                   "Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}, method=method)
        try:
            raw = self.web.open(q, timeout=90).read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
        try:
            return json.loads(raw)
        except ValueError:
            return raw


admin, team = Person(os.environ["DEVKIT_ADMIN_USER"], os.environ["DEVKIT_ADMIN_PASSWORD"]), Person("analyste", "Analyste2026")
db = next(v for v in admin("GET", "published")["views"] if (v.get("view_id") or v.get("id")) == "rapports.v_qualite_region_jour")["database_id"]
cell = lambda f: f"<TablixCell><CellContents><Textbox Name='t{f}'><Paragraphs><Paragraph><TextRuns><TextRun><Value>=Fields!{f}.Value</Value></TextRun></TextRuns></Paragraph></Paragraphs></Textbox></CellContents></TablixCell>"  # noqa: E731
xml = f"""<?xml version='1.0' encoding='utf-8'?>
<Report xmlns='http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition' xmlns:rd='http://schemas.microsoft.com/SQLServer/reporting/reportdesigner'>
<DataSources><DataSource Name='S'><DataSourceReference>/ESSAI_ECARTS</DataSourceReference></DataSource></DataSources>
<DataSets><DataSet Name='D'><Query><DataSourceName>S</DataSourceName><CommandText>select d::date as jour, clock_timestamp()::text || ' {int(time.time())}' as lu from generate_series(current_date - 3, current_date, interval '1 day') as d</CommandText></Query>
<Fields><Field Name='jour'><DataField>jour</DataField><rd:TypeName>System.DateTime</rd:TypeName></Field><Field Name='lu'><DataField>lu</DataField><rd:TypeName>System.String</rd:TypeName></Field></Fields></DataSet></DataSets>
<ReportSections><ReportSection><Body><ReportItems><Tablix Name='T'><TablixBody><TablixRows><TablixRow><TablixCells>{cell('jour')}{cell('lu')}</TablixCells></TablixRow></TablixRows></TablixBody>
<TablixColumnHierarchy><TablixMembers><TablixMember/><TablixMember/></TablixMembers></TablixColumnHierarchy><TablixRowHierarchy><TablixMembers><TablixMember><Group Name='Details'/></TablixMember></TablixMembers></TablixRowHierarchy>
<DataSetName>D</DataSetName><Top>1cm</Top><Left>1cm</Left></Tablix></ReportItems></Body></ReportSection></ReportSections></Report>"""
got = admin("POST", "rdl/import", {"files": [{"path": "Contrôle/Essai cache.rdl", "xml": xml}], "sources": {"ESSAI_ECARTS": db}})["files"][0]
slug = got["slug"]
try:
    doc = yaml.safe_load(admin("GET", f"reports/{slug}/bundle"))
    doc["reports"][0]["parameters"] = [{"name": "Jour", "type": "date", "default": ["AUJOURDHUI()"]}]
    doc["reports"][0]["blocks"][0]["filters"] = [{"name": "jour", "op": "<=", "value": {"formula": 'PARAMETRE("Jour")'}}]
    put = admin("POST", "reports/import", {"yaml": yaml.safe_dump(doc, allow_unicode=True), "replace": True})
    block = admin("GET", "reports/" + slug)["state"]["blocks"][0]
    today = admin("POST", f"reports/{slug}/params", {"given": {}, "chosen": []})["params"][0]["value"]
    q = dict({k: block[k] for k in ("view", "columns", "filters") if k in block}, limit=10000, of=slug, given={"Jour": today}, chosen=[])
    stamp = lambda r: r["rows"][0][-1] if r.get("rows") else r  # noqa: E731
    first = admin("POST", "run", q)
    admin("POST", f"reports/{slug}/shared", {"shared": True})
    ok("a first reading, with its date", len(first.get("rows", [])) == 4 and abs(first["read_at"] - time.time()) < 60, (put, first))
    ok("a second one asks nothing of the base", stamp(admin("POST", "run", q)) == stamp(first))
    ok("a colleague is served the same", stamp(team("POST", "run", dict(q))) == stamp(first), team("POST", "run", q))
    again = team("POST", "run", dict(q, fresh=0))
    ok("a fresh reading is theirs to ask", stamp(again) != stamp(first) and again["read_at"] >= first["read_at"], again)
    ok("and everybody gets it", stamp(admin("POST", "run", q)) == stamp(again))
    ok("the page offers it to both", all('id="fresh"' in who.page("/sharpsight/atelier/lire/" + slug) for who in (admin, team)))
    book = openpyxl.load_workbook(io.BytesIO(admin("POST", "export", {"format": "xlsx", "state": json.dumps({"report": slug, "given": {"Jour": today}, "chosen": []})}, form=True)))
    state = " ".join(str(c) for r in book.worksheets[0].iter_rows(values_only=True) for c in r if c)
    ok("the workbook has what the screen shows, and when it was read", book.worksheets[1]["B2"].value == stamp(again) and "Données lues le" in state, (book.worksheets[1]["B2"].value, state))
    alone = admin("POST", "export", {"format": "csv", "state": json.dumps(dict(q, name="Essai"))}, form=True).decode("utf8")
    ok("so has the table alone", stamp(again) in alone and "Données lues le" in alone, alone[:400])
    other = admin("POST", "run", dict(q, given={"Jour": time.strftime("%Y-%m-%dT00:00:00", time.localtime(time.time() - 86400))}, chosen=["Jour"]))
    ok("another day is another question", len(other.get("rows", [])) == 3, other)
    box(f"import sys,time; sys.path.insert(0,'/app/pythonpath'); from atelier import cache; c=cache.Cache(); s=c.store\n"
        f"for k in list(s.scan_iter(cache.DATA+'*')):\n e=cache.unpack(s.get(k))\n"
        f" if abs(e[4]-{again['read_at']})<2: e[4]-=86400; s.set(k,cache.pack(*e),ex=3600)")
    after = team("POST", "run", q)
    ok("the first opening of the next day reads the source again", stamp(after) != stamp(again) and time.time() - after["read_at"] < 60, (after, again))
    ok("the second does not", stamp(admin("POST", "run", q)) == stamp(after))
finally:
    admin("DELETE", "reports/" + slug)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
