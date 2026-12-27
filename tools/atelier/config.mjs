// CONFIGURATION, WHOLE-REPORT EXPORT, DUPLICATES: checked through the API, on data this script makes and removes.
//   DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… node tools/atelier/config.mjs [where to keep the workbook]
import { writeFileSync } from "node:fs";
const BASE = "http://127.0.0.1:3002", ROOT = BASE + "/sharpsight/atelier", Z = "Essai " + Date.now().toString(36);
let failed = 0; const ok = (what, cond, extra = "") => { if (!cond) failed++; console.log((cond ? "PASS " : "FAIL ") + what + (cond ? "" : "  — " + extra)); };
async function signIn(user, pass) {
  const jar = {}, keep = r => (r.headers.getSetCookie?.() || []).forEach(c => { const [k, v] = c.split(";")[0].split("="); jar[k] = v; });
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/"); keep(r); const token = /name="csrf_token"[^>]*value="([^"]+)"/.exec(await r.text())[1];
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual", headers: { cookie: ck(), "content-type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ csrf_token: token, username: user, password: pass }) }); keep(r);
  const csrf = /id="csrf_token"[^>]*value="([^"]+)"/.exec(await (await fetch(ROOT + "/", { headers: { cookie: ck() } })).text())?.[1];
  return async (method, path, body) => { const a = await fetch(ROOT + "/api/" + path, { method, body: body instanceof URLSearchParams ? (body.set("csrf_token", csrf), body) : body && JSON.stringify(body), headers: { cookie: ck(), ...(body instanceof URLSearchParams ? {} : { "content-type": "application/json" }), "X-CSRFToken": csrf, Referer: ROOT + "/" } });
    const b = Buffer.from(await a.arrayBuffer()); let j = null; try { j = JSON.parse(b.toString()); } catch { /* a file */ } return { status: a.status, j, b }; };
}
const [A, N, C] = await Promise.all([signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || ""), signIn("analyste", "Analyste2026"), signIn("client", "AtelierClient2026")]);
const label = (kind, action, name, to, who = A) => who("POST", "labels", { kind, action, name, to });
const used = async (kind, name) => (await A("GET", "labels")).j.labels[kind].find(x => x.name === name)?.used;

// ── folders and domains ──
let r = await label("dossier", "add", Z + "/Sous"); ok("a folder is made before any report", r.status === 200 && await used("dossier", Z + "/Sous") === 0 && await used("dossier", Z) === 0, JSON.stringify(r.j).slice(0, 200));
ok("the same name twice is refused", (await label("dossier", "add", (Z + "/sous"))).status === 409);
ok("an analyst sees them and cannot change them; a client sees nothing", (await N("GET", "labels")).status === 200 && (await label("domaine", "add", Z, "", N)).status === 403 && (await C("GET", "labels")).status === 403);
ok("the reports page knows the empty folder", (await A("GET", "reports?scope=all&light=1")).j.folders.includes(Z + "/Sous"));

// ── a report of tables from different connections ──
const heads = (await A("GET", "published?light=1")).j.views, far = heads.find(v => v.imported && /Oracle/.test(v.database_name || ""));
const Q = "rapports.v_qualite_region_jour", c = (...n) => n.map(x => Array.isArray(x) ? { name: x[0], agg: x[1], label: x[0] } : { name: x, label: x });
const second = heads.find(v => v.view_id === "bi.mart_cem_qoe_daily"), full = (await A("GET", "view?id=" + second.view_id)).j;
const farv = (await A("GET", "view?id=" + far.view_id)).j;
const blocks = [
  { title: "Score : par région / jour", data: Q, columns: c("region", "date", ["qoe_score", "avg"]), pivot: { rows: ["region"], cols: ["date"], values: ["qoe_score"] }, filters: [{ name: "date", op: "between", value: ["2026-07-27", "2026-07-30"] }] },
  { title: "Autre connexion", data: second.view_id, columns: c(full.columns.find(x => !x.hidden && x.type !== "number").name) },
  { title: "Score : par région / jour", data: Q, columns: c("region", ["active_users", "sum"]) },
  { title: "Source injoignable", data: far.view_id, columns: c(farv.columns[0].name) }];
