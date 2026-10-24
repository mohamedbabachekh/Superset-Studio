/* What the Studio is holding: the draft being edited, every move that may be made on it, and what each
 * command may do for the person looking at it.
 *
 * One rule runs through this file: the specification is the truth, and the engine is its judge. Each move
 * below is also a rule in aibi/layout.py, which checks it again when the draft is saved and once more when
 * it is committed. What is here is not a second authority — it is so that a person is never offered a move
 * the engine will refuse, and is told why when one is impossible.
 *
 * A second rule since ADR 0026: what a command may do comes from the payload and from nothing else. The
 * engine writes a `may_*` flag and its refusal sentence from the same code that judges the click
 * (policy_engine.explain), and the layout moves it serves (`allowed_moves`) from the same rules its visual QA
 * uses. A mode decides what is SHOWN; whether a thing is allowed is never decided here.
 *
 * This file draws nothing and reads no page when it is loaded, so `node --test` can load it to check the
 * command table against a payload written by hand.
 */
import { t, toast } from './ui.js';

export const state = {
  payload: null,       // what the engine last said about this project
  spec: null,          // the specification being edited
  token: 'none',       // the draft this page is a change to (§50.3)
  // the layout the engine holds for this draft — the payload's, then the last one saved. A save sends a
  // different one only when a layout move was made (ADR 0026): a title edit used to send the widths the
  // canvas had materialised, and the commit's visual QA refused them ninety seconds later.
  baseLayout: undefined,
  selected: null,
  // ANALYST or ENGINEER: what is shown, never what is allowed. Kept by the engine for the person
  // (/me/preferences), so it follows them to another browser; this browser's storage only when that fails.
  mode: 'analyst',
  modeKnown: false,
  // WHICH SCREEN. The Studio is four of them on one page — the builder, the copilot, the governed data, and
  // the releases — and the rail switches between them without leaving Superset's page.
  screen: 'design',   // design · ai · model · release
  pane: 'components', // the builder's left pane: components · templates · outline
  modelTab: 'overview',
  modelAsset: null,   // the dataset being read on the modelling screen
  schema: {},         // its columns, by dataset id — names, types, roles; never a row
  releaseTab: 'versions',
  dirty: false,
  saving: false,
  savedAt: null,
  loading: true,
  // what the last save's checks found: { summary, checks, problems }. It is the only validation there is —
  // a save runs the level-1 checks — and Submit for review refuses to send while it failed.
  checks: null,
  validation: null,    // the same report, under the name the Versions screen reads
  report: null,
  lineage: {},
  changes: null,
  run: null,
  targets: null,            // where a version may be published — read when the Versions screen asks
  deployments: null,
  deciding: false,          // a decision or a publication is on its way
  review: false,            // the review panel is open
  datasets: [],
  metrics: [],
  search: '',
  explorer: true,
  copilot: true,
  said: [],            // the conversation with the copilot, in order
  proposal: null,
  thinking: false,
  past: [],
  future: [],
};

let redraw = () => {};
let api = null;

export function wire(client, draw) {
  api = client;
  redraw = draw;
}

const copy = value => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));
// an empty layout is no layout: the template's is in force, and the engine reads both the same way
const layoutOf = spec => (spec && Array.isArray(spec.layout) && spec.layout.length ? spec.layout : null);

/* ── what the engine says this person may do ─────────────────────────────────────────────────────────────
 * The flag is `may_<name>` (on the payload's `project` — where the engine writes it — or on the payload or
 * its `viewer`, or `<name>` under `may`), and its sentence is `why_not[<name>]` (or `reasons[<name>]`). A flag the payload does not carry is a no: a button the engine has not
 * vouched for is a button that may answer 403.
 */
const holders = payload => [payload, payload && payload.viewer, payload && payload.project].filter(Boolean);

function flag(payload, name) {
  if (payload && payload.may && typeof payload.may[name] === 'boolean') return payload.may[name];
  for (const holder of holders(payload)) {
    if (typeof holder[`may_${name}`] === 'boolean') return holder[`may_${name}`];
  }
  return undefined;
}

