// A PUBLISHED VIEW TRAVELS AS A FILE, OR IT DOES NOT TRAVEL.
//
// Everything the Atelier knows about a view lives in one table on one Superset. The contract YAML is how
// that decision leaves the machine: committed beside the platform's governed files, reviewed, and
// published again on another instance. This checks the round trip, and — more importantly — that reading
// a file back grants nothing. A YAML is an input, not a permission.
//
//   DEVKIT_ADMIN_USER=admin DEVKIT_ADMIN_PASSWORD=… node tools/atelier/contracts.mjs
import YAML from "node:util";   // not a YAML parser: the assertions below read the text, on purpose

const BASE = "http://127.0.0.1:3002";
const ROOT = BASE + "/sharpsight/atelier";
let failed = 0;
const ok = (who, what, cond, extra = "") => {
  if (!cond) failed++;
  console.log("  " + (cond ? "PASS" : "FAIL") + " " + who.padEnd(9) + " " + what + (extra ? "  — " + extra : ""));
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
    user,
    get: p => fetch(ROOT + p, { headers: { cookie: ck() } }),
    post: (p, body) => fetch(ROOT + p, { method: "POST",
      headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" },
      body: JSON.stringify(body) }),
  };
}

const A = await signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || "");
const N = await signIn("analyste", "Analyste2026");
const C = await signIn("client", "AtelierClient2026");

// ── 1. export ────────────────────────────────────────────────────────────────────────────────────────
console.log("\n— a view comes out as a file —");
let r = await A.get("/api/published/contracts");
const all = await r.text();
ok("admin", "every contract downloads", r.status === 200, "HTTP " + r.status + ", " + all.length + " bytes");
ok("admin", "it is offered as a file",
   (r.headers.get("content-disposition") || "").includes("attachment"), r.headers.get("content-disposition"));
ok("admin", "it names the connection, not just an id", /connection: /.test(all));
ok("admin", "it carries the filing", /domaine:/.test(all) && /thematique:/.test(all));
ok("admin", "it carries the audience", /audience:/.test(all));
ok("admin", "it is versioned", /contract: 1/.test(all));

r = await C.get("/api/published/contracts");
ok("client", "a reader cannot export contracts", r.status === 403, "HTTP " + r.status);

// ── 2. a round trip changes nothing ──────────────────────────────────────────────────────────────────
console.log("\n— the same file, read back, is the same view —");
const VID = "rapports.v_qualite_region_jour";
const before = await (await A.get(`/api/published/${encodeURIComponent(VID)}/contract`)).text();
ok("admin", "one view exports on its own", before.includes(VID), before.split("\n")[1]);

r = await A.post("/api/published/import", { yaml: before, dry_run: true });
let j = await r.json();
ok("admin", "a dry run refuses to overwrite silently", r.status === 200 && j.refused.length === 1 && !j.ready.length,
   (j.refused[0] || {}).why);
r = await A.post("/api/published/import", { yaml: before, dry_run: true, replace: true });
j = await r.json();
ok("admin", "with « replace » it is ready", j.ready.length === 1 && j.ready[0].replacing === true);
ok("admin", "a dry run writes nothing", (j.imported || []).length === 0);

