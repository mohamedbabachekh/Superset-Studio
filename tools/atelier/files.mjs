// REPORTS AS FILES, END TO END: what somebody does in VS Code, done by a script and checked at each step.
//   DEVKIT_ADMIN_USER=… DEVKIT_ADMIN_PASSWORD=… node tools/atelier/files.mjs
import { execFile, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
const BASE = "http://127.0.0.1:3002", ROOT = BASE + "/sharpsight/atelier", DIR = mkdtempSync(join(tmpdir(), "ss-code-"));
const env = { ...process.env, ATELIER_CODE_DIR: DIR }, stamp = Date.now().toString(36);
let failed = 0; const ok = (what, cond, extra = "") => { if (!cond) failed++; console.log((cond ? "PASS " : "FAIL ") + what + (extra && !cond ? "  — " + extra : "")); };
const cli = (...a) => new Promise(done => execFile("node", ["tools/atelier/code.mjs", ...a], { env }, (e, out, err) => done({ code: e?.code || 0, out: out + err })));
async function signIn(user, pass) {
  const jar = {}, keep = r => (r.headers.getSetCookie?.() || []).forEach(c => { const [k, v] = c.split(";")[0].split("="); jar[k] = v; });
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/"); keep(r); const token = /name="csrf_token"[^>]*value="([^"]+)"/.exec(await r.text())[1];
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual", headers: { cookie: ck(), "content-type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ csrf_token: token, username: user, password: pass }) }); keep(r);
  const csrf = /id="csrf_token"[^>]*value="([^"]+)"/.exec(await (await fetch(ROOT + "/", { headers: { cookie: ck() } })).text())?.[1];
  return async (method, path, body) => { const a = await fetch(ROOT + "/api/" + path, { method, body: body && JSON.stringify(body), headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" } });
    const b = Buffer.from(await a.arrayBuffer()); let j = null; try { j = JSON.parse(b.toString()); } catch { /* a file */ } return { status: a.status, j, b }; };
}
const [A, N, C] = await Promise.all([signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || ""), signIn("analyste", "Analyste2026"), signIn("client", "AtelierClient2026")]);
const run = b => A("POST", "run", { view: b.view, columns: b.columns, filters: b.filters, sort: b.sort, limit: b.limit });
const src = (await A("GET", "code")).j.reports, any = (await A("GET", "published")).j, list = any.views || any.published;
const conn = list.find(v => v.view_id === "rapports.v_qualite_region_jour").database_name;

// ── a report written by hand, in two files ──
const V = `test.files_${stamp}`, RP = `rapports/Essais/Essai fichiers ${stamp}.yaml`, VP = `vues/${V}.yaml`;
const view = sql => `contract: 1
source: {connection: ${conn}, schema: test, object: files_${stamp}}
view: {label: Essai fichiers, audience: team}
columns:
- {name: region, type: string}
- {name: qoe_score, type: number, decimals: 1, agg: [avg]}
${sql.includes("users") ? "- {name: users, type: number, agg: [sum]}\n" : ""}definition_sql: |
  ${sql}
`;
mkdirSync(join(DIR, "rapports/Essais"), { recursive: true }); mkdirSync(join(DIR, "vues"));
const put = (p, t) => writeFileSync(join(DIR, p), t), take = p => readFileSync(join(DIR, p), "utf8");
put(VP, view("select region, qoe_score from rapports.v_qualite_region_jour where date = '2026-07-27'"));
put(RP, `rapport: 1\nname: Essai fichiers ${stamp}\nfolder: Essais\ntags: ["domain:cem", "essai"]\nblocks:\n- title: Par région\n  data: ${V}\n  columns: [{name: region}, {name: qoe_score}]\n- title: Moyenne\n  data: ${V}\n  columns: [{name: qoe_score, agg: avg}]\n`);
let r = await cli("check"); ok("check says it can be sent, and writes nothing", r.code === 0 && /serait créé/.test(r.out) && !(await A("GET", "code")).j.reports.some(x => x.name.includes(stamp)), r.out);
r = await cli("push"); ok("push creates the report and its view", r.code === 0, r.out);
const slug = /^id: (\S+)/m.exec(take(RP))?.[1]; ok("the file received the report's id", !!slug);
let rep = (await A("GET", "reports/" + slug)).j;
ok("the report has its folder, tags and two tables", rep.folder === "Essais" && rep.tags.join() === "domain:cem,essai" && rep.state.blocks.length === 2, JSON.stringify(rep).slice(0, 300));
let d = await run(rep.state.blocks[0]); ok("its data comes back", d.status === 200 && d.j.rows.length > 1, JSON.stringify(d.j));
r = await cli("push"); ok("nothing changed, nothing sent", /Rien à envoyer/.test(r.out), r.out);

// ── edit the SQL, as in the editor ──
put(VP, view("select region, qoe_score, active_users as users from rapports.v_qualite_region_jour where date = '2026-07-28'"));
put(RP, take(RP).replace("columns: [{name: region}, {name: qoe_score}]", "columns: [{name: region}, {name: qoe_score}, {name: users}]").replace("title: Par région", "title: Par région, avec clients"));
r = await cli("push"); ok("a new SQL column and its use arrive together", r.code === 0, r.out);
rep = (await A("GET", "reports/" + slug)).j; d = await run(rep.state.blocks[0]);
ok("the running report shows them", rep.state.blocks[0].title === "Par région, avec clients" && d.j.columns?.length === 3 && d.j.rows[0][2] !== null, JSON.stringify(d.j).slice(0, 200));

