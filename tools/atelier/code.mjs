// REPORTS AS CODE: take them out as files, edit them in VS Code, send them back.
//
//   node tools/atelier/code.mjs list  [text]        what there is (name or folder contains the text)
//   node tools/atelier/code.mjs pull  <text|--all>  write them under atelier-code/, one YAML per report and per view
//   node tools/atelier/code.mjs check               try what you changed, write nothing
//   node tools/atelier/code.mjs push                send what you changed
//   node tools/atelier/code.mjs watch               send each file as you save it
//
// It refuses to overwrite: your unsent edits on a pull, or somebody else's newer change on a push. Add
// --force to overwrite anyway. Deleting a file here never deletes a report. LOCAL KIT ONLY, on purpose.
import { existsSync, mkdirSync, readFileSync, readdirSync, watch as watchDir, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), "../.."), DIR = resolve(process.env.ATELIER_CODE_DIR || join(REPO, "atelier-code"));
const STATE = join(DIR, ".atelier.json"), BATCH = 60;
const env = Object.fromEntries((existsSync(join(REPO, ".env")) ? readFileSync(join(REPO, ".env"), "utf8") : "").split(/\r?\n/)
  .map(l => /^([A-Z_]+)=(.*)$/.exec(l)).filter(Boolean).map(m => [m[1], m[2].replace(/^(['"])(.*)\1$/, "$2")]));
const get = k => process.env[k] || env[k];
const BASE = process.env.DEVKIT_URL || "http://127.0.0.1:" + (get("DEVKIT_PORT") || 3002), ROOT = BASE + "/sharpsight/atelier";
const [cmd = "help", ...rest] = process.argv.slice(2), force = rest.includes("--force"), words = rest.filter(w => !w.startsWith("--")).join(" ").toLowerCase();
const die = m => { console.error("✗ " + m); process.exit(1); };
if (!["127.0.0.1", "localhost"].includes(new URL(BASE).hostname)) die("Cet outil ne parle qu’au kit local.");

const sha = s => createHash("sha256").update(s.replace(/\r\n/g, "\n")).digest("hex");
const load = () => existsSync(STATE) ? JSON.parse(readFileSync(STATE, "utf8")) : { files: {} };
const save = s => { mkdirSync(DIR, { recursive: true }); writeFileSync(STATE, JSON.stringify(s, null, 1)); };
const text = p => readFileSync(join(DIR, p), "utf8").replace(/^\ufeff/, "");
const chunks = (a, n) => Array.from({ length: Math.ceil(a.length / n) }, (_, i) => a.slice(i * n, i * n + n));

let call;
async function signIn() {
  const jar = {}, keep = r => (r.headers.getSetCookie?.() || []).forEach(c => { const [k, v] = c.split(";")[0].split("="); jar[k] = v; });
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/").catch(() => die("Superset ne répond pas sur " + BASE + ".")); keep(r);
  const token = /name="csrf_token"[^>]*value="([^"]+)"/.exec(await r.text())?.[1];
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual", headers: { cookie: ck(), "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ csrf_token: token, username: get("ATELIER_USER") || get("DEVKIT_ADMIN_USER") || "admin", password: get("ATELIER_PASSWORD") || get("DEVKIT_ADMIN_PASSWORD") || "" }) }); keep(r);
  if (r.status !== 302) die("Connexion refusée. Vérifiez DEVKIT_ADMIN_USER et DEVKIT_ADMIN_PASSWORD dans .env.");
  const csrf = /id="csrf_token"[^>]*value="([^"]+)"/.exec(await (await fetch(ROOT + "/", { headers: { cookie: ck() } })).text())?.[1];
  call = async (path, body) => {
    const a = await fetch(ROOT + "/api/" + path, body ? { method: "POST", body: JSON.stringify(body),
      headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" } } : { headers: { cookie: ck() } });
    const s = await a.text(); let j; try { j = JSON.parse(s); } catch { throw new Error("HTTP " + a.status); }
    if (!a.ok) throw new Error(j.error || "HTTP " + a.status);
    return j;
  };
}
// Every YAML under the folder, with what became of it since it was last in step with Superset.
function local(state) {
  if (!existsSync(DIR)) return [];
  return readdirSync(DIR, { recursive: true }).map(p => p.replaceAll("\\", "/")).filter(p => /^(rapports|vues)\/.*\.ya?ml$/i.test(p))
    .map(path => { const t = text(path), was = state.files[path]; return { path, text: t, was, status: !was ? "nouveau" : was.local === sha(t) ? "" : "modifié" }; });
}
const remote = async items => (await call("code/files", { reports: items.filter(i => i.kind === "report").map(i => i.id), views: items.filter(i => i.kind === "view").map(i => i.id) })).files;

async function pull() {
  if (!words && !rest.includes("--all")) die("Dites quoi prendre : un nom, un dossier, ou --all.");
  const all = (await call("code")).reports.filter(r => !words || r.path.toLowerCase().includes(words) || r.name.toLowerCase().includes(words));
  if (!all.length) die("Aucun rapport ne correspond.");
  const state = load(), where = Object.fromEntries(Object.entries(state.files).map(([p, f]) => [f.id, p])); let n = 0, kept = [];
  const done = new Set();
  for (const lot of chunks(all, BATCH)) for (const f of (await call("code/files", { reports: lot.map(r => r.id) })).files) {
    if (done.has(f.id)) continue; done.add(f.id);
    const path = where[f.id] && existsSync(join(DIR, where[f.id])) ? where[f.id] : f.path, was = state.files[path];
    if (existsSync(join(DIR, path)) && !force && (!was || was.local !== sha(text(path)))) { kept.push(path); continue; }
    mkdirSync(dirname(join(DIR, path)), { recursive: true }); writeFileSync(join(DIR, path), f.text);
    state.files[path] = { kind: f.kind, id: f.id, local: sha(f.text), remote: sha(f.text) }; n++;
  }
  save(state);
  console.log(`✓ ${all.length} rapport(s), ${n} fichier(s) écrits dans ${relative(process.cwd(), DIR) || "."}`);
  if (kept.length) console.log(`  ${kept.length} gardé(s) tels quels, vous les avez modifiés : ${kept.slice(0, 5).join(", ")}${kept.length > 5 ? "…" : ""}\n  (--force pour les remplacer)`);
  if (all.length <= 5) all.forEach(r => console.log("  " + r.path));
}

async function send(dry, only) {
  const state = load(), changed = local(state).filter(f => f.status && (!only || only.has(f.path)));
  if (!changed.length) { if (!only) console.log("Rien à envoyer : aucun fichier modifié."); return true; }
  if (changed.length > 150) throw new Error(changed.length + " fichiers modifiés. Envoyez-en 150 au maximum à la fois.");
  if (!force) {
    const now = Object.fromEntries((await remote(changed.filter(f => f.was).map(f => f.was))).map(f => [f.id, sha(f.text)]));
    const late = changed.filter(f => f.was && now[f.was.id] && now[f.was.id] !== f.was.remote);
    if (late.length) throw new Error("Modifié dans Superset depuis votre dernier pull : " + late.map(f => f.path).join(", ") + "\n  Gardez une copie de vos changements, puis « pull --force », ou « push --force » pour écraser.");
  }
  const j = await call("reports/import", { files: Object.fromEntries(changed.map(f => [f.path, f.text])), dry_run: dry, replace: true, replace_views: true });
  const verb = dry ? "serait" : "est";
  j.views.forEach(v => console.log(`  vue      ${v.label || v.view_id} ${verb} ${v.replacing ? "modifiée" : "créée"}${v.readers ? `  (${v.readers} autre(s) rapport(s) la lisent)` : ""}${v.untested ? "\n           non essayée : " + v.untested : ""}`));
  j.reports.forEach(r => console.log(`  rapport  ${r.name} ${verb} ${r.replacing ? "modifié" : "créé"}`));
  j.refused.forEach(r => console.log(`  ✗ ${r.view_id} : ${r.why}`));
  const same = j.unchanged.reports + j.unchanged.views; if (same) console.log(`  ${same} fichier(s) sans changement réel`);
  if (!dry) {
    // a report with no id yet gets the one it was given, or the next push would create it a second time
    for (const w of j.written) { const f = changed.find(x => x.path === w.file);
      if (f && !/^id:\s*\S/m.test(f.text)) { f.text = f.text.replace(/^rapport:.*$/m, m => m + "\nid: " + w.slug); writeFileSync(join(DIR, f.path), f.text); }
      f && (f.new = { kind: "report", id: w.slug }); }
    j.imported_views.forEach(id => { const v = j.views.find(x => x.view_id === id), f = changed.find(x => x.path === v?.file); if (f) f.new = { kind: "view", id }; });
    const sent = changed.filter(f => f.new || (f.was && !j.refused.length)); sent.forEach(f => { f.new ||= f.was; });
    const now = Object.fromEntries((await remote(sent.map(f => f.new))).map(f => [f.id, sha(f.text)]));
    sent.forEach(f => { state.files[f.path] = { ...f.new, local: sha(f.text), remote: now[f.new.id] }; });
    save(state);
    j.written.forEach(w => console.log(`  → ${ROOT}/${changed.some(f => f.path === w.file && /^blocks:/m.test(f.text)) ? "lire/" : "?rapport="}${w.slug}`));
  }
  console.log(j.refused.length ? `✗ ${j.refused.length} refusé(s)` : dry ? "✓ Tout peut être envoyé" : "✓ Envoyé");
  return !j.refused.length;
}

try {
  if (!["list", "pull", "check", "push", "watch"].includes(cmd)) { console.log(readFileSync(fileURLToPath(import.meta.url), "utf8").split("\n").slice(0, 11).map(l => l.replace(/^\/\/ ?/, "")).join("\n")); process.exit(0); }
  await signIn();
  if (cmd === "list") { const l = (await call("code")).reports.filter(r => !words || r.path.toLowerCase().includes(words)); l.slice(0, 60).forEach(r => console.log("  " + r.path)); console.log(l.length + " rapport(s)"); }
  if (cmd === "pull") await pull();
  if (cmd === "check" || cmd === "push") process.exitCode = await send(cmd === "check") ? 0 : 1;
  if (cmd === "watch") {
    if (!existsSync(DIR)) die("Commencez par un pull.");
    console.log("J’envoie chaque fichier dès que vous l’enregistrez. Ctrl+C pour arrêter.");
    let wait = null, saved = new Set(), busy = false;
    const go = async () => { if (busy) { wait = setTimeout(go, 400); return; } busy = true; const lot = saved; saved = new Set();
      try { await send(false, lot); } catch (e) { console.error("  ✗ " + e.message); } busy = false; };
    watchDir(DIR, { recursive: true }, (_e, p) => { p = String(p || "").replaceAll("\\", "/");
      if (!/^(rapports|vues)\/.*\.ya?ml$/i.test(p)) return; saved.add(p); clearTimeout(wait); wait = setTimeout(go, 400); });
  }
} catch (e) { die(e.message); }
