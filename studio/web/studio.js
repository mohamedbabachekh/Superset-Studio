/* SharpSight Studio — the visual builder of the brief's sections 46 to 60, inside Superset.
 *
 * WHERE IT LIVES. Superset 6.1.0 takes an extension panel in SQL Lab and nowhere else (docs/ai-bi.md §3), so
 * this is not a panel: it is a page of Superset's own, under Superset's own top bar, served by
 * studio/addon/sharpsight_bi.py. Same address, same session, same theme.
 *
 * WHAT IT EDITS. Not a dashboard — a SPECIFICATION. The canvas is an editor for the layout and the fields a
 * specification carries, which is why there is no second renderer, no second chart editor and no second SQL
 * Lab here (the brief's section 0 forbids all three). Superset draws the dashboard; the Studio says what the
 * dashboard should be; the engine's ten gates decide whether that may become a version.
 *
 * THREE STEPS, TWO MODES (ADR 0026). People see Draft → In review → Live. A save runs the checks, one
 * « Submit for review » commits and submits, and a reviewer or a release manager decides here, inside
 * Superset, with every gate, the audit chain and separation of duties still the engine's. Analyst and
 * Engineer decide what is shown; what is allowed is the payload's `may_*` and nothing else.
 *
 * NO FRAMEWORK, NO BUILD STEP. The page already holds Superset's React, for the bar; a second React on one
 * page is a risk nobody needed to take for a workspace this size. Plain ES modules, served as they are in
 * the repository — so the kit ships a workspace without needing Node.
 *
 *     studio.js   this file: what each command does, and the keyboard
 *     view.js     drawing the bar, the three panes and the drawer
 *     review.js   the review panel, loaded only when it is opened
 *     state.js    the draft, every move that may be made on it, and the command table
 *     api.js      what is asked of the extension's API, with the person's Superset session
 *     ui.js       nodes, buttons, toasts, a modal, a sheet, the words
 */
import { client } from './api.js';
import * as act from './state.js';
import { state } from './state.js';
import { close, isOpen, node, palette, sheet, shortcuts, t, theme, themeNow, toast } from './ui.js';
import * as view from './view.js';

const el = document.getElementById('sharpsight-studio');
const api = client(el);
const user = el.dataset.user || '';
const sleep = ms => new Promise(done => setTimeout(done, ms));

// what is said when a proposal is not asked for because the draft it would be made on could not be saved
const NOT_ASKED = 'Nothing was asked: your unsaved changes could not be saved first, and a proposal is made '
  + 'on the saved draft.';

/** Refuse a command the engine has not said yes to, in the engine's words. True when it was refused. */
function refused(command) {
  if (command && command.enabled) return false;
  toast(command ? command.reason : t('The engine did not say that you may do this.'), { kind: 'bad', seconds: 9 });
  return true;
}

