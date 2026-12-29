"""Who opens a report and which lines they see, checked on the Atelier's real routes WITHOUT the dev kit: Superset's login,
roles and connections are stood in for, PostgreSQL and Redis are real and thrown away afterwards.

    docker run -d --rm --name atelier-rights-pg -e POSTGRES_PASSWORD=t -p 127.0.0.1:55439:5432 postgres:16-alpine
    docker run -d --rm --name atelier-rights-redis -p 127.0.0.1:56399:6379 redis:7-alpine
    python tools/atelier/check_access.py            # needs: sqlalchemy<2 flask flask-login sqlglot pyyaml openpyxl xlsxwriter psycopg2-binary redis
"""
import contextlib, io, json, os, pathlib, sys, types

PG = "postgresql://postgres:t@127.0.0.1:55439/postgres"
os.environ["SUPERSET_REDIS_URL"] = "redis://127.0.0.1:56399/0"
import flask, flask_login, openpyxl, redis, sqlalchemy as sa
from sqlalchemy.orm import declarative_base, scoped_session, sessionmaker

redis.Redis.from_url(os.environ["SUPERSET_REDIS_URL"]).flushall()
main = sa.create_engine(PG)
with main.begin() as c:
    c.exec_driver_sql("drop schema public cascade; create schema public; drop schema if exists src cascade; create schema src")
    c.exec_driver_sql("""create table dbs (id int primary key, database_name text);
        insert into dbs values (1, 'cem'), (2, 'autre');
        create table src.kpi (region text, site text, code int, jour date, trafic int);
        insert into src.kpi values ('Nord','N1',1,'2026-12-01',10),('Nord','N2',1,'2026-12-01',20),('Sud','S1',2,'2026-12-01',300),
          ('Sud','S2',2,'2026-12-01',400),('Est','E1',3,'2026-12-01',5000);
        create table src.noms (region text, chef text); insert into src.noms values ('Nord','Nora'),('Sud','Sami'),('Est','Elie');
        create table src.secret (region text, paie int); insert into src.secret values ('Nord',1)""")

# ── what stands in for Superset ──
Base = declarative_base()


class Database(Base):
    __tablename__ = "dbs"
    id = sa.Column(sa.Integer, primary_key=True)
    database_name = sa.Column(sa.Text)
    backend = "postgresql"

    @contextlib.contextmanager
    def get_sqla_engine(self, *a, **k):
        yield main


class Role:
    def __init__(self, name): self.name, self.permissions = name, set()


ROLES = {n: Role(n) for n in ("Admin", "Public", "Nord", "Sud", "Direction", "Radio", "Autre", "sharpsight_reader", "sharpsight_bi_developer")}
PEOPLE = {"root": ["Admin"], "nora": ["Nord"], "sami": ["Sud"], "both": ["Nord", "Sud"], "chef": ["Direction"], "rado": ["Radio"],
          "ana": ["sharpsight_bi_developer"], "client": ["sharpsight_reader"], "outsider": ["Autre"]}


class SM:
    def get_user_roles(self): return flask_login.current_user.roles
    def get_all_roles(self): return list(ROLES.values())
    def find_role(self, n): return ROLES.get(n)
    def add_permission_view_menu(self, p, v): return (p, v)
    def add_permission_role(self, r, pv): r.permissions.add(pv)
    def has_access(self, p, v): return any((p, v) in r.permissions for r in self.get_user_roles())
    def can_access(self, p, v): return False
    def can_access_database(self, d): return self.has_access("menu_access", "Vues publiées")


appbuilder = types.SimpleNamespace(sm=SM(), menu=types.SimpleNamespace(menu=[]), add_link=lambda *a, **k: None, get_url_for_login="/login")
db = types.SimpleNamespace(session=scoped_session(sessionmaker(bind=main)))
for name, attrs in {"superset": {}, "superset.extensions": {"db": db, "appbuilder": appbuilder}, "superset.models": {},
                    "superset.models.core": {"Database": Database}}.items():
    sys.modules[name] = types.ModuleType(name)
    vars(sys.modules[name]).update(attrs)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "kit" / "superset"))
import atelier
from atelier import store

app = flask.Flask("t")
app.secret_key = "t"


class User(flask_login.UserMixin):
    def __init__(self, n): self.username, self.id, self.roles = n, n, [ROLES[r] for r in PEOPLE[n]]


