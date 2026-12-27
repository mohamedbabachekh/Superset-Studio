// ONE REPORT, TWO SOURCES — and the arithmetic has to survive the crossing.
//
// A join that returns rows is not a join that is right. Every assertion below compares the composed
// answer against what each side says ON ITS OWN, so a wrong key, a dropped row or a total computed over
// a truncated side fails here rather than in front of a client.
//
//   DEVKIT_ADMIN_USER=admin DEVKIT_ADMIN_PASSWORD=… node tools/atelier/compose.mjs
//
// Connections 1 (« Dev kit store ») and 3 (« SharpSight BI ») are two DIFFERENT Superset connections, so
// this exercises the cross-source path even though both happen to speak PostgreSQL. The Oracle and SQL
// Server hosts are unreachable from this machine, so no test here pretends otherwise.

const BASE = "http://127.0.0.1:3002";
const ROOT = BASE + "/sharpsight/atelier";
let failed = 0;
const ok = (what, cond, extra = "") => {
  if (!cond) failed++;
  console.log("  " + (cond ? "PASS" : "FAIL") + " " + what + (extra ? "  — " + extra : ""));
};

async function signIn(user, pass) {
  const jar = {};
  const keep = r => (r.headers.getSetCookie?.() || []).forEach(c => { const [k, v] = c.split(";")[0].split("="); jar[k] = v; });
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/", { redirect: "manual" }); keep(r);
  const token = /name="csrf_token"[^>]*value="([^"]+)"/.exec(await r.text())[1];
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual",
    headers: { cookie: ck(), "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ csrf_token: token, username: user, password: pass }) }); keep(r);
  if (r.status !== 302) throw new Error(user + ": sign-in refused (HTTP " + r.status + ")");
  const page = await (await fetch(ROOT + "/", { headers: { cookie: ck() } })).text();
  const csrf = (page.match(/id="csrf_token"[^>]*value="([^"]+)"/) || [])[1];
  return {
    ck, csrf,
    get: p => fetch(ROOT + p, { headers: { cookie: ck() } }),
    post: (p, body) => fetch(ROOT + p, { method: "POST",
      headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" },
      body: JSON.stringify(body) }),
  };
}

const A = await signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || "");
const CK = A.ck, CSRF = A.csrf;
const C = await signIn("client", "AtelierClient2026");

const LEFT = "rapports.v_qualite_region_jour";   // connection 1, Dev kit store
const RIGHT = "bi.mart_cem_qoe_daily";           // connection 3, SharpSight BI
const VID = "atelier.v_compose_test";

// ── what each side says on its own, so the join can be checked against it ────────────────────────────
async function alone(view, cols) {
  const r = await A.post("/api/run", { view, columns: cols, filters: [], limit: 5000, totals: true });
  const j = await r.json();
  if (r.status !== 200) throw new Error(view + ": " + j.error);
  return j;
}

console.log("\n— each source, asked on its own —");
const left = await alone(LEFT, [{ name: "region" }, { name: "active_users", agg: "sum" }]);
ok("the left side answers", left.rows.length > 0, left.rows.length + " régions, connexion 1");
const right = await alone(RIGHT, [{ name: "region" }, { name: "qoe_score", agg: "avg" }]);
ok("the right side answers", right.rows.length > 0, right.rows.length + " régions, connexion 3");

const leftBy = Object.fromEntries(left.rows.map(r => [r[0], r[1]]));
const rightBy = Object.fromEntries(right.rows.map(r => [r[0], r[1]]));