const commands = {
  redraw: () => view.draw(el, api, commands),
  reload: () => reload(),
  help: () => view.help(),
  gallery: (slot, kind) => view.gallery(typeof slot === 'string' ? slot : null,
    typeof kind === 'string' ? kind : null, commands),

  /** Every command, enabled or not, with the engine's sentence when it is not (state.js::commandsFor). */
  table: () => act.commandsFor(state.payload, state),

  /** Go to one of the four screens, and ask for whatever that screen reads. The Data and Versions screens
   *  are Engineer mode's; in Analyst the builder and the copilot are the whole Studio. */
  screen(name, tab) {
    if ((name === 'model' || name === 'release') && state.mode !== 'engineer') {
      toast(t('The data and the versions are shown in Engineer mode.'), {
        action: () => commands.mode('engineer').then(() => commands.screen(name, tab)),
        label: t('Switch to Engineer') });
      return;
    }
    state.screen = name;
    if (tab && name === 'model') state.modelTab = tab;
    if (tab && name === 'release') state.releaseTab = tab;
    commands.redraw();
    if (name === 'model') {
      commands.openAsset(state.modelAsset
        || (state.spec.components || []).map(one => one.dataset).find(Boolean)
        || (state.datasets[0] || {}).id);
    }
    if (name === 'release' && state.targets === null) commands.deployments();
  },

  select(slot) {
    state.selected = slot;
    commands.redraw();
  },

  /** Analyst or Engineer. The engine keeps the choice for the person (state.js::setMode). */
  async mode(wanted) {
    const to = typeof wanted === 'string' ? wanted : commands.table().mode.to;
    await act.setMode(to, user);
    if (to === 'analyst' && (state.screen === 'model' || state.screen === 'release')) state.screen = 'design';
    commands.redraw();
  },

  /** Save now. The save runs the level-1 checks and answers with them, so this is also « check ». */
  async save() {
    if (refused(commands.table().save)) return false;
    if (!state.dirty) {
      const said = act.saveState();
      toast(said.reason || said.label, { kind: said.kind === 'bad' ? 'bad' : 'plain' });
      return true;
    }
    return act.save();
  },

  undo: () => (refused(commands.table().undo) ? false : act.undo('undo')),
  redo: () => (refused(commands.table().redo) ? false : act.undo('redo')),
  removeChart: slot => act.removeChart(typeof slot === 'string' ? slot : state.selected),
  resetLayout: () => act.resetLayout(),

  /** Open the dashboard this draft is built as, in this tab: the person who asked for it owns it in DEV. */
  preview() {
    const command = commands.table().preview;
    if (refused(command)) return;
    window.location.assign(state.payload.project.dashboard);
  },

  /** Submit for review: settle the draft, refuse while its checks fail, show what changed and take a note,
   *  commit, follow the run, and draw the page again from what the engine then says. It replaces both the
   *  separate « check the draft » and « commit » entries: a save already checks, and the commit IS the move
   *  to In review. */
  async submit() {
    // someone who may not edit is told so before anything is saved
    if (refused(commands.table().save)) return false;
    if (!(await act.settle())) {
      toast(t('Nothing was submitted: your unsaved changes could not be saved first.'), { kind: 'bad', seconds: 0 });
      return false;
    }
    const found = act.problems();
    if (found.length) {
      // the engine's mark_ready would refuse it too, about ninety seconds later; this says why now, in the
      // words of the first problem rather than as a count
      toast(t('Nothing was submitted: {why}', { why: found[0] }), { kind: 'bad', seconds: 0 });
      commands.redraw();
      return false;
    }
    // the flags as the engine reads them after that save: a first save is what makes Submit possible
    await act.refreshed();
    if (refused(commands.table().submit)) return false;
    let fresh = null;
    try { fresh = await api.studio(); } catch (problem) { fresh = null; }
    const changed = ((fresh || state.payload).diff || []);
    const answer = await sheet({
      title: t('Submit for review'),
      lead: t('A reviewer will see this version, its checks and your note. It stays in Draft until it is sent.'),
      items: changed.length ? changed : [t('Nothing changed against the last version.')],
      fields: [{ name: 'note', label: t('A note for the reviewer'), kind: 'textarea',
        placeholder: t('What does this version change, and why?') }],
      confirm: t('Submit') });
    if (!answer) return false;
    let ended = null;
    try {
      const started = await api.commit(answer.note || '');
      toast(t('Checking and committing the draft…'), { seconds: 4 });
      ended = await follow(started.run_id);
      toast(ended.status === 'succeeded' ? t('Submitted: the version awaits a reviewer.')
        : t('The submission failed: {why}', { why: ended.error || ended.status }),
      { kind: ended.status === 'succeeded' ? 'good' : 'bad', seconds: 0 });
    } catch (problem) {
      toast(t('Nothing was submitted: {why}', { why: problem.message }), { kind: 'bad', seconds: 0 });
    } finally {
      await reload();
    }
    return Boolean(ended && ended.status === 'succeeded');
  },

  /** Approve the version for UAT or for PROD. The engine binds the decision to the version and its package's
   *  sha256, and refuses (409) when either changed since the page was drawn. PROD asks for a comment and the
   *  person's password (a step-up the engine checks against Superset and keeps nothing of). `given` is what
   *  the review panel already asked: { comment, step_up } — then no second sheet is shown. */
  async approve(target, given = null) {
    const table = commands.table();
    const command = target === 'PROD' ? table.approveProd : target === 'UAT' ? table.approveUat : table.approve;
    if (refused(command)) return false;
    const bound = act.decisionOf();
    if (!bound || !bound.sha256) {
      toast(t('This version cannot be reviewed: it has no package.'), { kind: 'bad', seconds: 0 });
      return false;
    }
    const prod = command.target === 'PROD';
    const answer = given || await sheet({
      title: command.label,
      lead: prod ? t('Approving {v} for PROD lets the release manager publish it to its audience. Nothing is '
        + 'published now.', { v: bound.version })
        : t('Approving {v} for UAT puts it in UAT at once, where its testers see it.', { v: bound.version }),
      items: [t('Version {v}', { v: bound.version }), t('Package sha256 {sha}', { sha: bound.sha256 })],
      fields: [{ name: 'comment', label: t('Comment'), kind: 'textarea', required: prod },
        ...(prod ? [{ name: 'step_up', label: t('Your password'), kind: 'password', required: true }] : [])],
      confirm: t('Approve') });
    if (!answer) return false;
    const wanted = { target: command.target, sha256: bound.sha256, comment: answer.comment || '' };
    if (prod) wanted.confirm = true;
    if (answer.step_up) wanted.step_up = answer.step_up;
    return decide(() => api.approve(bound.version, wanted),
      prod ? t('{v} is approved for PROD, waiting to be published.', { v: bound.version })
        : t('{v} is approved and in UAT.', { v: bound.version }));
  },

  /** Send the version back, with a comment — always required: the person who made it reads why. */
  async reject(comment) {
    if (refused(commands.table().reject)) return false;
    const bound = act.decisionOf();
    if (!bound || !bound.sha256) {
      toast(t('This version cannot be reviewed: it has no package.'), { kind: 'bad', seconds: 0 });
      return false;
    }
    let said = typeof comment === 'string' ? comment.trim() : '';
    if (!said) {
      const answer = await sheet({ title: t('Send back'),
        lead: t('{v} goes back to Draft, and the person who submitted it sees your comment.', { v: bound.version }),
        fields: [{ name: 'comment', label: t('Why is it sent back?'), kind: 'textarea', required: true }],
        confirm: t('Send back'), kind: 'danger' });
      if (!answer) return false;
      said = answer.comment;
    }
    return decide(() => api.reject(bound.version, { sha256: bound.sha256, comment: said }),
      t('{v} is sent back.', { v: bound.version }));
  },

  /** Publish to PROD, or to another Superset: the release manager's, after a reviewer approved it. A run,
   *  followed until it ends; the password is asked every time. `given` is { step_up } from the panel. */
  async publish(target, given = null) {
    const command = commands.table().publish;
    const to = typeof target === 'string' && target ? target : command.target;
    if (refused({ ...command, ...act.publishTo(to) })) return false;
    const bound = act.decisionOf();
    if (!bound || !bound.sha256) {
      toast(t('This version cannot be published: it has no package.'), { kind: 'bad', seconds: 0 });
      return false;
    }
    const answer = given || await sheet({
      title: t('Publish to {target}', { target: to }),
      lead: t('Publishing {v} to {target} makes it what its audience sees. The package is checked again '
        + 'before anything moves.', { v: bound.version, target: to }),
      items: [t('Version {v}', { v: bound.version }), t('Package sha256 {sha}', { sha: bound.sha256 }),
        ...(bound.approved_by ? [t('Approved for PROD by {who}', { who: bound.approved_by })] : [])],
      fields: [{ name: 'step_up', label: t('Your password'), kind: 'password', required: true }],
      confirm: t('Publish') });
    if (!answer) return false;
    return decide(() => api.publish(bound.version, { target: to, sha256: bound.sha256, step_up: answer.step_up }),
      t('{v} is published to {target}.', { v: bound.version, target: to }));
  },

  /** The review panel, in place of the copilot. It is its own module, loaded when it is opened: a person
   *  who never reviews never loads it, and a page where it cannot load still works — and says so. */
  async review() {
    state.review = true;
    commands.redraw();
    await mountReview();
  },

  async tiles() {
    const waiting = toast('Photographing the dashboard — every chart runs its own query…', { seconds: 0 });
    try {
      state.payload.pictures = await api.tiles();
      toast('Tiles taken.', { kind: 'good' });
    } catch (problem) {
      toast(`The tiles could not be taken: ${problem.message}`, { kind: 'bad', seconds: 0 });
    } finally {
      waiting.remove();
      commands.redraw();
    }
  },

  async propose(request) {
    const asked = (request || '').trim();
    if (!asked) return;
    state.said.push({ who: 'person', text: asked });
    state.thinking = true;
    state.proposal = null;
    commands.redraw();
    try {
      // the copilot reads the SAVED draft: what has not been saved yet is saved first, or nothing is asked
      if (!(await act.settle())) {
        state.said.push({ who: 'studio', text: NOT_ASKED });
        return;
      }
      const made = await api.propose(asked);
      state.proposal = made;
      state.said.push({ who: 'studio', text: made.answer || made.summary
        || (made.unresolved || []).join(' ') || 'nothing is proposed' });
    } catch (problem) {
      state.said.push({ who: 'studio', text: problem.message });
      toast(problem.message, { kind: 'bad' });
    } finally {
      state.thinking = false;
      commands.redraw();
    }
  },

  async compose(wanted) {
    state.thinking = true;
    commands.redraw();
    try {
      if (!(await act.settle())) {
        toast(NOT_ASKED, { kind: 'bad' });
        return;
      }
      const made = await api.compose(wanted);
      state.proposal = made;
      state.said.push({ who: 'person', text: `add ${wanted.metric} on ${wanted.slot}` });
      state.said.push({ who: 'studio', text: made.summary || (made.unresolved || []).join(' ') });
      if (!made.spec) toast((made.unresolved || []).join(' '), { kind: 'bad', seconds: 0 });
    } catch (problem) {
      toast(problem.message, { kind: 'bad', seconds: 0 });
    } finally {
      state.thinking = false;
      commands.redraw();
    }
  },

  /** A chart's content changed from the inspector's own controls. It is the same proposal the words and the
   *  gallery produce — shown in the copilot, applied by hand — because changing what a chart measures is
   *  checked, not typed. */
  async alter(wanted) {
    state.thinking = true;
    state.copilot = true;
    commands.redraw();
    try {
      if (!(await act.settle())) {
        toast(NOT_ASKED, { kind: 'bad' });
        return;
      }
      const made = await api.alter(wanted);
      state.proposal = made;
      // an empty field is one taken away — "broken down by: none" — and is said so, not as a blank
      state.said.push({ who: 'person', text: Object.entries(wanted)
        .filter(([name]) => name !== 'slot')
        .map(([name, value]) => `${name} → ${value === '' ? 'none' : value}`).join(', ')
        + ` on ${wanted.slot}` });
      state.said.push({ who: 'studio', text: made.summary || (made.unresolved || []).join(' ') });
      if (!made.spec) toast((made.unresolved || []).join(' '), { kind: 'bad', seconds: 9 });
    } catch (problem) {
      toast(problem.message, { kind: 'bad', seconds: 0 });
    } finally {
      state.thinking = false;
      commands.redraw();
    }
  },

  /** Where a version may be published, and where it has been: what the Versions screen lists. */
  async deployments() {
    try {
      const [targets, done] = await Promise.all([api.targets(), api.deployments()]);
      state.targets = targets;
      state.deployments = done;
    } catch (problem) {
      state.targets = state.targets || [];
      toast(problem.message, { kind: 'bad' });
    }
    commands.redraw();
  },

  /** The report a run left: the checks only a run can make. Engineer mode's Versions screen reads it. */
  async report() {
    try {
      state.report = await api.report();
    } catch (problem) {
      toast(problem.message, { kind: 'bad' });
    }
    commands.redraw();
  },

  async changes() {
    try {
      state.changes = await api.changes();
    } catch (problem) {
      toast(problem.message, { kind: 'bad' });
    }
    commands.redraw();
  },

  /** Everything the workspace can do, by name, for this mode. It offers no command the panes do not, and
   *  none the engine would refuse: a disabled command is left out, and the bar gives its reason. */
  palette() {
    const table = commands.table();
    const engineer = state.mode === 'engineer';
    const shown = command => command.enabled && command.modes.includes(state.mode);
    const free = state.payload.free_slots || [];
    const from = (id, run, keys, where = t('Do')) => ({ where, label: table[id].label, keys, run,
      when: shown(table[id]) });
    const entries = [
      from('save', commands.save, '⌘S'),
      from('submit', commands.submit),
      from('preview', commands.preview),
      from('undo', commands.undo, '⌘Z'),
      from('redo', commands.redo, '⇧⌘Z'),
      from('mode', () => commands.mode(table.mode.to), null, t('View')),
      // the decisions sit on top of either mode: whoever may take one is offered it
      { where: t('Decide'), label: table.approveUat.label, run: () => commands.approve('UAT'),
        when: table.approveUat.enabled },
      { where: t('Decide'), label: table.approveProd.label, run: () => commands.approve('PROD'),
        when: table.approveProd.enabled },
      { where: t('Decide'), label: table.reject.label, run: () => commands.reject(), when: table.reject.enabled },
      { where: t('Decide'), label: table.publish.label, run: () => commands.publish(), when: table.publish.enabled },
      { where: t('Decide'), label: table.review.label, run: commands.review, when: table.review.enabled },
      // Engineer mode's own. Discard is shown in Analyst too, but in the ⋯ menu, behind its sheet: the
      // Analyst palette is the short list ADR 0026 gives it, and nothing else
      { ...from('discard', commands.discard), when: engineer && shown(table.discard) },
      from('resetLayout', commands.resetLayout),
      { where: t('Do'), label: table.removeChart.label, keys: '⌫', run: () => commands.removeChart(),
        when: engineer && table.removeChart.enabled },
      from('export', commands.export_),
      { where: t('Do'), label: t('Add a chart'), keys: 'a', run: () => commands.gallery(),
        when: engineer && act.editable() && free.length > 0 },
      { where: t('Do'), label: t('Take the tiles again'), run: commands.tiles, when: engineer },
      { where: t('View'), label: t('Dark or light'), run: () => { theme(themeNow() === 'dark' ? 'light' : 'dark');
        commands.redraw(); }, when: engineer },
      { where: t('View'), label: t('Keyboard shortcuts'), keys: '?', run: commands.help, when: engineer },
      ...[['design', t('The builder')], ['model', t('The data')], ['release', t('The versions')]]
        .map(([screen, label]) => ({ where: t('Go to'), label, run: () => commands.screen(screen), when: engineer })),
      ...act.rows().flatMap(row => row.slots.map(place => ({
        where: t('Chart'), label: act.title(place.id), run: () => commands.select(place.id), when: engineer }))),
      ...free.map(slot => ({ where: t('Free slot'), label: `${t('Add a chart')} · ${slot.purpose} · ${slot.slot}`,
        run: () => commands.gallery(slot.slot), when: engineer && act.editable() })),
    ];
    palette(entries.filter(entry => entry.when));
  },

  export_(wanted) {
    if (refused(commands.table().export)) return;
    const versions = (state.payload.versions || []).filter(version => version.package);
    const latest = (typeof wanted === 'string' && versions.find(one => one.version === wanted))
      || versions[versions.length - 1];
    if (!latest) {
      toast(t('No version of this project has a package yet.'), { kind: 'bad' });
      return;
    }
    window.open(api.packageUrl(latest.version), '_blank', 'noopener');
    toast(`Downloading the package of version ${latest.version}: the immutable file it was cut as.`,
      { seconds: 9 });
  },

  /** Throw the draft away, after a sheet that names what is kept. */
  async discard() {
    if (refused(commands.table().discard)) return false;
    const version = state.payload.project.version;
    const answer = await sheet({ title: t('Discard draft'),
      lead: t('The draft, and every change saved in it since the last submitted version, is thrown away.'),
      items: [version ? t('Kept: version {v}, as it was committed.', { v: version })
        : t('Kept: the specification this project started from.'),
      t('Kept: what Superset holds now — nothing in Superset changes.')],
      confirm: t('Discard'), kind: 'danger' });
    if (!answer) return false;
    try {
      await api.drop();
      toast(t('The draft is gone. The last committed version is kept, and so is what Superset holds.'),
        { kind: 'good' });
    } catch (problem) {
      toast(problem.message, { kind: 'bad', seconds: 0 });
    } finally {
      await reload();
    }
    return true;
  },

  /** Open a governed dataset on the Data Modeling screen: its columns, its dbt model, its tests. Neither
   *  call reads a row of it — one is the registry's metadata, the other is dbt's own graph. */
  async openAsset(dataset) {
    if (!dataset) return;
    state.screen = 'model';
    state.modelAsset = dataset;
    if (!['datasets', 'metrics', 'lineage', 'tests'].includes(state.modelTab)) state.modelTab = 'overview';
    commands.redraw();
    if (state.schema[dataset] === undefined) {
      try {
        state.schema[dataset] = await api.dataset(dataset);
      } catch (problem) {
        state.schema[dataset] = null;
        toast(problem.message, { kind: 'bad' });
      }
      commands.redraw();
    }
    if (state.lineage[dataset] === undefined) await commands.lineage(dataset);
  },

  async lineage(dataset) {
    try {
      state.lineage[dataset] = await api.lineage(dataset);
    } catch (problem) {
      state.lineage[dataset] = null;
      toast(problem.message, { kind: 'bad' });
    }
    commands.redraw();
  },
};