function because(payload, name) {
  for (const holder of holders(payload)) {
    for (const reasons of [holder.why_not, holder.reasons]) {
      if (reasons && typeof reasons === 'object') {
        const said = reasons[name] || reasons[`may_${name}`];
        if (said) return String(said);
      }
    }
  }
  return '';
}

/** Whether the engine said yes to `name`, and its sentence when it said no. `fallback` is used only when
 *  the payload carries no flag for it at all — never to overturn one it carries. */
export function may(name, payload = state.payload, fallback = undefined) {
  const said = flag(payload, name);
  const enabled = said === undefined ? Boolean(fallback) : said;
  return { enabled, reason: enabled ? '' : (because(payload, name)
    || t('The engine did not say that you may do this.')) };
}

/** Editing: may_edit, and not over a Live version (HELD, pipeline.py) — said in words either way. */
function editing(payload) {
  const project = (payload && payload.project) || {};
  const allowed = may('edit', payload);
  if (!allowed.enabled) {
    return { enabled: false, reason: because(payload, 'edit') || t('You may not edit this project.') };
  }
  if (project.held) {
    return { enabled: false, reason: because(payload, 'held') || project.step_detail || t(
      'This dashboard is Live: in this kit a next version would change what its audience sees before anyone '
      + 'approved it, and a DEV copy per version is not built yet.') };
  }
  return { enabled: true, reason: '' };
}

/** The version a decision is about, and the sha256 of its package: what the engine binds the decision to. */
export function decisionOf(payload = state.payload) {
  if (!payload) return null;
  if (payload.decision && payload.decision.version) return payload.decision;
  const versions = payload.versions || [];
  const project = payload.project || {};
  const latest = versions.find(one => one.version === project.version) || versions[versions.length - 1];
  if (!latest) return null;
  const pack = latest.package && typeof latest.package === 'object' ? latest.package : {};
  // the PROD approval a publication rests on, said in its sheet
  const prod = (latest.approvals || []).filter(one => /PROD/.test(`${one.gate || ''} ${one.target || ''} `
    + `${one.status || ''}`)).pop();
  return { version: latest.version, gate: latest.status, sha256: latest.sha256 || latest.package_sha256
    || pack.sha256 || (latest.version === project.version ? project.sha256 : null) || null,
  package: latest.package || null, approved_by: prod ? (prod.user || prod.by || prod.approver || null) : null };
}

/** Whether this person may publish the version to `target`: PROD from the project's own flag, another
 *  Superset from its entry in `publish_targets`, each with the engine's sentence. */
export function publishTo(target = 'PROD', payload = state.payload) {
  if (!target || target === 'PROD') return may('publish', payload);
  const entry = ((payload && payload.publish_targets) || []).find(one => one.name === target);
  if (!entry) return { enabled: false, reason: t('No other Superset is configured for this kit.') };
  return entry.may_publish ? { enabled: true, reason: '' }
    : { enabled: false, reason: entry.why_not || t('The engine did not say that you may do this.') };
}

/* ── the moves the engine serves ─────────────────────────────────────────────────────────────────────────
 * `allowed_moves` is a list of moves (layout.allowed_moves: { move, row, slot, slots, direction }, each one
 * already tried against the save's rules), or of names. A move it does not name is not offered — width, height and park are not served today, because the
 * commit's visual QA refuses them; one comes back the day the engine serves it.
 */
const MOVE_NAMES = {
  order_in_row: ['order_in_row', 'reorder_in_row', 'move_within_row'],
  order_rows: ['order_rows', 'row_order', 'reorder_rows'],
  move_to_row: ['move_to_row', 'move_between_rows'],
  width: ['width', 'resize'],
  height: ['height', 'row_height'],
};

function served(payload) {
  const said = (payload && (payload.allowed_moves
    || (payload.layout && !Array.isArray(payload.layout) && payload.layout.allowed_moves)
    || (payload.template && payload.template.allowed_moves))) || [];
  if (Array.isArray(said)) {
    return said.map(one => (typeof one === 'string' ? { move: one } : { move: one.move || one.id || one.name,
      slots: one.slots, row: one.row, direction: one.direction }));
  }
  return Object.entries(said).filter(([, on]) => on).map(([move]) => ({ move }));
}

