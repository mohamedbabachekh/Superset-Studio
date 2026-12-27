// A REPORT TRAVELS AS ONE FILE, OR IT DOES NOT TRAVEL.
//
// A view contract says what data exists; a bundle says what somebody made of it. The whole point is
// that the file is self-contained: the report, its columns, its filters, its wording, AND every view
// it needs to run — a composition's parts included. This checks that the round trip is lossless, that
// a hand-edited file behaves, and — the part that matters — that a bundle grants nothing a report
// could not already do.
//
//   DEVKIT_ADMIN_USER=admin DEVKIT_ADMIN_PASSWORD=… node tools/atelier/reports.mjs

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
  return { user,
    get: p => fetch(ROOT + p, { headers: { cookie: ck() } }),
    post: (p, body) => fetch(ROOT + p, { method: "POST",
      headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" },
      body: JSON.stringify(body) }),
    del: p => fetch(ROOT + p, { method: "DELETE",
      headers: { cookie: ck(), "X-CSRFToken": csrf, Referer: ROOT + "/" } }) };
}

const A = await signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || "");
const N = await signIn("analyste", "Analyste2026");
const C = await signIn("client", "AtelierClient2026");

const VIEW = "rapports.v_qualite_region_jour";
const STATE = {
  view: VIEW,
  columns: [{ name: "region", agg: "none" }, { name: "qoe_score", agg: "avg" },
            { name: "active_users", agg: "sum" }],
  filters: [{ name: "date", op: "between", value: ["2026-07-27", "2026-07-30"] }],
  sort: [{ name: "region", dir: "asc" }], limit: 1000, totals: true, dens: "", name: "Bundle de contrôle",
};

// ── 1. a report comes out as one self-contained file ─────────────────────────────────────────────────
console.log("\n— a report comes out as one file —");
let r = await A.post("/api/reports", { name: "Bundle de contrôle", view: VIEW, state: STATE,
                                       description: "Rapport de contrôle du bundle",
                                       tags: ["contrôle", "qualité"] });
let j = await r.json();
const SLUG = j.slug;
ok("admin", "a report saves with a description and tags", !!SLUG && j.tags.length === 2,
   JSON.stringify(j.tags) + " " + (j.description || ""));
ok("admin", "and the trail says who made it",
   (j.history || []).length === 1 && j.history[0].action === "créé" && j.history[0].who === A.user,
   JSON.stringify(j.history));

r = await A.get(`/api/reports/${SLUG}/bundle`);
const file = await r.text();
ok("admin", "the bundle downloads as a file", r.status === 200 &&
   (r.headers.get("content-disposition") || "").includes("attachment"),
   "HTTP " + r.status + ", " + file.length + " bytes");