/** Follow a run until it ends — a commit or a publication — and resolve to how it ended. A run that cannot
 *  be read three times in a row is said as failed to read, not as failed: the engine may still finish it,
 *  and the reload that follows shows where it stands. */
async function follow(id) {
  state.run = { id, status: 'running', steps: [] };
  commands.redraw();
  let misses = 0;
  for (let polled = 0; polled < 480; polled += 1) {
    await sleep(2500);
    try {
      state.run = await api.run(id);
      misses = 0;
    } catch (problem) {
      misses += 1;
      if (misses >= 3) {
        state.run = { id, status: 'unknown', error: problem.message, steps: [] };
        break;
      }
    }
    commands.redraw();
    if (state.run.status !== 'running') break;
  }
  return state.run;
}

/** A decision: sent, its run followed when it has one, and the page drawn again from the engine whatever
 *  happened — a 409 (« this version changed since you opened it »), a 429, or a 5xx included — so what is
 *  on the screen is never the version the engine just refused. */
async function decide(call, done) {
  state.deciding = true;
  commands.redraw();
  try {
    const said = await call();
    if (said && said.run_id) {
      const ended = await follow(said.run_id);
      toast(ended.status === 'succeeded' ? done : `${ended.error || ended.status}`,
        { kind: ended.status === 'succeeded' ? 'good' : 'bad', seconds: 0 });
      return ended.status === 'succeeded';
    }
    toast(done, { kind: 'good', seconds: 9 });
    return true;
  } catch (problem) {
    toast(problem.message, { kind: 'bad', seconds: 0 });
    return false;
  } finally {
    state.deciding = false;
    await reload();
  }
}