/** Whether the engine serves this move — for this slot, this row and this direction when it says which. */
export function moveAllowed(name, slot = null, payload = state.payload, { row = null, direction = null } = {}) {
  const names = MOVE_NAMES[name] || [name];
  const offered = served(payload).find(one => names.includes(one.move)
    && (!slot || !Array.isArray(one.slots) || one.slots.includes(slot))
    && (!row || !one.row || one.row === row)
    && (!direction || !one.direction || one.direction === direction));
  if (!editing(payload).enabled) return editing(payload);
  return offered ? { enabled: true, reason: '' } : { enabled: false, reason: t(
    'This move is not offered for this template: the commit’s visual QA would refuse it.') };
}

/** Whether a slot may be left empty — the only place « Remove chart » is offered. The payload says so per
 *  slot (`may_be_empty`); a slot it says nothing about is kept. */
export function mayBeEmpty(slot, payload = state.payload) {
  if (!payload || !slot) return false;
  const one = (payload.components || []).find(c => c.slot === slot) || {};
  const defined = ((payload.template || {}).slots || {})[slot] || {};
  const listed = payload.may_be_empty;
  return one.may_be_empty === true || defined.may_be_empty === true
    || (Array.isArray(listed) && listed.includes(slot))
    || Boolean(listed && !Array.isArray(listed) && typeof listed === 'object' && listed[slot] === true);
}

/* ── what the last save's checks found ───────────────────────────────────────────────────────────────── */
const sentence = check => {
  const said = check.detail || check.message || check.name || '';
  return check.subject && !said.includes(check.subject) ? `${check.subject}: ${said}` : said;
};

/** Every problem the draft has, in sentences, the failed checks first: what « Saved · N problems ▸ » counts,
 *  and the first of which Submit for review says when it refuses. */
export function problems(st = state) {
  const failed = ((st.checks && st.checks.checks) || []).filter(check => check.status === 'fail').map(sentence);
  const placing = ((st.payload && st.payload.problems) || []).map(String);
  return [...failed, ...placing.filter(one => !failed.includes(one))].filter(Boolean);
}

/** The save-state button's words: « Save », « Saved · checks passed », « Saved · N problems ▸ ». */
export function saveState(st = state) {
  if (st.saving) return { label: t('Saving…'), kind: 'plain', reason: '' };
  if (st.dirty) return { label: t('Save'), kind: 'plain', reason: t('Not saved yet') };
  const found = problems(st);
  const summary = (st.checks && st.checks.summary) || {};
  // a page opened on a draft knows how many problems its last save found, not their sentences
  const counted = Math.max(found.length, summary.passed === false
    ? (summary.failures || 0) + (Number(summary.problems) || 0) : 0);
  if (counted) {
    return { label: counted === 1 ? t('Saved · 1 problem ▸') : t('Saved · {n} problems ▸', { n: counted }),
      kind: 'bad', reason: found[0] || '' };
  }
  if (st.checks && st.checks.summary && st.checks.summary.passed) {
    return { label: t('Saved · checks passed'), kind: 'good', reason: '' };
  }
  return { label: t('Saved'), kind: 'plain', reason: '' };
}

function checksOf(said) {
  const report = said.report || said.validation || (Array.isArray(said.checks) ? said : null);
  if (!report) return null;
  const checks = Array.isArray(report.checks) ? report.checks : [];
  const failures = checks.filter(check => check.status === 'fail').length;
  const summary = report.summary || { passed: !failures, checks: checks.length, failures,
    warnings: checks.filter(check => check.status === 'warn').length };
  return { of: 'draft', summary, checks, problems: said.problems || report.problems || [] };
}

/* ── the command table ───────────────────────────────────────────────────────────────────────────────────
 * Every command the bar, the palette, the keyboard and the review panel can offer, with whether it is
 * enabled and the engine's sentence when it is not. `modes` is where it is shown; it never enables anything.
 */
