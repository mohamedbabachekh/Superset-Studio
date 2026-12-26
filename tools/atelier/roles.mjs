// WHAT EACH AUDIENCE MAY DO. Three people, one script: the client who reads, the analyst who defines
// views and writes reports, and the outsider who is signed into Superset and has no business here.
// Run it after any change to the rights, with the dev kit up:
//   node tools/atelier/roles.mjs
// It needs DEVKIT_ADMIN_USER / DEVKIT_ADMIN_PASSWORD from .env, and the three local users the README
// names. It changes nothing it does not clean up.
const BASE = "http://127.0.0.1:3002";
let bad = 0;
const ok = (who, what, pass, extra = "") => {
  if (!pass) bad++;
  console.log(`  ${pass ? "PASS " : "FAIL "}${who.padEnd(9)} ${what}${extra ? "  — " + extra : ""}`);
};

async function signIn(user, pass) {
  const jar = {};
  const put = r => { for (const c of (r.headers.getSetCookie?.() || [])) { const [k, v] = c.split(";")[0].split("="); jar[k] = v; } };
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/", { redirect: "manual" }); put(r);
  const t = (await r.text()).match(/name="csrf_token"[^>]*value="([^"]+)"/);
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual",
    headers: { "content-type": "application/x-www-form-urlencoded", cookie: ck() },
    body: new URLSearchParams({ csrf_token: t[1], username: user, password: pass }).toString() });
  put(r);
  // Superset's own /api/v1/security/csrf_token/ is 403 for a bare role, so take the token the page
  // itself carries — which is what the browser does.
  const page = await (await fetch(BASE + "/sharpsight/atelier/", { headers: { cookie: ck() } })).text();
  const csrf = (page.match(/id="csrf_token"[^>]*value="([^"]+)"/) || [])[1] || "";
  const H = () => ({ cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf,
                     Referer: BASE + "/sharpsight/atelier/" });
  const get = p => fetch(BASE + "/sharpsight/atelier" + p, { headers: { cookie: ck() }, redirect: "manual" });
  const post = (p, body) => fetch(BASE + "/sharpsight/atelier" + p, { method: "POST", headers: H(), body: JSON.stringify(body) });
  const del = p => fetch(BASE + "/sharpsight/atelier" + p, { method: "DELETE", headers: H() });
  return { ck, csrf, get, post, del };
}

const A = await signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || "");
const N = await signIn("analyste", "Analyste2026");
const C = await signIn("client", "AtelierClient2026");
const O = await signIn("outsider", "Outsider2026");

console.log("\n— the outsider, signed into Superset with no part in this —");
for (const [p, label] of [["/", "the builder"], ["/rapports/", "Rapports"], ["/api/views", "the view list"],
                          ["/api/reports", "the report list"], ["/api/published", "the console API"]])
  ok("outsider", `refused ${label}`, [302, 403].includes((await O.get(p)).status));

console.log("\n— the analyst defines —");
let j = await (await N.get("/api/sources")).json();
ok("analyste", "sees only the connections granted to them", j.databases?.length === 1 && j.databases[0].id === 3,
   (j.databases || []).map(d => `${d.id} ${d.name} (${d.kind})`).join(", "));
ok("analyste", "refused a connection they were not granted", (await N.get("/api/sources/1/schemas")).status === 403);
ok("analyste", "may read the schemas of the one they were granted", (await N.get("/api/sources/3/schemas")).status === 200);

// A relation the administrator has NOT published, picked the way the page does it: describe it first,
// then publish what came back. bi.mart_cem_qoe_daily is deliberately NOT this one — it belongs to the
// administrator, and trying it is the next check.
const REL = { schema: "bi", name: "stg_cem__site_kpi_daily" };
const desc = await (await N.get(`/api/sources/3/describe?schema=${REL.schema}&name=${REL.name}`)).json();
ok("analyste", "may describe a free relation", Array.isArray(desc.columns) && desc.columns.length > 0,
   (desc.columns || []).map(c => c.name).join(", ").slice(0, 70));

console.log("\n— what the analyst may NOT do —");
let r = await N.post("/api/published", { database_id: 3, schema_name: "bi", object_name: "mart_cem_qoe_daily",
  label: "Vol de vue", columns: [{ name: "region", type: "string" }] });
ok("analyste", "publishing the administrator's view is refused", r.status === 403, "HTTP " + r.status);
r = await N.post("/api/published", { database_id: 1, schema_name: "rapports", object_name: "v_qualite_region_jour",
  label: "Connexion interdite", columns: [{ name: "region", type: "string" }] });