/* ── the review panel ────────────────────────────────────────────────────────────────────────────────────
 * Mounted from review.js with what it needs and nothing more: the payload, the client, the sheet, the toast,
 * and a way to draw the page again. The commands go too, so its buttons are these same refusing, binding,
 * reloading commands and not a second copy of them. If the module cannot be loaded, the panel says that
 * reviewing is not available and offers nothing — never a button that would go nowhere.
 */
let reviewHost = null;

function hostForReview() {
  const inside = el.querySelector('[data-pane="review"]');
  if (inside) return inside;
  if (!reviewHost) {
    reviewHost = node('aside', { class: 'ss-review', 'data-pane': 'review', role: 'complementary',
      'aria-label': t('Review'), style: 'position: fixed; right: 0; top: 56px; bottom: 0; width: min(400px, 100vw); '
        + 'overflow: auto; z-index: 900; background: var(--ss-surface); color: var(--ss-text); '
        + 'border-left: 1px solid var(--ss-border); box-shadow: var(--ss-shadow-lg); padding: 16px; '
        + 'font: 13px/1.55 Inter, -apple-system, system-ui, sans-serif' });
  }
  if (!reviewHost.isConnected) document.body.appendChild(reviewHost);
  return reviewHost;
}

async function mountReview() {
  if (!state.review || !state.payload) return;
  const host = hostForReview();
  const frame = node('div', {});
  const head = node('div', { style: 'display: flex; align-items: center; gap: 8px; margin-bottom: 10px' },
    node('strong', { text: t('Review') }), node('span', { style: 'flex: 1' }),
    node('button', { type: 'button', class: 'ss-btn', 'data-weight': 'quiet', 'aria-label': t('Close'), text: '✕',
      on: { click: () => { state.review = false; host.remove(); commands.redraw(); } } }));
  host.textContent = '';
  if (host === reviewHost) host.appendChild(head);
  host.appendChild(frame);
  try {
    const module = await import('./review.js');
    const mount = module.mount || module.default;
    if (typeof mount !== 'function') throw new Error('review.js has no mount');
    await mount(frame, { payload: state.payload, api, sheet, toast, refresh: reload, commands });
  } catch (error) {
    frame.textContent = '';
    frame.appendChild(node('p', { class: 'ss-note', 'data-review-state': 'unavailable',
      text: t('Reviewing is not available') }));
  }
}