// ── publishing a composition ─────────────────────────────────────────────────────────────────────────
console.log("\n— a composed view is published from its parts, not from a form —");
const recipe = {
  kind: "enrich",
  parts: [
    { view: LEFT, prefix: "dk", key: ["region"] },
    { view: RIGHT, prefix: "cem", key: ["region"] },
  ],
};
const publish = (extra = {}) => A.post("/api/published", {
  database_id: 1, schema_name: "atelier", object_name: "v_compose_test",
  label: "Qualité croisée (2 sources)", domaine: "Réseau", thematique: "Synthèse",
  audience: "team", max_rows: 10000, compose: recipe, ...extra,
});
let r = await publish();
let j = await r.json();
ok("it publishes", r.status === 200, "HTTP " + r.status + " " + (j.error || ""));
const names = (j.columns || []).map(c => c.name);
ok("the key appears once, unprefixed", names.filter(n => n === "region").length === 1, names.join(", "));
ok("every other column is prefixed", names.filter(n => n !== "region").every(n => /^(dk|cem)__/.test(n)));
ok("a key is never offered as a measure",
   ((j.columns || []).find(c => c.name === "region") || {}).aggs.length === 0);
ok("the labels say which source", ((j.columns || []).find(c => n2(c)) || {}).label.includes("("),
   ((j.columns || []).find(c => n2(c)) || {}).label);
function n2(c) { return c.name.startsWith("cem__"); }

// ── the join is right, not merely non-empty ──────────────────────────────────────────────────────────
console.log("\n— the arithmetic survives the crossing —");
r = await A.post("/api/run", { view: VID, totals: true, limit: 5000, filters: [],
  columns: [{ name: "region" }, { name: "dk__active_users", agg: "sum" }, { name: "cem__qoe_score", agg: "avg" }] });
j = await r.json();
ok("the composed view runs", r.status === 200, "HTTP " + r.status + " " + (j.error || ""));
ok("it keeps the caller's column order",
   JSON.stringify(j.columns) === JSON.stringify(["region", "dk__active_users", "cem__qoe_score"]), (j.columns || []).join(", "));
ok("« compléter » keeps every row of the first part", j.rows.length === left.rows.length,
   j.rows.length + " vs " + left.rows.length);

let same = 0, wrong = [];
for (const row of j.rows || []) {
  const [region, users, score] = row;
  if (leftBy[region] === users && (rightBy[region] ?? null) === score) same++;
  else wrong.push(region + ": " + users + "/" + leftBy[region] + " · " + score + "/" + rightBy[region]);
}
ok("every joined line matches both sides read separately", wrong.length === 0, wrong.slice(0, 2).join(" ; "));
ok("the parts are reported to whoever publishes", (j.parts || []).length === 2,
   (j.parts || []).map(p => p.label + ":" + p.rows).join(" · "));

const sumLeft = Object.values(leftBy).reduce((a, b) => a + b, 0);
ok("a summed total is the sum of the joined rows", Math.abs(j.totals[1] - sumLeft) < 0.5,
   j.totals[1] + " vs " + sumLeft);
const scores = (j.rows || []).map(r => r[2]).filter(v => v !== null);
const avg = scores.reduce((a, b) => a + b, 0) / scores.length;
ok("an averaged total is averaged, never summed", Math.abs(j.totals[2] - avg) < 1e-6, j.totals[2] + " vs " + avg);

// ── « comparer » drops what only one side has ────────────────────────────────────────────────────────
console.log("\n— « comparer » keeps only what both sides hold —");
await publish({ compose: { ...recipe, kind: "compare" } });
r = await A.post("/api/run", { view: VID, limit: 5000, filters: [],
  columns: [{ name: "region" }, { name: "cem__qoe_score", agg: "avg" }] });
j = await r.json();
const both = Object.keys(leftBy).filter(k => k in rightBy).length;
ok("only the shared keys come back", j.rows.length === both, j.rows.length + " vs " + both);

// ── a filter goes to the side that owns the column ───────────────────────────────────────────────────
console.log("\n— a filter is sent to the side that owns the column —");
await publish({ compose: recipe });
const oneRegion = left.rows[0][0];
r = await A.post("/api/run", { view: VID, limit: 5000,
  filters: [{ name: "region", op: "in", value: [oneRegion] }],
  columns: [{ name: "region" }, { name: "dk__active_users", agg: "sum" }, { name: "cem__qoe_score", agg: "avg" }] });
j = await r.json();
ok("a filter on the key narrows both sides", j.rows.length === 1 && j.rows[0][0] === oneRegion,
   JSON.stringify(j.rows));