export function commandsFor(payload = state.payload, st = state) {
  const p = payload || {};
  const project = p.project || {};
  const edit = editing(p);
  const both = ['analyst', 'engineer'];
  const engineer = ['engineer'];
  const entry = (label, allowed, modes = both, extra = {}) => ({ label, enabled: Boolean(allowed.enabled),
    reason: allowed.enabled ? '' : allowed.reason, modes, ...extra });
  const also = (allowed, ok, reason) => (allowed.enabled && !ok ? { enabled: false, reason } : allowed);

  const approveUat = entry(t('Approve for UAT'), may('approve_uat', p), both, { target: 'UAT' });
  const approveProd = entry(t('Approve for PROD'), may('approve_prod', p), both, { target: 'PROD' });
  // the approval this version is waiting for: PROD once it is in UAT, UAT before that
  const approve = project.gate === 'UAT' ? approveProd : approveUat;
  const target = p.publish_target || (p.decision && p.decision.target) || 'PROD';
  const decisions = ['approve_uat', 'approve_prod', 'reject', 'publish'].some(name => may(name, p).enabled);
  const packaged = (p.versions || []).some(version => version.package);
  const selected = st.selected;
  const mode = st.mode === 'engineer' ? 'engineer' : 'analyst';

  return {
    save: entry(saveState(st).label, edit),
    submit: entry(t('Submit for review'), editing(p).enabled ? may('submit', p, true) : edit),
    preview: entry(t('Preview'), also(may('preview', p, true), Boolean(project.dashboard),
      t('No dashboard has been built for this project yet.'))),
    undo: entry(t('Undo'), also(edit, st.past.length > 0, t('There is nothing to undo.'))),
    redo: entry(t('Redo'), also(edit, st.future.length > 0, t('There is nothing to redo.')), engineer),
    discard: entry(t('Discard draft'), also(editing(p).enabled ? may('discard', p, true) : edit, Boolean(p.draft),
      t('There is no draft to discard: what you see is the last committed version.'))),
    removeChart: entry(t('Remove chart'), !selected ? { enabled: false, reason: t('Select a chart first.') }
      : also(edit, mayBeEmpty(selected, p), t('This slot may not be left empty in this template.'))),
    resetLayout: entry(t('Reset layout to the template'), also(edit, Boolean(st.spec && layoutOf(st.spec)),
      t('The dashboard already has the template’s layout.')), engineer),
    mode: entry(mode === 'engineer' ? t('Switch to Analyst') : t('Switch to Engineer'), { enabled: true },
      both, { to: mode === 'engineer' ? 'analyst' : 'engineer' }),
    approve,
    approveUat,
    approveProd,
    reject: entry(t('Send back'), may('reject', p)),
    publish: entry(t('Publish to {target}', { target }), publishTo(target, p), both, { target }),
    review: entry(t('Open the review panel'), may('review', p, decisions)
      .enabled ? { enabled: true } : { enabled: false, reason: because(p, 'review') || t('Nothing waits on you here.') }),
    export: entry(t('Export (.ssbi)'), may('export', p, packaged).enabled ? { enabled: true }
      : { enabled: false, reason: because(p, 'export') || t('No version of this project has a package yet.') },
    engineer),
  };
}

/* ── reading the specification ───────────────────────────────────────────────────────────────────────────── */
export const component = slot => (state.spec.components || []).find(c => c.slot === slot);
export const described = slot => (state.payload.components || []).find(c => c.slot === slot) || {};
export const slotOf = slot => (state.payload.template.slots || {})[slot] || {};
export const editable = () => editing(state.payload).enabled;
export const title = slot => (component(slot) || {}).title || described(slot).title || slot;

export function minWidth(slot) {
  const least = state.payload.template.min_slot_width || {};
  const purpose = slotOf(slot).purpose;
  if (least[purpose] !== undefined) return least[purpose];
  return least.chart === undefined ? 1 : least.chart;
}

/** The rows as they are drawn: the specification's own layout, or the template's, with only the slots that
 *  hold a chart. The engine materialises it the same way (aibi/layout.py::materialise). Reading them writes
 *  nothing into the specification: only a move does (see `own`). */
export function rows() {
  return rowsOf(state.spec);
}

