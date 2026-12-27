// CALCULATED COLUMNS and CHANGING A REPORT'S TABLES, through the API, on reports this script makes and removes.
//   DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… node tools/atelier/calc.mjs [where to keep the workbook]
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

const Q = "rapports.v_qualite_region_jour", near = (a, b) => Math.abs(a - b) < 1e-9 * Math.max(1, Math.abs(b));
const F = { name: "calc_t", agg: "none", label: "Par point", formula: "[active_users] / [qoe_score]", dec: 1 };
const base = [{ name: "region", agg: "none" }, { name: "active_users", agg: "sum" }, { name: "qoe_score", agg: "avg" }];
const state = { view: Q, columns: [...base, F], filters: [], sort: [], limit: 1000, totals: true };

// ── a run ──
let r = await A("POST", "run", state), rows = r.j.rows || [];
ok("the column is worked out on every row", rows.length > 3 && rows.every(x => near(x[3], x[1] / x[2])), JSON.stringify(r.j).slice(0, 300));
ok("its total is the ratio of the totals", near(r.j.totals[3], r.j.totals[1] / r.j.totals[2]), JSON.stringify(r.j.totals));
ok("the database is not asked about it", !/calc_t|Par point/.test(r.j.sql) && r.j.columns[3] === "calc_t");
const best = Math.max(...rows.map(x => x[3]));
r = await A("POST", "run", { ...state, sort: [{ name: "calc_t", dir: "desc" }], limit: 2 });
ok("sorted on it, then cut", r.j.rows.length === 2 && near(r.j.rows[0][3], best) && r.j.truncated === true, JSON.stringify(r.j.rows));
r = await A("POST", "run", { ...state, columns: [F, ...base] }); ok("it can stand first", near(r.j.rows[0][0], r.j.rows[0][2] / r.j.rows[0][3]));
r = await A("POST", "formula", { view: Q, columns: [...base, { ...F, formula: "[inconnue] * 2" }] }); ok("an unknown column is named", r.status === 400 && r.j.error.includes("inconnue"), r.j.error);
r = await A("POST", "run", { ...state, columns: [...base, { ...F, name: "region_code", formula: "1;drop table x" }] }); ok("a formula is never SQL", r.status === 400, JSON.stringify(r.j).slice(0, 200));
r = await C("POST", "run", state); ok("a client may calculate too, and sees no SQL", r.status === 200 && r.j.sql === null && r.j.rows[0].length === 4);

// ── files ──
const file = (who, format, s) => who("POST", "export", new URLSearchParams({ format, state: JSON.stringify(s) }));
r = await file(A, "csv", state); const csv = r.b.toString(); ok("the CSV has the column, its heading and its formula", /;Par point\r?\n/.test(csv) && csv.includes("Colonnes calculées") && csv.includes("Par point = ["), csv.slice(0, 600));

// ── a one-table report ──
r = await A("POST", "reports", { name: Z, state, description: "gardée", tags: ["essai"] }); const one = r.j.slug; ok("saved", !!one, JSON.stringify(r.j).slice(0, 200));
await A("POST", "reports", { slug: one, name: Z, state }); r = await A("GET", "reports/" + one);
ok("reopened with its formula, not called out of date", r.j.stale === null && r.j.state.columns[3].formula === F.formula);
ok("saving from the builder keeps description and tags", r.j.description === "gardée" && r.j.tags[0] === "essai", JSON.stringify([r.j.description, r.j.tags]));
const y = (await A("GET", "reports/" + one + "/bundle")).b.toString(); ok("the YAML says it", y.includes("formula:") && y.includes("Par point") && y.includes("decimals: 1"), y.slice(0, 900));
r = await A("POST", "reports/import", { yaml: y, replace: true, dry_run: true }); ok("and reads back as the same report", r.j.unchanged.reports === 1, JSON.stringify(r.j).slice(0, 400));
r = await A("POST", "reports/import", { yaml: y.replace("[qoe_score]", "[nimporte]"), replace: true, dry_run: true }); ok("a wrong formula in a file is refused", r.j.refused.length === 1 && /nimporte/.test(r.j.refused[0].why), JSON.stringify(r.j.refused));