ok("and the figures are unchanged by filtering", j.rows[0][1] === leftBy[oneRegion], j.rows[0][1] + " vs " + leftBy[oneRegion]);

r = await A.post("/api/run", { view: VID, limit: 5000,
  filters: [{ name: "cem__qoe_score", op: ">", value: 999 }],
  columns: [{ name: "region" }, { name: "cem__qoe_score", agg: "avg" }] });
j = await r.json();
ok("a filter owned by the second part is applied there", r.status === 200 && j.rows.length === 0,
   "HTTP " + r.status + ", " + (j.rows || []).length + " lignes");

console.log("\n— the filter picker asks the source that holds the column —");
r = await A.get(`/api/values?view=${encodeURIComponent(VID)}&column=region`);
j = await r.json();
ok("a key's values come from the first part", r.status === 200 && j.values.length === left.rows.length,
   "HTTP " + r.status + ", " + (j.values || []).length + " valeurs");
r = await A.get(`/api/values?view=${encodeURIComponent(VID)}&column=cem__rat`);
j = await r.json();
ok("a second part's values come from that part", r.status === 200 && (j.values || []).length > 0,
   JSON.stringify((j.values || []).slice(0, 4)));
r = await A.get(`/api/values?view=${encodeURIComponent(VID)}&column=nulle__part`);
ok("a column of no part is refused", r.status >= 400, (await r.json()).error);

// ── what it refuses ──────────────────────────────────────────────────────────────────────────────────
console.log("\n— what it refuses —");
for (const t of [
  ["one part only", { kind: "enrich", parts: [{ view: LEFT, prefix: "dk", key: ["region"] }] }],
  ["four parts", { kind: "enrich", parts: [1, 2, 3, 4].map((n) => ({ view: LEFT, prefix: "p" + n, key: ["region"] })) }],
  ["a view that is not published", { kind: "enrich", parts: [{ view: LEFT, prefix: "dk", key: ["region"] }, { view: "nulle.part", prefix: "x", key: ["region"] }] }],
  ["a key that is not published", { kind: "enrich", parts: [{ view: LEFT, prefix: "dk", key: ["pas_une_colonne"] }, { view: RIGHT, prefix: "cem", key: ["region"] }] }],
  ["two parts with the same prefix", { kind: "enrich", parts: [{ view: LEFT, prefix: "dk", key: ["region"] }, { view: RIGHT, prefix: "dk", key: ["region"] }] }],
  ["keys of different widths", { kind: "enrich", parts: [{ view: LEFT, prefix: "dk", key: ["region", "day"] }, { view: RIGHT, prefix: "cem", key: ["region"] }] }],
  ["no key at all", { kind: "enrich", parts: [{ view: LEFT, prefix: "dk", key: [] }, { view: RIGHT, prefix: "cem", key: [] }] }],
  ["a way of combining that does not exist", { kind: "cartesien", parts: recipe.parts }],
]) {
  r = await publish({ compose: t[1] });
  const b = await r.json();
  ok("refused: " + t[0], r.status >= 400, "HTTP " + r.status + " " + (b.error || "").slice(0, 80));
}

await publish();   // back to a good recipe
r = await A.post("/api/run", { view: VID, limit: 100, filters: [], columns: [{ name: "pas__une_colonne" }] });
ok("refused: a column belonging to no part", r.status >= 400, (await r.json()).error);

// a composition of a composition
r = await A.post("/api/published", { database_id: 1, schema_name: "atelier", object_name: "v_compose_de_compose",
  label: "Composition de composition", audience: "team",
  compose: { kind: "enrich", parts: [{ view: VID, prefix: "a", key: ["region"] }, { view: RIGHT, prefix: "b", key: ["region"] }] } });
ok("refused: composing a composition", r.status >= 400, (await r.json()).error);

// ── a client sees it only once it is released, and never its recipe ──────────────────────────────────
console.log("\n— the audience rules are the ordinary ones —");
r = await C.post("/api/run", { view: VID, limit: 10, filters: [], columns: [{ name: "region" }] });
ok("a client cannot read a team composition", r.status >= 400, "HTTP " + r.status);

