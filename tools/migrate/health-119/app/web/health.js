// SharpSight ▸ Santé de la plateforme. One request (/sharpsight/sante/api/state) feeds the whole page; the only
// write is « Rafraîchir », which queues a dashboard for the refresher (POST /devkit/refresh/<id>, Admins only).
const root = document.getElementById('ssh');
const CSRF = root.dataset.csrf;
const TZ = 'Africa/Casablanca';
const nf = new Intl.NumberFormat('fr-FR');
const nf1 = new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 1 });
const C = { blue: '#257de0', orange: '#f47230', aqua: '#00b894', yellow: '#f2a600', magenta: '#ee7fac',
  green: '#008a17', violet: '#6a4ce2', red: '#ec4647', crit: '#dc3c3d', grid: '#e7e7e7', axis: '#c2c2c2', ink2: '#5d6470' };
const SVGNS = 'http://www.w3.org/2000/svg';

let DATA = null;
const TAB_WORDS = { platform: 'plateforme', dash: 'tableaux-de-bord', slow: 'requetes-lentes', conn: 'connexions', users: 'utilisateurs', errors: 'erreurs', server: 'serveur' };
const fromHash = Object.keys(TAB_WORDS).find((k) => location.hash === '#' + TAB_WORDS[k]);
const ui = { tab: fromHash || 'dash', dashFilter: 'all', search: '', open: new Set(), sort: {} };