/** The same reading of ANY specification, without touching it — what a proposal would be laid out as. */
export function rowsOf(spec) {
  if (layoutOf(spec)) return spec.layout;
  const held = new Set((spec.components || []).map(c => c.slot));
  return (state.payload.template.rows || []).map(row => ({
    row: row.row, height: row.height,
    slots: row.slots.filter(place => held.has(place.id)).map(place => ({ id: place.id, width: place.width })),
  })).filter(row => row.slots.length);
}

/** The specification's own layout, made from the template's the first time a move needs one. */
function own() {
  if (!layoutOf(state.spec)) state.spec.layout = copy(rowsOf({ ...state.spec, layout: null }));
  return state.spec.layout;
}

/** Whether the layout now differs from the one the engine holds: what decides whether a save sends it. */
export const layoutMoved = (st = state) =>
  JSON.stringify(layoutOf(st.spec)) !== JSON.stringify(layoutOf({ layout: st.baseLayout }));

export const rowOf = slot => rows().find(row => row.slots.some(place => place.id === slot));
export const sectionOfRow = name => ((state.payload.template.sections || [])
  .find(section => (section.rows || []).includes(name)) || {}).id;

/* ── changing it ─────────────────────────────────────────────────────────────────────────────────────────── */
export function change(what) {
  if (!editable()) return false;
  const before = JSON.stringify(state.spec);
  what();
  if (JSON.stringify(state.spec) === before) return false;
  state.past.push(before);
  if (state.past.length > 60) state.past.shift();
  state.future = [];
  state.dirty = true;
  redraw();
  autosave();
  return true;
}

export function undo(which) {
  const from = which === 'undo' ? state.past : state.future;
  const to = which === 'undo' ? state.future : state.past;
  if (!from.length || !editable()) return false;
  to.push(JSON.stringify(state.spec));
  state.spec = JSON.parse(from.pop());
  state.dirty = true;
  redraw();
  autosave();
  return true;
}

let pending = null;
let inflight = null;
export function autosave() {
  clearTimeout(pending);
  pending = setTimeout(save, 1200);
}

/** Save the draft, and keep what its checks found. Resolves to whether what is on the page is now what the
 *  engine holds: false when the save was refused, so that a caller about to ask the engine something about
 *  the draft can refuse too. */
export function save() {
  if (state.saving) return inflight;
  if (!state.dirty || !editable()) return Promise.resolve(!state.dirty);
  clearTimeout(pending);
  state.saving = true;
  redraw();
  // what is sent, so that a move made while the save is on its way is not marked as saved with it
  const sent = JSON.stringify(state.spec);
  const body = JSON.parse(sent);
  const moved = layoutMoved();
  // no layout move: the layout the engine already holds goes back as it is, never one drawn from the canvas
  if (!moved) {
    // exactly as the engine gave it — an empty list stays an empty list, an absent one stays absent
    if (state.baseLayout === undefined) delete body.layout;
    else body.layout = copy(state.baseLayout);
  }
  inflight = (async () => {
    try {
      const said = await api.save(body, state.token);
      state.token = said.token;
      state.savedAt = said.saved_at;
      state.dirty = JSON.stringify(state.spec) !== sent;
      if (moved) state.baseLayout = copy(body.layout);
      state.payload.problems = said.problems || [];
      state.payload.layout_of = said.layout_of;
      state.checks = checksOf(said);
      state.validation = state.checks;
      refresh();
      if (state.dirty) autosave();
      return true;
    } catch (problem) {
      if (problem.status === 409) {
        toast(t('Someone else saved this draft since you opened it. Nothing of yours was saved.'),
          { kind: 'bad', action: () => window.location.reload(), label: t('Reload'), seconds: 0 });
      } else {
        toast(t('Not saved: {why}', { why: problem.message }), { kind: 'bad', seconds: 0 });
      }
      return false;
    } finally {
      state.saving = false;
      inflight = null;
      redraw();
    }
  })();
  return inflight;
}

/* What the engine says this person may do changes with a save — a first save makes « Submit » possible, a
 * failed check makes it impossible — so after each save the flags, the draft's record and (when nothing was
 * changed since) the moves it serves are read again. The specification on the page is not touched. */