await publish({ audience: "clients" });
r = await C.post("/api/run", { view: VID, limit: 5000, filters: [],
  columns: [{ name: "region" }, { name: "cem__qoe_score", agg: "avg" }] });
j = await r.json();
ok("once released a client reads it", r.status === 200 && j.rows.length > 0, "HTTP " + r.status);
ok("and is told nothing of how it is made", j.sql === null && j.parts === null);
const seen = (await (await C.get("/api/views")).json()).views.find(v => v.id === VID);
ok("the view list hides the recipe too", !!seen && !JSON.stringify(seen).includes(RIGHT),
   seen ? Object.keys(seen).join(",") : "absent");

// withdrawing one part stops the composition
await A.post(`/api/published/${encodeURIComponent(RIGHT)}/enabled`, { enabled: false });
r = await C.post("/api/run", { view: VID, limit: 10, filters: [], columns: [{ name: "region" }] });
ok("withdrawing a part stops the composition at once", r.status >= 400, (await r.json()).error);
await A.post(`/api/published/${encodeURIComponent(RIGHT)}/enabled`, { enabled: true });

console.log("\n— the file is the screen —");
await publish({ audience: "clients" });
r = await fetch(BASE + "/sharpsight/atelier/api/export", { method: "POST",
  headers: { cookie: CK(), "content-type": "application/x-www-form-urlencoded", Referer: ROOT + "/" },
  body: new URLSearchParams({ csrf_token: CSRF, format: "csv",
    state: JSON.stringify({ view: VID, columns: [{ name: "region" }, { name: "dk__active_users", agg: "sum" }] }) }).toString() });
const csv = await r.text();
ok("a composed view exports", r.status === 200 && !(r.headers.get("content-type") || "").includes("json"),
   "HTTP " + r.status + ", " + csv.length + " octets");
ok("the file holds every joined line", csv.split("\n").filter(l => l.trim()).length >= left.rows.length,
   csv.split("\n").filter(l => l.trim()).length + " lignes");
ok("and no part of the recipe", !csv.includes(RIGHT) && !csv.toLowerCase().includes("select"));
await publish({ audience: "team" });

// ── a composition travels as a contract too ─────────────────────────────────────────────────────────
console.log("\n— a composition exports and imports like any other view —");
await publish({ audience: "team" });
r = await A.get(`/api/published/${encodeURIComponent(VID)}/contract`);
const yaml = await r.text();
ok("it exports", r.status === 200 && yaml.includes("compose:"), yaml.split("\n").find(l => /relation:/.test(l)));
ok("the recipe names its parts", yaml.includes(LEFT) && yaml.includes(RIGHT));
r = await A.post("/api/published/import", { yaml, dry_run: true, replace: true });
j = await r.json();
ok("it imports back", (j.ready || []).length === 1 && !(j.refused || []).length,
   JSON.stringify((j.refused || [])[0] || (j.ready || [])[0]));
r = await A.post("/api/published/import", { yaml, replace: true });
ok("and really imports", ((await r.json()).imported || []).includes(VID));
r = await A.post("/api/run", { view: VID, limit: 5000, filters: [],
  columns: [{ name: "region" }, { name: "dk__active_users", agg: "sum" }] });
j = await r.json();
ok("the re-imported composition still runs", r.status === 200 && j.rows.length === left.rows.length,
   "HTTP " + r.status + " " + (j.error || j.rows.length));

const broken = yaml.replace(RIGHT, "nulle.part");
r = await A.post("/api/published/import", { yaml: broken, replace: true });
j = await r.json();
ok("a recipe naming a view we have not got is refused", !(j.imported || []).length,
   ((j.refused || [])[0] || {}).why);

// ── putting it back ──────────────────────────────────────────────────────────────────────────────────
console.log("\n— putting it back —");
await A.post(`/api/published/${encodeURIComponent(VID)}/enabled`, { enabled: false });
await A.post(`/api/published/${encodeURIComponent(VID)}/delete`, {});
console.log("  " + VID + " removed");

console.log(failed ? `\n${failed} FAILED` : "\nALL PASS");
process.exit(failed ? 1 : 0);
