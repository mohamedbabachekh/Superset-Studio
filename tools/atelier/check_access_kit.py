"""Rights and lines by role on the RUNNING dev kit, with real Superset roles, users and sign-ins. It creates three roles and three
users named « zz… », a report and a row rule, and removes them all, failures included. The logic itself is in check_access.py.

    DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… python tools/atelier/check_access_kit.py
"""
import io, json, os, re, secrets, sys

import openpyxl, requests

BASE = "http://127.0.0.1:3002"
VIEW, COL, NUM = "rapports.v_qualite_region_jour", "region", "active_users"
bad, PW = 0, "Zz9!" + secrets.token_hex(8)


def ok(what, cond, saw=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"   saw: {str(saw)[:400]}"), flush=True)


class Person:
    def __init__(self, user, password):
        self.s = requests.Session()
        tok = lambda t: re.search(r'(?:name|id)="csrf_token"[\s\S]{0,80}?value="([^"]+)"', t)
        first = tok(self.s.get(BASE + "/login/").text)
        r = self.s.post(BASE + "/login/", data={"csrf_token": first.group(1), "username": user, "password": password}, allow_redirects=False)
        self.inside = r.status_code == 302 and "login" not in r.headers.get("Location", "")
        page = self.s.get(BASE + "/sharpsight/atelier/rapports/")
        self.page, found = page.status_code, tok(page.text) or first
        self.s.headers.update({"X-CSRFToken": found.group(1), "Referer": BASE + "/"})

    def ask(self, path, body=None, method=None, base="/sharpsight/atelier/api/", **kw):
        r = self.s.request(method or ("GET" if body is None else "POST"), BASE + base + path, json=body, timeout=60, **kw)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.content


root = Person(os.environ.get("DEVKIT_ADMIN_USER", "admin"), os.environ["DEVKIT_ADMIN_PASSWORD"])
sec = lambda path, body=None, method=None: root.ask(path, body, method, "/api/v1/security/")
roles, users, slug = {}, [], None
before = next(v for v in root.ask("published?light=1")[1]["views"] if v["view_id"] == VIEW).get("rules")
assert not before, "this view already has lines by role: not touching it"
STATE = {"view": VIEW, "columns": [{"name": COL}, {"name": NUM, "agg": "sum"}], "filters": [], "limit": 1000}
RUN = dict(STATE, totals=True)
regions = lambda p: sorted(r[0] for r in (p.ask("run", RUN)[1].get("rows") or []))
try:
    for n in ("zzNord", "zzSud", "zzRadio"):
        code, j = sec("roles/", {"name": n})
        assert code in (200, 201), (code, j)
        roles[n] = j["id"]
        code, j = sec("users/", {"username": n.lower(), "first_name": n, "last_name": "test", "email": n.lower() + "@test.invalid", "active": True,
                                 "password": PW, "roles": [roles[n]]})
        assert code in (200, 201), (code, j)
        users.append(j["id"])
    code, j = root.ask("reports", {"name": "zz droits", "state": STATE})
    slug = j["slug"]
    ALL = regions(root)
    ok("the administrator reads every region", len(ALL) > 2, ALL)
    ok("the roles are offered", set(roles) <= set(root.ask("access/roles")[1]["roles"]))
    p = Person("zznord", PW)
    ok("before: signed in, but no way in", p.inside and p.ask("reports?light=1")[0] == 403, (p.inside, p.page))
    code, j = root.ask("reports/access", {"reports": [slug], "roles": {"zzNord": "view", "zzRadio": "edit"}})
    ok("rights given", code == 200 and j["changed"] == 1, (code, j))
    code, j = root.ask("published/rows", {"views": [VIEW], "rows": {"column": COL, "roles": {"zzNord": [ALL[0]], "zzRadio": ALL[1:3]}}})
    ok("lines by role set", code == 200 and j["changed"] == 1, (code, j))
    p = {n: Person(n.lower(), PW) for n in roles}
    ok("the page opens for the role", p["zzNord"].page == 200, p["zzNord"].page)
    given = sec(f"roles/{roles['zzNord']}/permissions/")[1].get("result")
    ok("the role got the menu entry and nothing else: no right on a source", {(x["permission_name"], x["view_menu_name"]) for x in given or []}
       == {("menu_access", "Rapports"), ("menu_access", "SharpSight")}, given)
    ok("the report is in their list, not in the other's", [r["slug"] for r in p["zzNord"].ask("reports?light=1")[1].get("reports", [])] == [slug] and p["zzSud"].ask("reports?light=1")[0] == 403)
    ok("Nord: one region, after the administrator's answer was kept", regions(p["zzNord"]) == [ALL[0]], regions(p["zzNord"]))
    ok("Radio: two", regions(p["zzRadio"]) == ALL[1:3], regions(p["zzRadio"]))
    ok("the administrator still reads all", regions(root) == ALL)
    ok("a user who isn't named is refused", p["zzSud"].ask("run", RUN)[0] == 403)
    ok("filter values", p["zzNord"].ask("values", {"view": VIEW, "column": COL})[1].get("values") == [ALL[0]])
    one = next(r[1] for r in root.ask("run", RUN)[1]["rows"] if r[0] == ALL[0])
    ok("the total is that of their lines", p["zzNord"].ask("run", RUN)[1]["totals"][1] == one)
    r = p["zzNord"].s.post(BASE + "/sharpsight/atelier/api/export", data={"csrf_token": p["zzNord"].s.headers["X-CSRFToken"], "format": "xlsx", "state": json.dumps({"report": slug})})
    t = " ".join(str(c) for ws in openpyxl.load_workbook(io.BytesIO(r.content)) for x in ws.iter_rows(values_only=True) for c in x if c) if r.ok else r.text
    ok("Excel: their region only", ALL[0] in t and not any(x in t for x in ALL[1:]), t)
    save = {"slug": slug, "name": "zz droits", "state": STATE}
    ok("view only: save, rename, delete refused", [p["zzNord"].ask("reports", save)[0], p["zzNord"].ask(f"reports/{slug}/properties", {"name": "x"})[0], p["zzNord"].ask(f"reports/{slug}", method="DELETE")[0]] == [403] * 3)
    ok("edit: save accepted, delete refused", p["zzRadio"].ask("reports", save)[0] == 200 and p["zzRadio"].ask(f"reports/{slug}", method="DELETE")[0] == 403, p["zzRadio"].ask("reports", save))
    text = root.ask(f"reports/{slug}/bundle")[1].decode()
    ok("the exported file carries both", "zzNord: view" in text and "zzRadio: edit" in text and "rows:" in text, text[:500])
    code, j = root.ask("reports/import", {"yaml": text, "dry_run": True, "replace": True, "replace_views": True})
    ok("sent back unchanged: nothing to do", code == 200 and j["unchanged"]["reports"] == 1 and not j["unknown_roles"], j)
finally:
    root.ask("published/rows", {"views": [VIEW], "rows": None})
    if slug:
        root.ask(f"reports/{slug}", method="DELETE")
    for u in users:
        sec(f"users/{u}", method="DELETE")
    for r in roles.values():
        sec(f"roles/{r}", method="DELETE")
left = [r for r in root.ask("access/roles")[1]["roles"] if r.startswith("zz")]
now = next(v for v in root.ask("published?light=1")[1]["views"] if v["view_id"] == VIEW).get("rules")
ok("everything removed", not left and not now and not any(r["name"] == "zz droits" for r in root.ask("reports?light=1")[1]["reports"]), (left, now))
print(f"{bad} failure(s)")
sys.exit(bool(bad))