flask_login.LoginManager(app).request_loader(lambda r: User(r.headers["X-User"]) if r.headers.get("X-User") else None)
app.teardown_appcontext(lambda e: db.session.remove())
with app.app_context():
    atelier.install(app)

bad = 0


def ok(what, cond, saw=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + what + ("" if cond else f"   saw: {str(saw)[:400]}"))


def ask(who, path, body=None, method=None, **kw):
    r = app.test_client().open("/sharpsight/atelier/api/" + path, method=method or ("GET" if body is None and not kw else "POST"),
                               json=body, headers={"X-User": who}, **kw)
    return r.status_code, (r.get_json(silent=True) if r.is_json else r.data)


def lines(who, view="src.kpi", col="site", **kw):
    code, j = ask(who, "run", {"view": view, "columns": [{"name": col, "agg": "none"}], "filters": [], "limit": 200, **kw})
    return sorted(r[0] for r in j["rows"]) if code == 200 else (code, j)


COLS = {"kpi": [("region", "string"), ("site", "string"), ("code", "number"), ("jour", "date"), ("trafic", "number")],
        "noms": [("region", "string"), ("chef", "string")], "secret": [("region", "string"), ("paie", "number")]}
for t, cols in COLS.items():
    code, j = ask("root", "published", {"database_id": 1, "schema_name": "src", "object_name": t, "label": t, "audience": "team",
                                        "columns": [{"name": n, "type": k, "label": n, "aggs": ["sum"] if k == "number" else []} for n, k in cols]})
    ok(f"publish {t}", code == 200, j)

STATE = {"view": "src.kpi", "columns": [{"name": "site", "agg": "none"}, {"name": "trafic", "agg": "sum"}], "filters": [], "limit": 200, "totals": True}
code, j = ask("root", "reports", {"name": "Trafic", "state": STATE})
SLUG = j["slug"]
MULTI = {"params": [{"name": "Reg", "label": "Région", "type": "text", "multi": True, "options": {"view": "src.kpi", "value": "region"}, "optional": True}],
         "blocks": [dict(STATE, id="a", title="Un"),
                    {"id": "b", "title": "Deux", "view": "src.noms", "filters": [], "columns": [{"name": "region", "agg": "none"}, {"name": "chef", "agg": "none"}]}]}
with app.app_context():
    store.put_imported_report("multi", "Multi", "root", MULTI, "", {})


def rights(roles, slugs=(SLUG, "multi"), who="root", mode="set"): return ask(who, "reports/access", {"reports": list(slugs), "roles": roles, "mode": mode})
def rows(rule, views=("src.kpi",), who="root"): return ask(who, "published/rows", {"views": list(views), "rows": rule})
def seen(who): return {r["slug"] for r in (ask(who, "reports?light=1")[1] or {}).get("reports", [])}


print("\n— who opens a report —")
ok("nothing decided: Nord has no way in", ask("nora", "reports?light=1")[0] == 403)
ok("only an administrator decides", rights({"Nord": "view"}, who="ana")[0] == 403 and rows(None, who="ana")[0] == 403 and ask("ana", "access/roles")[0] == 403)
ok("Admin and unknown roles refused", rights({"Admin": "view"})[0] == 400 and rights({"Inconnu": "view"})[0] == 400, rights({"Admin": "view"}))
code, j = rights({"Nord": "view", "Sud": "view", "Direction": "view", "Radio": "edit"})
ok("four roles at once on two reports", code == 200 and j["changed"] == 2, j)
ok("each finds both in the list", all(seen(p) == {SLUG, "multi"} for p in ("nora", "sami", "chef", "rado")), seen("nora"))
ok("the menu entry follows", ("menu_access", "Rapports") in ROLES["Nord"].permissions)
ok("the outsider still has no way in", ask("outsider", "reports?light=1")[0] == 403 and ask("outsider", f"reports/{SLUG}")[0] == 403)
ok("a client without the role neither", SLUG not in seen("client") and ask("client", f"reports/{SLUG}")[0] == 404)
ok("nor the analyst, once roles are set", SLUG not in seen("ana") and ask("ana", f"reports/{SLUG}")[0] == 404)
code, j = ask("nora", f"reports/{SLUG}")
ok("view: opens, may not change, does not see the rights", code == 200 and j["level"] == "view" and not j["may_change"] and "access" not in j, j)
code, j = ask("rado", f"reports/{SLUG}")
ok("edit: may change, does not own", j["level"] == "edit" and j["may_change"] and not j["may_own"], j)

