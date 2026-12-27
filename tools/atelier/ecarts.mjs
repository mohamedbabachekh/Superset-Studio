// WHAT AN SSRS REPORT SHOWS, SHOWN HERE: charts, a crossed table with an evolution column, a numbered table with its
// total, one figure per line. fixtures/ecarts.rdl is imported on the kit's own PostgreSQL, run, exported, sent out as
// YAML and taken back. The figures are worked out again here from the formula of its query.
//   DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… node tools/atelier/ecarts.mjs [where to keep the workbook]
import { readFileSync, writeFileSync } from "node:fs";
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

const xml = readFileSync(new URL("./fixtures/ecarts.rdl", import.meta.url), "utf8"), near = (a, b) => Math.abs(a - b) < 0.011;
const db = (await A("GET", "published")).j.views.find(v => (v.view_id || v.id) === "rapports.v_qualite_region_jour").database_id;
const doy = d => 205 + d, CITIES = [["Casablanca", "Ouest", 820, 1], ["Rabat", "Ouest", 540, 2], ["Tanger", "Nord", 410, 3], ["Tétouan", "Nord", 190, 4], ["Fès", "Centre", 330, 5], ["Meknès", "Centre", 240, 6], ["Marrakech", "Sud", 460, 7], ["Agadir", "Sud", 300, 8]];
const v = (c, d) => Math.round(c[2] * (1 + 0.12 * Math.sin(doy(d) + c[3])) * 100) / 100, D = [0, 1, 2, 3, 4, 5, 6], sum = a => a.reduce((x, y) => x + y, 0);

let r = await A("POST", "rdl/import", { files: [{ path: "Contrôle/Essai écarts API.rdl", xml }], sources: { ESSAI_ECARTS: db } }); const slug = r.j.files[0].slug;
ok("it comes over with nothing missing", r.j.files[0].status === "ok" && !!slug, JSON.stringify(r.j));
try {
  const rep = (await A("GET", "reports/" + slug)).j, B = rep.state.blocks;
  ok("six items, in the order of the page, no note", B.map(b => b.title).join("|") === "Trafic par ville|Trafic par zone, ville et jour|Dernier jour|Répartition par zone|Trafic par jour et zone|Synthèse" && B.every(b => !b.notes?.length), JSON.stringify(B.map(b => [b.title, b.notes])));
  ok("the three charts are charts", [0, 3, 4].map(i => B[i].chart?.type).join() === "line,pie,column" && B[4].chart.stacked === true);
  const runs = await Promise.all(B.map(b => A("POST", "run", b))), R = runs.map(x => x.j);
  ok("all six run", runs.every(x => x.status === 200), JSON.stringify(R.map(x => x.error)));
  const at = (i, n) => R[i].columns.indexOf(n), city = (i, c) => R[i].rows.filter(x => x.includes(c));
  const total = sum(CITIES.flatMap(c => D.map(d => v(c, d))));
  ok("each city, each day", R[0].rows.length === 56 && CITIES.every(c => { const got = city(0, c[0]).map(x => x[at(0, "trafic")]).sort((a, b) => a - b), want = D.map(d => v(c, d)).sort((a, b) => a - b); return got.every((g, i) => near(g, want[i])); }));
  const evo = CITIES.map(c => (v(c, 6) - v(c, 5)) / v(c, 5));
  ok("the evolution of the last day", CITIES.every((c, i) => city(1, c[0]).some(x => x.some(y => typeof y === "number" && Math.abs(y - evo[i]) < 1e-4))), JSON.stringify(R[1].rows[0]));
  const last = CITIES.map(c => [c[0], v(c, 6)]).sort((a, b) => b[1] - a[1]);
  ok("the last day, numbered from the largest", last.every((x, i) => R[2].rows[i].includes(i + 1) && R[2].rows[i].includes(x[0]) && R[2].rows[i].some(y => near(y, x[1]))), JSON.stringify(R[2].rows));
  ok("the share is of every row of the query, as SSRS counts it", R[2].rows[0].some(y => Math.abs(y - last[0][1] / total) < 1e-6), JSON.stringify(R[2].rows[0]));
  ok("its total line", R[2].totals.some(y => near(y, sum(last.map(x => x[1])))), JSON.stringify(R[2].totals));
  r = await A("GET", "reports/" + slug + "/bundle"); const y = r.b.toString();
  r = await A("POST", "reports/import", { yaml: y.replace("title: Dernier jour", "title: Dernier jour connu"), replace: true });
  const back = (await A("GET", "reports/" + slug)).j.state.blocks; ok("the renamed table is taken", back?.[2]?.title === "Dernier jour connu", JSON.stringify(r.j.refused || r.j));
  const keep = b => JSON.stringify(["view", "columns", "filters", "sort", "group", "pivot", "chart"].map(k => { const x = b[k]; return Array.isArray(x) && !x.length && k !== "group" ? null : x ?? null; }), (k, x) => x && typeof x === "object" && !Array.isArray(x) ? Object.fromEntries(Object.entries(x).filter(([, z]) => z !== null && z !== false && z !== "").sort()) : x);
  B.forEach((b, i) => { if (keep(b) !== keep(back[i])) console.log(keep(b) + "\n" + keep(back[i])); });
  ok("YAML out and back changes nothing else", B.every((b, i) => keep(b) === keep(back[i])));
  r = await A("POST", "export", new URLSearchParams({ format: "xlsx", state: JSON.stringify({ report: slug }) })); ok("the workbook is made", r.status === 200 && r.b.subarray(0, 2).toString() === "PK", JSON.stringify(r.j));
  if (process.argv[2]) writeFileSync(process.argv[2], r.b);
  ok("with its three charts drawn by Excel", ["1", "2", "3"].every(n => r.b.includes("xl/charts/chart" + n + ".xml")) && !r.b.includes("xl/charts/chart4.xml"));
} finally { ok("the report is removed", (await A("DELETE", "reports/" + slug)).status === 200); }
console.log(failed ? failed + " FAILED" : "ALL PASS"); process.exit(failed ? 1 : 0);