const make = async name => (await A("POST", "reports/import", { files: { "a.yaml": JSON.stringify({ rapport: 1, name, blocks }) } })).j;
const m1 = await make(Z), m2 = await make(Z + " bis"), s1 = m1.imported[0], s2 = m2.imported[0]; ok("two copies of a four-table report", !!s1 && !!s2, JSON.stringify(m1).slice(0, 400));
r = await A("POST", "reports/move", { reports: [s1], folder: Z + "/Sous" }); ok("a report is filed", r.j.moved === 1 && await used("dossier", Z) === 1);
r = await label("dossier", "rename", Z, Z + " B"); ok("renaming a folder takes what is below along", (await A("GET", "reports/" + s1)).j.folder === Z + " B/Sous", JSON.stringify(r.j).slice(0, 200));
ok("a folder cannot go inside itself", (await label("dossier", "rename", Z + " B", Z + " B/x")).status === 400);
await label("dossier", "delete", Z + " B/Sous"); ok("deleting a folder moves its reports up", (await A("GET", "reports/" + s1)).j.folder === Z + " B");
await label("dossier", "delete", Z + " B"); ok("and out of the last one, without deleting them", (await A("GET", "reports/" + s1)).j.folder === null);

// ── the whole report in one workbook ──
const xlsx = (who, slug) => who("POST", "export", new URLSearchParams({ format: "xlsx", state: JSON.stringify({ report: slug }) }));
const t0 = Date.now(); r = await xlsx(A, s1); ok("a report with one dead source still exports", r.status === 200 && r.b.subarray(0, 2).toString() === "PK", r.j?.error); console.log("     " + (Date.now() - t0) + " ms, " + r.b.length + " bytes");
writeFileSync(process.argv[2] || "atelier-code/essai-export.xlsx", r.b);
ok("a client cannot export a private report", (await xlsx(C, s1)).status === 404);

// ── duplicates ──
r = await A("GET", "reports/duplicates"); ok("the copy is found", r.j.same.some(g => g.some(x => x.slug === s1) && g.some(x => x.slug === s2)));
ok("an analyst is not shown private reports", !(await N("GET", "reports/duplicates")).j.same.some(g => g.some(x => x.slug === s1)));

// ── views ──
await label("domaine", "add", Z); r = await A("POST", "published/bulk", { views: [far.view_id], domaine: Z, listed: true });
ok("views are filed together, and one is offered to the builder", r.j.changed === 1 && await used("domaine", Z) === 1 && (await A("GET", "views")).j.views.some(v => v.id === far.view_id));
await label("domaine", "rename", Z, Z + " C"); ok("renaming a domain changes its views", (await A("GET", "view?id=" + far.view_id)).j.domaine === Z + " C");
await A("POST", "published/bulk", { views: [far.view_id], domaine: far.domaine || "", listed: false }); await label("domaine", "delete", Z + " C");
ok("and it is put back", (await A("GET", "view?id=" + far.view_id)).j.domaine === far.domaine && !(await A("GET", "views")).j.views.some(v => v.id === far.view_id));
r = await A("POST", "published", { ...farv, columns: farv.columns.map((x, n) => n ? x : { ...x, label: "Libellé d’essai" }), creating: false });
ok("an imported view is configured while its base is unreachable", r.status === 200 && r.j.columns[0].label === "Libellé d’essai" && !!r.j.untested, JSON.stringify(r.j).slice(0, 300));
await A("POST", "published", { ...farv, creating: false });
ok("an analyst cannot open views to clients", (await N("POST", "published/bulk", { views: [far.view_id], audience: "clients" })).status === 403);
ok("a view in service cannot be deleted", (await A("POST", `published/${far.view_id}/delete`, {})).status === 409);
for (const s of [s1, s2]) await A("DELETE", "reports/" + s);
console.log(failed ? failed + " FAILED" : "ALL PASS"); process.exit(failed ? 1 : 0);
