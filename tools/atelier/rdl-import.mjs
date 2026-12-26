// Import a folder of RDL files the way the « Importer des RDL » button does, from the command line.
//
//   node tools/atelier/rdl-import.mjs <folder> <mapping.json> [--limit N] [--match text]
//
// mapping.json: { "Oracle": 8, "CEM": 6, … } — RDL source name → Superset connection id. Safe to run
// again: a file that has not changed, tied to the same connections, is skipped.
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
const BASE = process.env.DEVKIT_URL || "http://127.0.0.1:3002", ROOT = BASE + "/sharpsight/atelier";
const [dir, mapFile, ...opt] = process.argv.slice(2);
const val = n => { const i = opt.indexOf(n); return i < 0 ? null : opt[i + 1]; };
const jar = {}, keep = r => (r.headers.getSetCookie?.() || []).forEach(c => { const [k, v] = c.split(";")[0].split("="); jar[k] = v; });
const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
let r = await fetch(BASE + "/login/"); keep(r);
const token = /name="csrf_token"[^>]*value="([^"]+)"/.exec(await r.text())[1];
r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual", headers: { cookie: ck(), "content-type": "application/x-www-form-urlencoded" },
  body: new URLSearchParams({ csrf_token: token, username: process.env.DEVKIT_ADMIN_USER || "admin", password: process.env.DEVKIT_ADMIN_PASSWORD || "" }) }); keep(r);
if (r.status !== 302) throw new Error("sign-in refused");
const csrf = /id="csrf_token"[^>]*value="([^"]+)"/.exec(await (await fetch(ROOT + "/", { headers: { cookie: ck() } })).text())[1];

let files = readdirSync(dir, { recursive: true }).filter(f => /\.rdl$/i.test(f)).map(f => join(dir, f));
if (val("--match")) files = files.filter(f => f.includes(val("--match")));
if (val("--limit")) files = files.slice(0, +val("--limit"));
const lots = []; let lot = [], size = 0;
for (const f of files) {
  const xml = readFileSync(f, "utf8");
  if (lot.length && (size + xml.length > 900000 || lot.length >= 10)) { lots.push(lot); lot = []; size = 0; }
  lot.push({ path: relative(dir, f).replaceAll("\\", "/"), xml }); size += xml.length;
}
if (lot.length) lots.push(lot);
const sources = JSON.parse(readFileSync(mapFile, "utf8")), out = [], t0 = Date.now(); let slow = 0;
const worker = async () => { for (let l; (l = lots.shift());) {
  const t = Date.now();
  const a = await fetch(ROOT + "/api/rdl/import", { method: "POST", body: JSON.stringify({ files: l, sources }),
    headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" } });
  const s = await a.text(); let j; try { j = JSON.parse(s); } catch { j = { error: "HTTP " + a.status }; }
  slow = Math.max(slow, Date.now() - t);
  out.push(...(j.files || l.map(f => ({ path: f.path, status: "failed", why: j.error }))));
} };
await Promise.all([worker(), worker()]);
const n = {}; out.forEach(f => { n[f.status] = (n[f.status] || 0) + 1; });
console.log(files.length, "files", Math.round((Date.now() - t0) / 1000) + " s, slowest request " + slow + " ms", n, "unchanged", out.filter(f => f.unchanged).length);
const why = {}; out.filter(f => f.why).forEach(f => { why[f.why] = (why[f.why] || 0) + 1; });
Object.entries(why).sort((a, b) => b[1] - a[1]).slice(0, 15).forEach(([k, v]) => console.log(" ", v, k));
if (val("--out")) writeFileSync(val("--out"), JSON.stringify(out, null, 1));
