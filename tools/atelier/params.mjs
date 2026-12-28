// WHAT A REPORT ASKS ITS READER: a day, a list of zones, a threshold, a name; and a hidden one worked out from the day.
// fixtures/parametres.rdl is imported on the kit's own PostgreSQL. Expected figures come from the formula of its query.
//   DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… node tools/atelier/params.mjs [keep]      keep: leaves the report there
import { readFileSync } from "node:fs";
const BASE = "http://127.0.0.1:3002", ROOT = BASE + "/sharpsight/atelier";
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
const A = await signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || "");


const xml = readFileSync(new URL("./fixtures/parametres.rdl", import.meta.url), "utf8"), near = (a, b) => Math.abs(a - b) < 0.011;
const db = (await A("GET", "published")).j.views.find(v => (v.view_id || v.id) === "rapports.v_qualite_region_jour").database_id;
const doy = d => 205 + d, CITIES = [["Casablanca", "Ouest", 820, 1], ["Rabat", "Ouest", 540, 2], ["Tanger", "Nord", 410, 3], ["Tétouan", "Nord", 190, 4], ["Fès", "Centre", 330, 5], ["Meknès", "Centre", 240, 6], ["Marrakech", "Sud", 460, 7], ["Agadir", "Sud", 300, 8]];
const v = (c, d) => Math.round(c[2] * (1 + 0.12 * Math.sin(doy(d) + c[3])) * 100) / 100;      // day 0 is 2026-07-24
const want = (d, keep = () => true) => CITIES.filter(keep).map(c => [c[0], v(c, d)]).sort((a, b) => a[0] < b[0] ? -1 : 1);
const same = (rows, exp) => rows?.length === exp.length && [...rows].sort((a, b) => a[0] < b[0] ? -1 : 1).every((x, i) => x[0] === exp[i][0] && near(x[1], exp[i][1]));