/* ── the keyboard: every move the mouse can make ─────────────────────────────────────────────────────────── */
function neighbour(by) {
  const slots = act.rows().flatMap(row => row.slots.map(place => place.id));
  if (!slots.length) return;
  const at = slots.indexOf(state.selected);
  state.selected = slots[(at + by + slots.length) % slots.length] || slots[0];
  commands.redraw();
}

shortcuts({
  'mod+k': () => commands.palette(),
  'mod+K': () => commands.palette(),
  '?': () => view.help(),
  'mod+s': () => { commands.save(); },
  'mod+z': () => { commands.undo(); },
  'mod+shift+z': () => { commands.redo(); },
  'mod+shift+Z': () => { commands.redo(); },
  Escape: () => { if (isOpen()) close(); else { state.selected = null; commands.redraw(); } },
  ArrowLeft: () => neighbour(-1),
  ArrowRight: () => neighbour(1),
  // a move the engine does not serve is refused with its reason (state.js::moveAllowed), not silently ignored
  'shift+ArrowLeft': () => (state.selected ? act.moveWithin(state.selected, -1) : false),
  'shift+ArrowRight': () => (state.selected ? act.moveWithin(state.selected, 1) : false),
  'shift+ArrowUp': () => (state.selected ? act.moveRow(act.rowOf(state.selected).row, -1) : false),
  'shift+ArrowDown': () => (state.selected ? act.moveRow(act.rowOf(state.selected).row, 1) : false),
  // nothing selected: the key is left to the page
  Backspace: () => (state.selected ? commands.removeChart(state.selected) : false),
  a: () => commands.gallery(),
  // the screens, in the rail's own order; the last two are Engineer mode's
  '1': () => commands.screen('design'),
  '2': () => commands.screen('ai'),
  '3': () => commands.screen('model'),
  '4': () => commands.screen('release'),
  '/': () => { const box = document.getElementById('ss-search'); if (box) box.focus(); },
});