r = await A.post("/api/published/import", { yaml: before, replace: true });
j = await r.json();
ok("admin", "importing it back works", (j.imported || []).includes(VID), JSON.stringify(j.refused));
const after = await (await A.get(`/api/published/${encodeURIComponent(VID)}/contract`)).text();
// Only the dated header comment is excused. « rows: » used to be excused too, which hid that every
// import nulled the row estimate — and with it « exiger un calcul au-delà de », a threshold that
// cannot fire without one.
const strip = t => t.split("\n").filter(l => !/^# /.test(l)).join("\n");
ok("admin", "and the view is unchanged, estimate included", strip(before) === strip(after));
const rowsLine = t => (t.split("\n").find(l => l.startsWith("  rows:")) || "(no rows line)").trim();
ok("admin", "the estimate survived the round trip", rowsLine(before) === rowsLine(after),
   rowsLine(before) + " -> " + rowsLine(after));

// Comparing « null » to « null » proves little, so the same check runs again with a real number on
// the row — an import used to overwrite the estimate unconditionally, so a view that HAD one lost it.
// It runs on this harness's own throwaway row, never on a real view: seeding 4242 onto a published
// view and leaving it there would be exactly the drift being fixed.

// ── 3. a file grants nothing ─────────────────────────────────────────────────────────────────────────
console.log("\n— a YAML is an input, not a permission —");
const forged = (body) => ({ yaml: body });

r = await C.post("/api/published/import", forged(before));
ok("client", "a reader cannot import at all", r.status === 403, "HTTP " + r.status);

// the analyst holds connection 3 only; this contract names « Dev kit store » (connection 1)
r = await N.post("/api/published/import", { yaml: before, dry_run: true, replace: true });
j = await r.json();
ok("analyste", "a connection they were not granted is refused", !j.ready.length && j.refused.length === 1,
   (j.refused[0] || {}).why);

// an analyst may not release to clients by writing it in a file
const mineYaml = `
contract: 1
source:
  connection: SharpSight BI (read-only)
  schema: atelier
  object: v_contrat_test
view:
  label: Contrat de test
  audience: clients
  domaine: Réseau
  thematique: Synthèse
columns:
  - name: region
    type: string
  - name: jours
    type: number
    agg: [sum, drop_table]
limits:
  max_rows: 500
definition_sql: |
  select region, count(*) as jours from bi.mart_cem_qoe_daily group by region
`;
// replace, because the row survives from the previous run: the collision guard is covered above
r = await N.post("/api/published/import", { yaml: mineYaml, replace: true });
j = await r.json();
ok("analyste", "their own definition imports", (j.imported || []).includes("atelier.v_contrat_test"),
   JSON.stringify(j.refused));
ok("analyste", "but « clients » written in a file does not release it",
   (j.ready[0] || {}).audience === "team" && (j.ready[0] || {}).downgraded === true);
const mine = await (await N.get("/api/published")).json();
const made = (mine.views || []).find(v => v.view_id === "atelier.v_contrat_test");
ok("analyste", "an aggregation the Atelier does not know is dropped",
   !!made && JSON.stringify((made.columns.find(c => c.name === "jours") || {}).aggs) === '["sum"]',
   JSON.stringify((made || {}).columns && made.columns.map(c => c.name + ":" + (c.aggs || []).join("/"))));
ok("analyste", "the limit from the file is kept", !!made && made.max_rows === 500, (made || {}).max_rows);

// ── 3b. a file does not put a withdrawn view back in front of its audience ───────────────────────────
// Importing eleven contracts on 2026-12-26 re-published all eight withdrawn views, `bi.dim_region`
// among them — and that one is open to clients. A contract carries no « published » field, and silence
// about a field has never meant « change it ».
console.log("\n— importing a contract does not republish what was withdrawn —");
const WID = "atelier.v_contrat_test";
await N.post(`/api/published/${encodeURIComponent(WID)}/enabled`, { enabled: false });
let state = async (who, id) => ((await (await who.get("/api/published")).json()).views || [])
  .find(v => v.view_id === id);
ok("analyste", "the view starts withdrawn", (await state(N, WID)).enabled === false);

r = await N.post("/api/published/import", { yaml: mineYaml, dry_run: true, replace: true });
j = await r.json();
ok("analyste", "the dry run says it stays withdrawn", (j.ready[0] || {}).enabled === false,
   JSON.stringify((j.ready[0] || {})));
r = await N.post("/api/published/import", { yaml: mineYaml, replace: true });
j = await r.json();
ok("analyste", "importing it changes the definition, not the publication",
   (j.imported || []).includes(WID) && (await state(N, WID)).enabled === false,
   JSON.stringify(j.refused));

// And the other direction: a view this Superset has never seen arrives published, so an import is
// still an import. The audience clamp above is what decides who « published » means. This asks the
// dry run rather than importing, because a run that really created the row could only prove it once:
// the second run would find it already there, and a check that leaves rows behind is the drift again.
r = await N.post("/api/published/import",
                 { yaml: mineYaml.replace("v_contrat_test", "v_contrat_jamais_vu"), dry_run: true });
j = await r.json();
ok("analyste", "a view that is new here would arrive published",
   (j.ready[0] || {}).enabled === true && (j.imported || []).length === 0,
   JSON.stringify(j.ready[0] || j.refused));

// the seeded-estimate half of the round trip, on the row this harness owns
{
  const mine0 = ((await (await N.get("/api/published")).json()).views || [])
    .find(v => v.view_id === WID);
  r = await N.post("/api/published", { database_id: mine0.database_id, schema_name: mine0.schema_name,
    object_name: mine0.object_name, columns: mine0.columns, max_rows: mine0.max_rows,
    label: mine0.label, definition_sql: mine0.definition_sql, row_estimate: 4242 });
  ok("analyste", "an estimate can be put on a view", r.status === 200, "HTTP " + r.status);
  const doc = await (await N.get(`/api/published/${encodeURIComponent(WID)}/contract`)).text();
  await N.post("/api/published/import", { yaml: doc, replace: true });
  const back = await (await N.get(`/api/published/${encodeURIComponent(WID)}/contract`)).text();
  ok("analyste", "and importing its contract does not wipe it",
     /^  rows: 4242$/m.test(back),
     (back.split("\n").find(l => l.startsWith("  rows:")) || "(none)").trim());
}

// ── 3c. a contract is complete, or it is not a contract ──────────────────────────────────────────────
// Three fields used to fall out of the file and be silently reinvented on the way back in: a hidden
// column came back visible (a disclosure, not a cosmetic difference), an export that had been turned
// off came back on, and a composition shipped with its own parts was refused because the parts had not
// been written yet when its recipe was checked.
console.log("\n— the file carries everything that was decided —");
{
  const doc = await (await A.get(`/api/published/${encodeURIComponent(VID)}/contract`)).text();
  const v = ((await (await A.get("/api/published")).json()).views || []).find(x => x.view_id === VID);
  ok("admin", "the contract states whether export is allowed", /^  exportable: /m.test(doc),
     (doc.split("\n").find(l => l.includes("exportable")) || "(absent)").trim());

  // hide a column, round-trip, and see it come back hidden
  const cols = v.columns.map((c, i) => i === v.columns.length - 1 ? { ...c, hidden: true } : c);
  r = await A.post("/api/published", { database_id: v.database_id, schema_name: v.schema_name,
    object_name: v.object_name, columns: cols, max_rows: v.max_rows, label: v.label,
    description: v.description, certified: v.certified, deny_raw_over: v.deny_raw_over,
    row_estimate: v.row_estimate, audience: v.audience, exportable: false,
    domaine: v.domaine, thematique: v.thematique });
  ok("admin", "a column can be hidden and export turned off", r.status === 200, "HTTP " + r.status);
  const hid = await (await A.get(`/api/published/${encodeURIComponent(VID)}/contract`)).text();
  ok("admin", "the hidden column is in the file", /hidden: true/.test(hid));
  ok("admin", "and « exportable: false » with it", /exportable: false/.test(hid));
  await A.post("/api/published/import", { yaml: hid, replace: true });
  const v2 = ((await (await A.get("/api/published")).json()).views || []).find(x => x.view_id === VID);
  ok("admin", "importing keeps the column hidden",
     v2.columns.filter(c => c.hidden).length === 1, JSON.stringify(v2.columns.filter(c => c.hidden).map(c => c.name)));
  ok("admin", "and does not switch export back on", v2.exportable === false, String(v2.exportable));

  // put the view back the way it was found
  r = await A.post("/api/published", { database_id: v.database_id, schema_name: v.schema_name,
    object_name: v.object_name, columns: v.columns, max_rows: v.max_rows, label: v.label,
    description: v.description, certified: v.certified, deny_raw_over: v.deny_raw_over,
    row_estimate: v.row_estimate, audience: v.audience, exportable: true,
    domaine: v.domaine, thematique: v.thematique });
  const v3 = ((await (await A.get("/api/published")).json()).views || []).find(x => x.view_id === VID);
  ok("admin", "and the view is handed back as it was found",
     v3.exportable === true && !v3.columns.some(c => c.hidden) && v3.deny_raw_over === v.deny_raw_over
     && v3.description === v.description, "HTTP " + r.status);
}

// a bundle carrying a composition AND the views it joins, none of them published here
{
  // its own composition, removed at the end: nothing on the kit has to be there already
  const MINE = "atelier.v_essai_contrats";
  await A.post("/api/published", { database_id: 1, schema_name: "atelier", object_name: "v_essai_contrats", label: "Essai composé",
    audience: "team", max_rows: 10000, compose: { kind: "enrich", parts: [
      { view: "rapports.v_qualite_region_jour", prefix: "dk", key: ["region"] }, { view: "bi.mart_cem_qoe_daily", prefix: "cem", key: ["region"] }] } });
  const bundle = await (await A.get("/api/published/contracts")).text();
  await A.post(`/api/published/${encodeURIComponent(MINE)}/enabled`, { enabled: false });
  await A.post(`/api/published/${encodeURIComponent(MINE)}/delete`, {});
  const docs = bundle.split(/^---$/m);
  const part = docs.find(d => d.includes("object: v_qualite_region_jour"));
  const comp = docs.find(d => /^compose:/m.test(d) && d.includes("object: v_essai_contrats"));
  ok("admin", "the kit holds a composition to test with", !!comp && !!part,
     comp ? (comp.split("\n").find(l => l.startsWith("  id:")) || "").trim() : "(none)");
  if (comp && part) {
    // the composition FIRST in the file, so only ordering can make it work
    r = await A.post("/api/published/import", { yaml: comp + "\n---\n" + part,
                                                dry_run: true, replace: true });
    j = await r.json();
    ok("admin", "a composition is planned after the parts it joins, whatever order the file is in",
       j.ready.length === 2 && !j.refused.length,
       JSON.stringify((j.refused[0] || {}).why || j.ready.map(x => x.view_id)));
  }
}

// ── 4. a file that writes, or lies, is refused ───────────────────────────────────────────────────────
console.log("\n— a contract is checked like anything else —");
const bad = (name, yaml, hint) => ({ name, yaml, hint });
for (const t of [
  bad("a statement that writes", mineYaml.replace("select region, count(*) as jours from bi.mart_cem_qoe_daily group by region",
                                                  "drop table bi.mart_cem_qoe_daily"), "lecture"),
  bad("a forbidden function", mineYaml.replace("count(*) as jours", "count(*) as jours, version() as v"), "interdit"),
  bad("a relation that is not there", mineYaml.replace("definition_sql: |", "definition_sql_off: |")
                                              .replace("object: v_contrat_test", "object: pas_de_table"), ""),
  bad("a connection this Superset has not got", mineYaml.replace("SharpSight BI (read-only)", "Un autre Superset"), "introuvable"),
]) {
  r = await N.post("/api/published/import", { yaml: t.yaml, replace: true });
  j = await r.json();
  const why = ((j.refused || [])[0] || {}).why || "";
  ok("analyste", "refused: " + t.name, r.status === 400 || ((j.imported || []).length === 0 && j.refused.length > 0),
     (why || JSON.stringify(j)).slice(0, 110));
}

for (const t of [
  ["not YAML at all", "{{{{"],
  ["an empty file", "   "],
  ["a document with no relation", "contract: 1\nview:\n  label: rien\n"],
  ["an audience that does not exist", mineYaml.replace("audience: clients", "audience: tout le monde")],
]) {
  r = await N.post("/api/published/import", { yaml: t[1] });
  const body = await r.json();
  ok("analyste", "refused: " + t[0], r.status === 400, (body.error || "").slice(0, 90));
}

// ── 5. putting it back ───────────────────────────────────────────────────────────────────────────────
console.log("\n— putting it back —");
r = await A.post("/api/published/import", { yaml: before, replace: true });
console.log("  " + VID + " restored from its own contract: " + JSON.stringify((await r.json()).imported));
await N.post(`/api/published/${encodeURIComponent("atelier.v_contrat_test")}/enabled`, { enabled: false });
await N.post(`/api/published/${encodeURIComponent("atelier.v_contrat_test")}/delete`, {});

console.log(failed ? `\n${failed} FAILED` : "\nALL PASS");
process.exit(failed ? 1 : 0);
