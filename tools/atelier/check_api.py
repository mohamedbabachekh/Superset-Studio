"""End-to-end checks of the Atelier's API, against the running dev kit.

    DEVKIT_ADMIN_PASSWORD=... python tools/atelier/check_api.py

It republishes the two `rapports.*` views from their registry contracts (labels, units, notes, calculations),
then checks results, refusals, totals, exports and saved reports. It deletes the report it creates.
Needs: requests, pyyaml, openpyxl.
"""
import csv, io, json, os, pathlib, re, sys
import openpyxl, requests, yaml

BASE = "http://127.0.0.1:3002"
API = BASE + "/sharpsight/atelier/api/"
REG = "rapports.v_qualite_region_jour"
SITE = "rapports.v_qualite_site_jour"
ROOT = pathlib.Path(__file__).resolve().parents[2]
bad = 0


def ok(name, cond, saw=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"   saw: {str(saw)[:300]}"))


s = requests.Session()
page = s.get(BASE + "/login/").text
tok = re.search(r'name="csrf_token"[\s\S]{0,80}?value="([^"]+)"', page).group(1)
s.post(BASE + "/login/", data={"csrf_token": tok, "username": os.environ.get("DEVKIT_ADMIN_USER", "admin"),
                               "password": os.environ["DEVKIT_ADMIN_PASSWORD"]})
html = s.get(BASE + "/sharpsight/atelier/").text
CSRF = re.search(r'id="csrf_token"[^>]*value="([^"]+)"', html).group(1)
s.headers["X-CSRFToken"] = CSRF
ok("font survives in the stylesheet", "&#39;" not in re.search(r'id="ss-atelier-style">([\s\S]*?)</style>', html).group(1))

for vid in (REG, SITE):
    doc = yaml.safe_load((ROOT / "governance/registry/views" / f"{vid}.yaml").read_text("utf8"))
    v = next(x for x in s.get(API + "published").json()["views"] if x["view_id"] == vid)
    given = {c["name"]: c for c in doc["columns"]}
    d = s.get(API + f"sources/{v['database_id']}/describe",
              params={"schema": v["schema_name"], "name": v["object_name"]}).json()
    cols = []
    for c in d["columns"]:
        g = given.get(c["name"])
        c["hidden"] = g is None
        if g:
            c.update(label=g["label"], unit=g.get("unit"), note=(g.get("note") or "").strip() or None,
                     decimals=g.get("decimals", 0), scale=g.get("scale"), aggs=g.get("agg") or [])
        cols.append(c)
    r = s.post(API + "published", json={
        "database_id": v["database_id"], "schema_name": v["schema_name"], "object_name": v["object_name"],
        "label": doc["view"]["label"], "description": " ".join(doc["view"]["description"].split()),
        "certified": doc["view"]["certified"], "exportable": True, "max_rows": doc["limits"]["max_rows"],
        "deny_raw_over": doc["limits"]["deny_raw_over"], "row_estimate": d["row_estimate"], "columns": cols})
    ok(f"publish {vid}", r.ok, r.text)


def run(view, cols, **kw):
    r = s.post(API + "run", json={"view": view, "columns": cols, **kw})
    return r.status_code, r.json()


