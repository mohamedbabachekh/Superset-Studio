/*  A screenshot of the Atelier, taken through the local Chrome.
 *
 *  WHY this exists: every check we ran on the pages was a grep for a marker in the HTML, and every
 *  complaint we got back was about how the page LOOKS. A marker cannot answer that. This drives the
 *  Chrome already installed on the machine over the DevTools protocol — Node 22 speaks WebSocket on
 *  its own, so nothing is installed and nothing is added to the image.
 *
 *  node tools/atelier/shot.mjs <out-dir> [steps]
 *      steps: "plain"  — the two pages as they load
 *             "built"  — a report built, filtered, saved, reopened, printed; the console's list and editor
 */
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const OUT = process.argv[2] || ".";
const STEPS = process.argv[3] || "plain";
const BASE = "http://127.0.0.1:3002";
const USER = process.env.DEVKIT_ADMIN_USER || "admin";
const PASS = process.env.DEVKIT_ADMIN_PASSWORD || "";
const CHROME = "C:/Program Files/Google/Chrome/Application/chrome.exe";

mkdirSync(OUT, { recursive: true });
const profile = mkdtempSync(join(tmpdir(), "ss-shot-"));
// A port of this run's own. A fixed 9222 is captured by any Chrome left behind by an earlier run, and
// the script then drives a browser it did not start and cannot steer — it simply hangs.
const PORT = 9800 + Math.floor(Math.random() * 180);
const chrome = spawn(CHROME, [
  "--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
  "--no-first-run", "--no-default-browser-check", "--disable-gpu",
  "--window-size=1600,1000", "about:blank",
], { stdio: "ignore" });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function target() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      const page = list.find((t) => t.type === "page");
      if (page) return page.webSocketDebuggerUrl;
    } catch { /* chrome is still coming up */ }
    await sleep(250);
  }
  throw new Error("Chrome never opened its debugging port");
}

const ws = new WebSocket(await target());
await new Promise((r) => ws.addEventListener("open", r, { once: true }));

let id = 0;
const waiting = new Map();
const events = [];
const dialogs = [];
ws.addEventListener("message", (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && waiting.has(msg.id)) { waiting.get(msg.id)(msg); waiting.delete(msg.id); }
  else if (msg.method === "Page.javascriptDialogOpening") {
    // A confirm() stops the renderer dead until something answers it, and every later evaluate waits
    // for ever behind it. Answer it here — and keep what it said, because a dialog the page did not
    // expect is itself a finding.
    dialogs.push(msg.params.message);
    ws.send(JSON.stringify({ id: ++id, method: "Page.handleJavaScriptDialog", params: { accept: true } }));
  }
  else if (msg.method === "Runtime.exceptionThrown") {
    // A rejected fetch throws a Response, whose `description` is the single word "Response" — which is
    // how two real page errors went unexamined on 2026-12-23. Print what the object actually holds, and
    // the frame that threw it, so the next one names its own URL.
    const d = msg.params.exceptionDetails, ex = d.exception || {};
    const bits = Object.fromEntries((ex.preview?.properties || []).map(p => [p.name, p.value]));
    const where = (d.stackTrace?.callFrames || []).slice(0, 2).map(f => `${f.url.split("/").pop()}:${f.lineNumber + 1}`).join(" < ");
    console.log("  PAGE ERROR:", ex.description?.slice(0, 200) || d.text,
      Object.keys(bits).length ? JSON.stringify(bits) : "", where ? "@ " + where : "");
  }
  else if (msg.method) events.push(msg.method);
});
// Every call gets a deadline. A DevTools call whose answer never comes — a renderer that went away
// mid-evaluate — leaves the promise pending for ever, and the whole run simply stops with no error and
// no screenshot. A harness that can hang is worse than no harness: it looks like the page is slow.
const send = (method, params = {}, ms = 20000) =>
  new Promise((res, rej) => {
    const n = ++id;
    const timer = setTimeout(() => {
      waiting.delete(n);
      rej(new Error(`${method}: no answer from Chrome after ${ms} ms`));
    }, ms);
    waiting.set(n, (m) => {
      clearTimeout(timer);
      m.error ? rej(new Error(method + ": " + m.error.message)) : res(m.result);
    });
    ws.send(JSON.stringify({ id: n, method, params }));
  });

const js = async (expr) => {
  const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(expr.slice(0, 60) + " → " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  return r.result.value;
};

/** Wait until an expression is true, rather than sleeping and hoping. */
async function until(expr, label, ms = 15000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (await js(`!!(${expr})`)) return Date.now() - t0;
    await sleep(200);
  }
  const said = await js(`(document.getElementById('errbox')||{}).textContent||''`).catch(() => "");
  await shot("zz-timeout-" + label.replace(/[^a-z]+/gi, "-")).catch(() => {});
  throw new Error(`timed out waiting for ${label}${said ? " — the page says: " + said.trim() : ""}`);
}

async function go(url) {
  await send("Page.navigate", { url }, 60000);
  await until("document.readyState==='complete'", "load of " + url, 45000);
}

async function shot(name, full = true) {
  const { data } = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: full });
  const file = join(OUT, name + ".png");
  writeFileSync(file, Buffer.from(data, "base64"));
  const h = await js("document.documentElement.scrollHeight");
  console.log(`  ${name}.png  (page ${h}px)`);
}

const giveUp = setTimeout(() => {
  console.log("the run exceeded its own deadline — stopping");
  try { chrome.kill(); } catch {}
  process.exit(3);
}, 150000);