let refreshing = Promise.resolve();
function refresh() {
  refreshing = (async () => {
    try {
      const fresh = await api.studio();
      if (!fresh || !state.payload) return;
      state.payload.project = fresh.project;
      state.payload.draft = fresh.draft;
      state.payload.versions = fresh.versions;
      if (!state.dirty && !state.saving) {
        for (const key of ['allowed_moves', 'may_be_empty', 'components', 'diff', 'free_slots']) {
          if (fresh[key] !== undefined) state.payload[key] = fresh[key];
        }
      }
      redraw();
    } catch (error) { /* the flags drawn stay the last ones the engine gave; the routes judge again anyway */ }
  })();
  return refreshing;
}

/** Resolves once the flags read after the last save are on the page. */
export const refreshed = () => refreshing;

/** Make the engine hold what the page holds before asking it anything about the draft. The copilot, the
 *  gallery and the inspector's proposals are all made on the SAVED draft: asked with edits still unsaved,
 *  the engine would answer about a draft the person has already changed, and applying its answer would
 *  throw those edits away. Resolves to false when the draft could not be saved — and then nothing is asked. */
export async function settle() {
  clearTimeout(pending);
  if (state.saving && !(await inflight)) return false;
  if (!state.dirty) return true;
  return save();
}

/** What the page holds once the engine has answered: the payload, the specification, the layout and the
 *  checks it already ran. Undo starts again from here. */
export function hold(payload) {
  state.payload = payload;
  state.spec = copy(payload.spec);
  state.baseLayout = copy(payload.spec.layout);
  state.token = payload.token;
  state.savedAt = payload.draft ? payload.draft.saved_at : null;
  const checked = payload.draft && payload.draft.checked;
  state.checks = payload.checks || payload.validation ? checksOf(payload)
    : checked ? { of: 'draft', summary: checked, checks: [], problems: payload.problems || [] } : null;
  state.validation = state.checks;
  state.dirty = false;
  state.loading = false;
  state.past = [];
  state.future = [];
  if (state.selected && !(payload.spec.components || []).some(c => c.slot === state.selected)) state.selected = null;
}

/* ── the mode: Analyst or Engineer, remembered per person ────────────────────────────────────────────────
 * The engine keeps it (GET/PUT /me/preferences), so it follows the person to another browser. This
 * browser's storage is a fallback only, used when that call fails, under a key of its own per user: two
 * people on one machine do not share a choice. Storage can throw (a private window, blocked site data).
 */
const MODES = ['analyst', 'engineer'];
const kept = user => `sharpsight-studio-mode:${user || ''}`;

function remembered(user) {
  try { return window.localStorage.getItem(kept(user)); } catch (error) { return null; }
}

function remember(user, mode) {
  try { window.localStorage.setItem(kept(user), mode); } catch (error) { /* the engine's copy is the one */ }
}

/** The mode the page opens in: the engine's (in the payload, or asked), else this browser's, else Analyst. */
export async function readMode(payload, user) {
  const viewer = (payload && payload.viewer) || {};
  let mode = viewer.studio_mode;
  if (!MODES.includes(mode)) {
    try {
      mode = ((await api.preferences()) || {}).studio_mode;
    } catch (error) {
      mode = null;
    }
  }
  if (!MODES.includes(mode)) mode = remembered(user);
  state.mode = MODES.includes(mode) ? mode : 'analyst';
  state.modeKnown = true;
  return state.mode;
}

/** Switch, and keep the choice: the page changes at once, the engine is told, and only if the engine cannot
 *  keep it is it kept in this browser — said, so nobody expects it on another one. */
export async function setMode(mode, user) {
  if (!MODES.includes(mode)) return state.mode;
  state.mode = mode;
  state.modeKnown = true;
  redraw();
  try {
    await api.prefer({ studio_mode: mode });
    remember(user, mode);
  } catch (problem) {
    remember(user, mode);
    toast(t('Mode kept in this browser only: {why}', { why: problem.message }), { seconds: 8 });
  }
  return mode;
}