print("\n— view only —")
def saves(who, state=STATE, **kw): return ask(who, "reports", {"slug": SLUG, "name": "Trafic", "state": state, **kw})
ok("save refused", saves("nora")[0] == 403, saves("nora"))
ok("rename refused", ask("nora", f"reports/{SLUG}/properties", {"name": "X"})[0] == 403)
ok("table edit refused", ask("nora", "reports/multi/tables", {"action": "delete", "at": 0, "updated_at": "x"})[0] in (403,), ask("nora", "reports/multi/tables", {"action": "delete", "at": 0}))
ok("share, delete refused", ask("nora", f"reports/{SLUG}/shared", {"shared": True})[0] == 403 and ask("nora", f"reports/{SLUG}", method="DELETE")[0] == 403)
ok("a new report on these data refused", ask("nora", "reports", {"name": "Moi", "state": STATE})[0] == 400, ask("nora", "reports", {"name": "Moi", "state": STATE}))
ok("another view of the team refused", ask("nora", "run", {"view": "src.secret", "columns": [{"name": "paie", "agg": "none"}]})[0] == 400)
ok("not offered in the builder's lists", not ask("nora", "views")[1]["views"], ask("nora", "views")[1])

ask("root", "published/bulk", {"views": ["src.noms"], "audience": "clients"})
code, j = ask("root", "reports", {"name": "Pour les clients", "state": {"view": "src.noms", "columns": [{"name": "chef", "agg": "none"}], "filters": []}})
PUB = j["slug"]
ask("root", f"reports/{PUB}/shared", {"shared": True})
with app.app_context():                                    # Multi reads src.noms: take the role off it, so nothing but « clients » could open it
    store.set_access("multi", {"Radio": "edit"})
ok("a reader of the Atelier has what is open to clients", PUB in seen("client") and lines("client", "src.noms", "chef") == ["Elie", "Nora", "Sami"], seen("client"))
ok("a role opened one report does not", seen("nora") == {SLUG} and ask("nora", f"reports/{PUB}")[0] == 404 and lines("nora", "src.noms", "chef")[0] == 400, (seen("nora"), lines("nora", "src.noms", "chef")))
ok("nor may an editor bring client data to such a report", ask("rado", "reports", {"slug": SLUG, "name": "x", "state": {"view": "src.noms", "columns": [{"name": "chef", "agg": "none"}], "filters": []}})[0] == 403)
ask("root", f"reports/{PUB}", method="DELETE")
ask("root", "published/bulk", {"views": ["src.noms"], "audience": "team"})
rights({"Nord": "view", "Sud": "view", "Direction": "view", "Radio": "edit"})

print("\n— edit —")
code, j = saves("rado", dict(STATE, limit=1000))
with app.app_context():
    r = store.get_report_any(SLUG)
ok("save accepted, the owner stays, the author of the change is named", code == 200 and r["owner"] == "root" and r["updated_by"] == "rado", (code, j, r["owner"]))
ok("the roles stay", r["access"] == {"Direction": "view", "Nord": "view", "Radio": "edit", "Sud": "view"}, r["access"])
ok("rename accepted", ask("rado", f"reports/{SLUG}/properties", {"name": "Trafic 2"})[0] == 200, ask("rado", f"reports/{SLUG}/properties", {"name": "Trafic 2"}))
ok("other data refused", saves("rado", {"view": "src.secret", "columns": [{"name": "paie", "agg": "none"}], "filters": []})[0] == 403)
look = dict(STATE, columns=STATE["columns"] + [{"name": "p", "label": "p", "lookup": {"view": "src.secret", "key": "[site]", "match": "[region]", "value": "[paie]"}}])
ok("other data through a lookup refused", saves("rado", look)[0] == 403, saves("rado", look))
ok("delete refused", ask("rado", f"reports/{SLUG}", method="DELETE")[0] == 403)

