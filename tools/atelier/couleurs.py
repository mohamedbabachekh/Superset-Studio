"""Coloured tables, end to end: fixtures/couleurs.rdl is imported, run, exported, sent out as YAML and taken back.

The colour each cell should have is worked out again here from the figure the cell shows, and compared with what the
page receives and with the fill of the same cell in the workbook. Runs on the host, needs openpyxl:
  DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… python tools/atelier/couleurs.py [where to keep the workbook]
"""
import http.cookiejar
import io
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import openpyxl

BASE = "http://127.0.0.1:3002"
web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
bad = 0


def ok(what, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"  — {str(extra)[:900]}"))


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
        raw = web.open(q, timeout=90).read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
    try:
        return json.loads(raw)
    except ValueError:
        return raw


own = lambda v: "ffd700" if v < 300 else "00ff00" if v > 800 else None  # noqa: E731
SUD = ("Marrakech", "Agadir")
xml = (pathlib.Path(__file__).parent / "fixtures" / "couleurs.rdl").read_text(encoding="utf8")
db = next(v for v in api("GET", "published")["views"] if (v.get("view_id") or v.get("id")) == "rapports.v_qualite_region_jour")["database_id"]
got = api("POST", "rdl/import", {"files": [{"path": "Contrôle/Essai couleurs.rdl", "xml": xml}], "sources": {"ESSAI_ECARTS": db}})["files"][0]
ok("it comes over with nothing missing", got["status"] == "ok", got)
slug = got["slug"]
try:
    blocks = api("GET", "reports/" + slug)["state"]["blocks"]
    runs = [api("POST", "run", b) for b in blocks]
    ok("the five tables run", all("rows" in r for r in runs), [r.get("error") for r in runs])
    ok("none lost a colour", all(r["paint"] and not r["paint"]["lost"] for r in runs), [r["paint"] for r in runs])

    def worn(i, line, name):
        p, at = runs[i]["paint"], str(runs[i]["columns"].index(name))
        n = (p["cols"].get(at) or [None] * (line + 1))[line]
        return (None, None) if n is None else tuple(x and x[1:] for x in p["pairs"][n])

    def cells(i, name):
        at = runs[i]["columns"].index(name)
        return [(n, r[at], r) for n, r in enumerate(runs[i]["rows"])]
    ok("each reading by its own value", len(runs[0]["rows"]) == 296 and all(worn(0, n, "trafic")[0] == own(v) for n, v, _r in cells(0, "trafic")))
    ok("the last day in red, on a column that is not shown", all(worn(0, n, "jour")[1] == ("ff0000" if str(v).startswith("2026-07-30") else None) for n, v, _r in cells(0, "jour")))
    mean = {}
    for r in runs[0]["rows"]:
        mean.setdefault(r[0], []).append(r[2])
    ok("a sum coloured by its average", all(worn(1, n, "trafic")[0] == ("ff6347" if sum(mean[r[0]]) / 37 < 400 else None) for n, _v, r in cells(1, "trafic")), runs[1])
    ok("the numbered table", all(worn(2, n, "trafic")[0] == own(v) for n, v, _r in cells(2, "trafic")) and len(runs[2]["rows"]) == 8)
    for i, b in enumerate(blocks):
        bare = dict(b, columns=[{k: v for k, v in c.items() if k not in ("fill", "ink")} for c in b["columns"]])
        r = api("POST", "run", bare)
        ok(f"« {b['title']} »: the figures are the same without its colours", (r["rows"], r["totals"], r["columns"]) == (runs[i]["rows"], runs[i]["totals"], runs[i]["columns"]) and r["paint"] is None)

    out = api("POST", "export", {"format": "xlsx", "state": json.dumps({"report": slug})}, form=True)
    if len(sys.argv) > 1:
        pathlib.Path(sys.argv[1]).write_bytes(out)
    book = openpyxl.load_workbook(io.BytesIO(out))
    fill = lambda c: c.fill.fgColor.rgb[-6:].lower() if c.fill.fill_type else None  # noqa: E731
    lines = lambda n: list(book.worksheets[n].iter_rows(min_row=2))  # noqa: E731
    ok("Excel: the readings", len(lines(1)) == 296 and all(fill(r[2]) == own(r[2].value) for r in lines(1)))
    ok("Excel: by average", all(fill(r[1]) == ("ff6347" if sum(mean[r[0].value]) / 37 < 400 else None) for r in lines(2)))
    ok("Excel: the last day, its total line plain", all(fill(r[2]) == own(r[2].value) for r in lines(3)[:8]) and all(fill(c) is None for c in lines(3)[8]), [[fill(c) for c in r] for r in lines(3)])
    ok("Excel: crossed, headings, days and the whole week", len(lines(4)) == 8 and all(
        fill(r[0]) == ("87ceeb" if r[0].value in SUD else None) and all(fill(c) == own(c.value) for c in r[1:8])
        and fill(r[8]) == ("ffc7ce" if r[8].value < 2000 else "c6efce") for r in lines(4)), [[(c.value, fill(c)) for c in r] for r in lines(4)])
    ok("Excel: one figure per line", len(lines(5)) == 2 and all(fill(c) == ("ffd700" if c.value < 3300 else "00ff00") for c in lines(5)[0][1:])
       and all(fill(c) == ("ff0000" if c.value < 3300 else None) for c in lines(5)[1][1:]), [[(c.value, fill(c)) for c in r] for r in lines(5)])
    one = api("POST", "export", {"format": "xlsx", "state": json.dumps(dict(blocks[0], name="Essai"))}, form=True)
    one = list(openpyxl.load_workbook(io.BytesIO(one)).worksheets[0].iter_rows(min_row=2, max_row=297)) if isinstance(one, bytes) else []
    ok("Excel: the same table exported alone", len(one) == 296 and all(fill(r[2]) == own(r[2].value) for r in one), one[:1])

    flat = api("POST", "export", {"format": "csv", "state": json.dumps(dict(blocks[0], name="Essai"))}, form=True)
    ok("CSV: the figures, without colours", flat.startswith(b"\xef\xbb\xbf") and b"Casablanca" in flat and b"ffd700" not in flat, flat[:200])

    doc = api("GET", f"reports/{slug}/bundle").decode()
    ok("the rules are in the file", doc.count("fill:") == 8 and doc.count("ink:") == 1, doc[:600])
    api("POST", "reports/import", {"yaml": doc.replace("Tomato", "Orange"), "replace": True})
    back = api("GET", "reports/" + slug)["state"]["blocks"]
    rules = lambda bs: [[(c["name"], c.get("fill"), c.get("ink")) for c in b["columns"]] for b in bs]  # noqa: E731
    ok("changed there, taken back here", json.dumps(rules(back)) == json.dumps(rules(blocks)).replace("Tomato", "Orange"), rules(back))
    ask = lambda rule: api("POST", "formula", dict(blocks[0], columns=[dict(blocks[0]["columns"][0], fill=rule)] + blocks[0]["columns"][1:], colours=True))  # noqa: E731
    ok("a wrong rule is said to its author", "Couleur de" in ask("SI([rien] < 5; \"Red\")").get("error", "") and ask("SI([trafic] < 5; \"Red\")").get("ok"), ask("SI([rien] < 5; \"Red\")"))
finally:
    api("DELETE", "reports/" + slug)
print("ALL PASS" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