/* ── the moves ───────────────────────────────────────────────────────────────────────────────────────────── */
function refused(allowed) {
  if (allowed.enabled) return false;
  toast(allowed.reason, { kind: 'bad' });
  return true;
}

export function moveWithin(slot, by) {
  const row = rowOf(slot);
  if (!row) return false;
  if (refused(moveAllowed('order_in_row', slot, state.payload,
    { row: row.row, direction: by < 0 ? 'left' : 'right' }))) return false;
  const at = row.slots.findIndex(place => place.id === slot);
  if (at + by < 0 || at + by >= row.slots.length) return false;
  return change(() => {
    const mine = own().find(one => one.row === row.row);
    [mine.slots[at], mine.slots[at + by]] = [mine.slots[at + by], mine.slots[at]];
  });
}

export function moveRow(name, by) {
  if (refused(moveAllowed('order_rows', null, state.payload, { row: name, direction: by < 0 ? 'up' : 'down' }))) {
    return false;
  }
  const at = rows().findIndex(row => row.row === name);
  if (at < 0 || at + by < 0 || at + by >= rows().length) return false;
  return change(() => {
    const all = own();
    [all[at], all[at + by]] = [all[at + by], all[at]];
  });
}

export function resize(slot, by) {
  if (refused(moveAllowed('width', slot))) return false;
  const row = rowOf(slot);
  const at = row.slots.findIndex(place => place.id === slot);
  const mine = row.slots[at];
  const other = row.slots[at + 1] || row.slots[at - 1];
  const spare = state.payload.template.grid.columns - row.slots.reduce((sum, p) => sum + p.width, 0);
  if (mine.width + by < minWidth(slot)) {
    toast(`${title(slot)} is already as narrow as ${state.payload.template.id} allows a ${slotOf(slot).purpose}.`);
    return false;
  }
  if (by > 0 && !other && spare < by) {
    toast(`${title(slot)} has the whole row: there is nothing left to grow into.`);
    return false;
  }
  if (by > 0 && other && other.width - by < minWidth(other.id)) {
    toast(`${title(other.id)} cannot give up a column: it is at its smallest allowed width.`);
    return false;
  }
  return change(() => {
    const placed = own().find(one => one.row === row.row).slots;
    placed.find(place => place.id === slot).width += by;
    if (other) placed.find(place => place.id === other.id).width -= by;
  });
}

export function taller(name, by) {
  if (refused(moveAllowed('height'))) return false;
  return change(() => {
    const row = own().find(r => r.row === name);
    row.height = Math.max(6, Math.min(120, row.height + by));
  });
}

/** Back to the template's own layout: the specification stops carrying one. It is a layout move, so the
 *  next save sends it — as no layout, which the engine reads as the template's. */
export function resetLayout() {
  const allowed = commandsFor().resetLayout;
  if (refused(allowed)) return false;
  const done = change(() => { delete state.spec.layout; });
  if (done) toast(t('The layout is the template’s again.'), { action: () => undo('undo'), label: t('Undo') });
  return done;
}

/* ── the dashboard's own fields ──────────────────────────────────────────────────────────────────────────
 * A filter, a title, a brand: what a specification says about the dashboard rather than about one chart.
 * Each is bounded by the template — how many filters it allows, which roles of column may be filtered on —
 * and the engine checks it again at every save (the level-1 checks).
 */
export function setFilter(column, on) {
  const template = state.payload.template;
  const already = state.spec.filters || [];
  if (on && already.length >= template.filters.max) {
    toast(`Template ${template.id} allows ${template.filters.max} filters on a dashboard. `
      + 'Take one off first.', { kind: 'bad' });
    return;
  }
  const offered = (state.payload.filter_options || []).find(option => option.column === column);
  if (on && offered && !offered.reaches_every_chart) {
    toast(`${column} is not a column of every dataset this dashboard uses, so the filter will not reach `
      + 'every chart. The checks of the next save say which.', { seconds: 8 });
  }
  change(() => {
    state.spec.filters = on ? [...already, column] : already.filter(name => name !== column);
  });
}