print("\n— the lines each role sees —")
ALL = ["E1", "N1", "N2", "S1", "S2"]
ok("before: everybody reads every line", lines("nora") == ALL, lines("nora"))
code, j = rows({"column": "REGION", "roles": {"Nord": ["Nord"], "Sud": ["Sud"], "Direction": "*"}}, ("src.kpi", "src.secret"))
ok("set on two views, whatever the case of the column", code == 200 and j["changed"] == 2, j)
ok("the administrator first: every line", lines("root") == ALL, lines("root"))
ok("then Nord: only Nord, not the answer kept for the administrator", lines("nora") == ["N1", "N2"], lines("nora"))
ok("Sud", lines("sami") == ["S1", "S2"], lines("sami"))
ok("Nord and Sud add up", lines("both") == ["N1", "N2", "S1", "S2"], lines("both"))
ok("Direction: all", lines("chef") == ALL)
ok("Radio is not named: refused, with a reason", lines("rado")[0] == 403, lines("rado"))
ok("a filter cannot reach out", lines("nora", filters=[{"name": "region", "op": "=", "value": "Sud"}]) == [], lines("nora", filters=[{"name": "region", "op": "=", "value": "Sud"}]))
code, j = ask("nora", "run", dict(STATE, of=SLUG))
ok("the total is that of their lines", code == 200 and j["totals"][1] == 30 and not j["sql"], j)
for who, want in (("nora", ["Nord"]), ("sami", ["Sud"]), ("root", ["Est", "Nord", "Sud"])):
    ok(f"filter values, {who}", sorted(ask(who, "values", {"view": "src.kpi", "column": "region"})[1].get("values", [])) == want)
    code, j = ask(who, "reports/multi/params", {})
    ok(f"parameter choices, {who}", sorted(o["value"] for o in (j.get("choices") or {}).get("reg") or (j.get("choices") or {}).get("Reg") or []) == want
       or all(w in json.dumps(j) for w in want) and not any(x in json.dumps(j) for x in {"Est", "Nord", "Sud"} - set(want)), j)


def book(who, state, shape="xlsx"):
    code, raw = ask(who, "export", data={"format": shape, "state": json.dumps(state)}, method="POST")
    if code != 200:
        return code, raw
    if shape == "csv":
        return raw.decode("utf-8-sig")
    return " ".join(str(c) for ws in openpyxl.load_workbook(io.BytesIO(raw)) for r in ws.iter_rows(values_only=True) for c in r if c is not None)


for what, state, shape in (("CSV", STATE, "csv"), ("Excel, one table", STATE, "xlsx"), ("Excel, whole report", {"report": "multi"}, "xlsx")):
    book("root", state, shape)
    t = book("nora", state, shape)
    ok(f"{what}: only their lines", isinstance(t, str) and "N1" in t and "S1" not in t and "E1" not in t, t)
ok("numbers: rule on a number column", rows({"column": "code", "roles": {"Nord": ["2"]}})[0] == 200 and lines("nora") == ["S1", "S2"], lines("nora"))
ok("a date column is refused", rows({"column": "jour", "roles": {"Nord": ["x"]}})[1].get("left") == ["kpi"])
rows({"column": "region", "roles": {"Nord": ["Nord"], "Sud": ["Sud"], "Direction": "*"}})

print("\n— combined views and lookups —")
code, j = ask("root", "published", {"database_id": 1, "schema_name": "atelier", "object_name": "combi", "label": "combi", "audience": "team", "max_rows": 1000,
              "compose": {"kind": "enrich", "parts": [{"view": "src.kpi", "prefix": "k", "key": ["region"]}, {"view": "src.noms", "prefix": "n", "key": ["region"]}]}})
ok("combined view published", code == 200, j)
CSTATE = {"view": "atelier.combi", "columns": [{"name": "region"}, {"name": "k__trafic", "agg": "sum"}], "filters": [], "limit": 200}
code, j = ask("root", "reports", {"name": "Combi", "state": CSTATE})
ok("report on it saved", code == 200, j)
CS = j.get("slug")
rights({"Nord": "view", "Radio": "edit"}, (CS,))
ask("root", "run", CSTATE)
code, j = ask("nora", "run", CSTATE)
ok("combined: only their lines", code == 200 and [r[0] for r in j["rows"]] == ["Nord"], j)
ok("a rule is not put on the combination", rows({"column": "region", "roles": {"Nord": ["Nord"]}}, ("atelier.combi",))[1]["left"] == ["combi"])
rows({"column": "region", "roles": {"Nord": ["Sud"]}}, ("src.noms",))
lk = {"view": "src.kpi", "columns": [{"name": "region", "agg": "none"}, {"name": "c", "label": "Chef", "lookup": {"view": "src.noms", "key": "[region]", "match": "[region]", "value": "[chef]"}}], "filters": [], "limit": 200}
a, b = ask("root", "run", lk), ask("nora", "run", lk)
ok("a lookup obeys the rule of the view it reads", a[0] == 200 and "Nora" in json.dumps(a[1]["rows"]) and b[0] == 200 and "Nora" not in json.dumps(b[1]["rows"]), (a, b))
rows(None, ("src.noms",))