// ── mistakes ──
const good = [take(RP), take(VP)];
put(RP, good[0].replace("name: users", "name: userz")); r = await cli("check"); ok("a column that does not exist is named", r.code === 1 && r.out.includes("userz"), r.out);
put(RP, good[0] + "\n  : [oups"); r = await cli("push"); ok("broken YAML is refused with file and line", r.code === 1 && r.out.includes(RP) && /ligne \d+/.test(r.out), r.out);
put(RP, good[0]); put(VP, good[1].replace("select region", "delete from x; select region")); r = await cli("push"); ok("SQL that writes is refused", r.code === 1 && /✗/.test(r.out), r.out); put(VP, good[1]);
await A("POST", `reports/${slug}/properties`, { description: "changé dans la page" });
rep = (await A("GET", "reports/" + slug)).j; ok("a partial save keeps the tags and the folder", rep.tags.length === 2 && rep.folder === "Essais");
put(RP, good[0].replace("Moyenne", "Moyenne 2")); r = await cli("push"); ok("somebody else's change is not overwritten", r.code === 1 && /depuis votre dernier pull/.test(r.out), r.out);
r = await cli("pull", stamp); ok("a pull keeps the edited file", /gardé/.test(r.out) && take(RP).includes("Moyenne 2"), r.out);
r = await cli("pull", stamp, "--force"); ok("pull --force takes Superset's", take(RP).includes("changé dans la page"), r.out);

// ── save, and it is sent ──
const w = spawn("node", ["tools/atelier/code.mjs", "watch"], { env }); let said = ""; w.stdout.on("data", x => { said += x; }); w.stderr.on("data", x => { said += x; });
const until = async (f, ms) => { for (const t = Date.now(); Date.now() - t < ms;) { if (await f()) return true; await new Promise(z => setTimeout(z, 200)); } return false; };
await until(() => said.includes("Ctrl+C"), 8000); await new Promise(z => setTimeout(z, 300));
const t0 = Date.now(); put(RP, take(RP).replace(/title: Moyenne\b/, "title: Moyenne générale"));
ok("watch sends the file on save", await until(() => said.includes("✓ Envoyé"), 12000), said); const took = Date.now() - t0; w.kill();
ok("and the report changed", (await A("GET", "reports/" + slug)).j.state.blocks[1].title === "Moyenne générale"); console.log("     save to live: " + took + " ms");

// ── a source this machine cannot reach ──
const far = src.find(x => /VULA BH/.test(x.name)) || src.find(x => /Oracle/.test(x.path));
if (far) {
  await cli("pull", far.name); const vf = readdirSync(join(DIR, "vues/rdl")).map(f => "vues/rdl/" + f)[0], was = take(vf);
  ok("an imported report's SQL is readable in its file", /definition_sql: \|/.test(was));
  put(vf, was.replace(/definition_sql: \|[-+]?\n/, m => m + "  -- essai\n")); r = await cli("push");
  ok("its SQL can be edited while the source is unreachable, and says so", r.code === 0 && /non essayée/.test(r.out), r.out);
  put(vf, was); r = await cli("push"); ok("and put back", r.code === 0, r.out);
}

// ── the page's zip, and who may ──
const z = await A("POST", "code/files", { reports: [slug], zip: true }); ok("the page gets a zip", z.b.subarray(0, 2).toString() === "PK");
const back = await A("POST", "reports/import", { zip: z.b.toString("base64"), dry_run: true, replace: true, replace_views: true });
ok("the same zip changes nothing", back.j.unchanged?.reports === 1 && back.j.unchanged?.views === 1 && !back.j.reports.length && !back.j.refused.length, JSON.stringify(back.j).slice(0, 300));
ok("a client gets no files", (await C("GET", "code")).status === 403 && (await C("POST", "code/files", { reports: [slug] })).status === 403 && (await C("POST", "reports/import", { files: { a: good[0] } })).status === 403);
ok("an analyst does not get an administrator's private report", !(await N("POST", "code/files", { reports: [slug] })).j.files.length && !(await N("GET", "code")).j.reports.some(x => x.id === slug));
ok("an analyst cannot replace it either", (await N("POST", "reports/import", { files: { "a.yaml": take(RP).replace("Moyenne g", "Moyenne h") }, replace: true })).j.refused.length > 0);
const tags = (await A("GET", "tags")).j.tags; ok("Superset's tags are offered", tags.includes("domain:cem") && !tags.some(t => /^(owner|type|favorited_by):/.test(t)), tags.length + " tags"); console.log("     " + tags.length + " tags");
ok("the test report is removed", (await A("DELETE", "reports/" + slug)).status === 200);
await A("POST", `published/${V}/enabled`, { enabled: false });
ok("and its view", (await A("POST", `published/${V}/delete`, {})).status === 200);
rmSync(DIR, { recursive: true, force: true });
console.log(failed ? failed + " FAILED" : "ALL PASS"); process.exit(failed ? 1 : 0);