export function setDashboard(name, value) {
  change(() => {
    if (name === 'brand') {
      state.spec.theme = { ...(state.spec.theme || {}) };
      if (value) state.spec.theme.brand = value;
      else delete state.spec.theme.brand;
      return;
    }
    state.spec.dashboard = { ...state.spec.dashboard, [name]: value || undefined };
  });
}

/** A chart dragged to another row. The engine refuses it across sections — a section has an owner and
 *  filters of its own — so it is refused here too, with the same reason. */
export function drop(what, onto) {
  // two things can be dropped on a row: a chart that is already on the canvas, and a kind of chart from the
  // library. The second is not a move — it is an offer to fill a free slot of that row's section.
  if (String(what).startsWith('type:')) return String(what).slice(5);
  const slot = String(what).replace(/^slot:/, '');
  const from = rowOf(slot);
  if (!from || from.row === onto) return null;
  if (refused(moveAllowed('move_to_row', slot))) return null;
  if (sectionOfRow(from.row) !== sectionOfRow(onto)) {
    toast(`${title(slot)} belongs to section ${sectionOfRow(from.row)} and that row is ${sectionOfRow(onto)}'s. `
      + 'A chart does not leave the section it is accountable to — with this template, every section is one row.',
      { kind: 'bad', seconds: 9 });
    return null;
  }
  change(() => {
    const all = own();
    const was = all.find(r => r.row === from.row);
    const row = all.find(r => r.row === onto);
    const taken = was.slots.splice(was.slots.findIndex(place => place.id === slot), 1)[0];
    row.slots.push(taken);
    state.spec.layout = all.filter(r => r.slots.length);
  });
  return null;
}

/** A free slot of that row's section that accepts this kind of chart — what a drop from the library means. */
export function slotFor(kind, row) {
  const section = sectionOfRow(row);
  return (state.payload.free_slots || []).find(free => free.section === section
    && (free.accepts || []).includes(kind)) || null;
}

export function setField(slot, name, value) {
  change(() => {
    const target = component(slot);
    if (name === 'title') target.title = value || undefined;
    else if (name === 'description') target.description = value || undefined;
    else {
      target.options = target.options || {};
      if (value === '' || value === null) delete target.options[name];
      else target.options[name] = (name === 'row_limit' || name === 'bins') ? Number(value) : value;
    }
  });
}

/** Take a chart off the dashboard, where the payload says its slot may be empty. It replaces « park »: a
 *  parked chart could not be put back, and visual QA refused the hole it left. Undo, in the toast, puts it
 *  back exactly as it was. A layout the specification carries loses the slot too — a layout naming a chart
 *  that is gone is one the engine refuses — and that is the one case a save sends it. */
export function removeChart(slot = state.selected) {
  const allowed = !slot ? { enabled: false, reason: t('Select a chart first.') }
    : !editable() ? editing(state.payload)
      : mayBeEmpty(slot) ? { enabled: true } : { enabled: false,
        reason: t('This slot may not be left empty in this template.') };
  if (refused(allowed)) return false;
  const name = title(slot);
  const done = change(() => {
    state.spec.components = (state.spec.components || []).filter(c => c.slot !== slot);
    if (layoutOf(state.spec)) {
      state.spec.layout = state.spec.layout.map(row => ({ ...row, slots: row.slots.filter(p => p.id !== slot) }))
        .filter(row => row.slots.length);
    }
    if (state.selected === slot) state.selected = null;
  });
  if (done) {
    toast(t('{name} is removed from the dashboard.', { name }),
      { action: () => undo('undo'), label: t('Undo'), seconds: 10 });
  }
  return done;
}

/** What the copilot or the gallery proposed, taken into the draft. The proposal itself changed nothing:
 *  this is an ordinary save, checked like any other. */
export function apply(proposal) {
  if (!proposal || !proposal.spec) return;
  change(() => { state.spec = copy(proposal.spec); });
  state.proposal = null;
  state.said.push({ who: 'studio', text: `Applied: ${proposal.summary}` });
  toast(t('Applied to the draft.'), { kind: 'good', action: () => undo('undo'), label: t('Undo') });
}