print("\n— a query carried over from SSRS, with its parameter —")
with app.app_context():
    store.put_imported_view({"view_id": "rdl.q_test", "database_id": 1, "label": "q", "columns": [{"name": n, "type": k, "label": n, "aggs": []} for n, k in COLS["kpi"]],
                             "sql": "select * from src.kpi where trafic >= {{ PARAMETRE(\"Mini\") }}"}, "root")
    db.session.commit()
    store.put_imported_report("ssrs", "SSRS", "root", {"params": [{"name": "Mini", "label": "Mini", "type": "number"}], "blocks": [
        {"id": "a", "title": "T", "view": "rdl.q_test", "filters": [], "columns": [{"name": "site", "agg": "none"}, {"name": "trafic", "agg": "none"}]}]}, "", {})
rights({"Nord": "view", "Sud": "view"}, ("ssrs",))
ok("rule set on it", rows({"column": "region", "roles": {"Nord": ["Nord"], "Sud": ["Sud"]}}, ("rdl.q_test",))[1]["changed"] == 1)
P = {"of": "ssrs", "given": {"Mini": 15}}
ok("parameter and rule together", lines("root", "rdl.q_test", **P) == ["E1", "N2", "S1", "S2"] and lines("nora", "rdl.q_test", **P) == ["N2"] and lines("sami", "rdl.q_test", **P) == ["S1", "S2"],
   (lines("root", "rdl.q_test", **P), lines("nora", "rdl.q_test", **P)))
ok("its filter values too", sorted(ask("nora", "values", {"view": "rdl.q_test", "column": "site", **P})[1].get("values", [])) == ["N2"], ask("nora", "values", {"view": "rdl.q_test", "column": "site", **P}))
t = book("nora", {"report": "ssrs", "given": {"Mini": 15}})
ok("and its Excel file", isinstance(t, str) and "N2" in t and "S1" not in t and "E1" not in t, t)

from sqlalchemy.dialects import mssql, oracle
from atelier import access
from atelier.compiler import Refused, compile_query, compile_values
for name, d, sql in (("Oracle", oracle.dialect(), "with t as (select * from kpi) select region, site from t order by site"),
                     ("SQL Server", mssql.dialect(), "with t as (select * from kpi) select region, site from t order by site")):
    v = {"view_id": "rdl.q_x", "definition_sql": sql, "max_rows": 100, "columns": [{"name": "region", "type": "string"}, {"name": "site", "type": "string"}],
         "rules": {"column": "region", "roles": {"Nord": ["Nord"]}}}
    e = types.SimpleNamespace(dialect=d)
    got = [compile_query(access.seen_by(v, {"Nord"}), e, [{"name": "site", "agg": "none"}], []), compile_values(access.seen_by(v, {"Nord"}), e, "site", None)]
    ok(f"{name}: the rule is in the statement, outside the author's query", all("region in :atlrls" in c.sql.split("ss_src")[1] and c.params["atlrls"] == ["Nord"] and "atlrls" in c.expanding for c in got), got)
    try:
        compile_query(v, e, [{"name": "site", "agg": "none"}], [])
        ok(f"{name}: nobody's roles looked at, nothing compiled", False)
    except Refused:
        ok(f"{name}: nobody's roles looked at, nothing compiled", True)

print("\n— changing what others read —")
code, j = ask("ana", "published", {"database_id": 1, "schema_name": "src", "object_name": "noms", "label": "x", "columns": [{"name": "chef", "type": "string"}]})
ok("an analyst may not redefine a view roles read", code == 403, (code, j))
code, j = ask("root", "published", {"database_id": 1, "schema_name": "src", "object_name": "kpi", "label": "kpi", "audience": "team",
                                    "columns": [{"name": n, "type": k, "label": n} for n, k in COLS["kpi"]]})