ok("admin", "it is versioned", /^bundle: 1$/m.test(file));
ok("admin", "it carries the report", /^- id: /m.test(file) && file.includes("Bundle de contrôle"));
ok("admin", "it carries the wording and the filing", /description: /.test(file) && /tags:/.test(file));
ok("admin", "it carries the view the report reads", file.includes("object: v_qualite_region_jour"));
ok("admin", "it names the connection", /connections:/.test(file) && /- name: /.test(file));
ok("admin", "and no address or password is in it",
   !/(password|sqlalchemy|uri|host:|port:|@)/i.test(file.replace(/^#.*$/gm, "")),
   (file.split("\n").find(l => /password|uri|host:/i.test(l)) || "(none)"));
ok("admin", "no YAML anchors, so it stays hand-editable", !/[&*]id\d{3}/.test(file));

// ── 2. the round trip is lossless ────────────────────────────────────────────────────────────────────
console.log("\n— deleted, imported back, identical —");
const before = j.state;
await A.del(`/api/reports/${SLUG}`);
ok("admin", "the report is gone", (await A.get(`/api/reports/${SLUG}`)).status === 404);

r = await A.post("/api/reports/import", { yaml: file, dry_run: true });
j = await r.json();
ok("admin", "a dry run plans the report and writes nothing",
   j.reports.length === 1 && (j.imported || []).length === 0, JSON.stringify(j.refused));
ok("admin", "and leaves the view it already has alone",
   j.views.length === 0 && j.views_untouched.includes(VIEW), JSON.stringify(j.views_untouched));

r = await A.post("/api/reports/import", { yaml: file });
j = await r.json();
ok("admin", "importing it back works", (j.imported || []).length === 1, JSON.stringify(j.refused));
const back = await (await A.get(`/api/reports/${j.imported[0]}`)).json();
const same = k => JSON.stringify(back.state[k]) === JSON.stringify(before[k]);
ok("admin", "the columns survived", same("columns"), JSON.stringify(back.state.columns));
ok("admin", "the filters survived, dates included", same("filters"), JSON.stringify(back.state.filters));
ok("admin", "the sort, limit and totals survived",
   same("sort") && back.state.limit === before.limit && back.state.totals === before.totals);
ok("admin", "the description and tags survived",
   back.description === "Rapport de contrôle du bundle" && back.tags.length === 2,
   JSON.stringify(back.tags));
ok("admin", "the trail says it was imported",
   (back.history || []).some(h => h.action === "importé"), JSON.stringify((back.history || []).map(h => h.action)));

// and it still runs, on the same rows
r = await A.post("/api/run", { view: VIEW, columns: back.state.columns, filters: back.state.filters,
                               sort: back.state.sort, limit: back.state.limit, totals: true });
j = await r.json();
ok("admin", "and the imported report runs", r.status === 200 && (j.rows || []).length > 0,
   ((j.rows || []).length) + " lignes");

// ── 3. a hand-edited file is the point, so it has to behave ──────────────────────────────────────────
console.log("\n— a file somebody edited by hand —");
// an unquoted date loads as a date object, not a string: that used to take the report down
ok("admin", "the exported dates are quoted or re-read as text",
   /2026-07-27/.test(file), (file.split("\n").find(l => l.includes("2026-07-27")) || "").trim());
const edited = file.replace("Bundle de contrôle", "Bundle renommé à la main")
                   .replace(/limit: \d+/, "limit: 200");
r = await A.post("/api/reports/import", { yaml: edited, replace: true });
j = await r.json();
ok("admin", "a renamed, re-limited file imports", (j.imported || []).length === 1, JSON.stringify(j.refused));
const ed = await (await A.get(`/api/reports/${j.imported[0]}`)).json();
ok("admin", "and the edit took", ed.name === "Bundle renommé à la main" && ed.state.limit === 200,
   ed.name + " / " + ed.state.limit);

const typo = file.replace("name: region", "name: regionn");
r = await A.post("/api/reports/import", { yaml: typo, replace: true, dry_run: true });
j = await r.json();
ok("admin", "a column that does not exist is refused by name",
   !j.reports.length && j.refused.length === 1, (j.refused[0] || {}).why);

// ── 4. a bundle grants nothing ───────────────────────────────────────────────────────────────────────
console.log("\n— a bundle is an input, not a permission —");
r = await C.get(`/api/reports/${SLUG}/bundle`);
ok("client", "a reader cannot download a bundle", r.status === 403, "HTTP " + r.status);
r = await C.post("/api/reports/import", { yaml: file });
ok("client", "a reader cannot import one", r.status === 403, "HTTP " + r.status);
r = await C.get("/api/reports/bundle");
ok("client", "nor the whole catalogue", r.status === 403, "HTTP " + r.status);

// the analyst holds connection 3 only; this bundle's view lives on connection 1
r = await N.post("/api/reports/import", { yaml: file, dry_run: true, replace: true });
j = await r.json();
ok("analyste", "a report on data they cannot see is refused",
   !j.reports.length && j.refused.length >= 1, (j.refused[0] || {}).why);

// a file claiming an owner and a share gets neither
const forged = file.replace("reports:", "reports:").replace(/^  - id: .*$/m, m => m + "\n    owner: client\n    shared: true");
r = await A.post("/api/reports/import", { yaml: forged, replace: true });
j = await r.json();
const got = await (await A.get(`/api/reports/${(j.imported || [])[0]}`)).json();
ok("admin", "an owner written in the file is ignored", got.owner === A.user, got.owner);
ok("admin", "and so is a share written in the file", got.shared === false, String(got.shared));

// a view the file carries does not overwrite the one here unless asked
{
  const whole = await (await A.get("/api/reports/bundle?slugs=" + SLUG)).text();
  const tampered = whole.replace(/max_rows: \d+/, "max_rows: 7");
  r = await A.post("/api/reports/import", { yaml: tampered, replace: true, dry_run: true });
  j = await r.json();
  ok("admin", "without « remplacer la vue » the local view is left alone",
     j.views.length === 0 && j.views_untouched.includes(VIEW), JSON.stringify(j.views_untouched));
  r = await A.post("/api/reports/import", { yaml: tampered, replace: true, replace_views: true, dry_run: true });
  j = await r.json();
  ok("admin", "with the tick it is planned, and says so", j.views.length === 1,
     JSON.stringify(j.views.map(v => v.view_id + ":" + v.replacing)));
}

// the list page itself must not offer a reader the buttons it would refuse
{
  const page = await (await C.get("/rapports/")).text();
  ok("client", "the reader's list offers no import or export",
     !page.includes('id="b-imp"') && !page.includes('id="b-exp"') && /MAY_DEFINE=false/.test(page),
     (page.match(/MAY_DEFINE=\w+/) || ["(absent)"])[0]);
  const mine = await (await A.get("/rapports/")).text();
  ok("admin", "and an administrator's does", mine.includes('id="b-imp"') && /MAY_DEFINE=true/.test(mine));
}

// ── 5. a composition travels with its parts ──────────────────────────────────────────────────────────
console.log("\n— a composition brings its parts along —");
{
  // its own composition, removed at the end: nothing on the kit has to be there already
  const MINE = "atelier.v_essai_rapports";
  await A.post("/api/published", { database_id: 1, schema_name: "atelier", object_name: "v_essai_rapports", label: "Essai composé",
    audience: "team", max_rows: 10000, compose: { kind: "enrich", parts: [
      { view: "rapports.v_qualite_region_jour", prefix: "dk", key: ["region"] }, { view: "bi.mart_cem_qoe_daily", prefix: "cem", key: ["region"] }] } });
  const views = (await (await A.get("/api/published")).json()).views || [];
  const comp = views.find(v => v.view_id === MINE);
  // The kit keeps its compositions withdrawn between runs, so this one is published for the duration
  // of the check and handed back exactly as it was found.
  const wasOn = !!(comp && comp.enabled);
  if (comp && !wasOn) await A.post(`/api/published/${encodeURIComponent(comp.view_id)}/enabled`, { enabled: true });
  if (!comp) { ok("admin", "the kit holds a composition to test with", false, "(none published)"); }
  else {
    const cols = comp.columns.filter(c => !c.hidden).slice(0, 3)
      .map(c => ({ name: c.name, agg: (c.aggs || [])[0] || "none" }));
    r = await A.post("/api/reports", { name: "Bundle composé", view: comp.view_id,
      state: { view: comp.view_id, columns: cols, filters: [], sort: [], limit: 1000, totals: true,
               dens: "", name: "Bundle composé" } });
    const cj = await r.json();
    ok("admin", "a report saves on a composition", !!cj.slug, JSON.stringify(cj.error || ""));
    if (cj.slug) {
      const cfile = await (await A.get(`/api/reports/${cj.slug}/bundle`)).text();
      const parts = (comp.compose.parts || []).map(p => p.view);
      ok("admin", "the bundle carries the composition and every part",
         parts.every(p => cfile.includes("id: " + p)) && cfile.includes("compose:"),
         parts.join(", "));
      ok("admin", "the parts are written before the combination",
         parts.every(p => cfile.indexOf("id: " + p) < cfile.indexOf("id: " + comp.view_id)));
      await A.del(`/api/reports/${cj.slug}`);
    }
    if (!wasOn) await A.post(`/api/published/${encodeURIComponent(comp.view_id)}/enabled`, { enabled: false });
    const now = ((await (await A.get("/api/published")).json()).views || [])
      .find(v => v.view_id === comp.view_id);
    ok("admin", "and the composition is left as it was found", !!now && !!now.enabled === wasOn,
       String(now && now.enabled));
  }
  await A.post(`/api/published/${encodeURIComponent(MINE)}/enabled`, { enabled: false });
  await A.post(`/api/published/${encodeURIComponent(MINE)}/delete`, {});
}

// ── 6. tidy up ───────────────────────────────────────────────────────────────────────────────────────
console.log("\n— putting it back —");
for (const slug of new Set([SLUG, (await (await A.get("/api/reports")).json()).reports
      .filter(x => /Bundle (de contrôle|renommé|composé)/.test(x.name)).map(x => x.slug)].flat())) {
  if (slug) await A.del(`/api/reports/${slug}`);
}
const left = ((await (await A.get("/api/reports")).json()).reports || [])
  .filter(x => /Bundle /.test(x.name));
ok("admin", "the run removed its own reports", left.length === 0, JSON.stringify(left.map(x => x.name)));

console.log(failed ? `\n${failed} FAILED` : "\nALL PASS");
process.exit(failed ? 1 : 0);