// ── small helpers ──
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  return el;
}
function s(tag, attrs, ...kids) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) el.setAttribute(k, v);
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}
const num = (v) => (v == null ? '—' : nf.format(Math.round(v)));
const dec = (v) => (v == null ? '—' : nf1.format(v));
const gib = (b) => (b == null ? '—' : nf1.format(b / 1073741824) + ' Go');
const plural = (n, one, many) => `${nf.format(n)} ${n > 1 ? many : one}`;
// times the server already converted to Moroccan time come without a zone: read them as they are
function localStamp(v, withYear) {
  if (!v) return '—';
  const m = String(v).match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
  if (!m) return String(v);
  return `${m[3]}/${m[2]}${withYear ? '/' + m[1] : ''}${m[4] ? ' ' + m[4] + ':' + m[5] : ''}`;
}
// Moroccan time from an instant, with the offset the server sends (the browser's zone data may disagree)
function fmtZ(ms, opts) { return new Date(ms + ((DATA && DATA.tz_offset_min) || 60) * 60000).toLocaleString('fr-FR', { timeZone: 'UTC', ...opts }); }
const DM_HM = { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' };
function zonedStamp(v) {
  if (!v) return '—';
  return fmtZ(new Date(v).getTime(), DM_HM);
}
function ago(v) {
  if (!v) return '';
  const min = Math.round((Date.now() - new Date(v).getTime()) / 60000);
  if (min < 1) return "à l'instant";
  if (min < 60) return `il y a ${min} min`;
  const hrs = Math.round(min / 60);
  return hrs < 48 ? `il y a ${hrs} h` : `il y a ${Math.round(hrs / 24)} j`;
}
function status(kind, label) { return h('span', { class: 'st ' + kind }, h('i'), label); }
function stateOf(text) {
  const t = text || '';
  const kind = t.startsWith('🔴') ? 'crit' : t.startsWith('🟠') ? 'warn' : t.startsWith('🟡') ? 'warn' : t.startsWith('🟢') ? 'good' : 'none';
  return { kind, label: t.replace(/^\S+\s*/, '') || '—' };
}
const dashHref = (id, slug) => `/superset/dashboard/${slug || id}/`;
const chartHref = (id) => `/explore/?slice_id=${id}`;

// ── tooltip ──
const tip = h('div', { class: 'tip', role: 'tooltip' });
function showTip(evt, lines) {
  tip.replaceChildren(...lines.map((l) => h('div', {}, l)));
  tip.style.display = 'block';
  const r = tip.getBoundingClientRect();
  let x = evt.clientX + 14, y = evt.clientY + 14;
  if (x + r.width > innerWidth - 8) x = evt.clientX - r.width - 14;
  if (y + r.height > innerHeight - 8) y = evt.clientY - r.height - 14;
  tip.style.left = x + 'px'; tip.style.top = y + 'px';
}
function hideTip() { tip.style.display = 'none'; }
function sw(color) { return h('span', { class: 'sw', style: `background:${color}` }); }

// ── charts ──
function sparkline(values, color, w = 120, hgt = 24) {
  const svg = s('svg', { viewBox: `0 0 ${w} ${hgt}`, preserveAspectRatio: 'none', class: 'spark', 'aria-hidden': 'true' });
  const v = values.map((x) => (x == null ? null : +x));
  const known = v.filter((x) => x != null);
  if (known.length < 2) return svg;
  const max = Math.max(...known, 1e-9), min = Math.min(0, ...known);
  const X = (i) => (i / (v.length - 1)) * (w - 4) + 2;
  const Y = (x) => hgt - 3 - ((x - min) / (max - min || 1)) * (hgt - 6);
  let d = '', first = true;
  v.forEach((x, i) => { if (x == null) { first = true; return; } d += `${first ? 'M' : 'L'}${X(i).toFixed(1)},${Y(x).toFixed(1)}`; first = false; });
  svg.append(s('path', { d, fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke' }));
  const li = v.length - 1 - [...v].reverse().findIndex((x) => x != null);
  svg.append(s('circle', { cx: X(li), cy: Y(v[li]), r: 2.5, fill: color }));
  return svg;
}

// 48 lanes sharing one hour axis
function lanes(hours) {
  const box = h('div', { class: 'lanes' });
  const W = 1000, H = 44, n = hours.length, bw = W / n;
  const defs = [
    { key: 'opens', name: 'Ouvertures', sub: 'tableaux de bord', color: C.blue, fmt: num },
    { key: 'q_people', name: 'Requêtes des lecteurs', sub: 'graphiques affichés', color: C.orange, fmt: num },
    { key: 'refresh_min', name: 'Rafraîchissement', sub: 'temps de requête', color: C.aqua, fmt: (v) => (v >= 120 ? dec(v / 60) + ' h' : dec(v) + ' min') },
    { key: 't300', name: 'Plus de 5 min', sub: 'requêtes coupées', color: C.crit, fmt: num },
  ];
  const nightX = hours.map((r, i) => (String(r.hour).slice(11, 13) === '00' ? i : -1)).filter((i) => i >= 0);
  for (const d of defs) {
    const vals = hours.map((r) => +r[d.key] || 0);
    const max = Math.max(...vals, 1);
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none' });
    svg.append(s('line', { x1: 0, x2: W, y1: H, y2: H, stroke: C.axis, 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke' }));
    nightX.forEach((i) => svg.append(s('line', { x1: i * bw + bw / 2, x2: i * bw + bw / 2, y1: 0, y2: H, stroke: C.grid, 'stroke-dasharray': '3 3', 'vector-effect': 'non-scaling-stroke' })));
    vals.forEach((v, i) => {
      if (!v) return;
      const bh = Math.max(2, (v / max) * (H - 4));
      svg.append(s('rect', { x: i * bw + 1, y: H - bh, width: Math.max(1, bw - 2), height: bh, rx: 1.5, fill: d.color }));
    });
    const total = vals.reduce((a, b) => a + b, 0);
    box.append(h('div', { class: 'lane' },
      h('div', { class: 'name' }, h('b', {}, d.name), d.sub), svg, h('div', { class: 'tot' }, d.fmt(total))));
  }
  // the hour axis: a label every 6 hours, the day at midnight
  const ax = h('div', { class: 'ticks' });
  hours.forEach((r, i) => {
    const hh = String(r.hour).slice(11, 13);
    if (+hh % 6) return;
    ax.append(h('span', { style: `left:${((i + 0.5) / n) * 100}%` }, hh === '00' ? localStamp(r.hour).slice(0, 5) : hh + ' h'));
  });
  box.append(h('div', { class: 'axis' }, h('div'), ax, h('div')));
  // hover: one hour, every lane
  const line = h('div', { class: 'hoverline' });
  box.append(line);
  box.addEventListener('mousemove', (e) => {
    const svg = box.querySelector('.lane svg');
    const r = svg.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right) { hideTip(); line.style.display = 'none'; return; }
    const i = Math.min(n - 1, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * n)));
    const row = hours[i];
    line.style.display = 'block';
    line.style.left = (r.left - box.getBoundingClientRect().left + (i + 0.5) * (r.width / n)) + 'px';
    const hh = String(row.hour).slice(11, 13);
    showTip(e, [h('b', {}, `${localStamp(row.hour).slice(0, 5)} · ${hh} h – ${String((+hh + 1) % 24).padStart(2, '0')} h`),
      ...defs.map((d) => h('span', {}, sw(d.color), `${d.name} : ${d.fmt(+row[d.key] || 0)}`))]);
  });
  box.addEventListener('mouseleave', () => { hideTip(); line.style.display = 'none'; });
  return box;
}

// a time series with a crosshair; `series` = [{key, label, color}], optional reference line
function lineChart(rows, series, opts = {}) {
  const W = 560, H = 150, L = 34, B = 18, T = 6;
  const box = h('div', { class: 'plot' });
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none' });
  box.append(svg);
  if (rows.length < 2) {
    box.append(h('div', { class: 'empty' }, "L'historique se remplit à chaque relevé (toutes les 10 minutes)."));
    return box;
  }
  const t = rows.map((r) => new Date(r.at).getTime());
  const t0 = t[0], t1 = t[t.length - 1];
  const vals = series.flatMap((sr) => rows.map((r) => +r[sr.key]).filter((x) => !isNaN(x)));
  let yMax = opts.yMax ?? Math.max(...vals, opts.ref || 0, 1e-9) * 1.15;
  if (opts.floor) yMax = Math.max(yMax, opts.floor);
  const X = (ts) => L + ((ts - t0) / (t1 - t0 || 1)) * (W - L - 6);
  const Y = (v) => T + (1 - v / yMax) * (H - T - B);
  [0, 0.5, 1].forEach((f) => {
    const v = yMax * f;
    svg.append(s('line', { x1: L, x2: W - 6, y1: Y(v), y2: Y(v), stroke: f ? C.grid : C.axis, 'vector-effect': 'non-scaling-stroke' }));
    box.append(h('span', { class: 'ylab', style: `top:${(Y(v) / H) * 100}%;right:${(1 - (L - 6) / W) * 100}%` }, nf1.format(v)));
  });
  // a label per day
  const day = 86400000;
  const off = ((DATA && DATA.tz_offset_min) || 60) * 60000;
  for (let d = Math.ceil((t0 + off) / day) * day - off; d <= t1; d += day) {
    box.append(h('span', { class: 'xlab', style: `left:${(X(d) / W) * 100}%` }, fmtZ(d, { day: '2-digit', month: '2-digit' })));
  }
  if (opts.ref) {
    svg.append(s('line', { x1: L, x2: W - 6, y1: Y(opts.ref), y2: Y(opts.ref), stroke: C.ink2, 'stroke-dasharray': '4 4', 'vector-effect': 'non-scaling-stroke' }));
    box.append(h('span', { class: 'reflab', style: `top:${(Y(opts.ref) / H) * 100}%` }, opts.refLabel));
  }
  for (const sr of series) {
    let d = '', pen = false;
    rows.forEach((r, i) => {
      const v = r[sr.key];
      if (v == null) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${X(t[i]).toFixed(1)},${Y(+v).toFixed(1)}`; pen = true;
    });
    svg.append(s('path', { d, fill: 'none', stroke: sr.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke' }));
  }
  const cross = s('line', { y1: T, y2: H - B, stroke: C.ink2, 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke', visibility: 'hidden' });
  svg.append(cross);
  svg.addEventListener('mousemove', (e) => {
    const r = svg.getBoundingClientRect();
    const ts = t0 + ((e.clientX - r.left) / r.width * W - L) / (W - L - 6) * (t1 - t0);
    let i = 0; let best = Infinity;
    t.forEach((x, k) => { const dd = Math.abs(x - ts); if (dd < best) { best = dd; i = k; } });
    cross.setAttribute('x1', X(t[i])); cross.setAttribute('x2', X(t[i])); cross.setAttribute('visibility', 'visible');
    showTip(e, [h('b', {}, zonedStamp(rows[i].at)),
      ...series.map((sr) => h('span', {}, sw(sr.color), `${sr.label} : ${rows[i][sr.key] == null ? '—' : dec(+rows[i][sr.key]) + (opts.unit || '')}`))]);
  });
  svg.addEventListener('mouseleave', () => { hideTip(); cross.setAttribute('visibility', 'hidden'); });
  if (series.length > 1 || opts.legend) box.append(h('div', { class: 'legend' }, series.map((sr) => h('span', { style: `--c:${sr.color}` }, sr.label))));
  return box;
}

// a sortable table; cols = [{key, label, num, render, sort}]
function table(id, rows, cols, opts = {}) {
  const st = ui.sort[id] || opts.sort || null;
  let data = rows.slice();
  if (st) {
    const col = cols.find((c) => c.key === st.key);
    const val = col && (col.sort || ((r) => r[col.key]));
    data.sort((a, b) => {
      const x = val(a), y = val(b);
      if (x == null && y == null) return 0;
      if (x == null) return 1;
      if (y == null) return -1;
      return (x < y ? -1 : x > y ? 1 : 0) * (st.dir === 'asc' ? 1 : -1);
    });
  }
  const head = h('tr', {}, cols.map((c) => h('th', {
    class: c.num ? 'num' : null,
    'aria-sort': st && st.key === c.key ? (st.dir === 'asc' ? 'ascending' : 'descending') : null,
    onclick: () => { const cur = ui.sort[id] || opts.sort; ui.sort[id] = { key: c.key, dir: cur && cur.key === c.key && cur.dir === 'desc' ? 'asc' : 'desc' }; render(); },
  }, c.label)));
  const body = [];
  for (const r of data) {
    const tr = h('tr', { class: opts.detail ? 'row' + (ui.open.has(id + ':' + opts.rowKey(r)) ? ' open' : '') : null },
      cols.map((c) => h('td', { class: [c.num ? 'num' : '', c.cls || ''].join(' ').trim() || null },
        c.render ? c.render(r) : (r[c.key] == null ? '—' : c.num ? num(r[c.key]) : r[c.key]))));
    if (opts.detail) {
      const key = id + ':' + opts.rowKey(r);
      tr.addEventListener('click', (e) => {
        if (e.target.closest('a,button')) return;
        ui.open.has(key) ? ui.open.delete(key) : ui.open.add(key);
        render();
      });
      body.push(tr);
      if (ui.open.has(key)) body.push(h('tr', { class: 'detail' }, h('td', { colspan: cols.length }, opts.detail(r))));
    } else body.push(tr);
  }
  if (!data.length) return h('div', { class: 'empty' }, opts.empty || 'Rien à afficher.');
  return h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, head), h('tbody', {}, body)));
}

// ── the refresh action ──
const running = new Map();   // dashboard id -> text shown beside its button
const progressOf = new Map();   // dashboard id -> 0..1 while the refresher works on it
// the question asked before a re-read: the facts that decide it, in the page's own dialog
function askRefresh(d) {
  return new Promise((resolve) => {
    const oracle = /oracle/i.test(d.connection || '');
    const n = d.refresh_cached ? +d.refresh_cached.split('/').pop().trim() : null;
    const fails = DATA.failing.filter((f) => f.dashboard_id === d.dashboard_id);
    const timeouts = fails.filter((f) => /délai/i.test(f.error_type)).length;
    const st = stateOf(d.refresh_state);
    const fact = (label, value) => h('div', { class: 'dlg-fact' }, h('span', {}, label), h('b', {}, value));
    const dlg = h('dialog', { class: 'dlg', 'aria-labelledby': 'dlg-title' });
    const close = (yes) => { dlg.close(); dlg.remove(); resolve(yes); };
    const go = h('button', { class: 'primary', onclick: () => close(true) }, 'Relire maintenant');
    const no = h('button', { onclick: () => close(false) }, 'Annuler');
    dlg.append(
      h('div', { class: 'dlg-head' },
        h('div', { class: 'dlg-kicker' }, 'Rafraîchir les données'),
        h('h2', { id: 'dlg-title' }, d.dashboard)),
      h('div', { class: 'dlg-facts' },
        fact('Source', d.connection || '—'),
        fact('Requêtes à relire', n == null ? '—' : num(n)),
        fact('Données affichées', d.last_refresh_at ? 'du ' + localStamp(d.last_refresh_at) : '—'),
        fact('Prochain passage prévu', d.next_refresh_at ? localStamp(d.next_refresh_at) : '—'),
        fact('État', status(st.kind, st.label))),
      oracle ? h('div', { class: 'dlg-note warn' },
        h('b', {}, 'Lecture d’Oracle en journée. '),
        `Le passage normal est à 07:00. Relire maintenant envoie ${n == null ? 'ces' : num(n)} requêtes à Oracle hors de ce créneau.`) : null,
      timeouts ? h('div', { class: 'dlg-note crit' },
        h('b', {}, `${num(timeouts)} requête${timeouts > 1 ? 's ont' : ' a'} dépassé 5 minutes au dernier passage. `),
        'Elles échoueront sans doute encore : c’est la requête Oracle elle-même qui dure plus de 5 minutes.') : null,
      h('p', { class: 'dlg-after' }, 'La progression s’affiche dans la ligne du tableau de bord ; la page se met à jour à la fin.'),
      h('div', { class: 'dlg-actions' }, no, go));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(false); });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(false); });   // click on the backdrop
    root.append(dlg);
    dlg.showModal();
    (oracle ? no : go).focus();   // reading Oracle by day: the safe answer is the default one
  });
}

async function refresh(d, btn) {
  if (!(await askRefresh(d))) return;
  btn.disabled = true;
  running.set(d.dashboard_id, 'en file…');
  render();
  try {
    const res = await fetch(`/devkit/refresh/${d.dashboard_id}`, { method: 'POST', credentials: 'same-origin',
      headers: { 'X-CSRFToken': CSRF, Accept: 'application/json' } });
    if (!res.ok) throw new Error(`refusé (${res.status})`);
    const said = await res.json();
    if (!said.charts) { running.set(d.dashboard_id, 'aucune requête enregistrée : ouvrez le tableau de bord une fois'); render(); return; }
    poll(d.dashboard_id);
  } catch (err) {
    running.set(d.dashboard_id, 'échec : ' + err.message);
    render();
  }
}
const polling = new Set();
const clock = (epoch) => fmtZ(epoch * 1000, DM_HM);
function finishedText(p) {
  return `terminé le ${clock(p.finished || Date.now() / 1000)} : ${num(p.done)} relue${p.done > 1 ? 's' : ''}${p.failed ? `, ${num(p.failed)} en échec` : ''}`;
}
async function poll(id) {
  if (polling.has(id) && !poll.inner) return;
  polling.add(id);
  try {
    const res = await fetch(`/devkit/refresh/${id}/status`, { credentials: 'same-origin' });
    const p = await res.json();
    if (p.state === 'done') {
      polling.delete(id);
      running.set(id, finishedText(p));
      render();
      setTimeout(load, 1500);
      return;
    }
    running.set(id, p.state === 'queued' ? 'en file…' : `${p.done || 0} / ${p.total || '?'}${p.failed ? ` (${p.failed} en échec)` : ''}`);
    progressOf.set(id, p.total ? Math.min(1, ((p.done || 0) + (p.failed || 0)) / p.total) : 0);
    render();
  } catch (e) { /* keep polling */ }
  setTimeout(() => { poll.inner = true; poll(id); poll.inner = false; }, 2000);
}

// what the refresher says of every manual re-read, whoever asked and from whichever browser
function followProgress() {
  const now = Date.now() / 1000;
  for (const [id, p] of Object.entries(DATA.progress || {})) {
    const key = +id;
    if (p.state === 'queued' || p.state === 'running') {
      if (!polling.has(key)) {
        running.set(key, p.state === 'queued' ? 'en file…' : `${p.done || 0} / ${p.total || '?'}`);
        progressOf.set(key, p.total ? ((p.done || 0) + (p.failed || 0)) / p.total : 0);
        poll(key);
      }
    } else if (p.state === 'done' && p.total && p.finished && now - p.finished < 86400 && !running.has(key)) {
      running.set(key, finishedText(p));
    }
  }
}

// ── sections ──
function header() {
  const sv = DATA.server_now;
  const machine = sv ? `superset-srv · ${sv.cores} cœurs · ${gib(sv.mem_total)} de mémoire` : 'superset-srv';
  const syncWord = DATA.sync === 'started' ? ' · mise à jour en cours, la page se recharge dans quelques secondes' : '';
  const liveIds = new Set([...running.entries()].filter(([, m]) => !/^terminé|^échec|^aucune/.test(m)).map(([id]) => id));
  const liveWord = liveIds.size ? ` · rafraîchissement en cours sur ${plural(liveIds.size, 'tableau de bord', 'tableaux de bord')}` : '';
  return h('div', { class: 'head' },
    h('div', {}, h('h1', {}, 'Santé de la plateforme'), h('div', { class: 'machine' }, machine)),
    h('div', { class: 'stamp' }, h('span', {}, `Relevé du ${DATA.kpi.synced_at ? localStamp(DATA.kpi.synced_at) : zonedStamp(DATA.at)}${syncWord}${liveWord}`),
      h('button', { onclick: load }, 'Actualiser')));
}

function vitals() {
  const sv = DATA.server_now, hist = DATA.server;
  if (!sv) return h('div', { class: 'vitals' }, h('div', { class: 'vital' }, h('div', { class: 'lbl' }, 'Serveur'), h('div', { class: 'val' }, '—'), h('div', { class: 'note' }, 'Aucun relevé encore')));
  const memPct = 100 * (sv.mem_total - sv.mem_avail) / sv.mem_total;
  const diskPct = 100 * (sv.disk_total - sv.disk_avail) / sv.disk_total;
  const cell = (lbl, val, unit, note, chart) => h('div', { class: 'vital' },
    h('div', { class: 'lbl' }, lbl), h('div', { class: 'val' }, val, unit ? h('small', {}, unit) : null),
    h('div', { class: 'note', title: note }, note), chart);
  const pct = (v) => dec(v) + ' %';
  const go = (b) => gib(b);
  return h('div', { class: 'vitals' },
    cell('Processeur', dec(sv.cpu_pct), '%', `${sv.cores} cœurs`,
      vitalChart(hist, 'cpu_pct', { max: 100, fmt: pct })),
    cell('Mémoire', dec(memPct), '%', `${gib(sv.mem_total - sv.mem_avail)} / ${gib(sv.mem_total)}`,
      vitalChart(hist, 'mem_pct', { max: 100, fmt: pct })),
    cell('Charge', dec(sv.load1), '', `sur ${sv.cores} cœurs`,
      vitalChart(hist, 'load1', { max: sv.cores, fmt: dec })),
    cell('Disque /data', dec(diskPct), '%', `${gib(sv.disk_total - sv.disk_avail)} / ${gib(sv.disk_total)}`,
      vitalChart(hist, 'disk_pct', { max: 100, fmt: pct })),
    cell('Base Superset', gib(sv.pg_size).replace(' Go', ''), 'Go', `${sv.pg_conns} connexions`,
      vitalChart(hist, 'pg_size', { max: Math.max(...hist.map((r) => +r.pg_size || 0)) * 1.25, fmt: go, growth: true })));
}

// one vital over time, on its true scale (0 → 100 %, 0 → all cores): a quiet server reads as a line on the floor,
// and the caption says the peak in words. Hover gives the time and the value.
function vitalChart(rows, key, opt) {
  const W = 200, H = 40;
  const pts = rows.map((r) => ({ t: new Date(r.at).getTime(), v: r[key] == null ? null : +r[key] })).filter((p) => p.v != null && !isNaN(p.v));
  const box = h('div', { class: 'vchart' });
  if (pts.length < 2) { box.append(h('div', { class: 'vcap' }, 'Historique en cours de constitution')); return box; }
  const t0 = pts[0].t, t1 = pts[pts.length - 1].t, max = opt.max || 1;
  const X = (t) => ((t - t0) / (t1 - t0 || 1)) * (W - 4) + 2;
  const Y = (v) => H - 2 - Math.min(1, v / max) * (H - 4);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none' });
  svg.append(s('line', { x1: 0, x2: W, y1: H - 1, y2: H - 1, stroke: C.axis, 'vector-effect': 'non-scaling-stroke' }));
  svg.append(s('line', { x1: 0, x2: W, y1: 1, y2: 1, stroke: C.grid, 'stroke-dasharray': '3 3', 'vector-effect': 'non-scaling-stroke' }));
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${X(p.t).toFixed(1)},${Y(p.v).toFixed(1)}`).join('');
  svg.append(s('path', { d: `${line}L${X(t1).toFixed(1)},${H - 1}L${X(t0).toFixed(1)},${H - 1}Z`, fill: C.blue, opacity: 0.12 }));
  svg.append(s('path', { d: line, fill: 'none', stroke: C.blue, 'stroke-width': 2, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke' }));
  const cross = s('line', { y1: 0, y2: H, stroke: C.ink2, 'vector-effect': 'non-scaling-stroke', visibility: 'hidden' });
  svg.append(cross);
  svg.addEventListener('mousemove', (e) => {
    const r = svg.getBoundingClientRect();
    const t = t0 + ((e.clientX - r.left) / r.width) * (t1 - t0);
    const p = pts.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a));
    cross.setAttribute('x1', X(p.t)); cross.setAttribute('x2', X(p.t)); cross.setAttribute('visibility', 'visible');
    showTip(e, [h('b', {}, zonedStamp(new Date(p.t).toISOString())), opt.fmt(p.v)]);
  });
  svg.addEventListener('mouseleave', () => { hideTip(); cross.setAttribute('visibility', 'hidden'); });
  const peak = pts.reduce((a, b) => (b.v > a.v ? b : a));
  const hhmm = (t) => fmtZ(t, { hour: '2-digit', minute: '2-digit' });
  const since = fmtZ(t0, DM_HM);
  const caption = opt.growth
    ? `${pts[pts.length - 1].v >= pts[0].v ? '+' : '−'}${gib(Math.abs(pts[pts.length - 1].v - pts[0].v))} depuis le ${since}`
    : `pic ${opt.fmt(peak.v)} à ${hhmm(peak.t)} · depuis le ${since}`;
  // the numbers stay out of the tile: the peak is in the hover text, the time and value under the pointer
  box.title = caption;
  box.append(h('div', { class: 'vplot' }, svg));
  return box;
}

function todo() {
  const k = DATA.kpi, items = [];
  (DATA.checks || []).filter((c) => c.state !== 'good').forEach((c) => items.push({ kind: c.state === 'crit' ? 'crit' : 'warn', n: '!',
    what: c.label, sub: c.detail, go: () => { ui.tab = 'platform'; render(); } }));
  const night = DATA.night;
  if (night && night.failed) items.push({ kind: 'serious', n: night.failed, what: 'requêtes Oracle en échec cette nuit',
    sub: `Passe de ${zonedStamp(night.start)} : ${num(night.read)} relues sur ${num(night.requests)}.`, go: () => { ui.tab = 'platform'; render(); } });
  if (DATA.redis && DATA.redis.evicted_7d) items.push({ kind: 'serious', n: DATA.redis.evicted_7d, what: 'entrées chassées du cache Redis en 7 jours',
    sub: 'Le cache est plein : une donnée Oracle chassée est relue en journée.', go: () => { ui.tab = 'platform'; render(); } });
  const err5 = (DATA.errors_5xx || []).reduce((a, r) => a + r.n, 0);
  if (err5) items.push({ kind: 'serious', n: err5, what: 'erreurs serveur (5xx) en 7 jours', sub: 'Vues par le journal des requêtes.', go: () => { ui.tab = 'platform'; render(); } });
  const failingDash = [...new Set(DATA.failing.map((f) => f.dashboard))];
  if (DATA.failing.length) items.push({ kind: 'crit', n: DATA.failing.length,
    what: 'requêtes du rafraîchissement échouent',
    sub: `Sur ${plural(failingDash.length, 'tableau de bord', 'tableaux de bord')} : ${failingDash.slice(0, 3).join(' · ')}${failingDash.length > 3 ? ' et ' + (failingDash.length - 3) + ' autres' : ''}. Leurs graphiques gardent leurs anciennes données.`,
    go: () => { ui.tab = 'dash'; ui.dashFilter = 'failing'; render(); } });
  if (k.dashboards_to_fix) items.push({ kind: 'crit', n: k.dashboards_to_fix, what: 'tableaux de bord ont un graphique en erreur, sans dataset ou une carte vide',
    sub: 'Le détail est dans l’onglet Erreurs.', go: () => { ui.tab = 'errors'; render(); } });
  if (k.timeouts_7d) {
    const byConn = {};
    DATA.slow.forEach((r) => { if (r.n_300s) byConn[r.connection || '?'] = (byConn[r.connection || '?'] || 0) + r.n_300s; });
    const top = Object.entries(byConn).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([c, n]) => `${c} ${num(n)}`).join(', ');
    items.push({ kind: 'serious', n: k.timeouts_7d, what: 'requêtes de plus de 5 minutes cette semaine',
      sub: top ? `Oracle : arrêt à 15 min ; autres sources : 2 h. Sur 30 jours : ${top}.` : 'Oracle : arrêt à 15 min ; autres sources : 2 h.', go: () => { ui.tab = 'slow'; render(); } });
  }
  if (k.oracle_data_age_h > 26) items.push({ kind: 'warn', n: k.oracle_data_age_h + ' h',
    what: 'depuis la dernière lecture de la donnée Oracle la plus ancienne', sub: 'Normal : moins de 24 h. Ce sont les graphiques dont le rafraîchissement échoue.',
    go: () => { ui.tab = 'dash'; ui.dashFilter = 'failing'; render(); } });
  const sv = DATA.server_now;
  if (sv) {
    const memPct = 100 * (sv.mem_total - sv.mem_avail) / sv.mem_total;
    const diskPct = 100 * (sv.disk_total - sv.disk_avail) / sv.disk_total;
    if (memPct > 85) items.push({ kind: 'crit', n: dec(memPct) + ' %', what: 'de la mémoire utilisée', sub: 'Au-delà de 90 %, le système commence à arrêter des processus.', go: () => { ui.tab = 'server'; render(); } });
    if (diskPct > 85) items.push({ kind: 'crit', n: dec(diskPct) + ' %', what: 'du disque /data utilisé', sub: 'Postgres et Redis écrivent sur ce disque.', go: () => { ui.tab = 'server'; render(); } });
    if (sv.load15 > sv.cores) items.push({ kind: 'serious', n: dec(sv.load15), what: 'de charge sur 15 min, plus que les cœurs', sub: `Le serveur a ${sv.cores} cœurs.`, go: () => { ui.tab = 'server'; render(); } });
  }
  const idle = DATA.dashboards.filter((d) => !d.opens_30d).length;
  if (idle) items.push({ kind: 'none', n: idle, what: 'tableaux de bord non ouverts depuis 30 jours',
    sub: 'Candidats au ménage, ou à annoncer aux utilisateurs.', go: () => { ui.tab = 'dash'; ui.dashFilter = 'idle'; render(); } });
  const order = { crit: 0, serious: 1, warn: 2, none: 3 };
  items.sort((a, b) => order[a.kind] - order[b.kind]);
  const list = h('ul', { class: 'todo' }, items.map((it) => h('li', {},
    h('span', { class: 'st ' + it.kind, title: { crit: 'à corriger', serious: 'à surveiller de près', warn: 'à surveiller', none: 'information' }[it.kind] }, h('i')),
    h('span', { class: 'n' }, typeof it.n === 'number' ? num(it.n) : it.n),
    h('span', { class: 'what' }, it.what, ' ', h('button', { class: 'linkish', onclick: it.go }, 'voir'), h('span', {}, it.sub)))));
  return h('section', { class: 'panel' }, h('h2', {}, 'À traiter'),
    h('p', { class: 'sub' }, 'Calculé à partir du relevé, du plus urgent au moins urgent.'),
    items.length ? list : h('p', { class: 'ok-line' }, 'Rien à signaler : pas d’échec de rafraîchissement, pas de requête coupée, serveur au calme.'));
}

function day48() {
  const hrs = DATA.hours;
  return h('section', { class: 'panel' }, h('h2', {}, '48 dernières heures'),
    h('p', { class: 'sub' }, 'Heure par heure, heure du Maroc. Pointillés : minuit (le rafraîchissement Oracle part à 07:00).'),
    lanes(hrs));
}

function dashTab() {
  const ds = DATA.dashboards;
  const failingBy = {};
  DATA.failing.forEach((f) => (failingBy[f.dashboard_id] = failingBy[f.dashboard_id] || []).push(f));
  const filters = [
    ['all', 'Tous', ds.length],
    ['failing', 'Rafraîchissement en échec', ds.filter((d) => d.refresh_failing > 0).length],
    ['slow', 'Requêtes de plus de 5 min', ds.filter((d) => d.timeouts_30d > 0).length],
    ['oracle', 'Oracle', ds.filter((d) => /oracle/i.test(d.connection)).length],
    ['idle', 'Non ouverts depuis 30 j', ds.filter((d) => !d.opens_30d).length],
  ];
  const q = ui.search.trim().toLowerCase();
  const rows = ds.filter((d) => ({ all: true, failing: d.refresh_failing > 0, slow: d.timeouts_30d > 0,
    oracle: /oracle/i.test(d.connection), idle: !d.opens_30d })[ui.dashFilter])
    .filter((d) => !q || (d.dashboard + ' ' + (d.connection || '') + ' ' + (d.owners || '')).toLowerCase().includes(q));
  const tools = h('div', { class: 'tools' },
    h('input', { type: 'search', placeholder: 'Chercher un tableau de bord, une connexion, un propriétaire', value: ui.search,
      oninput: (e) => { ui.search = e.target.value; render(); requestAnimationFrame(() => { const i = root.querySelector('.tools input'); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }); } }),
    filters.map(([key, label, n]) => h('button', { class: 'chip', 'aria-pressed': String(ui.dashFilter === key), onclick: () => { ui.dashFilter = key; render(); } }, `${label} · ${nf.format(n)}`)));
  const cols = [
    { key: 'dashboard', label: 'Tableau de bord', sort: (r) => r.dashboard.toLowerCase(),
      render: (r) => h('div', {}, h('a', { href: dashHref(r.dashboard_id, r.slug) }, r.dashboard),
        h('div', { class: 'muted' }, [r.connection || 'sans source', r.published === 'Brouillon' ? 'brouillon' : null].filter(Boolean).join(' · '))) },
    { key: 'refresh_state', label: 'Données', sort: (r) => r.last_refresh_at || '',
      render: (r) => { const st = stateOf(r.refresh_state); return h('div', {}, status(st.kind, st.label), h('div', { class: 'muted' }, r.last_refresh_at ? 'du ' + localStamp(r.last_refresh_at) : r.schedule || '')); } },
    { key: 'opens_30d', label: 'Ouvertures 30 j', num: true,
      render: (r) => h('div', { style: 'display:flex;gap:10px;align-items:center;justify-content:flex-end' }, sparkline(r.opens_by_day, C.blue),
        h('div', {}, h('b', {}, num(r.opens_30d)), r.platform_opens_30d ? h('div', { class: 'muted' }, `${num(r.platform_opens_30d)} via SharpSight`) : null)) },
    { key: 'p95_s', label: 'Attente (95 %)', num: true, render: (r) => (r.p95_s == null ? '—' : dec(r.p95_s) + ' s') },
    { key: 'timeouts_30d', label: '> 5 min (30 j)', num: true, render: (r) => (r.timeouts_30d ? h('b', { style: 'color:var(--crit-ink)' }, num(r.timeouts_30d)) : '0') },
    { key: 'refresh_failing', label: 'Échecs', num: true, render: (r) => (r.refresh_failing ? h('b', { style: 'color:var(--crit-ink)' }, num(r.refresh_failing)) : '0') },
    { key: 'act', label: '', sort: () => 0,
      render: (r) => {
        const msg = running.get(r.dashboard_id);
        const busy = msg && !/^terminé|^échec|^aucune/.test(msg);
        return h('div', { style: 'white-space:nowrap;text-align:right' },
          r.refresh_cached ? h('button', { disabled: busy, onclick: (e) => refresh(r, e.target), title: 'Relire les données depuis la source maintenant' }, 'Rafraîchir') : h('span', { class: 'muted' }, 'jamais ouvert'),
          busy ? h('div', { class: 'bar', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': Math.round(100 * (progressOf.get(r.dashboard_id) || 0)) },
            h('i', { style: `width:${Math.max(4, 100 * (progressOf.get(r.dashboard_id) || 0))}%` })) : null,
          msg ? h('div', { class: 'progress' + (/^échec|^aucune/.test(msg) ? ' bad' : /^terminé/.test(msg) ? ' done' : '') }, msg) : null);
      } },
  ];
  const detail = (r) => {
    const fails = failingBy[r.dashboard_id] || [];
    const slow = DATA.slow.filter((x) => (x.dashboards || '').split(',').includes(String(r.dashboard_id)));
    return h('div', {},
      h('div', { class: 'facts' },
        h('div', {}, h('span', {}, 'Planification'), r.schedule || '—'),
        h('div', {}, h('span', {}, 'Dernier rafraîchissement'), r.last_refresh_at ? localStamp(r.last_refresh_at) : '—'),
        h('div', {}, h('span', {}, 'Prochain rafraîchissement'), localStamp(r.next_refresh_at)),
        h('div', {}, h('span', {}, 'Requêtes en cache'), r.refresh_cached || '—'),
        h('div', {}, h('span', {}, 'Propriétaires'), r.owners || '—'),
        h('div', {}, h('span', {}, 'Dernière ouverture'), r.last_opened_at ? `${localStamp(r.last_opened_at)} par ${r.last_opened_by || '?'}` : '—'),
        h('div', {}, h('span', {}, 'Utilisateurs Superset (30 j)'), num(r.users_30d)),
        h('div', {}, h('span', {}, 'Servi depuis le cache'), r.cache_pct == null ? '—' : num(r.cache_pct) + ' %'),
        h('div', {}, h('span', {}, 'Attente moyenne / plus longue'), `${r.avg_s == null ? '—' : dec(r.avg_s) + ' s'} / ${r.max_s == null ? '—' : dec(r.max_s) + ' s'}`),
        h('div', {}, h('span', {}, 'Graphiques'), num(r.charts)),
        h('div', {}, h('span', {}, 'Erreurs vues (7 j)'), num(r.errors_7d)),
        h('div', { style: 'grid-column: span 2' }, h('span', {}, 'Santé'), r.health_summary || stateOf(r.health_state).label || '—')),
      fails.length ? h('div', {}, h('h3', { style: 'font-size:13px;margin:10px 0 6px' }, `Requêtes en échec (${fails.length})`),
        table('fails-' + r.dashboard_id, fails, [
          { key: 'chart_id', label: 'Graphique', render: (f) => (f.chart_id ? h('a', { href: chartHref(f.chart_id) }, '#' + f.chart_id) : '—') },
          { key: 'dataset', label: 'Dataset' },
          { key: 'error_type', label: 'Cause' },
          { key: 'failed_at', label: 'Échec le', render: (f) => localStamp(f.failed_at) },
          { key: 'last_read_at', label: 'Dernière lecture réussie', render: (f) => localStamp(f.last_read_at) },
          { key: 'fails', label: 'Échecs de suite', num: true },
        ], { sort: { key: 'failed_at', dir: 'desc' } })) : null,
      slow.length ? h('div', {}, h('h3', { style: 'font-size:13px;margin:14px 0 6px' }, `Graphiques lents (${slow.length})`),
        table('slow-' + r.dashboard_id, slow, slowCols().filter((c) => c.key !== 'advice'), { sort: { key: 'max_s', dir: 'desc' } })) : null);
  };
  return h('div', {}, tools, table('dash', rows, cols, { sort: { key: 'opens_30d', dir: 'desc' }, detail, rowKey: (r) => r.dashboard_id,
    empty: 'Aucun tableau de bord ne correspond.' }));
}

function slowCols() {
  return [
    { key: 'state_rank', label: 'État', sort: (r) => -r.state_rank, render: (r) => { const st = stateOf(r.state); return status(st.kind === 'warn' ? 'serious' : st.kind, st.label); } },
    { key: 'chart', label: 'Graphique', sort: (r) => (r.chart || '').toLowerCase(), render: (r) => h('div', {}, h('a', { href: chartHref(r.chart_id) }, r.chart), h('div', { class: 'muted' }, [r.connection, r.dataset].filter(Boolean).join(' · '))) },
    { key: 'n', label: 'Requêtes', num: true },
    { key: 'avg_s', label: 'Moyenne', num: true, render: (r) => dec(r.avg_s) + ' s' },
    { key: 'p95_s', label: '95 %', num: true, render: (r) => dec(r.p95_s) + ' s' },
    { key: 'max_s', label: 'Plus longue', num: true, render: (r) => dec(r.max_s) + ' s' },
    { key: 'n_60s', label: '> 1 min', num: true },
    { key: 'n_300s', label: '> 5 min', num: true },
    { key: 'last_slow_day', label: 'Dernière fois', render: (r) => localStamp(r.last_slow_day) },
    { key: 'advice', label: 'Que faire', render: (r) => h('span', { class: 'muted' }, r.advice || '') },
  ];
}
function slowTab() {
  return h('div', {}, h('p', { class: 'sub' }, '30 derniers jours, toutes origines. La plupart de ces requêtes viennent du rafraîchissement de nuit : elles ne font pas attendre les lecteurs, mais celles de plus de 5 min laissent leur graphique sur les données de la veille.'),
    table('slow', DATA.slow, slowCols(), { sort: { key: 'n_300s', dir: 'desc' }, empty: 'Aucun graphique de plus d’une minute sur 30 jours.' }));
}
function connTab() {
  return table('conn', DATA.connections, [
    { key: 'connection', label: 'Connexion', render: (r) => h('div', {}, h('b', {}, r.connection), h('div', { class: 'muted' }, `${r.backend}${r.server ? ' · ' + r.server : ''}`)) },
    { key: 'dashboards', label: 'Tableaux de bord', num: true },
    { key: 'datasets', label: 'Datasets', num: true, render: (r) => h('div', {}, num(r.datasets), r.datasets_unused ? h('div', { class: 'muted' }, `${num(r.datasets_unused)} inutilisés`) : null) },
    { key: 'charts', label: 'Graphiques', num: true, render: (r) => h('div', {}, num(r.charts), r.charts_off_dash ? h('div', { class: 'muted' }, `${num(r.charts_off_dash)} hors tableau de bord`) : null) },
    { key: 'queries_30d', label: 'Requêtes 30 j', num: true },
    { key: 'p95_s', label: 'Attente 95 %', num: true, render: (r) => (r.p95_s == null ? '—' : dec(r.p95_s) + ' s') },
    { key: 'timeouts_30d', label: '> 5 min', num: true },
    { key: 'refresh_failing', label: 'Rafraîchissement', num: true, render: (r) => (r.refresh_requests ? h('div', {}, r.refresh_failing ? h('b', { style: 'color:var(--crit-ink)' }, `${num(r.refresh_failing)} en échec`) : 'OK', h('div', { class: 'muted' }, `sur ${num(r.refresh_requests)}`)) : '—') },
    { key: 'last_refresh_at', label: 'Dernière lecture', render: (r) => localStamp(r.last_refresh_at) },
    { key: 'errors_30d', label: 'Erreurs vues 30 j', num: true },
  ], { sort: { key: 'charts', dir: 'desc' } });
}
function usersTab() {
  const ch = DATA.channels_30d.map((c) => `${c.channel} : ${num(c.n)}`).join(' · ');
  return h('div', {}, h('p', { class: 'sub' }, `Ouvertures sur 30 jours par origine : ${ch || '—'}. La plateforme SharpSight ouvre les pages avec ses comptes de lecture : ses utilisateurs n’apparaissent pas un par un.`),
    table('users', DATA.users, [
      { key: 'user_name', label: 'Compte', render: (r) => h('div', {}, h('b', {}, r.user_name), h('div', { class: 'muted' }, r.full_name || '')) },
      { key: 'channel', label: 'Origine' },
      { key: 'roles', label: 'Rôles', render: (r) => h('span', { class: 'muted' }, r.roles || '—') },
      { key: 'opens_30d', label: 'Ouvertures 30 j', num: true },
      { key: 'dashboards_30d', label: 'Tableaux de bord', num: true },
      { key: 'last_opened_at', label: 'Dernière ouverture', render: (r) => localStamp(r.last_opened_at) },
      { key: 'last_login', label: 'Dernière connexion', render: (r) => localStamp(r.last_login) },
      { key: 'errors_30d', label: 'Erreurs vues', num: true },
      { key: 'active', label: 'Compte', render: (r) => (r.active === 'Actif' ? 'actif' : h('span', { class: 'muted' }, 'désactivé')) },
    ], { sort: { key: 'opens_30d', dir: 'desc' } }));
}
function errorsTab() {
  return table('errors', DATA.errors, [
    { key: 'state_rank', label: 'État', sort: (r) => -r.state_rank, render: (r) => { const st = stateOf(r.state); return status(st.kind, st.label); } },
    { key: 'chart', label: 'Graphique', render: (r) => h('div', {}, h('a', { href: chartHref(r.chart_id) }, r.chart), h('div', { class: 'muted' }, [r.connection, r.dataset].filter(Boolean).join(' · '))) },
    { key: 'dashboards', label: 'Tableaux de bord', render: (r) => h('span', { class: 'muted' }, r.dashboards || 'aucun') },
    { key: 'error_type', label: 'Cause' },
    { key: 'last_error', label: 'Dernière erreur', cls: 'err', render: (r) => (r.last_error || '').slice(0, 220) },
    { key: 'last_error_at', label: 'Le', render: (r) => localStamp(r.last_error_at) },
    { key: 'advice', label: 'Que faire', render: (r) => h('span', { class: 'muted' }, r.advice || '') },
  ], { sort: { key: 'last_error_at', dir: 'desc' }, empty: 'Aucun graphique en erreur.' });
}
function serverTab() {
  const rows = DATA.server, sv = DATA.server_now;
  const cores = sv ? sv.cores : null;
  const m = (title, now, chart) => h('div', { class: 'multiple' }, h('h3', {}, title), h('div', { class: 'now' }, now), chart);
  return h('div', {},
    h('p', { class: 'sub' }, `Sept derniers jours, un relevé toutes les 10 minutes (${num(rows.length)} relevés). Le serveur est mesuré depuis le conteneur Superset, qui voit toute la machine.`),
    h('div', { class: 'multiples' },
      m('Processeur', sv ? `maintenant ${dec(sv.cpu_pct)} %` : '', lineChart(rows, [{ key: 'cpu_pct', label: 'Processeur', color: C.blue }], { unit: ' %', floor: 10 })),
      m('Mémoire et disque', sv ? `mémoire ${gib(sv.mem_total - sv.mem_avail)} sur ${gib(sv.mem_total)} · disque ${gib(sv.disk_total - sv.disk_avail)} sur ${gib(sv.disk_total)}` : '',
        lineChart(rows, [{ key: 'mem_pct', label: 'Mémoire', color: C.blue }, { key: 'disk_pct', label: 'Disque /data', color: C.orange }], { unit: ' %', yMax: 100 })),
      m('Charge', sv ? `1 min ${dec(sv.load1)} · 15 min ${dec(sv.load15)} · ${cores} cœurs` : '',
        lineChart(rows, [{ key: 'load1', label: '1 min', color: C.blue }, { key: 'load15', label: '15 min', color: C.orange }], { ref: cores, refLabel: `${cores} cœurs = pleine charge`, floor: 4 })),
      m('Attente des ressources (PSI)', 'part du temps où des tâches attendent, moyenne sur 1 min',
        lineChart(rows, [{ key: 'psi_cpu', label: 'Processeur', color: C.blue }, { key: 'psi_mem', label: 'Mémoire', color: C.orange }, { key: 'psi_io', label: 'Disque', color: C.aqua }], { unit: ' %', floor: 5 }))),
    sv ? h('div', { class: 'facts', style: 'margin-top:16px' },
      h('div', {}, h('span', {}, 'Conteneur Superset'), `${gib(sv.superset_mem)}${sv.superset_mem_max ? ' sur ' + gib(sv.superset_mem_max) : ''}`),
      h('div', {}, h('span', {}, 'Cache Redis'), gib(sv.redis_mem)),
      h('div', {}, h('span', {}, 'Base Superset (Postgres)'), `${gib(sv.pg_size)} · ${sv.pg_conns} connexions`),
      h('div', {}, h('span', {}, 'Table du journal (logs)'), gib(sv.logs_size))) : null);
}

// ── Plateforme: the rules, services, sources, cache, night pass, growth and server errors (platform_checks.py) ──
function platformTab() {
  if (DATA.checks_error) return h('div', { class: 'empty' }, 'Les contrôles n’ont pas pu être lus : voir les journaux de Superset (sharpsight_health).');
  const st = (s) => (s === 'good' ? 'good' : s === 'crit' ? 'crit' : s === 'serious' ? 'serious' : 'warn');
  const word = { good: 'conforme', warn: 'à surveiller', serious: 'à vérifier', crit: 'à corriger' };
  const block = (title, sub, ...kids) => h('div', { class: 'block' }, h('h3', {}, title), sub ? h('p', { class: 'sub' }, sub) : null, ...kids);
  const ca = DATA.checks_at && DATA.checks_at[0];
  const checks = block('Contrôles', `Les règles de la plateforme, vérifiées à chaque ouverture de la page.${ca ? ` Sources, cache et versions relevés le ${zonedStamp(ca.at)}.` : ''}`,
    h('ul', { class: 'checks' }, (DATA.checks || []).map((c) => h('li', {},
      status(st(c.state), word[st(c.state)]),
      h('div', {}, h('b', {}, c.label), h('div', { class: 'muted' }, c.detail),
        c.fix ? h('div', { class: 'fix' }, 'À faire : ', c.fix) : null,
        c.link ? h('a', { href: c.link }, 'ouvrir') : null)))));
  const services = block('Services', 'Chaque service du serveur, interrogé depuis Superset.',
    h('div', { class: 'svc' }, (DATA.services || []).map((s) => h('div', { class: 'svc-item' }, status(s.ok ? 'good' : 'crit', s.ok ? 'en marche' : 'en panne'),
      h('b', {}, s.name), h('span', { class: 'muted' }, s.detail)))));
  const sources = block('Sources de données', 'Une connexion réseau à l’hôte et au port de chaque base, toutes les 10 minutes. Aucune requête SQL : le contrôle n’ouvre aucune session Oracle.',
    table('sources', DATA.sources || [], [
      { key: 'ok', label: 'État', sort: (r) => (r.ok ? 1 : 0), render: (r) => (r.ok ? status('good', 'joignable') : status('crit', 'injoignable')) },
      { key: 'name', label: 'Connexion', render: (r) => h('div', {}, h('b', {}, r.name), h('div', { class: 'muted' }, `#${r.db_id} · ${r.backend} · ${num(r.datasets)} datasets`)) },
      { key: 'host', label: 'Hôte', render: (r) => h('span', { class: 'mono' }, `${r.host}:${r.port}`) },
      { key: 'ms', label: 'Réponse', num: true, render: (r) => (r.ok ? r.ms + ' ms' : h('span', { class: 'muted', title: r.error || '' }, (r.error || '').slice(0, 60))) },
      { key: 'up_24h', label: 'Disponible 24 h', num: true, render: (r) => (r.up_24h == null ? '—' : dec(r.up_24h) + ' %') },
      { key: 'at', label: 'Contrôlé', render: (r) => ago(r.at) },
    ], { sort: { key: 'ok', dir: 'asc' }, empty: 'Premier contrôle dans les 10 minutes qui suivent le démarrage.' }));
  const r = DATA.redis || {}, rn = r.now || {};
  const memPct = rn.max ? 100 * rn.used / rn.max : null;
  const redis = block('Cache Redis', 'Les résultats des requêtes, gardés jusqu’au prochain passage. Quand il est plein, Redis chasse les plus anciens.',
    h('div', { class: 'facts' },
      h('div', {}, h('span', {}, 'Mémoire'), rn.used == null ? '—' : `${gib(rn.used)}${rn.max ? ' sur ' + gib(rn.max) + ` (${dec(memPct)} %)` : ''}`),
      h('div', {}, h('span', {}, 'Chassées en 7 j'), r.evicted_7d == null ? '—' : r.evicted_7d ? h('b', { style: 'color:var(--crit-ink)' }, num(r.evicted_7d)) : '0'),
      h('div', {}, h('span', {}, 'Trouvées dans le cache (7 j)'), r.hit_pct_7d == null ? '—' : dec(r.hit_pct_7d) + ' %'),
      h('div', {}, h('span', {}, 'Règle quand c’est plein'), rn.policy || '—')),
    r.samples && r.samples.length > 1 ? lineChart(r.samples.map((x) => ({ at: x.at, used_pct: x.maxmemory ? 100 * x.used / x.maxmemory : null })),
      [{ key: 'used_pct', label: 'Mémoire utilisée', color: C.blue }], { unit: ' %', yMax: 100 }) : null);
  const n = DATA.night || {};
  const night = block('Passe du matin (Oracle, 07:00)', n.start ? `Depuis le ${zonedStamp(n.start)}.` : null,
    h('div', { class: 'facts' },
      h('div', {}, h('span', {}, 'Relues'), `${num(n.read)} sur ${num(n.requests)}`),
      h('div', {}, h('span', {}, 'En échec'), n.failed ? h('b', { style: 'color:var(--crit-ink)' }, num(n.failed)) : '0'),
      h('div', {}, h('span', {}, 'Pas encore passées'), num(n.not_yet)),
      h('div', {}, h('span', {}, 'Première → dernière lecture'), n.first_read && n.last_read ? `${zonedStamp(n.first_read)} → ${zonedStamp(n.last_read)}` : '—')));
  const g = DATA.growth || {};
  const growth = block('Croissance', 'Sur les 30 derniers jours de relevés.',
    h('div', { class: 'facts' },
      h('div', {}, h('span', {}, 'Base Superset'), g.pg_per_day == null ? '—' : `${gib(g.pg1)} · +${gib(g.pg_per_day)} / jour`),
      h('div', {}, h('span', {}, 'Table du journal Superset (logs)'), g.logs_per_day == null ? gib(g.logs1) : `${gib(g.logs1)} · +${gib(g.logs_per_day)} / jour`),
      h('div', {}, h('span', {}, 'Lignes de logs'), `${num(g.logs_rows)} depuis le ${localStamp(g.logs_oldest, true)}`),
      h('div', {}, h('span', {}, 'Disque /data plein dans'), g.days_to_full == null ? 'pas de croissance mesurée' : `${num(g.days_to_full)} jours`)),
    h('p', { class: 'muted' }, 'Superset ne supprime jamais ses anciennes lignes de logs : la table grossit sans fin. Les vues de cette page n’utilisent que 30 jours.'));
  const e5 = DATA.errors_5xx || [];
  const errors = block('Erreurs serveur (5xx)', '7 derniers jours, vues par le journal des requêtes, regroupées par adresse (les numéros remplacés par …).',
    table('e5xx', e5, [
      { key: 'path', label: 'Adresse', render: (x) => h('span', { class: 'mono' }, x.path) },
      { key: 'n', label: 'Fois', num: true },
      { key: 'users', label: 'Comptes', num: true },
      { key: 'status', label: 'Code', num: true },
      { key: 'last_at', label: 'Dernière', render: (x) => h('div', {}, zonedStamp(x.last_at), h('div', { class: 'muted' }, ago(x.last_at))) },
    ], { sort: { key: 'n', dir: 'desc' }, empty: 'Aucune erreur serveur sur 7 jours.' }));
  return h('div', { class: 'platform' }, checks, h('div', { class: 'two' }, services, night), sources, h('div', { class: 'two' }, redis, growth), errors);
}

function tabs() {
  const k = DATA.kpi;
  const bad = (DATA.checks || []).filter((c) => c.state !== 'good').length;
  const defs = [
    ['platform', 'Plateforme', bad || null, platformTab],
    ['dash', 'Tableaux de bord', DATA.dashboards.length, dashTab],
    ['slow', 'Requêtes lentes', DATA.slow.length, slowTab],
    ['conn', 'Connexions', DATA.connections.length, connTab],
    ['users', 'Utilisateurs', k.users_active, usersTab],
    ['errors', 'Erreurs', DATA.errors.length, errorsTab],
    ['server', 'Serveur', null, serverTab],
  ];
  const cur = defs.find((d) => d[0] === ui.tab) || defs[0];
  return h('div', {},
    h('div', { class: 'tabs', role: 'tablist' }, defs.map(([key, label, n]) => h('button', { role: 'tab', 'aria-selected': String(key === cur[0]), onclick: () => { ui.tab = key; render(); } },
      label, n != null ? h('span', { class: 'count' }, nf.format(n)) : null))),
    h('div', { class: 'tabpanel', role: 'tabpanel' }, cur[3]()));
}

function usage() {
  const k = DATA.kpi;
  const diff = k.opens_prev_7d ? Math.round(100 * (k.opens_7d - k.opens_prev_7d) / k.opens_prev_7d) : null;
  const line = (label, value, note) => h('div', { style: 'display:flex;justify-content:space-between;gap:12px;padding:8px 0;border-top:1px solid var(--line)' },
    h('span', {}, label, note ? h('div', { class: 'muted' }, note) : null), h('b', { style: 'font-size:18px' }, value));
  return h('section', { class: 'panel' }, h('h2', {}, 'Cette semaine'),
    h('p', { class: 'sub' }, '7 derniers jours.'),
    line('Ouvertures de tableaux de bord', num(k.opens_7d), diff == null ? null : `${diff >= 0 ? '+' : ''}${diff} % par rapport à la semaine d’avant (${num(k.opens_prev_7d)})`),
    line('dont depuis la plateforme SharpSight', num(k.platform_opens_7d)),
    line('Utilisateurs Superset actifs', num(k.users_7d), `${num(k.dashboards_opened_7d)} tableaux de bord différents ouverts`),
    line('Attente moyenne d’un graphique', dec(k.avg_wait_s_7d) + ' s', `${num(k.cache_pct_7d)} % servis depuis le cache`),
    line('Requêtes de plus d’1 min', num(k.slow_7d), `dont ${num(k.timeouts_7d)} de plus de 5 min`));
}

// ═════ SharpSight ▸ Sécurité et connexions (/sharpsight/sante/securite/) ═════
// One request (/sharpsight/sante/api/security) for the alerts, sessions, accounts and addresses; the journal is read
// page by page (/api/security/journal). Writes: close sessions, mark an alert as seen, add or remove a known network.
const VIEW = root.dataset.view || 'health';
const SEC_WORDS = { sessions: 'sessions', users: 'comptes', journal: 'journal', ips: 'adresses', nets: 'reseaux' };
const secFromHash = Object.keys(SEC_WORDS).find((k) => location.hash === '#' + SEC_WORDS[k]);
const sec = { tab: secFromHash || 'sessions', showAcked: false, j: { user: '', kind: '', ip: '', sid: '', q: '' },
  events: null, more: false, loading: false, sessFilter: 'open' };
const KIND = {
  login: ['good', 'Connexion'], login_failed: ['crit', 'Échec de connexion'], logout: ['none', 'Déconnexion'],
  session_closed: ['serious', 'Session fermée'], admin: ['warn', 'Action d’administration'],
  page: ['none', 'Page'], read: ['none', 'Lecture API'], data: ['none', 'Données d’un graphique'],
  sql: ['warn', 'Requête SQL Lab'], export: ['warn', 'Export'], write: ['warn', 'Modification'],
  denied: ['serious', 'Accès refusé'], error: ['crit', 'Erreur serveur'], blocked: ['crit', 'Bloqué'],
};
const SEC_MORE = { changes: 'modifications', posture: 'hygiene' };
Object.assign(SEC_WORDS, SEC_MORE);
if (!secFromHash) { const k = Object.keys(SEC_MORE).find((x) => location.hash === '#' + SEC_MORE[x]); if (k) sec.tab = k; }
async function block(target, label) {
  const hours = await ask({ kicker: 'Bloquer', title: label, yes: 'Bloquer', danger: true,
    note: 'Toute requête de cette adresse ou de ce compte reçoit « Accès bloqué » (au plus 10 secondes après). Le blocage se lève seul à la fin du délai, ou avec « Débloquer ».',
    field: { label: 'Durée en heures (vide = jusqu’à ce qu’on débloque)', value: '24', placeholder: 'heures' } });
  if (hours == null) return;
  const h_ = hours.trim() === '' ? null : Math.max(1, parseInt(hours, 10) || 24);
  try { await secPost('block', { target, hours: h_, reason: 'bloqué à la main' }); flash(`${target.replace(/^\w+:/, '')} bloqué.`); }
  catch (err) { flash('Échec : ' + err.message, true); }
  load();
}
async function unblock(target) {
  try { await secPost('block', { target, remove: true }); flash(`${target.replace(/^\w+:/, '')} débloqué.`); } catch (err) { flash('Échec : ' + err.message, true); }
  load();
}
const blockedSet = () => new Set((DATA.blocks || []).map((b) => b.target));
const FIELD_KIND = { database: 'Connexion', dataset: 'Dataset', dashboard: 'Tableau de bord', chart: 'Graphique', permission: 'Droit d’un rôle', role: 'Rôle d’un compte', account: 'État d’un compte' };
const objHref = (k, id) => ({ database: '/databaseview/list/', dataset: `/tablemodelview/edit/${id}`, dashboard: `/superset/dashboard/${id}/`, chart: chartHref(id) }[k]);
function changesTab() {
  const base = DATA.changes_baseline || {};
  const show = (v) => (v == null ? h('span', { class: 'muted' }, 'vide') : typeof v === 'object' ? JSON.stringify(v) : String(v));
  const diff = (c) => {
    const b = c.before || {}, a = c.after || {};
    const keys = [...new Set([...Object.keys(b), ...Object.keys(a)])].filter((k) => k !== 'lien');
    if (!keys.length) return null;
    return h('table', { class: 'diff' }, h('tbody', {}, keys.map((k) => h('tr', {}, h('th', {}, k),
      h('td', { class: 'was' }, show(b[k])), h('td', { class: 'now' }, show(a[k]))))));
  };
  return h('div', {}, h('p', { class: 'sub' }, `Ce qui a changé dans les droits (rôles, permissions, comptes) et dans les objets (connexions, datasets, tableaux de bord, graphiques), relevé toutes les 10 minutes. Référence : droits depuis le ${zonedStamp(base.rights)}, objets depuis le ${zonedStamp(base.objects)} (${num(base.versions)} versions). « Par » vient de Superset ; « requêtes vues » est ce que le journal a vu juste avant.`),
    (DATA.changes || []).length ? h('ul', { class: 'changes' }, DATA.changes.map((c) => h('li', { id: 'change-' + c.id },
      h('div', { class: 'head' }, status(c.action === 'supprimé' || c.action === 'retiré' ? 'crit' : c.action === 'ajouté' || c.action === 'créé' ? 'warn' : 'serious', c.action),
        h('b', {}, FIELD_KIND[c.object_kind] || c.object_kind, ' · ', objHref(c.object_kind, c.object_id) && c.action !== 'supprimé'
          ? h('a', { href: objHref(c.object_kind, c.object_id) }, c.object_name || '#' + c.object_id) : (c.object_name || '#' + c.object_id)),
        h('span', { class: 'muted' }, `${zonedStamp(c.at)}${c.changed_by ? ' · par ' + c.changed_by : ''}`)),
      c.hint ? h('div', { class: 'muted' }, 'Requêtes vues : ', c.hint) : null,
      diff(c)))) : h('div', { class: 'empty' }, 'Aucune modification depuis la référence.'));
}
function postureTab() {
  const st = (s) => (s === 'good' ? 'good' : s === 'crit' ? 'crit' : s === 'serious' ? 'serious' : 'warn');
  const word = { good: 'bon', warn: 'à améliorer', serious: 'à revoir', crit: 'à corriger' };
  const users = new Map(DATA.users.map((u) => [u.username, u]));
  return h('div', {},
    h('h3', { class: 'sec-h' }, 'Hygiène des comptes'),
    h('ul', { class: 'checks' }, (DATA.hygiene || []).map((x) => h('li', {}, status(st(x.state), word[st(x.state)]),
      h('div', {}, h('b', {}, x.label), h('div', { class: 'muted' }, x.detail),
        x.who && x.who.length ? h('div', { class: 'who' }, x.who.map((w) => { const name = w.replace(/ \(\d+\)$/, ''); return users.has(name)
          ? h('button', { class: 'linkish', onclick: () => openJournal({ user: name }) }, w) : h('span', {}, w); })) : null)))),
    h('p', { class: 'muted' }, 'Pour changer un rôle ou désactiver un compte : ', h('a', { href: '/users/list/' }, 'Paramètres ▸ Lister les utilisateurs'), '.'),
    h('h3', { class: 'sec-h' }, 'Réglages de sécurité'),
    h('ul', { class: 'checks' }, (DATA.posture || []).map((x) => h('li', {}, status(st(x.state), word[st(x.state)]),
      h('div', {}, h('b', {}, x.label, ' : ', h('span', { style: 'font-weight:500' }, x.value)), h('div', { class: 'muted' }, x.why))))));
}
const kindMark = (k) => { const [c, l] = KIND[k] || ['none', k]; return status(c, l); };
const shortSid = (s) => (s ? s.slice(0, 8) : '—');

async function secPost(url, body) {
  const res = await fetch('/sharpsight/sante/api/security/' + url, { method: 'POST', credentials: 'same-origin',
    headers: { 'X-CSRFToken': CSRF, Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const said = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(said.message || `refusé (${res.status})`);
  return said;
}
// the page's own question dialog: title, facts, an optional text field, two buttons
function ask({ kicker, title, facts = [], note, field, yes, danger }) {
  return new Promise((resolve) => {
    const dlg = h('dialog', { class: 'dlg', 'aria-labelledby': 'dlg-title' });
    const input = field ? h('input', { type: 'text', value: field.value || '', placeholder: field.placeholder || '',
      style: 'font:inherit;width:100%;padding:8px 10px;border:1px solid var(--line-2);border-radius:8px' }) : null;
    const close = (ok) => { dlg.close(); dlg.remove(); resolve(ok ? (input ? input.value : true) : null); };
    const go = h('button', { class: 'primary', onclick: () => close(true) }, yes);
    const no = h('button', { onclick: () => close(false) }, 'Annuler');
    dlg.append(h('div', { class: 'dlg-head' }, h('div', { class: 'dlg-kicker' }, kicker), h('h2', { id: 'dlg-title' }, title)),
      facts.length ? h('div', { class: 'dlg-facts' }, facts.map(([l, v]) => h('div', { class: 'dlg-fact' }, h('span', {}, l), h('b', {}, v)))) : null,
      note ? h('div', { class: 'dlg-note ' + (danger ? 'crit' : 'warn') }, note) : null,
      input ? h('div', { style: 'margin:12px 24px 0' }, h('label', { style: 'display:block;font-size:13px;color:var(--ink-2);margin-bottom:4px' }, field.label), input) : null,
      h('div', { class: 'dlg-actions' }, no, go));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(false); });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) close(false); });
    root.append(dlg);
    dlg.showModal();
    (input || no).focus();
  });
}
async function closeSessions({ sid, user, label }) {
  const ok = await ask({ kicker: 'Fermer des sessions', title: label, yes: sid ? 'Fermer la session' : 'Fermer toutes ses sessions', danger: true,
    note: 'Le navigateur concerné est déconnecté à sa prochaine requête (au plus 10 secondes). La personne peut se reconnecter avec son mot de passe : pour l’en empêcher, désactivez le compte dans Paramètres ▸ Lister les utilisateurs.' });
  if (!ok) return;
  try { const r = await secPost('session/close', sid ? { sid } : { user }); flash(`${num(r.closed)} session(s) fermée(s).`); }
  catch (err) { flash('Échec : ' + err.message, true); }
  load();
}
async function addNetwork(cidr, hint) {
  const label = await ask({ kicker: 'Réseau connu', title: `Ajouter ${cidr} aux réseaux connus`, yes: 'Ajouter',
    note: 'Les adresses de ce réseau ne déclencheront plus l’alerte « hors des réseaux connus ». Une nouvelle adresse pour un compte reste signalée.',
    field: { label: 'Nom du réseau (par exemple « Bureau Casablanca, Wi-Fi »)', value: hint || '', placeholder: 'Nom du réseau' } });
  if (label == null) return;
  try { await secPost('network', { cidr, label }); flash(`${cidr} ajouté aux réseaux connus.`); } catch (err) { flash('Échec : ' + err.message, true); }
  load();
}
async function ack(key, undo) {
  try { await secPost('ack', { key, undo: !!undo }); } catch (err) { flash('Échec : ' + err.message, true); }
  load();
}
let flashMsg = null;
function flash(text, bad) { flashMsg = { text, bad, at: Date.now() }; render(); setTimeout(() => { if (flashMsg && Date.now() - flashMsg.at > 5500) { flashMsg = null; render(); } }, 6000); }

function openJournal(filter) {
  sec.j = { user: '', kind: '', ip: '', sid: '', q: '', ...filter };
  sec.tab = 'journal';
  loadJournal(false);
  render();
  requestAnimationFrame(() => document.querySelector('#ssh .tabs')?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
}
async function loadJournal(more) {
  sec.loading = true;
  const p = new URLSearchParams(Object.entries(sec.j).filter(([, v]) => v));
  p.set('limit', '300');
  if (more && sec.events && sec.events.length) p.set('before', sec.events[sec.events.length - 1].id);
  try {
    const res = await fetch('/sharpsight/sante/api/security/journal?' + p, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!res.ok) throw new Error(`le serveur a répondu ${res.status}`);
    const said = await res.json();
    sec.events = more ? sec.events.concat(said.events) : said.events;
    sec.more = said.more;
  } catch (err) { flash('Journal illisible : ' + err.message, true); }
  sec.loading = false;
  render();
}

function secHeader() {
  return h('div', { class: 'head' },
    h('div', {}, h('h1', {}, 'Sécurité et connexions'),
      h('div', { class: 'machine' }, DATA.journal_start
        ? `Journal de chaque requête depuis le ${zonedStamp(DATA.journal_start)} · conservé ${DATA.days} jours · heure du Maroc`
        : 'Le journal démarre : la première requête enregistrée apparaîtra ici.')),
    h('div', { class: 'stamp' }, flashMsg ? h('span', { style: `color:var(${flashMsg.bad ? '--crit-ink' : '--good-ink'})` }, flashMsg.text) : null,
      h('span', {}, `Relevé du ${zonedStamp(DATA.at)}`), h('button', { onclick: load }, 'Actualiser')));
}
function secAlerts() {
  const all = DATA.alerts || [];
  const open = all.filter((a) => !DATA.acked[a.key]);
  const seen = all.filter((a) => DATA.acked[a.key]);
  const shown = sec.showAcked ? all : open;
  const learning = DATA.learn_until && new Date(DATA.learn_until) > new Date();
  const actions = (a) => {
    const b = [];
    if (a.user) b.push(h('button', { class: 'linkish', onclick: () => openJournal({ user: a.user }) }, 'journal du compte'));
    if (a.ip) b.push(h('button', { class: 'linkish', onclick: () => openJournal({ ip: a.ip }) }, 'journal de l’adresse'));
    if (a.change_id) b.push(h('button', { class: 'linkish', onclick: () => { sec.tab = 'changes'; render(); requestAnimationFrame(() => document.getElementById('change-' + a.change_id)?.scrollIntoView({ block: 'center' })); } }, 'voir la modification'));
    if (a.ip && a.type !== 'change' && a.ip !== DATA.my_ip && !blockedSet().has('ip:' + a.ip) && (a.type === 'unknown_net' || a.type === 'failed')) b.push(h('button', { class: 'linkish', onclick: () => block('ip:' + a.ip, `Bloquer l’adresse ${a.ip}`) }, 'bloquer l’adresse'));
    if (a.sid) b.push(h('button', { class: 'linkish', onclick: () => closeSessions({ sid: a.sid, label: `Session ${shortSid(a.sid)} de ${a.user}` }) }, 'fermer la session'));
    if (a.type === 'new_ip' && a.user) b.push(h('button', { class: 'linkish', onclick: () => closeSessions({ user: a.user, label: `Toutes les sessions de ${a.user}` }) }, 'fermer ses sessions'));
    if (a.suggest && (a.type === 'unknown_net' || (a.type === 'new_ip' && !a.network))) b.push(h('button', { class: 'linkish', onclick: () => addNetwork(a.suggest) }, `ajouter ${a.suggest} aux réseaux connus`));
    b.push(DATA.acked[a.key]
      ? h('button', { class: 'linkish', onclick: () => ack(a.key, true) }, `vu par ${DATA.acked[a.key].acked_by} — remettre`)
      : h('button', { class: 'linkish', onclick: () => ack(a.key) }, 'marquer comme vu'));
    return h('span', { class: 'acts' }, b);
  };
  const list = h('ul', { class: 'todo alerts' }, shown.map((a) => h('li', { class: DATA.acked[a.key] ? 'acked' : null },
    h('span', { class: 'st ' + a.kind, title: { crit: 'critique', serious: 'à vérifier', warn: 'à surveiller', none: 'information' }[a.kind] }, h('i')),
    h('span', { class: 'n when' }, zonedStamp(a.at)),
    h('span', { class: 'what' }, a.title, h('span', {}, a.sub), actions(a)))));
  return h('section', { class: 'panel alerts-panel' + (open.some((a) => a.kind === 'crit') ? ' hot' : '') },
    h('div', { style: 'display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap' },
      h('h2', {}, `Alertes${open.length ? ` · ${num(open.length)} à examiner` : ''}`),
      seen.length ? h('button', { class: 'linkish', onclick: () => { sec.showAcked = !sec.showAcked; render(); } },
        sec.showAcked ? 'masquer les alertes vues' : `afficher les ${num(seen.length)} alerte(s) déjà vue(s)`) : null),
    h('p', { class: 'sub' }, '7 derniers jours : connexion depuis une adresse nouvelle pour le compte, adresse hors des réseaux connus, échecs de connexion répétés ou sur un compte inexistant, session utilisée depuis deux réseaux, accès refusés en série. Les comptes de lecture de la plateforme SharpSight comptent double : seule la passerelle doit les utiliser.'),
    learning ? h('p', { class: 'dlg-note warn', style: 'margin:0 0 10px' }, `Période d’apprentissage jusqu’au ${zonedStamp(DATA.learn_until)} : le journal vient de démarrer, toutes les adresses sont nouvelles, l’alerte « adresse jamais vue » attend la fin de ce premier jour.`) : null,
    shown.length ? list : h('p', { class: 'ok-line' }, all.length ? 'Toutes les alertes ont été vues.' : 'Aucune alerte sur 7 jours.'));
}
function secVitals() {
  const k = DATA.kpi;
  const tile = (lbl, val, note, go) => h('div', { class: 'vital' + (go ? ' clickable' : ''), onclick: go || null },
    h('div', { class: 'lbl' }, lbl), h('div', { class: 'val' }, val), h('div', { class: 'note' }, note));
  return h('div', { class: 'vitals' },
    tile('Sessions actives', num(k.active_now), `vues dans les 15 dernières minutes · ${num(k.open_sessions)} ouvertes`, () => { sec.tab = 'sessions'; sec.sessFilter = 'active'; render(); }),
    tile('Connectés aujourd’hui', num(k.users_today), `comptes · ${num(k.users_active)} comptes actifs en tout`, () => { sec.tab = 'users'; render(); }),
    tile('Échecs de connexion', num(k.failed_24h), 'sur 24 heures', () => openJournal({ kind: 'login_failed' })),
    tile('Adresses IP', num(k.ips_7d), 'différentes sur 7 jours', () => { sec.tab = 'ips'; render(); }),
    tile('Comptes Admin', `${num(k.admins)}`, `sur ${num(k.users_active)} comptes actifs`, () => { sec.tab = 'users'; render(); }));
}
function ipCell(ip, network) {
  if (!ip) return '—';
  return h('div', {}, h('button', { class: 'linkish mono', onclick: () => openJournal({ ip }) }, ip),
    h('div', { class: 'muted' }, network || h('b', { style: 'color:var(--crit-ink);font-weight:600' }, 'réseau inconnu')));
}
function userCell(name, sub) {
  return h('div', {}, h('button', { class: 'linkish', style: 'font-weight:600', onclick: () => openJournal({ user: name }) }, name || '(sans compte)'),
    sub ? h('div', { class: 'muted' }, sub) : null);
}
function sessionsTab() {
  const now = Date.now();
  const isActive = (s) => !s.ended_at && now - new Date(s.last_seen).getTime() < 15 * 60000;
  const isOpen = (s) => !s.ended_at;
  const pick = { active: isActive, open: isOpen, ended: (s) => !!s.ended_at }[sec.sessFilter];
  const list = DATA.sessions.filter(pick);
  const chip = (key, label, n) => h('button', { class: 'chip', 'aria-pressed': String(sec.sessFilter === key), onclick: () => { sec.sessFilter = key; render(); } }, `${label} · ${num(n)}`);
  return h('div', {},
    h('div', { class: 'tools' }, chip('active', 'Actives (15 min)', DATA.sessions.filter(isActive).length),
      chip('open', 'Ouvertes', DATA.sessions.filter(isOpen).length), chip('ended', 'Terminées (24 h)', DATA.sessions.filter((s) => s.ended_at).length)),
    h('p', { class: 'sub' }, 'Une session = un navigateur connecté (un cookie). Superset garde une session ouverte 31 jours si personne ne se déconnecte. Le numéro de session est donné par le journal ; les sessions ouvertes avant son démarrage reçoivent un numéro à leur première requête.'),
    table('sessions', list, [
      { key: 'username', label: 'Compte', render: (r) => userCell(r.username, r.roles) },
      { key: 'last_seen', label: 'État', sort: (r) => r.last_seen, render: (r) => h('div', {},
        r.ended_at ? status('none', r.end_reason || 'terminée') : isActive(r) ? status('good', 'active') : status('warn', 'inactive'),
        h('div', { class: 'muted' }, 'dernière requête ' + ago(r.last_seen))) },
      { key: 'ip', label: 'Adresse', render: (r) => h('div', {}, ipCell(r.ip, r.network), r.ips.length > 1 ? h('div', { class: 'muted' }, `aussi : ${r.ips.filter((x) => x !== r.ip).join(', ')}`) : null) },
      { key: 'browser', label: 'Navigateur', render: (r) => h('span', { title: r.ua || '' }, r.browser) },
      { key: 'started_at', label: 'Ouverte', render: (r) => h('div', {}, zonedStamp(r.started_at), h('div', { class: 'muted' }, r.by_login ? 'à la connexion' : 'avant le journal')) },
      { key: 'requests', label: 'Requêtes', num: true },
      { key: 'sid', label: 'Session', render: (r) => h('button', { class: 'linkish mono', onclick: () => openJournal({ sid: r.sid }) }, shortSid(r.sid)) },
      { key: 'act', label: '', render: (r) => (r.ended_at ? null : h('button', { onclick: () => closeSessions({ sid: r.sid, label: `Session ${shortSid(r.sid)} de ${r.username} (${r.ip || '?'}, ${r.browser})` }) }, 'Fermer')) },
    ], { sort: { key: 'last_seen', dir: 'desc' }, empty: 'Aucune session dans ce filtre.' }));
}
function accountsTab() {
  return h('div', {}, h('p', { class: 'sub' }, 'Tous les comptes de Superset. Les chiffres « 30 j » viennent du journal (il démarre le ' + (DATA.journal_start ? zonedStamp(DATA.journal_start) : '—') + ') ; « connexions » et « échecs » totaux viennent de Superset. Cliquez une ligne pour le détail.'),
    table('accounts', DATA.users, [
      { key: 'username', label: 'Compte', render: (r) => h('div', {}, h('b', {}, r.username), h('div', { class: 'muted' }, [r.full_name, r.email].filter(Boolean).join(' · '))) },
      { key: 'roles', label: 'Rôles', render: (r) => h('span', { class: 'muted' }, r.roles || '—') },
      { key: 'active', label: 'Compte', render: (r) => (r.active ? status('good', 'actif') : status('none', 'désactivé')) },
      { key: 'active_sessions', label: 'Sessions', num: true, render: (r) => h('div', {}, h('b', {}, num(r.active_sessions)), h('div', { class: 'muted' }, `${num(r.open_sessions)} ouvertes`)) },
      { key: 'last_seen', label: 'Dernière activité', sort: (r) => r.last_seen || r.last_login, render: (r) => h('div', {}, r.last_seen ? zonedStamp(r.last_seen) : localStamp(r.last_login), h('div', { class: 'muted' }, r.last_seen ? ago(r.last_seen) : 'dernière connexion (Superset)')) },
      { key: 'last_ip', label: 'Dernière adresse', render: (r) => ipCell(r.last_ip, r.network) },
      { key: 'browser', label: 'Navigateur', render: (r) => (r.last_ip ? r.browser : '—') },
      { key: 'ips_30d', label: 'Adresses 30 j', num: true },
      { key: 'failed_30d', label: 'Échecs', num: true, render: (r) => h('div', {}, r.failed_30d ? h('b', { style: 'color:var(--crit-ink)' }, num(r.failed_30d)) : '0', h('div', { class: 'muted' }, `${num(r.fail_login_count)} au compteur`)) },
      { key: 'acts_30d', label: 'Actes 30 j', num: true, render: (r) => h('div', { title: 'modifications, requêtes SQL Lab et exports' }, num(r.acts_30d)) },
    ], { sort: { key: 'last_seen', dir: 'desc' }, rowKey: (r) => r.username, detail: accountDetail }));
}
function accountDetail(r) {
  const sess = DATA.sessions.filter((s) => s.username === r.username && !s.ended_at);
  const ips = DATA.ips.filter((i) => (i.usernames || '').split(', ').includes(r.username));
  return h('div', {},
    h('div', { class: 'facts' },
      h('div', {}, h('span', {}, 'Créé le'), localStamp(r.created_on, true)),
      h('div', {}, h('span', {}, 'Dernière connexion (Superset)'), localStamp(r.last_login)),
      h('div', {}, h('span', {}, 'Connexions au total'), num(r.login_count)),
      h('div', {}, h('span', {}, 'Origine'), r.channel || '—'),
      h('div', {}, h('span', {}, 'Connexions 30 j (journal)'), num(r.logins_30d)),
      h('div', {}, h('span', {}, 'Requêtes 30 j'), num(r.events_30d)),
      h('div', {}, h('span', {}, 'Accès refusés 30 j'), num(r.denied_30d)),
      h('div', {}, h('span', {}, 'Sessions ouvertes'), num(sess.length))),
    ips.length ? h('p', { class: 'muted' }, 'Adresses sur 30 jours : ', ips.map((i, n) => [n ? ', ' : '', h('button', { class: 'linkish mono', onclick: () => openJournal({ ip: i.ip }) }, i.ip), ` (${i.network || 'réseau inconnu'}, ${i.browser})`])) : null,
    h('div', { class: 'tools', style: 'margin-top:8px' },
      h('button', { class: 'primary', onclick: () => openJournal({ user: r.username }) }, 'Tout son journal'),
      h('button', { onclick: () => openJournal({ user: r.username, kind: 'acts' }) }, 'Ses actes (connexions, modifications, SQL, exports, refus)'),
      sess.length ? h('button', { onclick: () => closeSessions({ user: r.username, label: `Les ${sess.length} session(s) ouvertes de ${r.username}` }) }, 'Fermer toutes ses sessions') : null,
      blockedSet().has('user:' + r.username) ? h('button', { onclick: () => unblock('user:' + r.username) }, 'Débloquer le compte')
        : r.username === DATA.me ? null : h('button', { onclick: () => block('user:' + r.username, `Bloquer le compte ${r.username}`) }, 'Bloquer le compte'),
      h('a', { href: '/users/list/', style: 'align-self:center' }, 'modifier ses rôles')));
}
function journalTab() {
  if (!sec.events && !sec.loading) loadJournal(false);
  const f = sec.j;
  const set = (k) => (e) => { sec.j[k] = e.target.value.trim(); };
  const users = DATA.users.map((u) => u.username);
  const filters = h('form', { class: 'tools', onsubmit: (e) => { e.preventDefault(); loadJournal(false); } },
    h('select', { onchange: (e) => { sec.j.user = e.target.value; loadJournal(false); } }, h('option', { value: '' }, 'Tous les comptes'),
      users.map((u) => h('option', { value: u, selected: f.user === u ? true : null }, u))),
    h('select', { onchange: (e) => { sec.j.kind = e.target.value; loadJournal(false); } },
      [['', 'Tous les types'], ['acts', 'Actes seulement (sans lectures)']].concat(Object.entries(KIND).map(([k, v]) => [k, v[1]]))
        .map(([k, l]) => h('option', { value: k, selected: f.kind === k ? true : null }, l))),
    h('input', { type: 'search', placeholder: 'Adresse IP', value: f.ip, oninput: set('ip'), style: 'min-width:140px' }),
    h('input', { type: 'search', placeholder: 'Chercher dans le chemin, le SQL…', value: f.q, oninput: set('q') }),
    f.sid ? h('span', { class: 'chip', 'aria-pressed': 'true' }, `session ${shortSid(f.sid)} `, h('button', { type: 'button', class: 'linkish', style: 'color:#fff', onclick: () => { sec.j.sid = ''; loadJournal(false); } }, '×')) : null,
    h('button', { type: 'submit', class: 'primary' }, 'Filtrer'),
    (f.user || f.kind || f.ip || f.q || f.sid) ? h('button', { type: 'button', onclick: () => openJournal({}) }, 'Tout effacer') : null);
  const ev = sec.events || [];
  const detail = (e) => {
    const d = e.detail || {};
    const bits = [];
    if (d.username && e.kind === 'login_failed') bits.push(`nom saisi : « ${d.username} »`);
    if (d.slice_id) bits.push(h('a', { href: chartHref(d.slice_id) }, `graphique ${d.slice_id}`));
    if (d.dashboard_id) bits.push(h('a', { href: dashHref(d.dashboard_id) }, `tableau de bord ${d.dashboard_id}`));
    if (d.format) bits.push(`format ${d.format}`);
    if (d.action) bits.push(`${d.action}${d.cidr ? ' ' + d.cidr : ''}${d.user ? ' ' + d.user : ''}${d.sid ? ' ' + shortSid(d.sid) : ''}${d.closed != null ? ` (${d.closed})` : ''}`);
    if (d.query) bits.push(h('span', { class: 'mono' }, '?' + d.query.slice(0, 160)));
    return h('div', {}, h('span', { class: 'mono' }, `${e.method || ''} ${e.path || ''}`),
      bits.length ? h('div', { class: 'muted' }, bits.map((b, i) => [i ? ' · ' : '', b])) : null,
      d.sql ? h('pre', { class: 'sql' }, d.sql) : null);
  };
  return h('div', {}, filters,
    h('p', { class: 'sub' }, sec.loading ? 'Lecture…' : `${num(ev.length)} ligne(s), de la plus récente à la plus ancienne${sec.more ? ' (il y en a d’autres)' : ''}. Ne sont pas journalisés : fichiers statiques, contrôles de santé, traces d’affichage du navigateur.`),
    ev.length ? h('div', { class: 'scroll' }, h('table', {}, h('thead', {}, h('tr', {}, ['Heure', 'Compte', 'Type', 'Requête', 'Statut', 'Durée', 'Adresse', 'Navigateur', 'Session'].map((t) => h('th', { class: t === 'Durée' || t === 'Statut' ? 'num' : null }, t)))),
      h('tbody', {}, ev.map((e) => h('tr', {},
        h('td', { style: 'white-space:nowrap' }, zonedStamp(e.at), h('div', { class: 'muted' }, ago(e.at))),
        h('td', {}, e.username ? h('button', { class: 'linkish', onclick: () => openJournal({ user: e.username }) }, e.username) : h('span', { class: 'muted' }, '—')),
        h('td', {}, kindMark(e.kind)),
        h('td', { class: 'req' }, detail(e)),
        h('td', { class: 'num' }, e.status >= 400 ? h('b', { style: 'color:var(--crit-ink)' }, e.status) : e.status),
        h('td', { class: 'num' }, e.ms == null ? '—' : e.ms >= 1000 ? dec(e.ms / 1000) + ' s' : e.ms + ' ms'),
        h('td', {}, ipCell(e.ip, e.network)),
        h('td', { class: 'muted' }, e.browser),
        h('td', {}, e.sid ? h('button', { class: 'linkish mono', onclick: () => openJournal({ sid: e.sid }) }, shortSid(e.sid)) : '—'))))))
      : h('div', { class: 'empty' }, sec.loading ? 'Lecture du journal…' : 'Aucune ligne pour ces filtres.'),
    sec.more ? h('div', { style: 'text-align:center;margin-top:12px' }, h('button', { disabled: sec.loading || null, onclick: () => loadJournal(true) }, 'Lignes plus anciennes')) : null);
}
function ipsTab() {
  return h('div', {}, h('p', { class: 'sub' }, 'Chaque adresse vue sur 30 jours. Derrière la plateforme SharpSight, l’adresse est celle de sa passerelle, pas celle de la personne.'),
    table('ips', DATA.ips, [
      { key: 'ip', label: 'Adresse', render: (r) => ipCell(r.ip, r.network) },
      { key: 'usernames', label: 'Comptes', render: (r) => h('div', {}, (r.usernames || '—').split(', ').map((u, i) => [i ? ', ' : '', u === '—' ? u : h('button', { class: 'linkish', onclick: () => openJournal({ user: u }) }, u)])) },
      { key: 'browser', label: 'Navigateur (dernier)' },
      { key: 'events', label: 'Requêtes', num: true },
      { key: 'logins', label: 'Connexions', num: true },
      { key: 'failed', label: 'Échecs', num: true, render: (r) => (r.failed ? h('b', { style: 'color:var(--crit-ink)' }, num(r.failed)) : '0') },
      { key: 'first_seen', label: 'Première fois', render: (r) => zonedStamp(r.first_seen) },
      { key: 'last_seen', label: 'Dernière fois', render: (r) => h('div', {}, zonedStamp(r.last_seen), h('div', { class: 'muted' }, ago(r.last_seen))) },
      { key: 'act', label: '', render: (r) => { const bl = blockedSet().has('ip:' + r.ip); return h('div', { class: 'tools', style: 'margin:0;flex-wrap:nowrap' },
        r.network ? null : h('button', { onclick: () => addNetwork(r.suggest) }, `Connu : ${r.suggest}`),
        bl ? h('button', { onclick: () => unblock('ip:' + r.ip) }, 'Débloquer')
          : r.ip === DATA.my_ip ? null : h('button', { onclick: () => block('ip:' + r.ip, `Bloquer l’adresse ${r.ip}`) }, 'Bloquer')); } },
    ], { sort: { key: 'last_seen', dir: 'desc' }, empty: 'Aucune adresse encore.' }));
}
function blocksPanel() {
  const b = DATA.blocks || [];
  if (!b.length) return null;
  return h('div', { class: 'blocks' }, h('b', {}, `${num(b.length)} blocage(s) en cours : `),
    b.map((x, i) => [i ? ' · ' : '', h('span', { class: 'mono' }, x.target.replace(/^ip:/, '').replace(/^user:/, 'compte ')),
      h('span', { class: 'muted' }, ` (${x.reason || ''}${x.until ? ', jusqu’au ' + zonedStamp(x.until) : ', sans fin'}, par ${x.by_whom}) `),
      h('button', { class: 'linkish', onclick: () => unblock(x.target) }, 'débloquer')]));
}
function netsTab() {
  let cidr = '', label = '';
  return h('div', {}, h('p', { class: 'sub' }, 'Une adresse hors de ces réseaux déclenche une alerte. Ajoutez ici les réseaux de vos bureaux, du VPN et de la passerelle SharpSight.'),
    table('nets', DATA.networks, [
      { key: 'cidr', label: 'Réseau', render: (r) => h('span', { class: 'mono' }, r.cidr) },
      { key: 'label', label: 'Nom' },
      { key: 'added_by', label: 'Ajouté par', render: (r) => h('div', {}, r.added_by || '—', h('div', { class: 'muted' }, zonedStamp(r.added_at))) },
      { key: 'act', label: '', render: (r) => h('button', { onclick: async () => {
        if (!(await ask({ kicker: 'Réseau connu', title: `Retirer ${r.cidr} (${r.label}) ?`, yes: 'Retirer', note: 'Les adresses de ce réseau déclencheront de nouveau l’alerte « hors des réseaux connus ».' }))) return;
        try { await secPost('network', { cidr: r.cidr, remove: true }); flash(`${r.cidr} retiré.`); } catch (err) { flash('Échec : ' + err.message, true); }
        load(); } }, 'Retirer') },
    ], { sort: { key: 'cidr', dir: 'asc' } }),
    h('form', { class: 'tools', style: 'margin-top:14px', onsubmit: async (e) => {
      e.preventDefault();
      try { const r = await secPost('network', { cidr, label }); flash(`${r.cidr} ajouté.`); } catch (err) { flash('Échec : ' + err.message, true); }
      load(); } },
      h('input', { type: 'search', placeholder: 'Réseau, ex. 10.254.147.0/24', oninput: (e) => { cidr = e.target.value; }, style: 'min-width:220px' }),
      h('input', { type: 'search', placeholder: 'Nom (bureau, VPN, passerelle…)', oninput: (e) => { label = e.target.value; } }),
      h('button', { type: 'submit', class: 'primary' }, 'Ajouter le réseau')));
}
function secTabs() {
  const k = DATA.kpi;
  const defs = [
    ['sessions', 'Sessions', k.open_sessions, sessionsTab],
    ['users', 'Comptes', DATA.users.length, accountsTab],
    ['journal', 'Journal', null, journalTab],
    ['changes', 'Modifications', (DATA.changes || []).length, changesTab],
    ['ips', 'Adresses IP', DATA.ips.length, ipsTab],
    ['nets', 'Réseaux connus', DATA.networks.length, netsTab],
    ['posture', 'Hygiène et réglages', (DATA.hygiene || []).concat(DATA.posture || []).filter((x) => x.state !== 'good').length || null, postureTab],
  ];
  const cur = defs.find((d) => d[0] === sec.tab) || defs[0];
  return h('div', {},
    h('div', { class: 'tabs', role: 'tablist' }, defs.map(([key, label, n]) => h('button', { role: 'tab', 'aria-selected': String(key === cur[0]), onclick: () => { sec.tab = key; render(); } },
      label, n != null ? h('span', { class: 'count' }, nf.format(n)) : null))),
    h('div', { class: 'tabpanel', role: 'tabpanel' }, cur[3]()));
}
function renderSecurity() {
  const want = '#' + SEC_WORDS[sec.tab];
  if (location.hash !== want) history.replaceState(null, '', location.pathname + location.search + want);
  const y = scrollY;
  root.replaceChildren(h('div', { class: 'wrap' }, secHeader(), secAlerts(), blocksPanel(), secVitals(), secTabs()), tip);
  scrollTo(0, y);
}

function render() {
  if (!DATA) return;
  if (VIEW === 'security') return renderSecurity();
  const want = '#' + TAB_WORDS[ui.tab];
  if (location.hash !== want) history.replaceState(null, '', location.pathname + location.search + want);
  const y = scrollY;
  root.replaceChildren(h('div', { class: 'wrap' }, header(), vitals(),
    h('div', { class: 'cols' }, todo(), usage()), day48(), tabs()), tip);
  scrollTo(0, y);
}

async function load() {
  try {
    const res = await fetch(VIEW === 'security' ? '/sharpsight/sante/api/security' : '/sharpsight/sante/api/state',
      { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (!res.ok) throw new Error(`le serveur a répondu ${res.status}`);
    DATA = await res.json();
    if (VIEW === 'security') {
      if (sec.tab === 'journal') { sec.events = null; }
      render();
      return;
    }
    followProgress();
    render();
    if (DATA.sync === 'started' && !load.again) { load.again = true; setTimeout(load, 9000); } else load.again = false;
    load.fails = 0;
  } catch (err) {
    // A passing server error must not blank the page: it asks again twice (3 s, then 9 s) and, when it already
    // shows a reading, keeps it with a short note. Only a page with nothing to show says « Lecture impossible ».
    load.fails = (load.fails || 0) + 1;
    if (load.fails <= 2) { setTimeout(load, load.fails === 1 ? 3000 : 9000); }
    if (DATA) { flash(`Mise à jour impossible (${err.message}) : la page garde la lecture précédente.`, true); return; }
    if (load.fails <= 2) { root.replaceChildren(h('p', { class: 'ssh-loading' }, 'Lecture en cours…')); return; }
    root.replaceChildren(h('p', { class: 'ssh-loading' }, `Lecture impossible : ${err.message}.`));
  }
}
// The window must scroll: Superset's application, once signed in, may hold html/body at the window's height with
// overflow hidden (its own screens scroll inside a panel). Inline !important outranks any stylesheet, and the
// observer puts it back if the application writes those styles again. Undone when the page leaves /sharpsight/.
function keepScroll() {
  if (location.pathname.indexOf('/sharpsight/') !== 0 || !document.getElementById('ssh')) return;
  for (const el of [document.documentElement, document.body]) {
    if (el.style.getPropertyValue('overflow-y') !== 'auto') el.style.setProperty('overflow-y', 'auto', 'important');
    if (el.style.getPropertyValue('height') !== 'auto') el.style.setProperty('height', 'auto', 'important');
    if (el.style.getPropertyValue('position') !== 'static') el.style.setProperty('position', 'static', 'important');
  }
}
keepScroll();
const scrollGuard = new MutationObserver(() => {
  if (location.pathname.indexOf('/sharpsight/') !== 0) {
    scrollGuard.disconnect();
    for (const el of [document.documentElement, document.body]) ['overflow-y', 'height', 'position'].forEach((p) => el.style.removeProperty(p));
    return;
  }
  keepScroll();
});
scrollGuard.observe(document.documentElement, { attributes: true, attributeFilter: ['style', 'class'] });
scrollGuard.observe(document.body, { attributes: true, attributeFilter: ['style', 'class'] });
load();