// ── a report of several tables ──
const c = (...n) => n.map(x => Array.isArray(x) ? { name: x[0], agg: x[1], label: "T " + x[0] } : { name: x, label: "T " + x });
const blocks = [{ title: "Un", data: Q, columns: c("region", ["active_users", "sum"], ["qoe_score", "avg"]), notes: ["La colonne calculée « Par point » n’est pas reprise.", "Un autre écart."] },
  { title: "Deux", data: Q, columns: c("region", "date", ["qoe_score", "avg"]), pivot: { rows: ["region"], cols: ["date"], values: ["qoe_score"] }, filters: [{ name: "date", op: "between", value: ["2026-07-27", "2026-07-28"] }] },
  { title: "Trois", data: Q, columns: c("region") }];
r = await A("POST", "reports/import", { files: { "a.yaml": JSON.stringify({ rapport: 1, name: Z + " multi", blocks }) } }); const many = r.j.imported[0];
let rep = (await A("GET", "reports/" + many)).j; const tables = (body, who = A) => who("POST", "reports/" + many + "/tables", { was: rep.updated_at, ...body });
const again = async () => { rep = (await A("GET", "reports/" + many)).j; return rep.state.blocks; };
const pause = () => new Promise(x => setTimeout(x, 1100));
await pause(); let b = rep.state.blocks[0];
r = await tables({ action: "save", at: 0, title: "Un bis", state: { ...b, columns: [...b.columns, F], limit: 500 } }); const old = rep.updated_at; b = await again();
ok("one table changes, the others do not", r.status === 200 && b[0].title === "Un bis" && b[0].columns[3].formula === F.formula && b[0].columns[0].label === "T region" && b[1].title === "Deux" && !!b[1].pivot, JSON.stringify(r.j) + JSON.stringify(b[0]).slice(0, 400));
ok("the note about that missing column goes, the other stays", b[0].notes.length === 1 && b[0].notes[0] === "Un autre écart.", JSON.stringify(b[0].notes));
r = await A("POST", "reports/" + many + "/tables", { was: old, action: "delete", at: 0 }); ok("a page left open too long changes nothing", r.status === 409, r.status);
await pause(); r = await tables({ action: "save", at: 1, title: "Deux", state: { ...b[1], columns: [...b[1].columns, { ...F, formula: "[qoe_score] * 2", label: "Double" }] } }); b = await again();
ok("a cross-table takes the new column as a figure", b[1].pivot?.values.join() === "qoe_score,calc_t", JSON.stringify(b[1].pivot));
r = await A("POST", "export", new URLSearchParams({ format: "xlsx", state: JSON.stringify({ report: many }) })); ok("the workbook is made", r.status === 200 && r.b.subarray(0, 2).toString() === "PK", JSON.stringify(r.j));
writeFileSync(process.argv[2] || "atelier-code/essai-calcul.xlsx", r.b);
await pause(); r = await tables({ action: "save", at: 1, title: "Deux", state: { ...b[1], columns: b[1].columns.filter(x => x.name !== "date") } }); b = await again(); ok("without its crossing column it is shown as lines", b[1].pivot === null);
await pause(); r = await tables({ action: "add", title: "Quatre", state: { ...state } }); b = await again(); ok("a table is added at the end", b.length === 4 && b[3].title === "Quatre" && r.j.at === 3);
await pause(); r = await tables({ action: "move", at: 3, to: 0 }); b = await again(); ok("moved", b[0].title === "Quatre" && b[1].title === "Un bis");
await pause(); r = await tables({ action: "delete", at: 0 }); b = await again(); ok("removed", b.length === 3 && b[0].title === "Un bis" && rep.history.some(h => /retiré/.test(h.detail || JSON.stringify(h))), JSON.stringify(rep.history).slice(0, 300));
r = await tables({ action: "save", at: 0, title: "x", state: { ...b[0], columns: [{ name: "region", agg: "sum" }] } }); ok("what cannot run is not saved", r.status === 400, JSON.stringify(r.j));
ok("a client cannot change it", [403, 404].includes((await tables({ action: "delete", at: 0 }, C)).status));
const rdl = (await A("GET", "published?light=1")).j.views.find(v => v.imported && !v.listed);
r = await A("GET", "views?avec=" + encodeURIComponent(rdl.view_id)); ok("the builder can be given an imported query", r.j.views.some(v => v.id === rdl.view_id));
r = await C("GET", "views?avec=" + encodeURIComponent(rdl.view_id)); ok("a client cannot ask for one", !r.j.views.some(v => v.id === rdl.view_id));
for (const s of [one, many]) await A("DELETE", "reports/" + s);
ok("nothing left behind", (await A("GET", "reports/" + many)).status === 404);
console.log(failed ? failed + " FAILED" : "ALL PASS"); process.exit(failed ? 1 : 0);
