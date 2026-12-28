"""The reports' cache, end to end, on a report whose query answers something new each time it really runs.

Read twice, read by somebody else, asked again by an administrator, exported, asked by the morning run. Host, needs openpyxl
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


def night(slug):
    """The morning run, for this report alone, as the kit's own account."""
    code = f"""
import sys; sys.path.insert(0, '/app/pythonpath')
from atelier import cache, refresh
real = cache.Cache().store
class Only:
    def hgetall(self, k): return {{f: v for f, v in real.hgetall(k).items() if b'{slug}' in v}}
    def __getattr__(self, n): return getattr(real, n)
print('DID', refresh.run(Only(), now_only=True))
"""
    out = subprocess.run(["docker", "exec", "-i", BOX, "/app/.venv/bin/python", "-"], input=code, capture_output=True, text=True, encoding="utf8", timeout=90)
    return out.stdout + out.stderr[-800:]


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
    ok("a fresh reading is not theirs to ask", stamp(team("POST", "run", dict(q, fresh=0))) == stamp(first))
    ok("and the page does not offer it", 'id="fresh"' in admin.page("/sharpsight/atelier/lire/" + slug) and 'id="fresh"' not in team.page("/sharpsight/atelier/lire/" + slug))
    again = admin("POST", "run", dict(q, fresh=0))
    ok("an administrator's is", stamp(again) != stamp(first) and again["read_at"] >= first["read_at"])
    book = openpyxl.load_workbook(io.BytesIO(admin("POST", "export", {"format": "xlsx", "state": json.dumps({"report": slug, "given": {"Jour": today}, "chosen": []})}, form=True)))
    state = " ".join(str(c) for r in book.worksheets[0].iter_rows(values_only=True) for c in r if c)
    ok("the workbook has what the screen shows, and when it was read", book.worksheets[1]["B2"].value == stamp(again) and "Données lues le" in state, (book.worksheets[1]["B2"].value, state))
    alone = admin("POST", "export", {"format": "csv", "state": json.dumps(dict(q, name="Essai"))}, form=True).decode("utf8")
    ok("so has the table alone", stamp(again) in alone and "Données lues le" in alone, alone[:400])
    other = admin("POST", "run", dict(q, given={"Jour": time.strftime("%Y-%m-%dT00:00:00", time.localtime(time.time() - 86400))}, chosen=["Jour"]))
    ok("another day is another question", len(other.get("rows", [])) == 3, other)
    said = night(slug)
    ok("the morning run signs in and asks both again", "'ok': 2" in said, said)
    after = admin("POST", "run", q)
    ok("the reader finds the morning's answer", stamp(after) != stamp(again) and after["read_at"] >= again["read_at"], (after, again))
    kept = subprocess.run(["docker", "exec", BOX, "/app/.venv/bin/python", "-c", "import os,redis;r=redis.from_url(os.environ['SUPERSET_REDIS_URL']);"
                           f"[print(v.decode()) for v in r.hgetall('atelier_cache:requests').values() if b'{slug}' in v]"], capture_output=True, text=True, encoding="utf8").stdout
    kept = [json.loads(x) for x in kept.splitlines()]
    ok("a usual answer is not written down, a chosen one is", sorted(len(e["body"]["given"]) for e in kept) == [0, 1], kept)
    # an Oracle view, read as the page of a report reads it: refused before any connection
    far = next((v for v in team("GET", "catalogue")["views"] if "oracle" in str(v["kind"]).lower() and not v["asks"]), None)
    if far:
        began = time.time()
        r = team("POST", "run", {"view": far["id"], "columns": [{"name": team("GET", "views?seule=" + far["id"])["views"][0]["columns"][0]["name"], "agg": "none"}], "limit": 5, "chosen": []})
        ok("Oracle is not asked because somebody opened a report", r.get("wait") and "pas encore en cache" in r["error"] and time.time() - began < 5, r)
    else:
        print("SKIP  no Oracle view this account may read")
finally:
    admin("DELETE", "reports/" + slug)
    subprocess.run(["docker", "exec", BOX, "/app/.venv/bin/python", "-c", "import os,redis;r=redis.from_url(os.environ['SUPERSET_REDIS_URL']);"
                    f"[r.hdel('atelier_cache:requests',k) for k,v in r.hgetall('atelier_cache:requests').items() if b'{slug}' in v]"], capture_output=True)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