ok("analyste", "publishing on a connection they lack is refused", r.status === 403, "HTTP " + r.status);

console.log("\n— the analyst defines a view of their own —");
const OWN = { database_id: 3, schema_name: REL.schema, object_name: REL.name,
  label: "QoE nationale par jour", domaine: "Réseau", thematique: "Qualité de service",
  audience: "clients",            // asked for on purpose: an analyst must not be granted it
  row_estimate: desc.row_estimate, columns: desc.columns };
r = await N.post("/api/published", OWN);
const saved = await r.json();
ok("analyste", "may define it", r.status === 200, "HTTP " + r.status + " " + JSON.stringify(saved).slice(0, 90));
ok("analyste", "asking for the client audience does not grant it", saved.audience === "team",
   "audience = " + saved.audience);
const VID = `${REL.schema}.${REL.name}`;

console.log("\n— the client must not see a team view —");
j = await (await C.get("/api/views")).json();
ok("client", "team view absent from the list", !(j.views || []).some(v => v.id === VID));
ok("client", "the relation name is not sent to a client", (j.views || []).every(v => v.relation === null));
r = await C.post("/api/run", { view: VID, columns: [{ name: desc.columns[0].name }] });
ok("client", "running it by id is refused", r.status !== 200, "HTTP " + r.status);
r = await fetch(BASE + "/sharpsight/atelier/api/export", { method: "POST",
  headers: { cookie: C.ck(), "content-type": "application/x-www-form-urlencoded", Referer: BASE + "/sharpsight/atelier/" },
  body: new URLSearchParams({ csrf_token: C.csrf, format: "csv", state: JSON.stringify({ view: VID, columns: [{ name: desc.columns[0].name }] }) }).toString() });
ok("client", "exporting it by id is refused", (r.headers.get("content-type") || "").includes("json"),
   r.headers.get("content-type"));
ok("client", "values on it are refused", (await C.get(`/api/values?view=${VID}&column=region`)).status !== 200);

console.log("\n— the analyst builds a report on their own view and shares it —");
const state = { view: VID, columns: [{ name: desc.columns[0].name }], filters: [], limit: 50 };
r = await N.post("/api/reports", { name: "Régions — partagé", state });
const rep = await r.json();
ok("analyste", "saves a report on it", r.status === 200 && !!rep.slug, rep.slug || JSON.stringify(rep).slice(0, 70));
r = await N.post(`/api/reports/${rep.slug}/shared`, { shared: true });
ok("analyste", "shares it", r.status === 200);
r = await C.get(`/api/reports/${rep.slug}`);
ok("client", "still cannot open it — the VIEW decides, not the sharing", r.status === 404, "HTTP " + r.status);

console.log("\n— the administrator releases the view to clients —");
r = await A.post("/api/published", { ...OWN, audience: "clients" });
ok("admin", "may release it", r.status === 200 && (await r.json()).audience === "clients");
j = await (await C.get("/api/views")).json();
ok("client", "now sees the view", (j.views || []).some(v => v.id === VID));
r = await C.get(`/api/reports/${rep.slug}`);
const opened = r.status === 200 ? await r.json() : {};
ok("client", "now opens the shared report", r.status === 200, "HTTP " + r.status);
ok("client", "but may not change it", opened.may_change === false);
r = await C.del(`/api/reports/${rep.slug}`);
ok("client", "and deleting it is refused, in so many words", r.status === 403, "HTTP " + r.status + " " + (await r.json()).error);
ok("client", "it is still there afterwards", (await C.get(`/api/reports/${rep.slug}`)).status === 200);

console.log("\n— putting it back —");
await A.post(`/api/reports/${rep.slug}/shared`, { shared: false });
await A.del(`/api/reports/${rep.slug}`);
// Hand the view back to the team before withdrawing it, or the next run finds a released view the
// analyst may no longer touch — which is the rule working, not a failure, but it makes the script
// runnable only once. Moving a view back is an administrator's call too, and this is how it is made.
await A.post("/api/published", { ...OWN, audience: "team" });
await A.post(`/api/published/${VID}/enabled`, { enabled: false });
console.log("  view handed back to the team and withdrawn, report deleted");
console.log(bad ? `\n${bad} FAILED\n` : "\nALL PASS\n");
process.exit(bad ? 1 : 0);