C = lambda n, a="none": {"name": n, "agg": a}
code, j = run(REG, [C("region"), C("active_users", "sum"), C("qoe_score", "avg")], totals=True, limit=1000)
ok("16 regions, true totals", code == 200 and len(j["rows"]) == 16 and not j["truncated"], j)
ok("total = sum of rows", j["totals"][0] is None and round(sum(r[1] for r in j["rows"])) == round(j["totals"][1]), j["totals"])
whole = j["totals"][1]
code, j = run(REG, [C("region"), C("active_users", "sum")], totals=True, limit=5)
ok("cut at 5, total still whole", len(j["rows"]) == 5 and j["truncated"] and j["totals"][1] == whole, j)
code, j = run(REG, [C("region"), C("active_users", "sum")], limit=16)
ok("exactly at the limit is not cut", len(j["rows"]) == 16 and not j["truncated"], j)
code, j = run(REG, [C("rat")])
ok("one text column gives distinct values", len(j["rows"]) == 4, j)
code, j = run(REG, [C("qoe_score", "avg")])
ok("one calculation alone", code == 200 and len(j["rows"]) == 1, j)
code, j = run(SITE, [C("date"), C("site_id"), C("active_users")], limit=999999)
ok("10 000 row ceiling", len(j["rows"]) == 10000 and j["truncated"] and j["cap"] == 10000, len(j.get("rows", [])))
code, j = run(REG, [C("region")], filters=[{"name": "rat", "op": "~", "value": "4g"}], sort=[{"name": "region", "dir": "desc"}])
ok("contains ignores case, sort applies", j["rows"] and j["rows"] == sorted(j["rows"], reverse=True), j)
code, j = run(REG, [C("region")], filters=[{"name": "region", "op": "=", "value": "x' or '1'='1"}])
ok("injected value is only a value", code == 200 and j["rows"] == [], j)
code, j = run(REG, [C("date")], filters=[{"name": "date", "op": "between", "value": ["2026-08-01", "2026-08-03"]}])
ok("date range", len(j["rows"]) == 3, j)
for name, view, cols, flt in [
    ("sum over a score", REG, [C("qoe_score", "sum")], []),
    ("unknown column", REG, [C("region_iso; drop table x")], []),
    ("hidden column", REG, [C("loaded_at")], []),
    ("unpublished view", "public.ab_user", [C("password")], []),
    ("text in a numeric filter", REG, [C("region")], [{"name": "active_users", "op": ">", "value": "abc"}]),
    ("201 values", REG, [C("region")], [{"name": "region", "op": "in", "value": [str(i) for i in range(201)]}]),
]:
    code, j = run(view, cols, filters=flt)
    ok("refused: " + name, code == 400 and "error" in j, (code, j))

state = {"view": REG, "name": "Contrôle été", "columns": [C("region"), C("active_users", "sum"), C("degraded_rate_pct", "avg")],
         "filters": [{"name": "rat", "op": "in", "value": ["4G", "5G"]}], "totals": True, "limit": 1000}
exp = lambda st, f: s.post(API + "export", data={"csrf_token": CSRF, "format": f, "state": json.dumps(st)})
code, j = run(REG, state["columns"], filters=state["filters"], totals=True)
r = exp(state, "xlsx")
wb = openpyxl.load_workbook(io.BytesIO(r.content))
cells = [c for ws in wb for row in ws.iter_rows(values_only=True) for c in row if c is not None]
ok("xlsx has the screen's numbers and total", any(abs(c - j["totals"][1]) < .01 for c in cells if isinstance(c, (int, float)))
   and all(row[0] in cells for row in j["rows"]), cells[:20])
ok("xlsx states it is complete", any("Résultat complet" in str(c) for c in cells), cells[:40])
print("     headers:", [c for c in cells if "Clients actifs" in str(c) or "Taux de" in str(c)])
r = exp(state, "csv")
txt = r.content.decode("utf-8-sig")
ok("csv, French labels", "Clients actifs" in txt and "Région" in txt, txt[:300])
ok("export refuses the same things", exp({**state, "columns": [C("qoe_score", "sum")]}, "xlsx").status_code == 400)

r = s.post(API + "reports", json={"name": "Contrôle été", "state": state}).json()
g = s.get(API + "reports/" + r["slug"]).json()
ok("report saved and reopened", g["state"]["columns"] == state["columns"] and g["stale"] is None, g)
al = s.get(API + "reports", params={"scope": "all"}).json()["reports"]
ok("list of all reports", any(x["slug"] == r["slug"] and x["mine"] and x["published"] and x["view_label"] for x in al), al)
used = next(x for x in s.get(API + "published").json()["views"] if x["view_id"] == REG)
ok("console counts reports", used["reports"] >= 1 and used["database_name"], used)
s.post(API + f"published/{REG}/enabled", json={"enabled": False})
code, j = run(REG, [C("region")])
g = s.get(API + "reports/" + r["slug"]).json()
d = s.get(API + f"sources/{used['database_id']}/describe", params={"schema": "rapports", "name": "v_qualite_region_jour"}).json()
s.post(API + f"published/{REG}/enabled", json={"enabled": True})
ok("withdrawn view: refused, report says so", code == 400 and g["stale"], (code, g.get("stale")))
ok("withdrawn view keeps its settings", d.get("existing", {}).get("enabled") is False and any(c["label"] == "Région" for c in d["columns"]), d.get("existing"))
ok("published again", run(REG, [C("region")])[0] == 200)
ok("report deleted", s.delete(API + "reports/" + r["slug"]).json()["ok"] and s.get(API + "reports/" + r["slug"]).status_code == 404)
a = requests.get(API + "views")
ok("anonymous refused", a.status_code == 401, a.status_code)
print("reports left:", [(x["slug"], x["name"]) for x in s.get(API + "reports").json()["reports"]])
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