ok("republished by the administrator, the rule stays", code == 200 and lines("nora") == ["N1", "N2"], (j, lines("nora")))
ask("root", "published", {"database_id": 1, "schema_name": "src", "object_name": "kpi", "label": "kpi", "audience": "team",
                          "columns": [{"name": n, "type": k, "label": n, "hidden": n == "region"} for n, k in COLS["kpi"]]})
ok("the column hidden from readers: still filtered", lines("nora") == ["N1", "N2"], lines("nora"))
ask("root", "published", {"database_id": 1, "schema_name": "src", "object_name": "kpi", "label": "kpi", "audience": "team",
                          "columns": [{"name": n, "type": k, "label": n} for n, k in COLS["kpi"] if n != "region"]})
ok("the column gone: closed, not open", lines("nora")[0] == 403, lines("nora"))
ask("root", "published", {"database_id": 1, "schema_name": "src", "object_name": "kpi", "label": "kpi", "audience": "team",
                          "columns": [{"name": n, "type": k, "label": n, "aggs": ["sum"] if k == "number" else []} for n, k in COLS["kpi"]]})

print("\n— carried to another Superset —")
got = {f["path"]: f["text"] for f in ask("root", "code/files", {"reports": [SLUG, "multi"]})[1]["files"]}
bundle = ask("root", f"reports/{SLUG}/bundle")[1].decode()
ok("the files say both", "access:" in "".join(got.values()) and "Direction: '*'" in "".join(got.values()).replace('"', "'"), "".join(got.values())[:600])
ok("sent back unchanged: nothing to do", ask("root", "reports/import", {"files": got, "replace": True, "replace_views": True, "dry_run": True})[1]["unchanged"]["reports"] == 2)
one = {k: v.replace("Nord: view", "Nord: edit") for k, v in got.items()}
code, j = ask("root", "reports/import", {"files": one, "replace": True})
ok("a change of rights alone is a change, applied", code == 200 and len(j["imported"]) == 2 and ask("nora", f"reports/{SLUG}")[1]["level"] == "edit", j)
code, j = ask("ana", "reports/import", {"files": got, "replace": True})
ok("somebody without the right cannot bring rights in by file", ask("nora", f"reports/{SLUG}")[1]["level"] == "edit", j)
code, j = ask("ana", "reports", {"name": "Le mien", "state": {"view": "src.noms", "columns": [{"name": "chef", "agg": "none"}], "filters": []}})
mine = ask("ana", f"reports/{j['slug']}/bundle")[1].decode().replace("  tags: []", "  tags: []\n  access:\n    Autre: view", 1) if code == 200 else ""
open_ = lambda: ask("outsider", f"reports/{j['slug']}")[0]
sent = ask("ana", "reports/import", {"yaml": mine, "replace": True})
ok("nor open their own report to a role that way: said, not done", "access:" in mine and sent[1].get("rights_ignored") == 1 and open_() == 403, (mine[-700:], sent))
with main.begin() as c:                                      # another Superset: nothing of ours, and « Sud » does not exist there
    c.exec_driver_sql(
                      "do $$ declare t text; begin for t in select tablename from pg_tables where schemaname='public' and tablename<>'dbs' loop execute 'truncate '||quote_ident(t); end loop; end $$")
gone = ROLES.pop("Sud")
code, j = ask("root", "reports/import", {"yaml": bundle, "dry_run": True})
ok("dry run names the missing role", code == 200 and j["unknown_roles"] == ["Sud"] and j["reports"][0]["access"], j)
code, j = ask("root", "reports/import", {"yaml": bundle, "replace_views": True})
ok("imported", code == 200 and not j["refused"], j)
new = j["written"][0]["slug"] if j.get("written") else None
ROLES["Sud"] = gone
ok("the same people read the same lines", lines("root") == ALL and lines("nora") == ["N1", "N2"] and lines("sami") == ["S1", "S2"], (lines("nora"), lines("sami")))
ok("the same rights", ask("nora", f"reports/{new}")[1].get("level") == "edit" or ask("nora", f"reports/{new}")[1].get("level") == "view", ask("nora", f"reports/{new}"))
ok("nobody else", ask("client", f"reports/{new}")[0] == 404)

