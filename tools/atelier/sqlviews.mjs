// A VIEW AN ANALYST WROTE. Nothing is created in the source: the SELECT is stored and wrapped as a
// derived table at query time. This checks that a write is refused, that a read is described, published,
// run, totalled, filtered and exported, and that the definition never reaches a client.
//   node tools/atelier/sqlviews.mjs
const BASE = "http://127.0.0.1:3002";
let bad = 0;
const ok = (what, pass, extra = "") => { if (!pass) bad++; console.log(`  ${pass ? "PASS " : "FAIL "}${what}${extra ? "  — " + extra : ""}`); };
async function signIn(user, pass) {
  const jar = {};
  const put = r => { for (const c of (r.headers.getSetCookie?.() || [])) { const [k, v] = c.split(";")[0].split("="); jar[k] = v; } };
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/", { redirect: "manual" }); put(r);
  const t = (await r.text()).match(/name="csrf_token"[^>]*value="([^"]+)"/);
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual",
    headers: { "content-type": "application/x-www-form-urlencoded", cookie: ck() },
    body: new URLSearchParams({ csrf_token: t[1], username: user, password: pass }).toString() }); put(r);
  const page = await (await fetch(BASE + "/sharpsight/atelier/", { headers: { cookie: ck() } })).text();
  const csrf = (page.match(/id="csrf_token"[^>]*value="([^"]+)"/) || [])[1] || "";
  const H = () => ({ cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: BASE + "/sharpsight/atelier/" });
  return { ck, csrf,
    get: p => fetch(BASE + "/sharpsight/atelier" + p, { headers: { cookie: ck() } }),
    post: (p, b) => fetch(BASE + "/sharpsight/atelier" + p, { method: "POST", headers: H(), body: JSON.stringify(b) }) };
}
const N = await signIn("analyste", "Analyste2026");
const C = await signIn("client", "AtelierClient2026");
const A = await signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || "");

console.log("\n— a statement that writes is refused —");
for (const [sql, label] of [
  ["drop table bi.dim_region", "drop"],
  ["insert into bi.dim_region values ('x','y')", "insert"],
  ["update bi.dim_region set region = 'x'", "update"],
  ["select region from bi.dim_region; drop table bi.dim_region", "a second statement"],
  ["with d as (delete from bi.dim_region returning *) select * from d", "a deleting CTE"],
  ["select * into bi.stolen from bi.dim_region", "select into"],
  ["create table bi.z as select 1", "create table as"],
  ["", "nothing at all"]]) {
  const r = await N.post("/api/sources/3/describe-sql", { sql });
  ok(`refused: ${label}`, r.status >= 400, "HTTP " + r.status);
}

console.log("\n— a read is described —");
const SQL = `select r.region,
       count(*) as jours,
       sum(m.active_users) as clients_actifs,
       avg(m.qoe_score) as score_qoe
from bi.mart_cem_qoe_daily m
join bi.dim_region r on r.region = m.region
group by r.region`;
let r = await N.post("/api/sources/3/describe-sql", { sql: SQL });
const d = await r.json();
ok("the columns come back", r.status === 200 && (d.columns || []).length === 4,
   (d.columns || []).map(c => `${c.name}:${c.type}`).join(" "));
ok("nothing was created in the source",
   !(await (await N.get("/api/sources/3/relations?schema=bi")).json()).relations.some(x => /stolen|^z$/.test(x.name)));

console.log("\n— it publishes, and reads —");
const REC = { database_id: 3, schema_name: "bi", object_name: "v_atelier_regions_sql",
  definition_sql: SQL, label: "Régions — synthèse (requête)", domaine: "Réseau",
  thematique: "Synthèse", columns: d.columns };
r = await N.post("/api/published", REC);
const pub = await r.json();
const VID = "bi.v_atelier_regions_sql";
ok("published", r.status === 200, "HTTP " + r.status + " " + JSON.stringify(pub).slice(0, 80));
ok("it kept the definition", !!pub.definition_sql);
ok("and it is a team view", pub.audience === "team");

r = await N.post("/api/run", { view: VID, columns: [{ name: "region" }, { name: "clients_actifs", agg: "sum" }], totals: true, limit: 50 });
const run = await r.json();
ok("it runs", r.status === 200 && run.rows.length === 16, (run.rows || []).length + " rows, total " + (run.totals || []).join("/"));
r = await N.post("/api/run", { view: VID, columns: [{ name: "region" }, { name: "score_qoe", agg: "avg" }],
  filters: [{ name: "region", op: "~", value: ["casa"] }], limit: 50 });