// any control drawn with data-review — the bar's « Review » button, a row of the Projects page carried
// through ?review=1 — opens the review panel
el.addEventListener('click', event => {
  const hit = event.target && event.target.closest ? event.target.closest('[data-review]') : null;
  if (!hit || hit === el) return;
  event.preventDefault();
  commands.review();
});

/* ── opening ─────────────────────────────────────────────────────────────────────────────────────────────── */
async function load() {
  const payload = await api.studio();
  act.hold(payload);
  // the mode is read once, when the page opens; after that it is the person's switch that decides
  if (!state.modeKnown) await act.readMode(payload, user);
  if (state.mode !== 'engineer' && (state.screen === 'model' || state.screen === 'release')) state.screen = 'design';
  state.run = state.run && state.run.status === 'running' ? state.run : null;
  commands.redraw();
  if (state.review) await mountReview();
}

/** Draw the page again from the engine. Never throws: a page that cannot be read again says so, and what
 *  it showed before stays on the screen. */
async function reload() {
  try {
    await load();
    return true;
  } catch (problem) {
    toast(`This project could not be read again: ${problem.message}`, { kind: 'bad', seconds: 0 });
    return false;
  }
}

async function start() {
  theme();
  act.wire(api, commands.redraw);
  // On a narrow screen the side panes are drawers, closed to begin with: a canvas squeezed into a third of
  // a laptop's width is worse than no canvas at all (§47.1).
  if (window.innerWidth < 1240) {
    state.explorer = false;
    state.copilot = false;
  }
  commands.redraw();
  try {
    await load();
  } catch (problem) {
    state.loading = false;
    el.textContent = '';
    el.appendChild(node('div', { class: 'ss-callout', 'data-kind': 'bad', style: 'margin: 16px', text:
      `This project could not be opened: ${problem.message}` }));
    return;
  }
  // ?review=1 (the « Waiting on you » row of Projects), or the page's own data-review: the panel at once
  let asked = el.dataset.review === '1' || el.dataset.review === 'true';
  try { asked = asked || new URLSearchParams(window.location.search).get('review') === '1'; } catch (error) { /* */ }
  if (asked) await commands.review();
  // the governed lists, after the workspace is on the screen: the canvas does not wait for them
  try { state.datasets = await api.datasets(); } catch (problem) { state.datasets = []; }
  try { state.metrics = await api.metrics(); } catch (problem) { state.metrics = []; }
  commands.redraw();
}

// the bar wraps differently as the window changes, and the drawers start below it
let wide = window.innerWidth >= 1240;
window.addEventListener('resize', () => {
  const now = window.innerWidth >= 1240;
  if (now !== wide) {
    wide = now;
    // closed because the screen was narrow, and back when it is not: a pane a person closed at full width
    // and then narrowed past is no reason to leave them with one pane when they widen again.
    state.explorer = now;
    state.copilot = now;
  }
  if (state.payload) commands.redraw();
});

window.addEventListener('beforeunload', event => {
  if (state.dirty) { event.preventDefault(); event.returnValue = ''; }
});

start();