with app.app_context():
    was = store.get_report_any(new)["access"]
import re
bare = re.sub(r"(?m)^( *)access:\n(?:\1 +.*\n)+", "", bundle)
code, j = ask("root", "reports/import", {"yaml": bare.replace("Trafic 2", "Trafic 3"), "replace": True})
with app.app_context():
    now = store.get_report_any(new)
ok("a file that says nothing about roles leaves them", "access:" not in bare and now["access"] == was and now["name"] == "Trafic 3", (j, now["access"], now["name"]))

print("\n— a deployment never opens more than its file —")


def wipe():
    with main.begin() as c:
        c.exec_driver_sql("do $$ declare t text; begin for t in select tablename from pg_tables where schemaname='public' and tablename<>'dbs' loop execute 'truncate '||quote_ident(t); end loop; end $$")


import yaml
contracts = ask("root", "published/contracts")[1].decode()
wipe()
code, j = ask("root", "published/import", {"yaml": contracts, "dry_run": True})
ok("Configuration, dry run: says the lines are by role", any((r.get("rules") or {}).get("column") == "region" for r in j["ready"]), j)
code, j = ask("root", "published/import", {"yaml": contracts, "replace": True})
with app.app_context():
    v = store.get_view("src.kpi")
ok("Configuration, views alone: the lines by role come with them", bool(v and v["enabled"] and v["rules"]), (j, v and v["rules"]))
rows(None)                                                     # the view is here, WITHOUT its rule
code, j = ask("root", "reports/import", {"yaml": bundle, "dry_run": True, "replace": True, "replace_views": True})
ok("dry run names the view the rights wait for", j["rights_wait_for"] == ["src.kpi"], j)
code, j = ask("root", "reports/import", {"yaml": bundle, "replace": True})
new = j["written"][0]["slug"]
ok("views not saved: report imported, rights held, and said", len(j["rights_held"]) == 1 and ask("nora", f"reports/{new}")[0] in (403, 404) and lines("nora")[0] in (400, 403), (j, lines("nora")))
code, j = ask("root", "reports/import", {"yaml": bundle, "replace": True, "replace_views": True})
ok("views saved too: rights and lines together", not j["rights_held"] and lines("nora") == ["N1", "N2"] and ask("nora", f"reports/{new}")[0] == 200, (j, lines("nora")))

rights({"sharpsight_bi_developer": "edit", "Nord": "view"}, (new,))
mine = yaml.safe_load(ask("root", f"reports/{new}/bundle")[1])
mine["views"] = [dict(yaml.safe_load(ask("root", "published/contracts")[1].decode().split("\n---")[0]))]
w = mine["views"][0]
w.pop("rows", None)
w["source"].update(object="secret", schema="src")
w["view"].update(id="src.secret", label="secret")
w["columns"] = [{"name": "paie", "type": "number", "label": "paie"}]
mine["reports"][0].update(data="src.secret", columns=[{"name": "paie", "agg": "none"}], filters=[], sort=[])
mine["reports"][0].pop("access", None)
with main.begin() as c:
    n = c.exec_driver_sql("select tablename from pg_tables where schemaname='public' and tablename like '%%published_view'").scalar()
    c.exec_driver_sql(f"delete from {n} where view_id = 'src.secret'")
code, j = ask("ana", "reports/import", {"yaml": yaml.safe_dump(mine, allow_unicode=True), "replace": True, "replace_views": True})
with app.app_context():
    r = store.get_report_any(new)
ok("an editor cannot bring new data in by file", r["views"] == ["src.kpi"] and "administrateur" in json.dumps(j, ensure_ascii=False), (j, r["views"]))
ok("the new view itself stays closed to the role", lines("nora", "src.secret", "paie")[0] in (400, 403))

print("\n— taking it back —")
rights({}, (new,))
ok("nobody named: only the owner and the administrator", ask("nora", "reports?light=1")[0] in (200, 403) and new not in seen("nora") and new in seen("root"))
ok("and the data close with it", ask("nora", "run", STATE)[0] in (400, 403), ask("nora", "run", STATE))
rights({}, (new,), mode="clear")
ask("root", f"reports/{new}/shared", {"shared": True})
ok("back to simple sharing: the team reads it", new in seen("ana"), seen("ana"))
print(f"\n{bad} failure(s)")
sys.exit(bool(bad))