const filt = await r.json();
ok("it filters", r.status === 200 && filt.rows.length === 1, JSON.stringify(filt.rows || []).slice(0, 60));
r = await N.get(`/api/values?view=${VID}&column=region`);
ok("its values list", r.status === 200 && (await r.json()).values.length === 16);

console.log("\n— the definition is the team's, not the client's —");
r = await A.post("/api/published", { ...REC, audience: "clients" });
ok("an administrator releases it", r.status === 200 && (await r.json()).audience === "clients");
const seen = (await (await C.get("/api/views")).json()).views.find(v => v.id === VID);
ok("the client sees the view", !!seen, seen ? seen.label : "absent");
ok("and not one word of the SQL", !!seen && !JSON.stringify(seen).toLowerCase().includes("select"));
r = await C.post("/api/run", { view: VID, columns: [{ name: "region" }], limit: 50 });
ok("the client reads it", r.status === 200 && (await r.json()).rows.length === 16);
r = await fetch(BASE + "/sharpsight/atelier/api/export", { method: "POST",
  headers: { cookie: C.ck(), "content-type": "application/x-www-form-urlencoded", Referer: BASE + "/sharpsight/atelier/" },
  body: new URLSearchParams({ csrf_token: C.csrf, format: "xlsx", state: JSON.stringify({ view: VID, columns: [{ name: "region" }, { name: "clients_actifs", agg: "sum" }] }) }).toString() });
ok("and exports it", r.status === 200 && !(r.headers.get("content-type") || "").includes("json"),
   (await r.arrayBuffer()).byteLength + " bytes");

console.log("\n— configuring it, then opening it again, must not undo the configuring —");
// The page re-checks the query when a saved view is opened. Before 2026-12-26 that replaced every
// column with the defaults, so opening a released view and saving it stripped its labels, its hidden
// columns and its audience without a word.
const CONFIGURED = { ...REC, audience: "clients", label: "Synthèse régionale",
  description: "Une ligne par région.",
  columns: d.columns.map(c => c.name === "jours"
    ? { ...c, hidden: true }
    : { ...c, label: "L. " + c.name, decimals: c.type === "number" ? 3 : 0 }) };
r = await A.post("/api/published", CONFIGURED);
ok("an administrator configures and releases it", r.status === 200, "HTTP " + r.status);

// what the page does when somebody opens that view: describe the query again, merge, save
const again = await (await A.post(`/api/sources/3/describe-sql`, { sql: SQL })).json();
const merged = again.columns.map(c => {
  const was = (CONFIGURED.columns || []).find(x => x.name === c.name);
  return was ? { ...c, label: was.label, unit: was.unit, decimals: was.decimals, hidden: was.hidden } : c;
});
r = await A.post("/api/published", { ...CONFIGURED, columns: merged });
const after = await r.json();
ok("re-saving keeps the labels", (after.columns || []).every(c =>
     c.name === "jours" || c.label === "L. " + c.name),
   (after.columns || []).map(c => c.label).join(", "));
ok("re-saving keeps the hidden column", (after.columns || []).find(c => c.name === "jours").hidden === true);
ok("re-saving keeps the decimals", (after.columns || []).find(c => c.name === "score_qoe").decimals === 3);
ok("re-saving keeps it released", after.audience === "clients", "audience = " + after.audience);
ok("re-saving keeps the filing", after.domaine === "Réseau" && after.thematique === "Synthèse");

console.log("\n— a label can be cleared, and silence still changes nothing —");
r = await A.post("/api/published", { ...CONFIGURED, columns: merged, domaine: "" });
ok("an empty string clears a label", (await r.json()).domaine === null);
r = await A.post("/api/published", { ...CONFIGURED, columns: merged, domaine: undefined, thematique: undefined });
const quiet = await r.json();
ok("saying nothing leaves the other one alone", quiet.thematique === "Synthèse", "thematique = " + quiet.thematique);

console.log("\n— putting it back —");
await A.post("/api/published", { ...REC, audience: "team" });
await A.post(`/api/published/${VID}/enabled`, { enabled: false });
console.log(bad ? `\n${bad} FAILED\n` : "\nALL PASS\n");
process.exit(bad ? 1 : 0);