let r = await A("POST", "rdl/import", { files: [{ path: "Contrôle/Essai paramètres API.rdl", xml }], sources: { ESSAI_ECARTS: db } }); const slug = r.j.files[0].slug;
ok("it comes over with nothing missing", r.j.files[0].status === "ok" && !!slug, JSON.stringify(r.j));
let kept = process.argv[2] === "keep";
try {
  const rep = (await A("GET", "reports/" + slug)).j, B = rep.state.blocks, asked = given => A("POST", "reports/" + slug + "/params", { given });
  const run = (i, given) => A("POST", "run", { ...B[i], of: slug, given });
  r = await asked({}); const P = Object.fromEntries(r.j.params.map(p => [p.name, p]));
  ok("four questions, the hidden one is not among them", Object.keys(P).join() === "Jour,Zones,Seuil,Sauf", JSON.stringify(r.j));
  ok("the zones come from the database, all chosen", P.Zones.choices?.map(c => c.value).join() === "Centre,Nord,Ouest,Sud" && P.Zones.value.length === 4, JSON.stringify(P.Zones));
  ok("the day starts on its usual value", P.Jour.value === "2026-07-30T00:00:00", P.Jour.value);
  ok("the name is still to be given", r.j.missing.join() === "Sauf");
  r = await run(1, {}); ok("and the table waits for it, in words", r.status === 422 && r.j.error.includes("Ville à écarter"), JSON.stringify(r.j));
  r = await run(0, {}); ok("a table that does not read it does not wait", r.status === 200 && same(r.j.rows, want(6)), JSON.stringify(r.j).slice(0, 400));
  r = await run(0, { Jour: "2026-07-26", Zones: ["Nord", "Sud"], Seuil: 250 });
  ok("another day, two zones, a threshold", r.status === 200 && same(r.j.rows, want(2, c => ["Nord", "Sud"].includes(c[1]) && v(c, 2) >= 250)), JSON.stringify(r.j).slice(0, 400));
  ok("the threshold inside a cell", r.j.rows?.every(x => near(x[2], x[1] - 250)));
  r = await run(1, { Jour: "2026-07-26", Sauf: "Fès" });
  ok("the hidden day follows", r.status === 200 && same(r.j.rows, want(1, c => c[0] !== "Fès")), JSON.stringify(r.j).slice(0, 400));
  r = await run(1, { Jour: "2026-07-26", Sauf: "x", Veille: "2026-07-30" }); ok("and cannot be sent", r.status === 200 && same(r.j.rows, want(1)));
  r = await run(1, { Sauf: "x' or '1'='1" }); ok("a quote in a name is a quote", r.status === 200 && same(r.j.rows, want(5)) && !r.j.sql.includes("'1'='1"), JSON.stringify(r.j).slice(0, 300));
  r = await run(0, { Zones: ["Ouest'); drop table x; --"] }); ok("in a list too", r.status === 200 && r.j.rows.length === 0, JSON.stringify(r.j).slice(0, 300));
  r = await run(0, { Jour: "hier" }); ok("a day that is not one is refused in words", r.status === 422 && r.j.error.includes("attend une date"), JSON.stringify(r.j));
  r = await A("POST", "run", { ...B[0], given: { Jour: "2026-07-26" } }); ok("a query cannot be asked outside its report", r.status === 422 && !r.j.rows, JSON.stringify(r.j));
  r = await A("POST", "values", { view: B[0].view, column: "ville", of: slug, given: { Jour: "2026-07-26" } }); ok("the values offered to a filter", r.j.values?.length === 8, JSON.stringify(r.j));
  const outsider = await signIn("outsider", "Outsider2026"), client = await signIn("client", "AtelierClient2026");
  for (const [who, X] of [["outsider", outsider], ["client", client]]) { const a = await X("POST", "reports/" + slug + "/params", { given: {} }), b = await X("POST", "run", { ...B[0], of: slug, given: {} }); ok("a private report answers nothing to " + who, a.status >= 400 && b.status >= 400 && !b.j?.rows, a.status + " " + b.status); }

  r = await A("POST", "export", new URLSearchParams({ format: "xlsx", state: JSON.stringify({ report: slug, given: { Sauf: "Fès" } }) })); ok("the workbook is made", r.status === 200 && r.b.subarray(0, 2).toString() === "PK", JSON.stringify(r.j));
  r = await A("POST", "export", new URLSearchParams({ format: "xlsx", state: JSON.stringify({ report: slug }) })); ok("not without the missing answer", r.status === 422, String(r.status));
  r = await A("POST", "export", new URLSearchParams({ format: "csv", state: JSON.stringify({ ...B[0], of: slug, given: { Jour: "2026-07-26" } }) })); const csv = r.b.toString();
  ok("one table as CSV says which day it is", r.status === 200 && csv.includes("Jour analysé") && csv.includes("26/07/2026"), csv.slice(0, 500));

  r = await A("GET", "reports/" + slug + "/bundle"); const y = r.b.toString();
  ok("the file carries the questions", y.includes("parameters:") && y.includes('PARAMETRE("Jour")'), y.slice(0, 600));
  r = await A("POST", "reports/import", { yaml: y.replace("label: Seuil de trafic", "label: Trafic minimum"), replace: true });
  const back = (await A("GET", "reports/" + slug)).j.state; ok("edited in the file, taken back", back.params?.find(p => p.name === "Seuil")?.label === "Trafic minimum" && !r.j.refused.length, JSON.stringify(r.j.refused));
  ok("and nothing else moved", JSON.stringify(back.params).replace("Trafic minimum", "Seuil de trafic") === JSON.stringify(rep.state.params) && JSON.stringify(back.blocks[0].filters) === JSON.stringify(B[0].filters), JSON.stringify(back.params));
  r = await A("POST", "reports/import", { yaml: y.replace(/PARAMETRE\("Seuil"\)/, 'PARAMETRE("Absent")'), replace: true, dry_run: true });
  ok("a parameter nobody asks is refused by name", r.j.refused?.some(x => x.why.includes("Absent")), JSON.stringify(r.j).slice(0, 400));
  const now = (await A("GET", "reports/" + slug)).j; r = await A("POST", "reports/" + slug + "/tables", { was: now.updated_at, action: "move", at: 0, to: 1 });
  ok("moving a table keeps the questions", r.status === 200 && (await A("GET", "reports/" + slug)).j.state.params?.length === 5, JSON.stringify(r.j));
  await A("POST", "reports/" + slug + "/tables", { was: r.j.updated_at, action: "move", at: 1, to: 0 });
} finally { if (kept) console.log("kept " + slug); else ok("the report is removed", (await A("DELETE", "reports/" + slug)).status === 200); }
console.log(failed ? failed + " FAILED" : "ALL PASS"); process.exit(failed ? 1 : 0);