try {
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride",
    { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });

  // Sign in over HTTP and hand Chrome the cookie. Superset 6 draws its sign-in form in React, so
  // filling it by script is a race against the bundle; the cookie is the same session either way.
  const jar = {};
  const keep = (res) => {
    for (const c of (res.headers.getSetCookie?.() || [])) {
      const [kv] = c.split(";");
      const i = kv.indexOf("=");
      jar[kv.slice(0, i).trim()] = kv.slice(i + 1).trim();
    }
  };
  const cookie = () => Object.entries(jar).map(([k, v]) => `${k}=${v}`).join("; ");

  const lp = await fetch(BASE + "/login/", { redirect: "manual" });
  keep(lp);
  const html = await lp.text();
  const tok = html.match(/name="csrf_token"[\s\S]{0,80}?value="([^"]+)"/);
  if (!tok) throw new Error("no csrf token on the sign-in page");
  const post = await fetch(BASE + "/login/", {
    method: "POST", redirect: "manual", headers: {
      "Content-Type": "application/x-www-form-urlencoded", Cookie: cookie(),
    },
    body: new URLSearchParams({ csrf_token: tok[1], username: USER, password: PASS }).toString(),
  });
  keep(post);
  if (post.status !== 302) throw new Error("sign-in refused: HTTP " + post.status);
  await send("Network.enable");
  for (const [name, value] of Object.entries(jar)) {
    await send("Network.setCookie", { name, value, domain: "127.0.0.1", path: "/" });
  }
  console.log("signed in as", USER, "— cookies:", Object.keys(jar).join(", "));

  const click = (sel) => js(`(function(){var e=document.querySelector(${JSON.stringify("#ss-atelier " + sel)});
      if(!e)throw new Error("not on the page"); e.click(); return 1;})()`);
  const set = (sel, value) => js(`(function(){var e=document.querySelector(${JSON.stringify("#ss-atelier " + sel)});
      e.value=${JSON.stringify(value)}; e.dispatchEvent(new Event('input',{bubbles:true}));
      e.dispatchEvent(new Event('change',{bubbles:true})); return 1;})()`);
  const settled = async () => { await sleep(150);
    await until("!document.querySelector('#ss-atelier .res.busy')", "the result"); await sleep(100); };
  const say = async (what, expr) => console.log("  " + what + ":", JSON.stringify(await js(expr)));

  // « mix » builds a composed view the way an analyst does: pick two published views, say what links
  // them, check, then publish — and read it back in the builder.
  if (STEPS === "mix") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier [data-new]')", "the console");
    // THE RUN REUSES ITS OWN ROW INSTEAD OF ADDING ONE. Publishing a fresh identifier every time left a
    // withdrawn combination behind on each run; publishing the same one twice is refused by the
    // collision guard, and rightly so. So a later run opens the row the first one made, which has the
    // side benefit of walking the edit path as well as the create path.
    const AGAIN = await js(`(function(){var b=[...document.querySelectorAll('#ss-atelier [data-edit]')]
      .find(function(x){return /Combinaison de contr/.test(x.innerText);});
      if(b){b.click();return true;} return false;})()`);
    await say("reopening the row from an earlier run", JSON.stringify(String(AGAIN)));
    if (!AGAIN) await click("[data-new]");
    await until("document.querySelector('#ss-atelier [data-mode=\"mix\"]')", "the modes");
    await say("definition modes", "[...document.querySelectorAll('#ss-atelier [data-mode]')].map(b=>b.innerText.trim())");
    await click('[data-mode="mix"]');
    await until("document.querySelector('#ss-atelier .part select[data-k=\"view\"] option[value]')", "the view pickers");
    await sleep(700);
    await say("connection picker hidden", "document.querySelector('#ss-atelier #dbcell').style.display === 'none'");
    await say("offered views", "[...document.querySelectorAll('#ss-atelier .part')][0].querySelector('select').length - 1");
    await shot("37-mix-empty", false);

    await js(`(function(){var p=[...document.querySelectorAll('#ss-atelier .part')];
      function pick(row,val){var s=row.querySelector('select[data-k=\"view\"]');s.value=val;s.dispatchEvent(new Event('change',{bubbles:true}));}
      pick(p[0],'rapports.v_qualite_region_jour');})();1`);
    await sleep(500);
    await js(`(function(){var p=[...document.querySelectorAll('#ss-atelier .part')];
      var s=p[1].querySelector('select[data-k=\"view\"]');s.value='bi.mart_cem_qoe_daily';s.dispatchEvent(new Event('change',{bubbles:true}));})();1`);
    await sleep(600);
    await say("keys offered", "[...document.querySelectorAll('#ss-atelier .part select[data-k=\"key\"]')].map(s=>[...s.options].map(o=>o.text).join('/'))");
    await js(`(function(){[...document.querySelectorAll('#ss-atelier .part select[data-k=\"key\"]')].forEach(function(s){s.value='region';s.dispatchEvent(new Event('change',{bubbles:true}));});})();1`);
    await sleep(400);
    await shot("38-mix-filled", false);
    await click("[data-runmix]");
    await until("document.querySelector('#ss-atelier #conf table.l tbody tr')", "the derived columns");
    await sleep(700);
    await say("note", "(document.querySelector('#ss-atelier .note')||{}).innerText");
    await say("derived columns", "[...document.querySelectorAll('#ss-atelier #conf table.l tbody tr')].map(r=>r.children[1].innerText.trim())");
    await shot("39-mix-columns", false);

    // A FIXED IDENTIFIER, SO THE RUN DOES NOT GROW THE CATALOGUE. A per-run name left one more withdrawn
    // combination behind every time, which is the same drift this harness is supposed to catch.
    const IDENT = "v_mix_test";
    await set("#m-label", "Combinaison de contrôle");
    await sleep(400);
    await say("suggested identifier", "document.querySelector('#ss-atelier #m-rel').value");
    await set("#m-rel", IDENT);
    await sleep(200);
    await click("[data-publish]"); await sleep(2000);
    await say("published", "(document.querySelector('#ss-atelier #dlg h2')||{}).innerText||(document.querySelector('#ss-atelier .note')||{}).innerText||'(nothing)'");
    // Creating offers « Créer un rapport » in the dialog; saving an edit just saves, so a later run
    // reaches the builder by URL. Either way the next lines read the same composed view back.
    const OFFERED = await js(`(function(){var b=[...document.querySelectorAll('#ss-atelier #dlg button')]
      .find(function(x){return /Créer un rapport/.test(x.innerText);}); if(b){b.click();return true;}
      return false;})()`);
    await say("the dialog offered a report", JSON.stringify(String(OFFERED)));
    if (!OFFERED) await go(BASE + "/sharpsight/atelier/?vue=atelier." + IDENT);
    await until("document.querySelector('#ss-atelier .f')", "the builder");
    // Wait for the catalogue itself, not for a guessed delay: reached by URL the builder has to fetch
    // the view before it has any column to offer.
    await until("document.querySelectorAll('#ss-atelier .f input[type=\"checkbox\"]').length > 5",
                "the columns of the combination");
    await sleep(600);
    await click('[data-do="all"]'); await settled();
    await say("the composed report reads", "document.querySelectorAll('#ss-atelier table.r tbody tr').length + ' lignes, colonnes: ' + [...document.querySelectorAll('#ss-atelier table.r thead th')].map(h=>h.innerText.trim()).join(' | ')");
    await shot("40-mix-report", false);

    // A WALKTHROUGH THAT PUBLISHES HAS TO TIDY UP AFTER ITSELF. Every run would otherwise leave another
    // combination in the catalogue, and « offered views » would drift from one run to the next. There is
    // no delete for a published view, so the run withdraws its own row the way the other harnesses do.
    // The call goes through the page, so it carries the same session and CSRF token as every other one.
    await say("withdrawn again", `fetch('/sharpsight/atelier/api/published/atelier.${IDENT}/enabled',
      {method:'POST', headers:{'Content-Type':'application/json',
        'X-CSRFToken':(document.getElementById('csrf_token')||{}).value||''},
       body:JSON.stringify({enabled:false})}).then(r=>r.status + ' ' + ${JSON.stringify(IDENT)})`);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « ran » opens a report and asks the screen what actually ran.
  if (STEPS === "ran") {
    await go(BASE + "/sharpsight/atelier/");
    await until("document.querySelector('#ss-atelier .f')", "the builder");
    await sleep(1500);
    await click('[data-do="all"]'); await settled();
    await say("the run badge says", "(document.querySelector('#ss-atelier #ran')||{}).innerText");
    await click("#ran");
    await until("document.querySelector('#ss-atelier #dlg ul.plan')", "the execution panel");
    await sleep(400);
    await say("it reports", "[...document.querySelectorAll('#ss-atelier #dlg > .rich > ul.plan > li')].map(l=>l.innerText.replace(/\\s+/g,' ').trim())");
    await shot("45-execution", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « list » walks the Rapports list the way an admin does: tick rows, read what the row says about
  // them, open the properties, and export the selection as a bundle.
  if (STEPS === "list") {
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('#ss-atelier table.l tbody tr')", "the reports list");
    await sleep(600);
    await say("header buttons", "[...document.querySelectorAll('#ss-atelier .head a, #ss-atelier .head button')].map(b=>b.innerText.trim()).filter(Boolean)");
    await say("columns", "[...document.querySelectorAll('#ss-atelier table.l thead th')].map(h=>h.innerText.trim())");
    await say("row actions", "[...document.querySelectorAll('#ss-atelier table.l tbody tr')][0] ? [...document.querySelectorAll('#ss-atelier table.l tbody tr')][0].querySelectorAll('td:last-child button').length : 0");
    await shot("41-list", false);

    await js("document.querySelector('#ss-atelier td.pick input').click();1");
    await sleep(300);
    await say("the export button now says", "document.querySelector('#ss-atelier #b-exp').innerText.trim()");
    await say("the ticked row is held apart", "!!document.querySelector('#ss-atelier table.l tbody tr.on')");
    await js("document.querySelector('#ss-atelier #all').click();1");
    await sleep(300);
    await say("ticking the header takes every shown row", "document.querySelector('#ss-atelier #b-exp').innerText.trim()");
    await shot("42-list-picked", false);

    await js("document.querySelector('#ss-atelier #all').click();1"); await sleep(200);
    await js("var b=document.querySelector('#ss-atelier [data-prop]');if(b)b.click();1");
    await until("document.querySelector('#ss-atelier #dlg #p-tags')", "the properties dialog");
    await sleep(400);
    await say("properties asks for", "[...document.querySelectorAll('#ss-atelier #dlg .lab')].map(l=>l.innerText.trim())");
    await say("and shows the trail", "(document.querySelector('#ss-atelier #dlg .plan')||document.querySelector('#ss-atelier #dlg .help')||{}).innerText.replace(/\\s+/g,' ').trim().slice(0,120)");
    await shot("43-properties", false);
    await js("var b=[...document.querySelectorAll('#ss-atelier #dlg button')].find(x=>/Annuler/.test(x.innerText));if(b)b.click();1");
    await sleep(300);

    // THE IMPORT PLAN, DRIVEN THE WAY A PERSON DRIVES IT: a real file on the real file input. The API
    // side is covered by reports.mjs; what only a browser can answer is whether the plan reads.
    const sent = await js(`(async function(){
      var slug = document.querySelector('#ss-atelier [data-yaml]').getAttribute('data-yaml');
      var text = await (await fetch('/sharpsight/atelier/api/reports/' + encodeURIComponent(slug) + '/bundle')).text();
      var dt = new DataTransfer();
      dt.items.add(new File([text], 'rapport.yaml', {type:'text/yaml'}));
      var input = document.getElementById('pick');
      input.files = dt.files;
      input.dispatchEvent(new Event('change', {bubbles:true}));
      return text.length;})()`);
    await say("bundle handed to the file input", JSON.stringify(String(sent)));
    await until("document.querySelector('#ss-atelier #dlg ul.plan')", "the import plan");
    await sleep(500);
    await say("the plan says", "[...document.querySelectorAll('#ss-atelier #dlg ul.plan li')].map(l=>l.innerText.replace(/\\s+/g,' ').trim())");
    await say("the button", "[...document.querySelectorAll('#ss-atelier #dlg .acts button')].map(b=>b.innerText.trim())");
    await say("it offers to replace the view too", "!!document.querySelector('#ss-atelier #dlg #rv')");
    await shot("44-import-plan", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « rdl » reads the list as it stands with the imported folders, opens one folder, then a report of
  // several tables. SHOT_SLUG names the report; without it, the one tools/atelier/rdl.mjs --keep leaves.
  if (STEPS === "rdl") {
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('#ss-atelier table.l tbody tr')", "the reports list");
    await sleep(700);
    await say("count", "document.getElementById('n').textContent");
    await say("folders", "[...document.querySelectorAll('#tree .it')].map(b=>b.innerText.replace(/\\s+/g,' '))");
    await say("rows drawn", "document.querySelectorAll('#list tbody tr').length");
    await say("weight", "performance.getEntriesByType('resource').filter(e=>e.name.includes('light=1')).map(e=>Math.round(e.decodedBodySize/1024)+' KB, '+Math.round(e.duration)+' ms')");
    await shot("50-rdl-list", false);
    await js("[...document.querySelectorAll('#tree [data-at]')].pop().click()");
    await js("const b=[...document.querySelectorAll('#tree [data-at]')].find(b=>/Outils|Quality/.test(b.innerText));b&&b.click()");
    await sleep(300);
    await shot("51-rdl-folder", false);
    await go(BASE + "/sharpsight/atelier/lire/" + (process.env.SHOT_SLUG || "rdl209e64918cc053"));
    await until("document.querySelector('#sheets .box')", "the report");
    await until("!document.querySelector('#toc .dot.run')&&document.querySelector('#toc .dot.ok,#toc .dot.bad')", "the first tables", 45000);
    await sleep(500);
    await say("tables", "[...document.querySelectorAll('#sheets .box')].map(b=>b.querySelector('h2').innerText+' / '+b.querySelector('.m').innerText+' / '+b.querySelectorAll('tbody tr').length)");
    await shot("52-rdl-read", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « config » : the views console, its editor on an imported query, the folders tab.
  if (STEPS === "config") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#rows table.l tbody tr')", "the views"); await sleep(700);
    await say("shown", "document.getElementById('f-n').textContent"); await shot("70-views", false);
    await js("const f=document.getElementById('f-origin');f.value='rdl';f.dispatchEvent(new Event('change',{bubbles:true}));document.querySelectorAll('#rows [data-pick]')[0].click();document.querySelectorAll('#rows [data-pick]')[1].click();document.querySelector('[data-bulk]').click()");
    await sleep(300); await shot("71-bulk", false); await js("document.querySelector('#dlg .acts button').click()");
    await js("document.querySelector('#rows [data-edit]').click()"); await until("document.querySelector('#conf table.l')", "the editor"); await sleep(900);
    await say("publish is ready", "!document.querySelector('[data-publish]').disabled"); await shot("72-edit", true);
    await go(BASE + "/sharpsight/atelier/config/"); await until("document.querySelector('[data-tab=mots]')", "the tabs"); await sleep(500);
    await js("document.querySelector('[data-tab=mots]').click()"); await until("document.querySelector('.wl li')", "the words");
    await js("document.querySelectorAll('[data-open]')[1].click()"); await sleep(300); await shot("73-words", false);
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « edit » : a table of a several-table report, opened, given a calculated column, saved; then moved and removed.
  // « ecarts »: an SSRS report with charts, a crossed table with an evolution column, a numbered table with its
  // total, and one figure per line, imported for real, read, opened in the builder, saved, and read again.
  if (STEPS === "ecarts") {
    const { readFileSync } = await import("node:fs");
    const xml = readFileSync(new URL("./fixtures/ecarts.rdl", import.meta.url), "utf8");
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await js("SSA.api('published').then(p=>SSA.api('rdl/import',{body:{files:[{path:'Contrôle/Essai écarts.rdl',xml:" + JSON.stringify(xml) + "}],sources:{ESSAI_ECARTS:(p.views||p.published).find(v=>(v.view_id||v.id)==='rapports.v_qualite_region_jour').database_id}}})).then(j=>{window.__s=j.files[0]},e=>{window.__s={status:String(e&&e.message||e)}})");
    await until("window.__s", "the import", 30000); await say("imported", "window.__s");
    const slug = await js("window.__s.slug"); if (!slug) throw new Error("not imported");
    const all = "document.querySelectorAll('#toc .dot.ok').length===6";
    try {
      await go(BASE + "/sharpsight/atelier/lire/" + slug); await until(all, "the six", 40000); await sleep(600);
      const n = await js("document.querySelectorAll('#sheets .box').length");
      for (let i = 0; i < n; i++) { await js(`document.querySelector('#b${i}').scrollIntoView({block:'start'})`); await sleep(350); await shot("90-read-" + i, false); }
      const grid = "[...document.querySelectorAll('#b1 table tr')].map(r=>[...r.cells].map(c=>c.innerText).join('|')).join('\\n')";
      const before = await js(grid); console.log(before);
      await js("document.querySelector('#b1 a.tint').click()"); await until("location.search.includes('tableau=1')&&document.querySelector('table.r tbody tr')", "the builder", 30000); await sleep(900);
      console.log((await js("/croisé : Zone, Ville en lignes, jour en colonnes/.test(document.body.innerText)")) ? "  PASS the builder says how the table is laid out" : "  FAIL the builder does not say the table is crossed");
      await js("[...document.querySelectorAll('[data-col]')].find(b=>/^VAR/.test(b.innerText)).click()"); await sleep(300); await shot("91-builder", false);
      await js("var p=document.getElementById('p-dec');p.value='2';p.dispatchEvent(new Event('change',{bubbles:true}))"); await sleep(900);
      await js("document.getElementById('btn-save').click()"); await until("location.pathname.includes('/lire/')&&" + all, "the report again", 40000); await sleep(400);
      const flat = t => t.replace(/[^|\n]*%/g, "%"); console.log(flat(await js(grid)) === flat(before) && /−6,47 %/.test(await js(grid)) ? "  PASS saving from the builder keeps the crossed table as it was" : "  FAIL the crossed table changed\n" + await js(grid));
      await js("document.querySelector('#b0 a.tint').click()"); await until("location.search.includes('tableau=0')&&document.querySelector('table.r tbody tr')", "the builder on a chart", 30000); await sleep(900);
      await shot("92-builder-chart", false);
    } finally { if (!process.argv.includes("--keep")) { await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); } else console.log("  KEPT", slug); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  // « couleurs »: coloured cells on the page and in the builder, and a rule written from the lists.
  if (STEPS === "couleurs") {
    const { readFileSync } = await import("node:fs");
    const xml = readFileSync(new URL("./fixtures/couleurs.rdl", import.meta.url), "utf8"), pass = async (what, expr) => console.log(((await js(expr)) ? "  PASS " : "  FAIL ") + what);
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await js("SSA.api('published').then(p=>SSA.api('rdl/import',{body:{files:[{path:'Contrôle/Essai couleurs écran.rdl',xml:" + JSON.stringify(xml) + "}],sources:{ESSAI_ECARTS:(p.views||p.published).find(v=>(v.view_id||v.id)==='rapports.v_qualite_region_jour').database_id}}})).then(j=>{window.__s=j.files[0]},e=>{window.__s={status:e.message}})");
    await until("window.__s", "the import", 30000); const slug = await js("window.__s.slug"); if (!slug) throw new Error("not imported");
    const all = "document.querySelectorAll('#toc .dot.ok').length===5";
    const help = "window.__n=c=>parseFloat(c.innerText.replace(/[\\s\\u202f\\u00a0]/g,'').replace(',','.'));window.__b=c=>{const s=c.style.backgroundColor;return s||'none'};window.__own=v=>v<300?'rgb(255, 215, 0)':v>800?'rgb(0, 255, 0)':'none';1";
    try {
      await go(BASE + "/sharpsight/atelier/lire/" + slug); await until(all, "the five", 60000); await sleep(500); await js(help);
      await pass("each reading by its own value", "(r=>r.length===200&&r.every(x=>__b(x.cells[2])===__own(__n(x.cells[2]))))([...document.querySelectorAll('#b0 tbody tr')])");
      await js("document.querySelector('#b0 [data-more]').click()"); await sleep(400);
      await pass("and past the first 200 lines", "(r=>r.length===296&&r.every(x=>__b(x.cells[2])===__own(__n(x.cells[2]))))([...document.querySelectorAll('#b0 tbody tr')])");
      await pass("the total line has no colour", "(r=>r&&[...r.cells].every(c=>__b(c)==='none'))(document.querySelector('#b2 tfoot tr'))");
      await pass("crossed: each day, the whole week, the towns of the south", "(r=>r.length===8&&r.every(x=>{const c=[...x.cells];return c.slice(1,8).every(d=>__b(d)===__own(__n(d)))&&__b(c[8])===(__n(c[8])<2000?'rgb(255, 199, 206)':'rgb(198, 239, 206)')&&__b(c[0])===(/Agadir|Marrakech/.test(c[0].innerText)?'rgb(135, 206, 235)':'none')}))([...document.querySelectorAll('#b3 tbody tr')])");
      await pass("one figure per line", "(r=>r.length===2&&[...r[0].cells].slice(1).every(c=>__b(c)===(__n(c)<3300?'rgb(255, 215, 0)':'rgb(0, 255, 0)'))&&[...r[1].cells].slice(1).every(c=>__b(c)===(__n(c)<3300?'rgb(255, 0, 0)':'none')))([...document.querySelectorAll('#b4 tbody tr')])");
      await js("document.querySelector('#b3').scrollIntoView({block:'start'})"); await sleep(300); await shot("A0-colours", false);
      await js("document.querySelector('#b0 a.tint').click()"); await until("location.search.includes('tableau=0')&&document.querySelector('table.r tbody tr')", "the builder", 40000); await sleep(900); await js(help);
      const own = "(r=>r.length>10&&r.every(x=>x.cells[2].style.backgroundColor===''||__b(x.cells[2])===__own(__n(x.cells[2])))&&r.some(x=>__b(x.cells[2])!=='none')&&r.every(x=>__b(x.cells[2])===__own(__n(x.cells[2]))))([...document.querySelectorAll('table.r tbody tr')])";
      await pass("the builder shows the same", own); await js("document.querySelector('[data-page=\"1\"]').click()"); await sleep(400); await pass("on its second page too", own);
      await js("[...document.querySelectorAll('[data-col]')].find(b=>/Trafic/.test(b.innerText)).click()"); await sleep(300); await js("document.querySelector('[data-paint]').click()"); await sleep(400);
      await pass("the SSRS rule is read back into lists", "(c=>c.length===2&&c[0].querySelector('[data-k=val]').value==='300'&&c[1].querySelector('[data-k=op]').value==='>'&&c[0].querySelector('[type=color]').value==='#ffd700')([...document.querySelectorAll('.cond')])");
      await shot("A1-rules", false);
      await js("var v=document.querySelectorAll('.cond [data-k=val]')[0];v.value='abc';document.querySelector('[data-kyes]').click()"); await sleep(300);
      await pass("a value that is no number is said", "/n’est pas un nombre/.test(document.getElementById('k-err').textContent)");
      await js("var v=document.querySelectorAll('.cond [data-k=val]')[0];v.value='500';var c=document.querySelectorAll('.cond [type=color]')[0];c.value='#ddebf7';document.querySelector('[data-kyes]').click()"); await until("!document.getElementById('dlg').open", "the dialog", 20000); await sleep(1200);
      await pass("the new rule shows", "[...document.querySelectorAll('table.r tbody tr')].every(x=>{const v=__n(x.cells[2]);return __b(x.cells[2])===(v<500?'rgb(221, 235, 247)':v>800?'rgb(0, 255, 0)':'none')})");
      await js("var b=document.getElementById('p-bar');b.click()"); await sleep(500); await pass("a comparison bar and a colour on the same cell", "(c=>c&&c.style.getPropertyValue('--w')&&c.style.backgroundColor)([...document.querySelectorAll('table.r td.gauge')].find(c=>c.style.backgroundColor))"); await shot("A2-builder", false);
      await js("document.getElementById('btn-save').click()"); await until("location.pathname.includes('/lire/')&&" + all, "the report again", 60000); await sleep(400); await js(help);
      await pass("saved, the page follows", "[...document.querySelectorAll('#b0 tbody tr')].every(x=>{const v=__n(x.cells[2]);return __b(x.cells[2])===(v<500?'rgb(221, 235, 247)':v>800?'rgb(0, 255, 0)':'none')})");
    } finally { await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  // « formes »: a pyramid, and an axis written by its label.
  if (STEPS === "formes") {
    const { readFileSync } = await import("node:fs");
    const xml = readFileSync(new URL("./fixtures/formes.rdl", import.meta.url), "utf8"), pass = async (what, expr) => console.log(((await js(expr)) ? "  PASS " : "  FAIL ") + what);
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await js("SSA.api('published').then(p=>SSA.api('rdl/import',{body:{files:[{path:'Contrôle/Essai formes.rdl',xml:" + JSON.stringify(xml) + "}],sources:{ESSAI_ECARTS:(p.views||p.published).find(v=>(v.view_id||v.id)==='rapports.v_qualite_region_jour').database_id}}})).then(j=>{window.__s=j.files[0]},e=>{window.__s={status:e.message}})");
    await until("window.__s", "the import", 30000); const slug = await js("window.__s.slug"); if (!slug) throw new Error("not imported");
    try {
      await go(BASE + "/sharpsight/atelier/lire/" + slug); await until("document.querySelectorAll('#toc .dot.ok').length===2", "the two", 40000); await sleep(500);
      await pass("two bands, the figures beside them", "document.querySelectorAll('#b0 svg[role=img] path').length===2&&/Débit utile/.test(document.querySelector('#b0 svg[role=img]').textContent)");
      await pass("the days as SSRS writes them", "/24\\/07/.test(document.querySelector('#b1 svg[role=img]').textContent)");
      await shot("99-shapes", false);
    } finally { await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  // « params »: what a report asks its reader. The bar is filled as a person fills it, the address keeps the answers.
  if (STEPS === "params") {
    const { readFileSync } = await import("node:fs");
    const xml = readFileSync(new URL("./fixtures/parametres.rdl", import.meta.url), "utf8"), pass = async (what, expr) => console.log(((await js(expr)) ? "  PASS " : "  FAIL ") + what);
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await js("SSA.api('published').then(p=>SSA.api('rdl/import',{body:{files:[{path:'Contrôle/Essai paramètres.rdl',xml:" + JSON.stringify(xml) + "}],sources:{ESSAI_ECARTS:(p.views||p.published).find(v=>(v.view_id||v.id)==='rapports.v_qualite_region_jour').database_id}}})).then(j=>{window.__s=j.files[0]},e=>{window.__s={status:e.message}})");
    await until("window.__s", "the import", 30000); await say("imported", "window.__s");
    const slug = await js("window.__s.slug"); if (!slug) throw new Error("not imported");
    const both = "document.querySelectorAll('#toc .dot.ok').length===2", rows = i => `[...document.querySelectorAll('#b${i} tbody tr')].map(r=>[...r.cells].map(c=>c.innerText).join('|')).join(' / ')`;
    try {
      await go(BASE + "/sharpsight/atelier/lire/" + slug); await until("document.querySelector('#ask .q')", "the questions", 30000); await sleep(500);
      await pass("it asks before it runs, and says what is missing", "/Renseignez « Ville à écarter »/.test(document.body.innerText)&&!document.querySelector('#sheets table')&&document.getElementById('whole').disabled"); await shot("95-ask", false);
      await js("var d=document.querySelector('#ask input[type=date]');d.value='2026-07-26';document.querySelector('#ask details').open=true;[...document.querySelectorAll('#ask [data-one]')].filter(x=>x.value==='Centre'||x.value==='Ouest').forEach(x=>x.click())"); await sleep(250); await shot("96-choices", false);
      await js("[...document.querySelectorAll('#ask .q')].filter(q=>/écarter/.test(q.innerText))[0].querySelector('input').value='Rabat';document.querySelector('#ask [type=submit]').click()"); await until(both, "the tables", 30000); await sleep(400); await shot("97-shown", false);
      const first = await js(rows(0)); console.log("  ", first);
      await pass("the two zones chosen, and the day before without Rabat", "/^Agadir[^/]*\\/ Marrakech[^/]*\\/ Tanger[^/]*\\/ Tétouan[^/]*$/.test(" + rows(0) + ")&&document.querySelectorAll('#b1 tbody tr').length===7&&!/Rabat/.test(document.querySelector('#b1').innerText)");
      await pass("the address keeps the answers", "/p\\.Jour=2026-07-26/.test(location.search)&&/p\\.Sauf=Rabat/.test(location.search)");
      await go(await js("location.href")); await until(both, "the same after a reload", 30000); console.log((await js(rows(0))) === first ? "  PASS a reload shows the same" : "  FAIL a reload changed the tables");
      await js("document.querySelector('#b0 a.tint').click()"); await until("location.search.includes('tableau=0')&&document.querySelector('table.r tbody tr')", "the editor", 30000); await sleep(700); await shot("98-editor", false);
      await pass("the editor shows the same lines, and names the parameter in the filter", "document.querySelectorAll('table.r tbody tr').length===4&&/paramètre « Zones »/.test(document.body.innerText)");
      await js("[...document.querySelectorAll('[data-col]')].find(b=>/Trafic/i.test(b.innerText)).click()"); await sleep(300);
      await js("var p=document.getElementById('p-dec');p.value='0';p.dispatchEvent(new Event('change',{bubbles:true}))"); await sleep(700);
      await js("document.getElementById('btn-save').click()"); await until("location.pathname.includes('/lire/')&&" + both, "the report again", 40000); await sleep(300);
      await pass("saved, back on the same answers, the filter still follows them", "document.querySelectorAll('#b0 tbody tr').length===4&&/p\\.Jour=2026-07-26/.test(location.search)");
      await js("document.querySelector('[data-usual]').click()"); await until("/Renseignez/.test(document.body.innerText)", "the usual values", 20000);
      await pass("« Valeurs par défaut » starts over", "!location.search&&document.querySelector('#ask input[type=date]').value==='2026-07-30'");
    } finally { await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  // « temps »: a reading every five minutes keeps its hour on both pages, in the filters and in Excel (2026-12-28: shown as days).
  if (STEPS === "temps") {
    const pass = async (what, expr) => { const r = await js(expr); console.log((r ? "  PASS " : "  FAIL ") + what); };
    const cell = f => `<TablixCell><CellContents><Textbox Name='t${f}'><Paragraphs><Paragraph><TextRuns><TextRun><Value>=Fields!${f}.Value</Value></TextRun></TextRuns></Paragraph></Paragraphs></Textbox></CellContents></TablixCell>`, field = (n, t) => `<Field Name='${n}'><DataField>${n}</DataField><rd:TypeName>System.${t}</rd:TypeName></Field>`;
    const xml = `<?xml version='1.0' encoding='utf-8'?><Report xmlns='http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition' xmlns:rd='http://schemas.microsoft.com/SQLServer/reporting/reportdesigner'><DataSources><DataSource Name='S'><DataSourceReference>/ESSAI_ECARTS</DataSourceReference></DataSource></DataSources><DataSets><DataSet Name='D'><Query><DataSourceName>S</DataSourceName><CommandText>select t as lu, t::date as jour, extract(hour from t)::int as charge from generate_series(timestamp '2026-12-27', timestamp '2026-12-28 23:55', interval '5 minutes') as t</CommandText></Query><Fields>${field("lu", "DateTime")}${field("jour", "DateTime")}${field("charge", "Int32")}</Fields></DataSet></DataSets><ReportSections><ReportSection><Body><ReportItems><Tablix Name='T'><TablixBody><TablixRows><TablixRow><TablixCells>${cell("lu")}${cell("jour")}${cell("charge")}</TablixCells></TablixRow></TablixRows></TablixBody><TablixColumnHierarchy><TablixMembers><TablixMember/><TablixMember/><TablixMember/></TablixMembers></TablixColumnHierarchy><TablixRowHierarchy><TablixMembers><TablixMember><Group Name='Details'/></TablixMember></TablixMembers></TablixRowHierarchy><DataSetName>D</DataSetName><Top>1cm</Top><Left>1cm</Left></Tablix></ReportItems></Body></ReportSection></ReportSections></Report>`;
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await js("SSA.api('published').then(p=>SSA.api('rdl/import',{body:{files:[{path:'Contrôle/Essai temps.rdl',xml:" + JSON.stringify(xml) + "}],sources:{ESSAI_ECARTS:(p.views||p.published).find(v=>(v.view_id||v.id)==='rapports.v_qualite_region_jour').database_id}}})).then(j=>{window.__s=j.files[0]},e=>{window.__s={error:e.message}})");
    await until("window.__s", "the import", 30000); const slug = await js("window.__s.slug"); if (!slug) throw new Error(JSON.stringify(await js("window.__s")));
    const lines = "document.getElementById('count').textContent.replace(/\\D/g,'')", first = "[...document.querySelectorAll('table.r tbody tr')][0].cells";
    try {
      await go(BASE + "/sharpsight/atelier/lire/" + slug); await until("document.querySelector('#b0 tbody tr')", "the report", 30000);
      await pass("the report shows the hour, midnight included, and plain days as days", "(function(){var r=[...document.querySelectorAll('#b0 tbody tr')].map(x=>x.cells[0].innerText+'|'+x.cells[1].innerText);return r[0]==='27/12/2026 00:00|27/12/2026'&&r[1]==='27/12/2026 00:05|27/12/2026';})()");
      await go(BASE + "/sharpsight/atelier/?rapport=" + slug + "&tableau=0"); await until("document.querySelector('table.r tbody tr')&&!document.querySelector('.res.busy')", "the editor", 30000); await sleep(300);
      await pass("the editor too", first + "[0].innerText==='27/12/2026 00:00'&&" + first + "[1].innerText==='27/12/2026'"); await shot("temps-1", false);
      const filter = async (op, values, hours) => { await js("document.querySelector('[data-fadd=lu]').click()"); await sleep(200);
        await js("(function(){var s=document.querySelector('.fp [data-fop]');s.value=" + JSON.stringify(op) + ";s.dispatchEvent(new Event('change',{bubbles:true}));" + values.map((v, i) => `document.querySelector('.fp [data-fv="${i}"]').value='${v}';document.querySelector('.fp [data-ft="${i}"]').value='${hours[i] || ""}';`).join("") + "})()"); await sleep(100); if (op === "between") await shot("temps-2", false);
        await js("document.querySelector('.fp [data-fapply]').click()"); await sleep(400); await settled(); await sleep(200);
        const got = [Number(await js(lines)), await js("document.querySelector('#flts .chip').innerText.trim()"), await js(first + "[0].innerText")]; await js("document.querySelector('[data-fdel]').click()"); await sleep(400); await settled(); return got; };
      const want = async (what, got, n) => console.log((got[0] === n ? "  PASS " : "  FAIL ") + what + " " + JSON.stringify(got));
      await want("« = 28/12 » is the whole day", await filter("=", ["2026-12-28"], []), 288);
      await want("« ≤ 27/12 » keeps that day", await filter("<=", ["2026-12-27"], []), 288);
      await want("« > 27/12 » starts the day after", await filter(">", ["2026-12-27"], []), 288);
      await want("between two hours", await filter("between", ["2026-12-28", "2026-12-28"], ["08:00", "09:00"]), 13);
      await js("(async function(){var q=(await SSA.api('reports/" + slug + "')).state.blocks[0],page=await(await fetch(location.href)).text(),t=page.match(/id=\"csrf_token\"[^>]*value=\"([^\"]+)\"/)[1];window.__x=[];for(var s of [Object.assign({name:'x'},q),{report:'" + slug + "'}]){var r=await fetch('/sharpsight/atelier/api/export',{method:'POST',body:new URLSearchParams({csrf_token:t,format:'xlsx',state:JSON.stringify(s)})}),b=new Uint8Array(await r.arrayBuffer()),o='';b.forEach(x=>{o+=String.fromCharCode(x)});window.__x.push(btoa(o));}})().catch(e=>{window.__x=['','']})");
      await until("window.__x&&window.__x.length===2", "the workbooks", 30000); for (const i of [0, 1]) writeFileSync(join(OUT, `temps-${i}.xlsx`), Buffer.from(await js(`window.__x[${i}]`), "base64"));
    } finally { await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  // « data »: choosing among 1,700 queries. An empty catalogue (as on .119 on 2026-12-28) still offers what came from SSRS.
  if (STEPS === "data") {
    const pass = async (what, expr) => { const r = await js(expr); console.log((r ? "  PASS " : "  FAIL ") + what); };
    const lines = "[...document.querySelectorAll('#d-list .it')]", type = (t) => js("(function(){var i=document.getElementById('d-q');i.value=" + JSON.stringify(t) + ";i.dispatchEvent(new Event('input',{bubbles:true}));})()");
    await go(BASE + "/sharpsight/atelier/"); await until("document.getElementById('data-name')&&document.getElementById('data-name').textContent", "the builder", 30000); await sleep(500);
    await click("#btn-data"); await until(lines + ".length", "the list"); await sleep(300); await shot("data-1", false);
    await pass("everything published is there, SSRS included", "parseInt(document.getElementById('d-n').textContent.replace(/\\D/g,''))>1600&&" + lines + ".some(b=>/SSRS/.test(b.innerText))");
    await type("drop zone nexist pas"); await pass("nothing found is said", "/Rien ne correspond/.test(document.getElementById('d-list').innerText)");
    await type("QUALITE region"); await sleep(100); await pass("accents and capitals do not matter", lines + ".some(b=>/Qualité par région/.test(b.innerText))");
    await type(""); await js("var s=document.querySelector('#dlg [data-facet=domaine]');s.value='Outils Performance';s.dispatchEvent(new Event('change',{bubbles:true}))"); await sleep(200);
    await pass("a domain narrows it", lines + ".length>0&&" + lines + ".every(b=>/Outils Performance/.test(b.innerText))"); await shot("data-2", false);
    await js("(" + lines + ".find(b=>!b.disabled)).click()"); await until("!document.getElementById('dlg').open&&document.querySelectorAll('#fields [data-tick]').length", "its columns", 20000); await sleep(300);
    await pass("its columns are offered, and no base was asked", "document.getElementById('data-name').textContent.length>3&&/Choisissez les colonnes/.test(document.getElementById('res').innerText)"); await shot("data-3", false);
    // the state .119 is in: nothing in the short catalogue
    await send("Page.addScriptToEvaluateOnNewDocument", { source: "var f=window.fetch;window.fetch=function(u,o){return /api\\/views$/.test(String(u))?Promise.resolve(new Response(JSON.stringify({views:[]}),{headers:{'Content-Type':'application/json'}})):f.call(this,u,o);};" });
    await go(BASE + "/sharpsight/atelier/"); await until("document.querySelector('#res [data-pick]')", "the invitation", 30000); await sleep(400); await shot("data-4", false);
    await js("document.querySelector('#res [data-pick]').click()"); await until(lines + ".length", "the list"); await pass("an empty short list still leads to all the data", lines + ".length===60");
    // a report saved on an SSRS query opens again (the query itself is not sent: `run` is answered here)
    await send("Page.addScriptToEvaluateOnNewDocument", { source: "var g=window.fetch;window.fetch=function(u,o){return /api\\/run$/.test(String(u))?Promise.resolve(new Response(JSON.stringify({error:'essai'}),{status:409,headers:{'Content-Type':'application/json'}})):g.call(this,u,o);};" });
    await js("(async function(){var v=(await SSA.api('catalogue')).views.find(x=>x.ssrs&&!x.asks),c=(await SSA.api('views?seule='+encodeURIComponent(v.id))).views[0].columns[0];window.__s=(await SSA.api('reports',{body:{slug:null,name:'Essai données',state:{view:v.id,columns:[{name:c.name,agg:'none'}],filters:[],sort:[],limit:200}}})).slug;})().catch(e=>{window.__s='!'+e.message})");
    await until("window.__s", "the report"); const slug = await js("window.__s"); if (slug[0] === "!") throw new Error(slug);
    try {
      await go(BASE + "/sharpsight/atelier/?rapport=" + slug); await until("document.getElementById('rname').value==='Essai données'", "it again", 20000); await sleep(500);
      await pass("a report saved on an SSRS query opens again", "document.querySelectorAll('#cols .chip').length===1&&document.querySelectorAll('#fields [data-tick]').length>0&&!/ne peut plus/.test(document.body.innerText)");
    } finally { await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  // « leave »: going away with work not saved. Our box, never the browser's, and only when something differs from what was saved.
  if (STEPS === "leave") {
    const pass = async (what, expr) => console.log(((await js(expr)) ? "  PASS " : "  FAIL ") + what), quiet = (what) => console.log((dialogs.length ? "  FAIL " : "  PASS ") + what);
    const q = { slug: null, name: "Essai quitter", state: { view: "rapports.v_qualite_region_jour", columns: [{ name: "region", agg: "none" }, { name: "qoe_score", agg: "avg" }], filters: [], sort: [], limit: 1000, totals: true } };
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await js("SSA.api('reports',{body:" + JSON.stringify(q) + "}).then(j=>{window.__s=j.slug},e=>{window.__s='!'+e.message})"); await until("window.__s", "the report");
    const slug = await js("window.__s"); if (slug[0] === "!") throw new Error(slug);
    const open = async () => { await go(BASE + "/sharpsight/atelier/?rapport=" + slug); await until("document.querySelector('table.r tbody tr')&&!document.querySelector('.res.busy')", "the editor", 30000); await sleep(400); };
    const total = () => js("(function(){var t=document.getElementById('tot');t.checked=!t.checked;t.dispatchEvent(new Event('change',{bubbles:true}));})()"), bar = "[...document.querySelectorAll('a[href]')].find(a=>!a.closest('#ss-atelier')&&/\\/(dashboard|chart)\\/list/.test(a.href))";
    const away = "!document.querySelector('#ss-atelier table.r')&&/list/.test(location.pathname)", asks = "document.getElementById('dlg')&&document.getElementById('dlg').open";
    try {
      await open(); await until(bar, "Superset's bar");
      await total(); await sleep(500); await js(bar + ".click()"); await until(asks, "our box"); await shot("leave-box", false);
      await pass("three ways out, in our own box", "[...document.querySelectorAll('#dlg button')].map(b=>b.innerText).join('|')==='Rester|Quitter sans enregistrer|Enregistrer'&&/Essai quitter/.test(document.getElementById('dlg').innerText)");
      await js("document.querySelector('#dlg button').click()"); await sleep(400); await pass("« Rester » stays, the work with it", "!(" + asks + ")&&document.querySelector('table.r')&&!document.getElementById('btn-save').disabled");
      await total(); await sleep(500); await pass("a change that was undone is not one", "document.getElementById('btn-save').disabled");
      await js(bar + ".click()"); await until(away, "the other page", 20000); quiet("so nothing is asked");
      await open(); await total(); await js(bar + ".click()"); await until(asks, "our box"); await js("document.querySelector('#dlg [value=go]').click()"); await until(away, "the other page", 20000); quiet("« Quitter » leaves, without the browser's box");
      await open(); await pass("and nothing was saved", "document.getElementById('tot').checked"); await total(); await js(bar + ".click()"); await until(asks, "our box"); await js("document.querySelector('#dlg [value=save]').click()"); await until(away, "the other page", 20000); quiet("« Enregistrer » saves, then goes");
      await open(); await pass("and it was saved", "!document.getElementById('tot').checked");
    } finally { dialogs.length = 0; await go(BASE + "/sharpsight/atelier/rapports/"); await js("window.__d=0;SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    ws.close(); chrome.kill(); process.exit(0);
  }
  if (STEPS === "edit") {
    await go(BASE + "/sharpsight/atelier/rapports/"); await until("document.querySelector('#list tbody tr')", "the reports");
    await say("no duplicates button", "!document.getElementById('b-dup')"); await shot("80-reports", false);
    const Q = "rapports.v_qualite_region_jour", col = (n, agg, label) => ({ name: n, agg: agg || "none", label });
    const doc = JSON.stringify({ rapport: 1, name: "Essai modification", blocks: [
      { title: "Qualité par région", data: Q, columns: [col("region", "", "Région"), col("active_users", "sum", "Utilisateurs"), col("qoe_score", "avg", "Score")] },
      { title: "Score par jour", data: Q, columns: [col("region", "", "Région"), col("date", "", "Jour"), col("qoe_score", "avg", "Score")], pivot: { rows: ["region"], cols: ["date"], values: ["qoe_score"] },
        filters: [{ name: "date", op: "between", value: ["2026-07-27", "2026-07-30"] }] }] });
    await js("SSA.api('reports/import',{body:{files:{'a.yaml':" + JSON.stringify(doc) + "}}}).then(j=>{window.__s=j.imported[0]})"); await until("window.__s", "the report");
    const slug = await js("window.__s");
    try {
      await go(BASE + "/sharpsight/atelier/lire/" + slug); await until("document.querySelectorAll('#toc .dot.ok').length===2", "the tables", 30000); await shot("81-read", false);
      await js("document.querySelector('#b0 a.tint').click()"); await until("location.search.includes('tableau=0')&&document.querySelector('table.r tbody tr')", "the builder", 30000); await sleep(500);
      await shot("82-builder", false);
      await js("document.querySelector('[data-calc]').click()"); await until("document.querySelector('#k-f')", "the formula");
      await js("document.querySelector('[data-kyes]').click()"); await say("a title is asked for", "document.getElementById('k-err').textContent");
      await js("document.getElementById('k-name').value='Utilisateurs par point';document.querySelector('[data-ins=\"[Utilisateurs]\"]').click();var f=document.getElementById('k-f');f.setRangeText(' / [Scor]',f.value.length,f.value.length,'end');document.querySelector('[data-kyes]').click()");
      await until("/Scor/.test(document.getElementById('k-err').textContent)", "the mistake"); await shot("83-formula", false);
      await js("var f=document.getElementById('k-f');f.value='ARRONDI([Utilisateurs] / [Score]; 0)';document.querySelector('[data-kyes]').click()");
      await until("!document.getElementById('dlg').open&&document.querySelectorAll('table.r thead th').length===4&&!document.querySelector('#res.busy')", "the new column"); await sleep(300);
      await js("[...document.querySelectorAll('[data-col]')].pop().click()"); await sleep(300); await shot("84-column", false);
      await js("[...document.querySelectorAll('[data-del]')].find(b=>b.getAttribute('aria-label').includes('Score')).click()"); await say("a column in use stays", "document.getElementById('toast').textContent");
      await js("[...document.querySelectorAll('table.r thead th')].pop().click()"); await sleep(1500);
      await js("document.getElementById('btn-save').click()"); await until("location.pathname.includes('/lire/')&&document.querySelectorAll('#toc .dot.ok').length===2", "the report again", 30000); await sleep(400);
      await say("heads", "[...document.querySelectorAll('#b0 th')].map(x=>x.innerText)"); await shot("85-saved", false);
      await js("document.querySelector('[data-mv=\"1\"][data-to=\"0\"]').click()"); await until("document.querySelector('#b0 h2').innerText==='Score par jour'", "the move"); await sleep(1200);
      await js("document.querySelector('[data-rm=\"0\"]').click()"); await sleep(200); await js("document.querySelector('#dlg .acts .main').click()");
      await until("document.querySelectorAll('#sheets .box').length===1", "the removal"); await sleep(300); await shot("86-one-left", false);
    } finally { await js("SSA.api('reports/" + slug + "',{method:'DELETE'}).then(()=>{window.__d=1})"); await until("window.__d", "the clean-up"); }
    const real = await js("SSA.api('reports?scope=all&light=1').then(j=>{window.__r=j.reports.find(r=>r.multi&&/^rdl/.test(r.slug)&&r.kind==='Oracle').slug})").then(() => until("window.__r", "an SSRS report")).then(() => js("window.__r"));
    await go(BASE + "/sharpsight/atelier/?rapport=" + real + "&tableau=0"); await until("document.querySelectorAll('[data-col]').length>0", "an SSRS table", 30000); await sleep(1500); await shot("87-ssrs", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « files » : one report as somebody editing it in VS Code meets it: read, its properties, its import plan.
  if (STEPS === "files") {
    const slug = process.env.SHOT_SLUG;
    await go(BASE + "/sharpsight/atelier/lire/" + slug);
    await until("!document.querySelector('#toc .dot.run')&&document.querySelector('#toc .dot.ok,#toc .dot.bad')", "the tables", 45000);
    await sleep(900);
    await say("tables", "[...document.querySelectorAll('#sheets .box')].map(b=>b.querySelector('h2').innerText+' / '+b.querySelector('.m').innerText)");
    await shot("60-read", false);
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('[data-prop=\"" + slug + "\"]')", "the reports list");
    await js("document.querySelector('[data-prop=\"" + slug + "\"]').click()");
    await until("document.querySelector('#p-sugg button')", "the properties");
    await sleep(400); await shot("61-properties", false);
    await js("const i=document.getElementById('p-tag');i.value='gate';i.dispatchEvent(new Event('input'));document.querySelector('#p-sugg [data-add]').click();document.querySelectorAll('#dlg details').forEach((d,n)=>d.open=n>0&&n<4)");
    await sleep(300); await say("tags after a click", "[...document.querySelectorAll('#p-chips .tag')].map(t=>t.firstChild.data)"); await say("still open", "document.getElementById('dlg').open");
    await shot("62-properties-more", false);
    await js("document.querySelector('#dlg .acts button').click()");
    await js(`(async()=>{const h={'Content-Type':'application/json','X-CSRFToken':SSA.CSRF};
      const f=(await (await fetch(SSA.ROOT+'/api/code/files',{method:'POST',headers:h,body:JSON.stringify({reports:['${slug}']})})).json()).files;
      const dt=new DataTransfer();f.forEach(x=>dt.items.add(new File([x.text.replace('max(date) - 6','max(date) - 3').replace('Sites les plus','Les sites les plus')],x.path.split('/').pop())));
      const i=document.getElementById('pick');i.files=dt.files;i.dispatchEvent(new Event('change',{bubbles:true}));})();1`);
    await until("document.querySelector('#dlg .rich ul.plan')&&document.getElementById('dlg').open", "the import plan");
    await sleep(500); await say("plan", "document.querySelector('#dlg .rich').innerText"); await shot("63-import", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « yaml » drives the contract buttons on the list: export the file, then import it back and read the
  // plan the server answered with.
  if (STEPS === "yaml") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier table.l tbody tr')", "the view list");
    await sleep(700);
    await say("header buttons", "[...document.querySelectorAll('#ss-atelier .head a, #ss-atelier .head button')].map(b=>b.innerText.trim()).filter(Boolean)");
    await shot("34-yaml-header", false);
    // fetch a contract the way the download link does, then hand it to the file input
    await js(`(async()=>{const t=await (await fetch('/sharpsight/atelier/api/published/contracts',{credentials:'same-origin'})).text();
      const dt=new DataTransfer();dt.items.add(new File([t],'atelier-contrats.yaml',{type:'text/yaml'}));
      const f=document.querySelector('#ss-atelier #pick');f.files=dt.files;f.dispatchEvent(new Event('change',{bubbles:true}));})();1`);
    await until("document.querySelector('#ss-atelier .rich')", "the import plan");
    await sleep(600);
    await say("plan", "document.querySelector('#ss-atelier .rich p').innerText");
    await say("rows", "[...document.querySelectorAll('#ss-atelier ul.plan li')].slice(0,3).map(l=>l.innerText.replace(/\\s+/g,' ').trim())");
    await say("the button", "[...document.querySelectorAll('#ss-atelier #dlg .acts button')].map(b=>b.innerText.trim())");
    await shot("35-yaml-import-plan", false);
    await js("[...document.querySelectorAll('#ss-atelier #dlg .acts button')].find(b=>b.value==='1').click()");
    await sleep(2500);
    await say("after importing", "(document.querySelector('#ss-atelier .toast')||{}).innerText||'(no toast)'");
    await say("views still here", "document.querySelectorAll('#ss-atelier table.l tbody tr').length");
    await shot("36-yaml-imported", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « author » walks the authoring path an analyst actually takes: write the SELECT, let the name be
  // suggested, publish, and be offered the report. Then prove the two guards: a name already taken, and
  // an edit that would cost a saved report its columns.
  if (STEPS === "author") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier [data-new]')", "the console");
    await click("[data-new]"); await until("document.querySelector('#ss-atelier #s-db')", "the dialog");
    await until('document.querySelector(\'#ss-atelier #s-db option[value="3"]\')', "the connections");
    await set("#s-db", "3"); await sleep(500);
    await click('[data-mode="sql"]'); await until("document.querySelector('#ss-atelier #s-sql')", "the SQL box");
    await set("#s-sql", "select region, count(*) as jours, avg(qoe_score) as score_moyen from bi.mart_cem_qoe_daily group by region");
    await click("[data-runsql]"); await until("document.querySelector('#ss-atelier #m-rel')", "the columns");
    await sleep(600);
    // a fresh name per run, so the walkthrough is repeatable and its rows are obviously test rows
    const RUN = "t" + Date.now().toString(36).slice(-4);
    await set("#m-label", "Score moyen par région " + RUN);
    await sleep(400);
    await say("suggested identifier", "document.querySelector('#ss-atelier #m-rel').value");
    await shot("29-author-suggest", false);
    await click("[data-publish]"); await sleep(1800);
    await say("offered next", "(document.querySelector('#ss-atelier #dlg h2')||{}).innerText||'(no dialog)'");
    await shot("30-author-published", false);
    await js("[...document.querySelectorAll('#ss-atelier #dlg button')].find(b=>/Créer un rapport/.test(b.innerText)).click()");
    await until("document.querySelector('#ss-atelier .f')", "the builder");
    await sleep(1500);
    await say("landed on", "document.querySelector('#ss-atelier #view') ? document.querySelector('#ss-atelier #view').value : (document.querySelector('#ss-atelier .note')||{}).innerText");
    await shot("31-author-builder", false);

    // build a report on it, so the next step has something to break
    await click('[data-do="all"]'); await settled();
    await set("#rname", "Rapport témoin " + RUN);
    await until("!document.querySelector('#ss-atelier #btn-save').disabled", "the save button");
    await click("#btn-save"); await sleep(2000);
    await say("report saved", "(document.querySelector('#ss-atelier .note')||{}).innerText||'(saved)'");

    // GUARD 1 — the same identifier a second time is a collision, not a silent edit
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier [data-new]')", "the console");
    await click("[data-new]"); await until("document.querySelector('#ss-atelier #s-db')", "the dialog");
    await until('document.querySelector(\'#ss-atelier #s-db option[value="3"]\')', "the connections");
    await set("#s-db", "3"); await sleep(500);
    await click('[data-mode="sql"]'); await until("document.querySelector('#ss-atelier #s-sql')", "the SQL box");
    await set("#s-sql", "select region, count(*) as jours from bi.mart_cem_qoe_daily group by region");
    await click("[data-runsql]"); await until("document.querySelector('#ss-atelier #m-rel')", "the columns");
    await sleep(600);
    await set("#m-rel", "v_score_moyen_par_region_" + RUN);
    await click("[data-publish]"); await sleep(1800);
    await say("name already taken", "(document.querySelector('#ss-atelier .note')||{}).innerText||'(no refusal)'");
    await shot("32-author-duplicate", false);

    // GUARD 2 — hiding a column a saved report reads must say whose report, and which column
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier table.l tbody tr')", "the view list");
    await sleep(700);
    await js("[...document.querySelectorAll('#ss-atelier table.l tbody tr')].find(r=>r.innerText.indexOf('" + RUN + "')>=0).querySelector('[data-edit]').click()");
    await until("document.querySelector('#ss-atelier #conf table.l tbody tr')", "the column table");
    await sleep(900);
    await js("var c=[...document.querySelectorAll('#ss-atelier #conf [data-k=\"vis\"]')];c[c.length-1].click();1");
    await click("[data-publish]"); await sleep(1800);
    await say("impact warning", "(document.querySelector('#ss-atelier #dlg h2')||{}).innerText+' — '+((document.querySelector('#ss-atelier #dlg p')||{}).innerText||'')");
    await shot("33-author-impact", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « kinds » checks the database-type facet, which only shows itself once two families are published.
  if (STEPS === "kinds") {
    await go(BASE + "/sharpsight/atelier/");
    await until("document.querySelector('#ss-atelier #btn-data')", "the builder"); await sleep(1000);
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier #f-q')", "the console filters");
    await sleep(800);
    await say("console facets", "[...document.querySelectorAll('#ss-atelier .filters select')].map(s=>s.id+': '+[...s.options].map(o=>o.text).join(' | '))");
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('#ss-atelier #list')", "the report list");
    await sleep(800);
    await say("rapports facets", "[...document.querySelectorAll('#ss-atelier select[id^=\"f-\"]')].map(s=>s.id+(s.hidden?' (caché)':'')+': '+[...s.options].map(o=>o.text).join(' | '))");
    await js("var s=document.querySelector('#ss-atelier #f-kind');s.value='Oracle';s.dispatchEvent(new Event('change',{bubbles:true}))");
    await sleep(700);
    await say("filtered to Oracle", "[...document.querySelectorAll('#ss-atelier #list tbody tr')].map(r=>r.children[0].innerText.replace(/\\s+/g,' ').trim())");
    await shot("28-facet-rapports", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « oracle » picks a connection whose host is unreachable: it must say so, not spin forever.
  if (STEPS === "oracle") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier [data-new]')", "the console");
    await click("[data-new]"); await until("document.querySelector('#ss-atelier #s-db')", "the dialog");
    await until('document.querySelector(\'#ss-atelier #s-db option[value="8"]\')', "the connection list");
    await set("#s-db", "8");
    await sleep(4000);
    await say("after 4s", "document.querySelector('#ss-atelier #s-sc').innerText.trim()");
    await sleep(22000);
    await say("after 26s", "document.querySelector('#ss-atelier #s-sc').innerText.trim()");
    await say("the message", "(document.querySelector('#ss-atelier .note')||{}).innerText||'(none)'");
    await shot("26-source-injoignable", false);
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « share » is the analyst's hand-off, driven through the pages rather than the API: build a report,
  // save it, share it. Run it as `analyste`; then run it as `client` to see what arrived.
  if (STEPS === "share") {
    await go(BASE + "/sharpsight/atelier/");
    await until("document.querySelector('#ss-atelier .f')", "the column list");
    await sleep(1200);
    await click('[data-do="all"]'); await settled();
    if (USER !== "client") {
      await set("#rname", "Synthèse partagée par l’équipe");
      await until("!document.querySelector('#ss-atelier #btn-save').disabled", "the save button");
      await click("#btn-save"); await sleep(2000);
    }
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('#ss-atelier #list tbody tr')", "the report list");
    await sleep(900);
    if (USER !== "client") {
      // aim at the row this run just saved: an admin sees everybody's, and share is a toggle
      await js("[...document.querySelectorAll('#ss-atelier #list tbody tr')].filter(r=>r.children[0].innerText.indexOf('partagée par l')>=0&&r.children[0].innerText.indexOf('Partagé')<0)[0].querySelector('[data-share]').click()");
      await sleep(1500);
      await say("shared now", "[...document.querySelectorAll('#ss-atelier #list tbody tr')].map(r=>r.children[0].innerText.replace(/\\s+/g,' ').trim())");
    }
    await go(BASE + "/sharpsight/atelier/");
    await until("document.querySelector('#ss-atelier #reports .rep')", "the side panel list");
    await say("side panel", "[...document.querySelectorAll('#ss-atelier #reports .rep')].map(r=>r.querySelector('.it b').innerText+'  ['+[...r.querySelectorAll('button')].map(b=>b.getAttribute('data-killr')?'Supprimer':'ouvrir').join(',')+']')");
    if (USER === "client") {
      // the whole point of sharing: open somebody else's report, and keep a copy of one's own
      await js("[...document.querySelectorAll('#ss-atelier #reports .it')][0].click()");
      await until("document.querySelector('#ss-atelier [data-tick=\"region\"], #ss-atelier tbody tr')", "the rows");
      await sleep(1200);
      await say("opened", "document.querySelector('#ss-atelier #rname').value + '  — rows: ' + document.querySelectorAll(\'#ss-atelier table.r tbody tr\').length");
      await set("#rname", "Ma copie");
      await until("!document.querySelector('#ss-atelier #btn-save').disabled", "the save button");
      await click("#btn-save"); await sleep(2000);
      await say("after saving", "[...document.querySelectorAll('#ss-atelier #reports .rep')].map(r=>r.querySelector('.it b').innerText+' ['+[...r.querySelectorAll('button')].map(b=>b.getAttribute('data-killr')?'Supprimer':'ouvrir').join(',')+']')");
    }
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('#ss-atelier #list tbody tr')", "the report list");
    await sleep(600);
    await shot("25-rapports-" + USER, false);
    await say("rows", "[...document.querySelectorAll('#ss-atelier #list tbody tr')].map(r=>r.children[0].innerText.replace(/\\s+/g,' ').trim()+'  [actions: '+[...r.querySelectorAll('button[data-xlsx],button[data-copy],button[data-kill],button[data-share]')].map(b=>b.getAttribute('aria-label').split(' ')[0]).join(',')+']')");
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « sql » drives the written-definition path the way an analyst does: new view, switch to the query
  // mode, type a SELECT, read its columns, fill the form, publish.
  if (STEPS === "sql") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier [data-new]')", "the console");
    await click("[data-new]"); await until("document.querySelector('#ss-atelier #s-db')", "the source card");
    // The connections arrive from the server; setting the value before they do selects nothing.
    await until("document.querySelector('#ss-atelier #s-db option[value=\"3\"]')", "the connections");
    await set("#s-db", "3"); await sleep(400);
    await click('[data-mode="sql"]'); await until("document.querySelector('#ss-atelier #s-sql')", "the query box");
    await set("#s-sql", "select r.region,\n       sum(m.active_users) as clients_actifs,\n       avg(m.qoe_score) as score_qoe\nfrom bi.mart_cem_qoe_daily m\njoin bi.dim_region r on r.region = m.region\ngroup by r.region");
    await sleep(200); await shot("21-sql-editor", false);
    await click("[data-runsql]");
    await until("document.querySelector('#ss-atelier #m-rel')", "the columns of the query");
    await sleep(600); await shot("22-sql-described", false);
    await say("column header", "[...document.querySelectorAll('#ss-atelier #conf table.l thead th')].map(h=>h.textContent.trim())");
    await say("columns found", "[...document.querySelectorAll('#ss-atelier #conf table.l tbody tr')].map(r=>[...r.children].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim()).join(' | '))");
    await set("#m-rel", "v_synthese_regions");
    await set("#m-label", "Synthèse par région");
    await set("#m-dom", "Réseau"); await set("#m-the", "Synthèse");
    await click("[data-publish]");
    await until("document.querySelector('#ss-atelier .filters')", "the list again");
    await sleep(800); await shot("23-sql-published", false);
    await say("published", "[...document.querySelectorAll('#ss-atelier table.l tbody tr')].map(r=>r.children[0].textContent.trim()).filter(x=>/Synth/.test(x))");
    // a refusal has to read as a refusal
    await click("[data-new]"); await until("document.querySelector('#ss-atelier #s-db')", "the source card");
    await until("document.querySelector('#ss-atelier #s-db option[value=\"3\"]')", "the connections");
    await set("#s-db", "3"); await sleep(400); await click('[data-mode="sql"]');
    await until("document.querySelector('#ss-atelier #s-sql')", "the query box");
    await set("#s-sql", "drop table bi.dim_region");
    await click("[data-runsql]"); await sleep(1200); await shot("24-sql-refused", false);
    await say("refusal", "(document.querySelector('#ss-atelier #errbox')||{}).innerText");
    ws.close(); chrome.kill(); process.exit(0);
  }

  // « config » takes the console alone, for whichever user signed in — the quickest way to compare what
  // an analyst sees with what an administrator sees.
  if (STEPS === "config") {
    await go(BASE + "/sharpsight/atelier/config/");
    await until("document.querySelector('#ss-atelier .filters, #ss-atelier .blank')", "the console");
    await sleep(1500);
    await shot("20-console-" + USER, false);
    await say("facets", "[...document.querySelectorAll('#ss-atelier [data-filter]')].map(x=>x.id)");
    await say("rows", "[...document.querySelectorAll('#ss-atelier table.l tbody tr')].map(r=>r.children[0].textContent.trim()+' | '+r.children[8].textContent.trim()+' | '+(r.children[10].textContent.trim()||'(lecture seule)'))");
    ws.close(); chrome.kill(); process.exit(0);
  }

  await go(BASE + "/sharpsight/atelier/");
  await until("document.querySelector('#ss-atelier .f')", "the column list");
  await sleep(1500);                        // let Superset's own bar finish mounting
  await say("page height / window", "[document.documentElement.scrollHeight, innerHeight]");
  await say("label font", "(function(){var c=getComputedStyle(document.querySelector('#ss-atelier .lab'));return c.fontSize+' '+c.fontFamily})()");
  if (STEPS !== "client") await shot("01-empty", false);

  if (STEPS === "built") {
    await set("#view", process.env.WANT || "rapports.v_qualite_region_jour");
    // Changing the view reloads the column list; clicking before it lands hits nodes that are gone.
    await until(`document.querySelector('#ss-atelier [data-tick="region"]')`, "the view's columns");
    for (const c of ["region", "active_users", "qoe_score", "degraded_rate_pct"]) await click(`[data-tick="${c}"]`);
    await settled();
    await say("chips", "[...document.querySelectorAll('#ss-atelier #cols .chip')].map(x=>x.textContent)");
    await click('[data-th="1"]'); await click('[data-th="1"]'); await settled();
    await click('[data-col="1"]'); await click("#p-bar"); await sleep(200);
    await shot("02-report", false);
    await click('[data-fadd="rat"]');
    await until("document.querySelector('#ss-atelier .vals input')", "the filter's values");
    await click('.vals [data-v="4G"]'); await click('.vals [data-v="5G"]');
    await shot("03-filter", false);
    await click("[data-fapply]"); await settled();
    await say("filter chip", "document.querySelector('#ss-atelier #flts').textContent");
    await say("first row and total", "['tbody tr','tfoot'].map(s=>document.querySelector('#ss-atelier table.r '+s).innerText)");
    await click("[data-close]");
    await set("#rname", "Contrôle écran"); await click("#btn-save");
    await until("/rapport=/.test(location.search)", "the saved report's address");
    await say("state after save", "document.getElementById('state').textContent");
    const saved = await js("location.href");
    await go(saved);
    await until("document.querySelector('#ss-atelier table.r tbody tr')", "the reopened report");
    await say("reopened", "[document.getElementById('rname').value, document.getElementById('state').textContent, document.querySelector('#flts').textContent]");
    await sleep(900);
    await click("#btn-open"); await sleep(200); await shot("04-reports", false);
    await go(BASE + "/sharpsight/atelier/rapports/");
    await until("document.querySelector('#ss-atelier #list tbody tr')", "the list of reports");
    await sleep(1200); await shot("13-all-reports", false);
    await set("#q", "zzz"); await say("no match", "document.querySelector('#list').textContent");
    await set("#q", "contrôle"); await say("found", "document.querySelector('#list tbody').innerText");
    await click("[data-copy]"); await until("document.querySelectorAll('#ss-atelier #list tbody tr').length===2", "the copy");
    await js("[...document.querySelectorAll('#ss-atelier #list tbody tr')].filter(r=>r.innerText.indexOf('(copie)')>=0)[0].querySelector('[data-kill]').click()");
    await click('#dlg [value="1"]'); await until("document.querySelectorAll('#ss-atelier #list tbody tr').length===1", "the copy to go");
    await click("#list a.link"); await until("document.querySelector('#ss-atelier table.r tbody tr')", "the report opened from the list");
    await sleep(900); await click("#btn-open"); await sleep(200);
    await click('[data-killr]'); await sleep(200); await shot("05-dialog", false);
    await click('#dlg [value="0"]');
    const slug = await js("new URLSearchParams(location.search).get('rapport')");
    await js(`window.SSA.api('reports/${slug}',{method:'DELETE'}).then(function(){return 1})`);
    // Paging, and a long detailed table.
    await click('[data-do="new"]'); await sleep(200);
    for (const c of ["date", "region", "rat", "active_users"]) await click(`[data-tick="${c}"]`);
    await settled(); await shot("06-long", false);
    await say("pager", "document.getElementById('foot').textContent");
    // What the printer gets: every row, not the page on screen.
    await js("window.__n=0;window.print=function(){window.__n=document.querySelectorAll('#ss-atelier table.r tbody tr').length};1");
    await click('[data-export="print"]'); await say("rows printed", "window.__n");
    await send("Emulation.setDeviceMetricsOverride", { width: 1100, height: 720, deviceScaleFactor: 1, mobile: false });
    await click('[data-col="0"]'); await sleep(300); await shot("07-narrow", false);
    await send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });
    await js("document.querySelector('#ss-atelier').querySelectorAll('[data-tick]:checked').forEach(function(x){x.click()});1");
  }

  if (STEPS === "client") {                 // the same screen for someone who may not publish
    await click('[data-do="all"]'); await settled();
    await click("#btn-more"); await sleep(200); await shot("11-client", false);
    await say("client menu", "[...document.querySelectorAll('#ss-atelier .menu.open .it')].map(x=>x.textContent)");
    await say("sql in the answer", "window.SSA.api('run',{body:{view:document.getElementById('view').value,columns:[{name:'region'}]}}).then(function(j){return [j.rows.length,j.sql,j.params]})");
    await say("console api", "fetch('/sharpsight/atelier/api/published').then(function(r){return r.status})");
    await click('#ss-atelier [data-tick]:checked'.replace("#ss-atelier ", "")); await sleep(300);
    await js("[...document.querySelectorAll('#ss-atelier [data-tick]:checked')].length");
    await go(BASE + "/sharpsight/atelier/config/"); await sleep(1500); await shot("12-client-console", false);
  } else {
  await go(BASE + "/sharpsight/atelier/config/");
  await until("document.querySelector('#ss-atelier table.l')", "the published views");
  await sleep(1200);
  await shot("08-console", false);
  if (STEPS === "built") {
    // A view backed by a RELATION, not one written as a SELECT: only the first kind has the schema and
    // relation selects this step is here to photograph, and « Synthèse par région » also matches « région ».
    await js("[...document.querySelectorAll('#ss-atelier table.l tbody tr')].filter(r=>/rapports\\./.test(r.innerText))[0].querySelector('[data-edit]').click()");
    await until("document.querySelector('#ss-atelier #m-label')", "the editor");
    await until("document.querySelector('#ss-atelier #s-rel') && document.querySelector('#ss-atelier #s-rel').value", "the source selects");
    await sleep(300); await shot("09-editor", false);
    await click("[data-back]"); await until("document.querySelector('#ss-atelier [data-toggle]')", "the list");
    // A withdrawn view's button says « Republier » and asks nothing, so aim at a published row.
    await js("[...document.querySelectorAll('#ss-atelier [data-toggle]')].filter(b=>b.textContent.trim()==='Retirer')[0].click()");
    await until("document.querySelector('#ss-atelier #dlg')", "the withdrawal dialog");
    await sleep(200); await shot("10-withdraw", false);
    await click('#dlg [value="0"]');
  }
  }

  if (dialogs.length) console.log("  dialogs answered:", dialogs.join(" | "));
} finally {
  clearTimeout(giveUp);
  try { ws.close(); } catch {}
  chrome.kill();                       // only the browser this run started; nobody else's
}
