/* Drawing the Studio: a header, the canvas, one inspector and the copilot — and, in Engineer mode, the data
 * and the versions (ADR 0026, « Two modes »).
 *
 * Everything here reads `state` and draws it; nothing here decides what may be done. Whether a control is
 * drawn at all is the payload's `may_*` flags, read through state.js's command table, and a control that the
 * engine would refuse is not drawn as a button that answers 403 — its reason is printed in words instead. A
 * MODE decides what is shown, never what is allowed: Analyst and Engineer read the same flags.
 *
 * ANALYST (the default) is the header (the step, the switch, Preview, the save state, Submit for review, ⋯),
 * the canvas drawn at the template's own widths, one inspector, and the copilot. ENGINEER adds the inspector's
 * data fields, the Filters, Interactions and Parameters tabs, the moves the engine serves (allowed_moves), the
 * Data screen and the Versions screen. A reviewer's Review panel takes the copilot's place in either mode.
 *
 * A redraw rebuilds the page; a text field commits on `change`, so typing is never interrupted by one, and
 * what had the focus is given it back.
 */
import * as act from './state.js';
import { state } from './state.js';
import { KEYS, button, close, field, icon, locale, modal, node, pair, select, t, theme, themeNow, toast }
  from './ui.js';

const BASE = '/extensions/sharpsight/bi';
// a yes or a no written into a data- attribute: node() drops a false, and « no » is what the stylesheet colours
const flag = value => String(Boolean(value));

/* ── the words this file adds ─────────────────────────────────────────────────────────────────────────────
 * ui.js holds the Studio's French for the sentences the commands say; these are the ones only the drawing
 * says. The English sentence is the key, as there, so an untranslated one is still shown, in English.
 */
const FR = {
  'Projects': 'Projets',
  'Draft': 'Brouillon',
  'In review': 'En revue',
  'Live · UAT': 'En ligne · UAT',
  'Live · PROD': 'En ligne · PROD',
  'Superseded': 'Remplacée',
  'Superseded by {v}': 'Remplacée par {v}',
  'Waiting for a reviewer': 'En attente d’un relecteur',
  'Checking…': 'Contrôle en cours…',
  'Not submitted yet': 'Pas encore soumise',
  'Gate: {gate}': 'Étape du moteur : {gate}',
  'Builder': 'Construction',
  'Data': 'Données',
  'Versions': 'Versions',
  'More': 'Plus',
  'All commands': 'Toutes les commandes',
  'Design': 'Conception',
  'Filters': 'Filtres',
  'Interactions': 'Interactions',
  'Parameters': 'Paramètres',
  'Canvas': 'Canevas',
  '+ Add a chart here': '+ Ajouter un graphique ici',
  'A {purpose} chart goes here': 'Un graphique « {purpose} » va ici',
  'no picture yet': 'pas encore de vignette',
  'Title': 'Titre',
  'Description': 'Description',
  'Top N': 'Top N',
  'Owner': 'Propriétaire',
  'The dashboard': 'Le tableau de bord',
  'Select a chart on the canvas to change it.': 'Sélectionnez un graphique du canevas pour le modifier.',
  'Where this number comes from': 'D’où vient ce chiffre',
  'Open in Data models': 'Ouvrir dans Modèles de données',
  'Reading where it comes from…': 'Lecture de son origine…',
  'The engine could not say where this number comes from.': 'Le moteur n’a pas pu dire d’où vient ce chiffre.',
  'metric': 'métrique',
  'dataset': 'jeu de données',
  'dbt model': 'modèle dbt',
  'source': 'source',
  'seed': 'seed',
  'certified': 'certifié',
  'not certified': 'non certifié',
  'tests passed': 'tests réussis',
  'tests failed': 'tests en échec',
  'tests warned': 'tests en avertissement',
  'tests not run': 'tests non exécutés',
  'no tests': 'aucun test',
  'Add a chart here': 'Ajouter un graphique ici',
  'What it shows': 'Ce qu’il montre',
  'Choose a metric…': 'Choisissez une métrique…',
  'Add to dashboard': 'Ajouter au tableau de bord',
  'Asking the engine for that chart…': 'Demande de ce graphique au moteur…',
  'Copilot': 'Copilote',
  'Ask for a change in your own words, then press Enter.': 'Demandez une modification avec vos mots, puis Entrée.',
  'Ask': 'Demander',
  'Reading…': 'Lecture…',
  'Clear': 'Effacer',
  'Type what you want changed, then press Enter.': 'Tapez ce que vous voulez changer, puis Entrée.',
  'Not understood': 'Pas compris',
  'Try one of these:': 'Essayez par exemple :',
  'Proposed': 'Proposé',
  'An answer': 'Une réponse',
  'Apply to the draft': 'Appliquer au brouillon',
  'This would not pass the checks, so it cannot be applied:': 'Cela ne passerait pas les contrôles, et ne peut donc pas être appliqué :',
  'Everything is saved.': 'Tout est enregistré.',
  'Everything is saved, and the last save’s checks passed.': 'Tout est enregistré, et les contrôles du dernier enregistrement sont passés.',
  'What the last save’s checks found': 'Ce qu’ont trouvé les contrôles du dernier enregistrement',
  'Fix these, then save: Submit for review is offered once the checks pass.':
    'Corrigez-les, puis enregistrez : la soumission est proposée quand les contrôles passent.',
  'Read only': 'Lecture seule',
  'You may read this dashboard and not change it.': 'Vous pouvez lire ce tableau de bord, pas le modifier.',
  'You may read this dashboard and not change it: {why}': 'Vous pouvez lire ce tableau de bord, pas le modifier : {why}',
  'This layout cannot be committed as it is: {why}': 'Cette disposition ne peut pas être validée en l’état : {why}',
  'Working — step {n} of {of}{now}': 'En cours — étape {n} sur {of}{now}',
  'Done.': 'Terminé.',
  'It failed: {why}': 'Échec : {why}',
  'Breakdown': 'Ventilation',
  'Chart type': 'Type de graphique',
  'Metric': 'Métrique',
  'Dataset': 'Jeu de données',
  'Time grain': 'Granularité',
  'Order': 'Ordre',
  '— none —': '— aucune —',
  'Move earlier on its row': 'Avancer sur sa ligne',
  'Move later on its row': 'Reculer sur sa ligne',
  'Move this row up': 'Monter cette ligne',
  'Move this row down': 'Descendre cette ligne',
  'Versions of this dashboard': 'Versions de ce tableau de bord',
  'This project has no version yet: Submit for review makes the first one.':
    'Ce projet n’a pas encore de version : « Soumettre pour revue » crée la première.',
  'History': 'Historique',
  'Approvals': 'Approbations',
  'Contributors': 'Contributeurs',
  'Package': 'Paquet',
  'no package': 'pas de paquet',
  'What changed': 'Ce qui change',
  'What Superset holds now': 'Ce que Superset détient',
  'Compare with Superset': 'Comparer avec Superset',
  'The last run’s report': 'Le rapport de la dernière exécution',
  'Reading the report…': 'Lecture du rapport…',
  'Publish': 'Publier',
  'No other Superset is configured for this kit.': 'Aucun autre Superset n’est configuré pour ce kit.',
  'Checks of the last save': 'Contrôles du dernier enregistrement',
  'Columns': 'Colonnes',
  'Lineage': 'Lignage',
  'Tests': 'Tests',
  'Metrics': 'Métriques',
  'Datasets': 'Jeux de données',
  'Components': 'Composants',
  'Templates': 'Modèles',
  'Outline': 'Plan',
};

function say(text, values = {}) {
  const own = locale() === 'fr' ? FR[text] : null;
  if (!own) return t(text, values);
  return own.replace(/\{(\w+)\}/g, (whole, name) => (values[name] === undefined ? whole : String(values[name])));
}

/* ── the page ────────────────────────────────────────────────────────────────────────────────────────────── */
let drawn = null;     // the commands of the last draw: what a fetch that ends later redraws with

export function draw(el, client, commands) {
  drawn = { el, client, commands };
  const where = window.scrollY;
  // what had the focus is given it back, with its caret, as long as it has an id
  const had = document.activeElement;
  const hadId = had && had.id && el.contains(had) ? had.id : null;
  const caret = hadId && typeof had.selectionStart === 'number' ? had.selectionStart : null;
  el.textContent = '';
  el.dataset.mode = state.mode === 'engineer' ? 'engineer' : 'analyst';
  if (state.loading || !state.payload) {
    el.appendChild(skeleton());
    return;
  }
  // the Data and Versions screens are Engineer mode's, and the copilot is not a screen of its own: it is the
  // pane beside the canvas (the « 2 » key puts the caret in it)
  if (state.screen === 'ai') {
    state.screen = 'design';
    setTimeout(() => { const box = document.getElementById('ss-ask'); if (box) box.focus(); }, 0);
  }
  if (state.mode !== 'engineer' && (state.screen === 'model' || state.screen === 'release')) state.screen = 'design';
  const table = commands.table();
  autoReview(table, commands);
  const top = header(table, commands);
  el.appendChild(top);
  banners(el, table, commands);
  el.appendChild(({ model: dataScreen, release: versionsScreen }[state.screen] || builderScreen)(client, commands,
    table));
  window.scrollTo(0, where);
  if (hadId) {
    const back = document.getElementById(hadId);
    if (back) {
      back.focus({ preventScroll: true });
      if (caret !== null && typeof back.setSelectionRange === 'function') {
        try { back.setSelectionRange(caret, caret); } catch (error) { /* a field that has no caret */ }
      }
    }
  }
}

const redraw = () => { if (drawn) drawn.commands.redraw(); };

/** A reviewer with a decision to take is shown the Review panel at once, in place of the copilot — once per
 *  page: closing it is a choice the next redraw respects. */
let reviewOffered = false;
function autoReview(table, commands) {
  if (reviewOffered || state.review || !table.review.enabled) return;
  reviewOffered = true;
  setTimeout(() => commands.review(), 0);
}

function skeleton() {
  return node('div', { class: 'ss-layout', 'data-screen': 'loading' },
    node('div', { class: 'ss-skeleton', style: 'height: 460px' }),
    node('div', { class: 'ss-skeleton', style: 'height: 320px' }));
}

/* ── the three steps (ADR 0026) ──────────────────────────────────────────────────────────────────────────
 * The engine maps its ten gates to three steps once (models.py, STEP) and writes `step`, `step_detail` and
 * `gate` into the payload. An engine that does not write them yet is read through the same table, so the page
 * never shows a raw gate as the step.
 */
const STEP_OF = { DRAFT: 'Draft', AI_GENERATED: 'Draft', VALIDATING: 'Draft', VALIDATION_FAILED: 'Draft',
  UAT_FAILED: 'Draft', READY_FOR_REVIEW: 'In review', APPROVED_FOR_UAT: 'Live · UAT', UAT: 'Live · UAT',
  APPROVED_FOR_PROD: 'Live · UAT', PROD: 'Live · PROD' };
const DETAIL_OF = { READY_FOR_REVIEW: 'Waiting for a reviewer', VALIDATING: 'Checking…',
  AI_GENERATED: 'Checking…', APPROVED_FOR_PROD: 'approved for PROD, waiting to be published' };

function stepOf(holder, latest = null) {
  const gate = holder.gate || holder.status || null;
  // an older version still waiting in review was replaced by a newer one: a display rule, not a gate
  const newer = holder.superseded_by || (gate === 'READY_FOR_REVIEW' && latest && holder.version
    && holder.version !== latest ? latest : null);
  if (newer && !holder.step) return { step: 'Superseded', detail: say('Superseded by {v}', { v: newer }), gate };
  const step = holder.step || STEP_OF[gate] || 'Draft';
  return { step, detail: holder.step_detail ? say(holder.step_detail) : DETAIL_OF[gate] ? say(DETAIL_OF[gate]) : '', gate };
}

const stepKind = step => (/^Live/.test(step) ? 'live' : step === 'In review' ? 'review'
  : /^Superseded/.test(step) ? 'old' : 'draft');

function stepChip(found, engineer) {
  const shown = /^Superseded/.test(found.step) ? say('Superseded') : say(found.step);
  // the raw gate is Engineer mode's, on hover only
  return node('span', { class: 'ss-step', 'data-step': stepKind(found.step),
    title: engineer && found.gate ? say('Gate: {gate}', { gate: found.gate }) : null, text: shown });
}

/* ── the header ──────────────────────────────────────────────────────────────────────────────────────────
 * What the dashboard is, where it stands, and the few things a person does to it. Every button here does
 * what its label says; one the engine would refuse is drawn disabled, with the engine's sentence beside it.
 */
function links() {
  try {
    const held = document.getElementById('sharpsight-links');
    if (held) return JSON.parse(held.textContent || '[]') || [];
    return JSON.parse(document.getElementById('sharpsight-studio').dataset.links || '[]');
  } catch (error) {
    return [];
  }
}

/** A primary control the engine may refuse: the button, and — when it is refused — the reason, as text. */
function reasoned(control, command) {
  if (command.enabled) return control;
  control.disabled = true;
  control.setAttribute('aria-describedby', `${control.dataset.command}-why`);
  return node('span', { class: 'ss-reasoned' }, control,
    node('span', { class: 'ss-why', id: `${control.dataset.command}-why`, text: command.reason }));
}

function header(table, commands) {
  const p = state.payload;
  const project = p.project || {};
  const engineer = state.mode === 'engineer';
  const editable = act.editable();
  const found = stepOf(project);
  const back = links().find(one => one.name === 'Projects');

  const title = node('div', { class: 'ss-title' },
    node('div', { class: 'ss-crumb' },
      back ? node('a', { class: 'ss-crumb-link', href: back.href, text: say('Projects') }) : null,
      back ? node('span', { class: 'ss-dim', text: '/' }) : null,
      node('h1', { text: project.title || project.dashboard_title || project.project_id })),
    node('div', { class: 'ss-stepline' }, stepChip(found, engineer),
      project.version ? node('span', { class: 'ss-faint', text: `v${project.version}` }) : null,
      found.detail ? node('span', { class: 'ss-detail', text: found.detail }) : null));

  const actions = node('div', { class: 'ss-actions' });
  actions.appendChild(modeSwitch(table, commands));
  if (engineer) actions.appendChild(screens(commands));
  actions.appendChild(reasoned(button(table.preview.label, commands.preview,
    { 'data-command': 'preview', title: t('Preview') }), table.preview));
  // the Review panel, when it was closed and a decision still waits: the page's [data-review] handler opens it
  if (table.review.enabled && !state.review) {
    actions.appendChild(node('button', { type: 'button', class: 'ss-btn', 'data-review': '1',
      'data-command': 'review', text: t('Review') }));
  }
  if (editable) {
    const said = act.saveState();
    actions.appendChild(node('button', { type: 'button', class: 'ss-btn ss-savestate', 'data-command': 'save',
      'data-kind': said.kind, title: said.reason || said.label, text: said.label,
      on: { click: () => saveState(commands) } }));
    actions.appendChild(reasoned(button(table.submit.label, commands.submit,
      { 'data-weight': 'primary', 'data-command': 'submit' }), table.submit));
  }
  actions.appendChild(moreMenu(table, commands, engineer, editable));
  return node('div', { class: 'ss-bar' }, title, node('span', { class: 'ss-spacer' }), actions);
}

/** The save state is a button: « Save » saves now; « Saved · N problems ▸ » lists them; « Saved · checks
 *  passed » says so. It never does nothing. */
function saveState(commands) {
  if (state.dirty || state.saving) {
    commands.save();
    return;
  }
  const found = act.problems();
  if (found.length) {
    modal({ title: say('What the last save’s checks found'),
      body: node('div', {},
        node('ul', { class: 'ss-problems' }, found.map(one => node('li', { text: one }))),
        node('p', { class: 'ss-note', text: say('Fix these, then save: Submit for review is offered once the '
          + 'checks pass.') })),
      footer: [button(t('Close'), close, { 'data-weight': 'primary' })] });
    return;
  }
  const passed = state.checks && state.checks.summary && state.checks.summary.passed;
  toast(passed ? say('Everything is saved, and the last save’s checks passed.') : say('Everything is saved.'),
    { kind: passed ? 'good' : 'plain' });
}

function modeSwitch(table, commands) {
  const engineer = state.mode === 'engineer';
  return node('button', { type: 'button', class: 'ss-modeswitch', role: 'switch', 'aria-checked': engineer,
    'data-command': 'mode', 'aria-label': `${t('Analyst')} | ${t('Engineer')}`, title: table.mode.label,
    on: { click: () => commands.mode(table.mode.to) } },
  node('span', { 'data-on': flag(!engineer), text: t('Analyst') }),
  node('span', { 'data-on': flag(engineer), text: t('Engineer') }));
}

/** Engineer mode's three screens: the builder, the data, the versions. */
function screens(commands) {
  const now = state.screen === 'model' || state.screen === 'release' ? state.screen : 'design';
  return node('div', { class: 'ss-screens', role: 'tablist', 'aria-label': say('Builder') },
    [['design', say('Builder')], ['model', say('Data')], ['release', say('Versions')]].map(([key, label]) =>
      node('button', { type: 'button', role: 'tab', 'aria-selected': now === key, text: label, disabled: now === key,
        on: { click: () => commands.screen(key) } })));
}

/* The ⋯ menu: Discard draft, behind its sheet, and the keyboard card; Engineer adds the palette, the theme
 * and the tiles. It closes when something in it is chosen, or anywhere else is clicked. */
let menuWired = false;
function moreMenu(table, commands, engineer, editable) {
  if (!menuWired) {
    menuWired = true;
    document.addEventListener('click', event => {
      if (state.menu && !(event.target.closest && event.target.closest('.ss-menuwrap'))) {
        state.menu = false;
        redraw();
      }
    });
  }
  const pick = run => () => { state.menu = false; redraw(); run(); };
  const items = [];
  if (editable) {
    items.push(table.discard.enabled
      ? node('button', { type: 'button', role: 'menuitem', 'data-kind': 'danger', text: table.discard.label,
        on: { click: pick(() => commands.discard()) } })
      : node('div', { class: 'ss-menu-off', role: 'menuitem', 'aria-disabled': true },
        node('span', { text: table.discard.label }), node('span', { class: 'ss-why', text: table.discard.reason })));
  }
  if (engineer) {
    items.push(node('button', { type: 'button', role: 'menuitem', on: { click: pick(() => commands.palette()) } },
      node('span', { text: say('All commands') }), node('span', { class: 'ss-key', text: '⌘K' })));
    if (table.undo.enabled) {
      items.push(node('button', { type: 'button', role: 'menuitem', on: { click: pick(() => commands.undo()) } },
        node('span', { text: table.undo.label }), node('span', { class: 'ss-key', text: '⌘Z' })));
    }
    if (table.redo.enabled) {
      items.push(node('button', { type: 'button', role: 'menuitem', on: { click: pick(() => commands.redo()) } },
        node('span', { text: table.redo.label }), node('span', { class: 'ss-key', text: '⇧⌘Z' })));
    }
    items.push(node('button', { type: 'button', role: 'menuitem', text: t('Take the tiles again'),
      on: { click: pick(() => commands.tiles()) } }));
    items.push(node('button', { type: 'button', role: 'menuitem', text: t('Dark or light'),
      on: { click: pick(() => theme(themeNow() === 'dark' ? 'light' : 'dark')) } }));
  }
  items.push(node('button', { type: 'button', role: 'menuitem', on: { click: pick(() => help()) } },
    node('span', { text: t('Keyboard shortcuts') }), node('span', { class: 'ss-key', text: '?' })));
  return node('div', { class: 'ss-menuwrap' },
    node('button', { type: 'button', class: 'ss-btn', 'data-weight': 'quiet', 'data-command': 'more',
      'aria-haspopup': 'menu', 'aria-expanded': Boolean(state.menu), 'aria-label': say('More'), title: say('More'),
      text: '⋯', on: { click: () => { state.menu = !state.menu; redraw(); } } }),
    state.menu ? node('div', { class: 'ss-menu', role: 'menu' }, items) : null);
}

/* ── what the page says above everything else: one sentence each ────────────────────────────────────────── */
function banners(el, table, commands) {
  const project = state.payload.project || {};
  if (!act.editable()) {
    // one sentence: the engine's reason when it gave one, and no second sentence repeating the first
    const generic = t('You may not edit this project.');
    const why = table.save.reason && table.save.reason !== generic ? table.save.reason : '';
    el.appendChild(node('p', { class: 'ss-callout ss-readonly', 'data-readonly': '1', role: 'note',
      text: project.held ? (why || project.step_detail || generic)
        : why ? say('You may read this dashboard and not change it: {why}', { why: why.replace(/\.$/, '') }) + '.'
          : say('You may read this dashboard and not change it.') }));
  }
  const placing = (state.payload.problems || []).filter(Boolean);
  if (placing.length && act.editable()) {
    el.appendChild(node('p', { class: 'ss-callout', 'data-kind': 'bad',
      text: say('This layout cannot be committed as it is: {why}', { why: placing.join('; ') }) }));
  }
  if (state.run) el.appendChild(runBanner(commands));
}

function runBanner(commands) {
  const run = state.run;
  const steps = run.steps || [];
  const done = steps.filter(step => step.status === 'done' || step.status === 'skipped').length;
  const now = steps.filter(step => step.status === 'running').map(step => step.title || step.key).join(', ');
  const kind = run.status === 'running' ? 'info' : run.status === 'succeeded' ? 'good' : 'bad';
  return node('div', { class: 'ss-callout ss-run', 'data-kind': kind },
    run.status === 'running' ? node('span', { class: 'ss-wait' }) : null,
    node('span', { text: run.status === 'running'
      ? say('Working — step {n} of {of}{now}', { n: done, of: steps.length || '…', now: now ? `: ${now}` : '' })
      : run.status === 'succeeded' ? say('Done.') : say('It failed: {why}', { why: run.error || run.status }) }),
    run.status !== 'running' ? button(t('Reload'), commands.reload, { 'data-weight': 'quiet' }) : null);
}

/* ── reading the specification for people: titles, never slot ids ─────────────────────────────────────── */
const metricOf = id => (state.metrics || []).find(one => one.id === id) || null;
const datasetOf = id => (state.datasets || []).find(one => one.id === id) || null;
const words = id => String(id || '').split('.').pop().replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
const metricName = id => (metricOf(id) || {}).name || words(id);

function chartTitle(slot) {
  const own = act.component(slot) || {};
  const said = act.described(slot);
  if (own.title || said.title) return own.title || said.title;
  // no title of its own: what it measures, and how — two charts of one metric must not read the same
  const what = metricName(own.metric || said.metric);
  const by = own.dimension || said.dimension;
  const purpose = purposeOf(slot);
  if (by && by !== 'date') return `${what} · ${words(by).toLowerCase()}`;
  return purpose && purpose !== 'kpi' ? `${what} · ${purpose}` : what || t('Chart');
}

const templateOf = () => state.payload.template || {};
const purposeOf = slot => ((templateOf().slots || {})[slot] || {}).purpose || '';

function sectionOfSlot(slot) {
  const template = templateOf();
  const row = (template.rows || []).find(one => (one.slots || []).some(place => place.id === slot));
  return row ? act.sectionOfRow(row.row) : null;
}

/** The template's slots that hold no chart: computed from the specification on the page, so the count is
 *  right after every apply, not only after the next read of the payload. */
function freeSlots() {
  const held = new Set((state.spec.components || []).map(one => one.slot));
  const listed = state.payload.free_slots || [];
  return Object.entries(templateOf().slots || {}).filter(([slot]) => !held.has(slot)).map(([slot, defined]) =>
    listed.find(one => one.slot === slot) || { slot, purpose: defined.purpose, accepts: defined.accepts || [],
      mandatory: Boolean(defined.mandatory), section: sectionOfSlot(slot) });
}

/* ── the builder ──────────────────────────────────────────────────────────────────────────────────────── */
const AREAS = [['design', 'Design'], ['filters', 'Filters'], ['interactions', 'Interactions'],
  ['parameters', 'Parameters']];

function builderScreen(client, commands, table) {
  const engineer = state.mode === 'engineer';
  const area = engineer ? (state.area && AREAS.some(([key]) => key === state.area) ? state.area : 'design') : 'design';
  const middle = node('div', { class: 'ss-middle' });
  if (engineer) {
    middle.appendChild(node('div', { class: 'ss-areas', role: 'tablist', 'aria-label': say('Design') },
      AREAS.map(([key, label]) => node('button', { type: 'button', role: 'tab', text: say(label),
        'aria-selected': area === key, disabled: area === key, on: { click: () => { state.area = key; redraw(); } } }))));
  }
  middle.appendChild(({ filters: filtersArea, interactions: interactionsArea, parameters: parametersArea }[area]
    || canvas)(client, commands, table));
  return node('div', { class: 'ss-layout', 'data-screen': 'design', 'data-mode': engineer ? 'engineer' : 'analyst' },
    engineer ? leftPane(commands) : null, middle, rightPane(client, commands, table));
}

/* The canvas, drawn at Fit: the template's own widths, row by row, and its heights scaled to the pane. It is
 * not a renderer — a tile is a photograph of the chart Superset drew, or its kind and what it measures. */
const SCALE = 0.55;

function canvasRows() {
  const template = templateOf();
  const held = new Set((state.spec.components || []).map(one => one.slot));
  const own = Array.isArray(state.spec.layout) && state.spec.layout.length;
  const rows = [];
  if (!own) {
    // the template's layout: every slot where the template puts it, filled or not
    (template.rows || []).forEach(row => rows.push({ row: row.row, height: row.height,
      slots: row.slots.map(place => ({ id: place.id, width: place.width, empty: !held.has(place.id) })) }));
    return rows;
  }
  // the project's own layout, and each row's empty slots after what it holds
  const drawnRows = act.rows();
  drawnRows.forEach(row => {
    const defined = (template.rows || []).find(one => one.row === row.row);
    const empty = defined ? defined.slots.filter(place => !held.has(place.id)) : [];
    rows.push({ row: row.row, height: row.height, slots: [...row.slots.map(place => ({ ...place, empty: false })),
      ...empty.map(place => ({ id: place.id, width: place.width, empty: true }))] });
  });
  (template.rows || []).forEach((row, at) => {
    if (rows.some(one => one.row === row.row)) return;
    rows.splice(Math.min(at, rows.length), 0, { row: row.row, height: row.height,
      slots: row.slots.filter(place => !held.has(place.id)).map(place => ({ ...place, empty: true })) });
  });
  return rows;
}

function canvas(client, commands, table) {
  const engineer = state.mode === 'engineer';
  const template = templateOf();
  const unit = (template.grid || {}).row_unit_px || 8;
  const sections = template.sections || [];
  const inner = node('div', { class: 'ss-canvas', style: `--cols: ${(template.grid || {}).columns || 12}` });
  inner.appendChild(node('div', { class: 'ss-canvas-head' },
    node('h2', { text: (state.spec.dashboard || {}).title || '' }),
    node('div', { class: 'ss-chipbar' }, (state.spec.filters || []).map(column => {
      const option = (state.payload.filter_options || []).find(one => one.column === column) || {};
      return node('span', { class: 'ss-filterchip', text: option.label || words(column) });
    }))));
  const announced = new Set();
  const rows = canvasRows();
  rows.forEach((row, at) => {
    const section = sections.find(one => (one.rows || []).includes(row.row));
    if (section && section.title && !announced.has(section.id)) {
      announced.add(section.id);
      inner.appendChild(node('div', { class: 'ss-section-title', text: section.title }));
    }
    inner.appendChild(node('div', { class: 'ss-rowblock' },
      engineer ? rowBar(row, at, rows.length) : null, rowNode(row, unit, client, commands)));
  });
  const reset = table.resetLayout;
  return node('section', { class: 'ss-card ss-canvas-card', 'aria-label': say('Canvas') },
    engineer ? node('header', {},
      node('span', { text: state.payload.layout_of === 'specification' || (state.spec.layout || []).length
        ? 'Canvas · this project’s layout' : 'Canvas · the template’s layout' }),
      node('span', { class: 'ss-spacer' }),
      act.editable() ? reasoned(button(reset.label, commands.resetLayout, { 'data-command': 'reset',
        'data-weight': 'quiet' }), reset) : null) : null,
    node('div', { class: 'ss-body' }, inner));
}

/** The row moves the engine serves for this row, and nothing else (layout.allowed_moves). */
function rowBar(row, at, count) {
  if (!act.editable() || row.slots.every(place => place.empty)) return null;
  const up = at > 0 && act.moveAllowed('order_rows', null, state.payload, { row: row.row, direction: 'up' }).enabled;
  const down = at < count - 1
    && act.moveAllowed('order_rows', null, state.payload, { row: row.row, direction: 'down' }).enabled;
  if (!up && !down) return null;
  return node('div', { class: 'ss-rowbar' },
    up ? node('button', { type: 'button', text: `↑ ${say('Move this row up')}`,
      on: { click: () => act.moveRow(row.row, -1) } }) : null,
    down ? node('button', { type: 'button', text: `↓ ${say('Move this row down')}`,
      on: { click: () => act.moveRow(row.row, 1) } }) : null);
}

function rowNode(row, unit, client, commands) {
  const height = Math.max(72, Math.round(row.height * unit * SCALE));
  const made = node('div', { class: 'ss-row', 'data-row': row.row, style: `--hpx: ${height}px` });
  // a drop is offered only where the engine serves moving a chart to another row
  if (state.mode === 'engineer' && act.moveAllowed('move_to_row', null).enabled) {
    made.addEventListener('dragover', event => { event.preventDefault(); made.dataset.over = 'true'; });
    made.addEventListener('dragleave', () => { delete made.dataset.over; });
    made.addEventListener('drop', event => {
      event.preventDefault();
      delete made.dataset.over;
      act.drop(event.dataTransfer.getData('text/plain'), row.row);
    });
  }
  const free = new Set(freeSlots().map(one => one.slot));
  row.slots.forEach(place => {
    if (!place.empty) {
      made.appendChild(tile(place, height, client, commands));
    } else if (act.editable() && free.has(place.id)) {
      made.appendChild(node('button', { type: 'button', class: 'ss-empty', 'data-slot': place.id,
        style: `--w: ${place.width}`, 'aria-pressed': state.adding === place.id,
        title: say('A {purpose} chart goes here', { purpose: purposeOf(place.id) }),
        on: { click: () => { state.selected = null; state.adding = place.id; state.addFor = null; redraw(); } } },
      say('+ Add a chart here')));
    } else {
      // where nothing is drawn and nothing may be added here: the space the dashboard leaves, and no control
      made.appendChild(node('div', { class: 'ss-hole', style: `--w: ${place.width}`, 'aria-hidden': 'true' }));
    }
  });
  return made;
}

function tile(place, height, client, commands) {
  const slot = place.id;
  const own = act.component(slot) || {};
  const said = act.described(slot);
  const taken = state.payload.pictures;
  const shot = taken && taken.slots && taken.slots[slot];
  const uncertified = said.governance && said.governance.metric_certified === false;
  const movable = state.mode === 'engineer' && act.editable() && act.moveAllowed('move_to_row', slot).enabled;
  const name = chartTitle(slot);
  return node('article', { class: 'ss-tile', style: `--w: ${place.width}`, 'data-slot': slot,
    'aria-selected': state.selected === slot, tabindex: '0', role: 'button', 'aria-label': name,
    draggable: movable, on: {
      // a second click on the chosen chart lets it go, and the inspector is the dashboard's again
      click: () => { state.adding = null; commands.select(state.selected === slot ? null : slot); },
      // Enter or Space on a focused tile selects it; focus alone does not, or a redraw would move the focus
      keydown: event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); state.adding = null; commands.select(slot); }
      },
      dragstart: event => { if (movable) event.dataTransfer.setData('text/plain', `slot:${slot}`); },
    } },
  node('header', {}, node('strong', { text: name }), node('span', { class: 'ss-spacer' }),
    uncertified ? node('span', { class: 'ss-cert', 'data-certified': 'false', text: `⚠ ${say('not certified')}` })
      : null),
  shot
    ? node('img', { class: 'ss-shot', src: client.picture(slot, taken.taken_at), loading: 'lazy',
      alt: name, style: `height: ${height}px` })
    : node('div', { class: 'ss-shot-missing', style: `height: ${height}px` },
      icon(own.type || 'other', { class: 'ss-kind-icon' }),
      node('span', { text: metricName(own.metric) }),
      node('span', { class: 'ss-faint', text: say('no picture yet') })));
}

/* ── the right pane: the inspector, and the copilot or the Review panel ───────────────────────────────── */
// The Review panel is mounted by studio.js into the node with data-pane="review". It is the same node on every
// redraw, so what review.js drew in it stays drawn when the rest of the page is drawn again.
let reviewHost = null;
function reviewPane() {
  if (!reviewHost) {
    reviewHost = node('section', { class: 'ss-card ss-reviewpane', 'data-pane': 'review', 'aria-label': t('Review') });
  }
  return reviewHost;
}

function rightPane(client, commands, table) {
  const pane = node('div', { class: 'ss-pane ss-stack' }, inspector(client, commands));
  if (state.review) {
    pane.appendChild(node('div', { class: 'ss-reviewhead' }, node('strong', { text: t('Review') }),
      node('span', { class: 'ss-spacer' }),
      act.editable() ? button(say('Copilot'), () => { state.review = false; redraw(); },
        { 'data-weight': 'quiet', title: say('Copilot') }) : null));
    pane.appendChild(reviewPane());
  } else if (act.editable()) {
    pane.appendChild(copilot(commands));
  }
  return pane;
}

function inspector(client, commands) {
  if (state.adding && act.editable() && freeSlots().some(one => one.slot === state.adding)) return addPanel(commands);
  if (state.selected && act.component(state.selected)) return chartPanel(client, commands);
  return dashboardPanel(commands);
}

function dashboardPanel() {
  const header = state.spec.dashboard || {};
  const editable = act.editable();
  const engineer = state.mode === 'engineer';
  const body = node('div', { class: 'ss-body' });
  if (editable) {
    body.appendChild(field(say('Title'), node('input', { id: 'ss-in-dtitle', value: header.title || '', maxlength: 120,
      on: { change: event => act.setDashboard('title', event.target.value) } })));
    body.appendChild(field(say('Description'), node('textarea', { id: 'ss-in-ddesc', rows: 3, maxlength: 500,
      on: { change: event => act.setDashboard('description', event.target.value) } }, header.description || '')));
    if (engineer) {
      body.appendChild(field(say('Owner'), node('input', { id: 'ss-in-downer', value: header.owner || '',
        maxlength: 80, on: { change: event => act.setDashboard('owner', event.target.value) } })));
      body.appendChild(field('Brand', select((state.spec.theme || {}).brand || '',
        [['', 'SharpSight'], 'sharpsight', 'inwi'], value => act.setDashboard('brand', value),
        { id: 'ss-in-brand' })));
    }
  } else {
    body.appendChild(node('ul', { class: 'ss-gov' }, pair(say('Title'), header.title),
      pair(say('Description'), header.description)));
  }
  if (engineer) {
    const security = state.payload.security || {};
    body.appendChild(node('ul', { class: 'ss-gov', style: 'margin-top: 8px' },
      pair('Template', `${templateOf().id} v${templateOf().version}`),
      pair('May open it', (security.audience || []).join(', ')),
      pair('Row-level rules', (security.row_rules || []).length)));
  }
  body.appendChild(node('p', { class: 'ss-note', text: say('Select a chart on the canvas to change it.') }));
  return node('section', { class: 'ss-card ss-inspector', 'aria-label': say('The dashboard') },
    node('header', {}, node('span', { text: say('The dashboard') })), body);
}

function chartPanel(client, commands) {
  const slot = state.selected;
  const own = act.component(slot) || {};
  const said = act.described(slot);
  const editable = act.editable();
  const engineer = state.mode === 'engineer';
  const body = node('div', { class: 'ss-body' });
  const options = own.options || {};
  if (editable) {
    body.appendChild(field(say('Title'), node('input', { id: 'ss-in-title', value: own.title || '', maxlength: 80,
      placeholder: chartTitle(slot), on: { change: event => act.setField(slot, 'title', event.target.value) } })));
    body.appendChild(field(say('Description'), node('textarea', { id: 'ss-in-desc', rows: 2, maxlength: 300,
      on: { change: event => act.setField(slot, 'description', event.target.value) } }, own.description || '')));
    if (['bar', 'table', 'pie'].includes(own.type)) {
      body.appendChild(field(say('Top N'), node('input', { id: 'ss-in-top', type: 'number', min: 1, max: 1000,
        value: options.row_limit || '', on: { change: event => act.setField(slot, 'row_limit', event.target.value) } })));
    }
  } else {
    body.appendChild(node('ul', { class: 'ss-gov' }, pair(say('Title'), chartTitle(slot)),
      pair(say('Description'), own.description), pair(say('Metric'), metricName(own.metric))));
  }
  if (engineer && editable) dataFields(body, slot, own, said, commands);
  if (engineer && editable) positionMoves(body, slot);
  body.appendChild(whereFrom(slot, own, commands));
  if (editable && act.mayBeEmpty(slot)) {
    body.appendChild(node('div', { class: 'ss-inspector-foot' },
      button(t('Remove chart'), () => commands.removeChart(slot), { 'data-command': 'remove' })));
  }
  return node('section', { class: 'ss-card ss-inspector', 'aria-label': chartTitle(slot) },
    node('header', {}, node('span', { class: 'ss-inspector-title', text: chartTitle(slot) }),
      node('span', { class: 'ss-spacer' }),
      engineer ? node('span', { class: 'ss-faint', text: purposeOf(slot) }) : null), body);
}

/* Engineer's data fields: what a chart MEASURES is the registry's, so none of them edits the draft. Each
 * asks for a proposal, shown under the field it came from, and applied — or not — by hand. */
function dataFields(body, slot, own, said, commands) {
  const proposal = state.proposal && state.alterFor === slot ? state.proposal : null;
  const inline = (proposal && proposal.inline) || {};
  const under = name => (inline[name] ? node('div', { class: 'ss-inline', 'data-accepted': flag(inline[name].accepted),
    text: inline[name].says }) : null);
  const ask = (name, value) => { state.alterFor = slot; commands.alter({ slot, [name]: value }); };
  const metric = metricOf(own.metric) || {};
  const metrics = (state.metrics || []).map(one => [one.id, `${one.name || one.id}${one.certified ? '' : ` (${say('not certified')})`}`]);
  const dimensions = [...new Set([own.dimension, ...(metric.dimensions || [])])].filter(Boolean);
  const datasets = (state.datasets || []).map(one => [one.id, `${one.id}${one.certified ? '' : ` (${say('not certified')})`}`]);
  const group = node('div', { class: 'ss-datafields' });
  group.appendChild(field(say('Metric'), node('div', {}, select(own.metric || '', metrics.length ? metrics : [own.metric || ''],
    value => ask('metric', value), { id: 'ss-in-metric', disabled: state.thinking }), under('metric'))));
  if (!['big_number', 'histogram'].includes(own.type)) {
    group.appendChild(field(say('Breakdown'), node('div', {}, select(own.dimension || '',
      [['', say('— none —')], ...dimensions], value => ask('dimension', value),
      { id: 'ss-in-dimension', disabled: state.thinking }), under('dimension'))));
  }
  if ((said.accepts || []).length > 1) {
    group.appendChild(field(say('Chart type'), node('div', {}, select(own.type, said.accepts, value => ask('type', value),
      { id: 'ss-in-type', disabled: state.thinking }), under('type'))));
  }
  group.appendChild(field(say('Dataset'), node('div', {}, select(own.dataset || '', datasets.length ? datasets : [own.dataset || ''],
    value => ask('dataset', value), { id: 'ss-in-dataset', disabled: state.thinking }), under('dataset'))));
  if (['line', 'area'].includes(own.type)) {
    group.appendChild(field(say('Time grain'), select((own.options || {}).time_grain || '',
      [['', say('— none —')], 'P1D', 'P1W', 'P1M'], value => act.setField(slot, 'time_grain', value),
      { id: 'ss-in-grain' })));
  }
  if (['bar', 'table'].includes(own.type)) {
    group.appendChild(field(say('Order'), select((own.options || {}).sort || '', [['', say('— none —')], 'desc', 'asc'],
      value => act.setField(slot, 'sort', value), { id: 'ss-in-sort' })));
  }
  if (proposal) group.appendChild(proposalCard(proposal, commands, { compact: true }));
  body.appendChild(group);
}

/** Along its row: only the moves the engine serves for this chart (layout.allowed_moves). */
function positionMoves(body, slot) {
  const row = act.rowOf(slot);
  if (!row) return;
  const offered = direction => (state.payload.allowed_moves || []).some(one => one && one.move === 'order_in_row'
    && one.direction === direction && (one.slot === slot || (Array.isArray(one.slots) && one.slots.includes(slot))));
  const left = offered('left');
  const right = offered('right');
  if (!left && !right) return;
  body.appendChild(node('div', { class: 'ss-moves' },
    left ? button(`← ${say('Move earlier on its row')}`, () => act.moveWithin(slot, -1), { 'data-weight': 'quiet' }) : null,
    right ? button(`${say('Move later on its row')} →`, () => act.moveWithin(slot, 1), { 'data-weight': 'quiet' }) : null));
}

/* « Add a chart here »: pick what it shows, the engine proposes the chart, « Add to dashboard » takes it. */
function addPanel(commands) {
  const slot = state.adding;
  const free = freeSlots().find(one => one.slot === slot) || {};
  const body = node('div', { class: 'ss-body' });
  const proposal = state.proposal && state.addFor === slot ? state.proposal : null;
  const metrics = (state.metrics || []).map(one => [one.id, `${one.name || one.id}${one.certified ? '' : ` (${say('not certified')})`}`]);
  body.appendChild(field(say('What it shows'), select(state.addMetric && state.addFor === slot ? state.addMetric : '',
    [['', say('Choose a metric…')], ...metrics], value => {
      if (!value) return;
      state.addFor = slot;
      state.addMetric = value;
      commands.compose({ slot, metric: value });
    }, { id: 'ss-in-add', disabled: state.thinking })));
  if (state.thinking && state.addFor === slot) {
    body.appendChild(node('p', { class: 'ss-note' }, node('span', { class: 'ss-wait' }),
      ` ${say('Asking the engine for that chart…')}`));
  }
  if (proposal) {
    body.appendChild(proposalCard(proposal, commands, { compact: true, applyLabel: say('Add to dashboard'),
      after: () => { state.adding = null; state.addFor = null; state.addMetric = null; } }));
  }
  return node('section', { class: 'ss-card ss-inspector', 'aria-label': say('Add a chart here') },
    node('header', {}, node('span', { text: say('Add a chart here') }), node('span', { class: 'ss-spacer' }),
      node('span', { class: 'ss-faint', text: free.purpose || '' })),
    body,
    node('div', { class: 'ss-inspector-foot' }, button(t('Cancel'), () => {
      state.adding = null; state.addFor = null; state.addMetric = null;
      if (proposal) state.proposal = null;
      redraw();
    }, { 'data-weight': 'quiet' })));
}

/* ── where a number comes from ────────────────────────────────────────────────────────────────────────────
 * One lineage call (GET /lineage/{kind}/{id}) for the inspector and the Data screen alike. An engine that does
 * not serve it yet is read through the dataset's own lineage (GET /datasets/{id}/lineage), which carries the
 * same dbt nodes and the same test results. A test's status is what dbt recorded — never assumed passed.
 */
const lineageAsked = {};
function lineageOf(kind, id) {
  const key = `${kind}:${id}`;
  if (lineageAsked[key] === undefined) {
    lineageAsked[key] = 'reading';
    fetch(`${BASE}/lineage/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`,
      { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(async answer => {
        let said = {};
        try { said = await answer.json(); } catch (error) { said = {}; }
        const found = said && said.result;
        lineageAsked[key] = answer.ok && found && (Array.isArray(found.chain) || Array.isArray(found.nodes)) ? found : null;
      })
      .catch(() => { lineageAsked[key] = null; })
      .finally(redraw);
  }
  return lineageAsked[key];
}

/** The dataset's own lineage (the older call), asked once. */
const fallbackAsked = new Set();
function datasetLineage(dataset, commands) {
  if (!dataset) return null;
  // on the Data screen, openAsset already asks it for the dataset it opened
  const opening = state.screen === 'model' && state.modelAsset === dataset;
  if (state.lineage[dataset] === undefined && !fallbackAsked.has(dataset) && !opening) {
    fallbackAsked.add(dataset);
    setTimeout(() => commands.lineage(dataset), 0);
  }
  return state.lineage[dataset] === undefined ? 'reading' : state.lineage[dataset];
}

function testsOf(tests) {
  if (tests && !Array.isArray(tests) && typeof tests === 'object' && tests.status) {
    return { status: tests.status, total: tests.total || 0, passed: tests.passed || 0, failed: tests.failed || 0,
      items: tests.items || tests.tests || [] };
  }
  const items = (Array.isArray(tests) ? tests : []).map(one => (typeof one === 'string'
    ? { name: one, status: 'not run' } : { name: one.name, status: String(one.status || 'not run').toLowerCase() }));
  const failed = items.filter(one => one.status === 'fail' || one.status === 'error').length;
  const warned = items.filter(one => one.status === 'warn').length;
  const passed = items.filter(one => one.status === 'pass' || one.status === 'success').length;
  const status = !items.length ? 'none' : failed ? 'fail' : passed + warned < items.length ? 'not run'
    : warned ? 'warn' : 'pass';
  return { status, total: items.length, passed, failed, items };
}

// a test's status as the stylesheet colours it: what dbt said, in four words
const statusOf = said => {
  const word = String(said || '').toLowerCase();
  if (word === 'pass' || word === 'success') return 'pass';
  if (word === 'fail' || word === 'error') return 'fail';
  if (word === 'warn') return 'warn';
  return 'none';
};

const TESTS_SAID = { pass: 'tests passed', fail: 'tests failed', warn: 'tests warned', 'not run': 'tests not run',
  none: 'no tests', 'no tests': 'no tests' };

function testBadge(tests) {
  if (!tests) return null;
  const found = testsOf(tests);
  const counted = found.total ? ` ${found.passed}/${found.total}` : '';
  return node('span', { class: 'ss-test', 'data-status': statusOf(found.status),
    text: `${say(TESTS_SAID[found.status] || 'tests not run')}${counted}` });
}

/** A chain, from either answer, as steps a person reads top to bottom: metric → dataset → dbt model → what
 *  the model is built from, down to its sources. */
function stepsOf(answer, own) {
  if (!answer || answer === 'reading') return null;
  const steps = [];
  if (Array.isArray(answer.chain)) {
    answer.chain.filter(one => !['dashboard', 'chart'].includes(one.kind)).forEach(one => steps.push(one));
    (answer.upstream || []).forEach(one => steps.push(one));
    return { steps, flags: answer.flags || [], model: answer.model || null,
      url: answer.data_models_url || null };
  }
  if (answer.dataset && typeof answer.dataset === 'object') {
    // the dataset kind: its node, its model's (among `nodes`), and what the model is built from
    steps.push(answer.dataset);
    const model = (answer.nodes || []).find(one => one.kind === 'model' && one.id === answer.model)
      || (typeof answer.model === 'object' ? answer.model : null);
    if (model) steps.push(model);
    (answer.upstream || []).forEach(one => steps.push(one));
    return { steps, flags: answer.flags || [], model: typeof answer.model === 'string' ? answer.model
      : (model || {}).id || null, url: answer.data_models_url || null };
  }
  // the dataset's own lineage: { model, nodes: [{ name, resource_type, relation, tests, depends_on }] }
  if (own && own.metric) {
    const metric = metricOf(own.metric) || { id: own.metric };
    steps.push({ kind: 'metric', id: metric.id, label: metric.name || words(metric.id), certified: metric.certified,
      expression: metric.expression, owner: metric.owner });
  }
  const dataset = datasetOf(answer.dataset || (own && own.dataset)) || { id: answer.dataset };
  if (dataset.id) {
    steps.push({ kind: 'dataset', id: dataset.id, label: dataset.name || dataset.id, certified: dataset.certified,
      relation: dataset.relation, owner: dataset.owner });
  }
  (answer.nodes || []).forEach(one => steps.push({ kind: one.resource_type || 'model', id: one.name, label: one.name,
    relation: one.relation, tests: one.tests || [], path: one.path, environment: one.environment }));
  return { steps, flags: [], model: answer.model || null, url: null };
}

function chainNode(steps, flags, model, url) {
  const list = node('ol', { class: 'ss-chain' }, steps.map(one => {
    const kind = one.kind === 'seed' ? 'seed' : one.kind;
    return node('li', { 'data-kind': kind, 'data-hidden': flag(one.hidden) },
      node('span', { class: 'ss-chain-kind', text: say(kind === 'model' ? 'dbt model' : kind) }),
      node('span', { class: 'ss-chain-name', text: one.label || one.id || one.name }),
      one.expression ? node('code', { class: 'ss-chain-sub', text: one.expression }) : null,
      !one.expression && one.relation ? node('span', { class: 'ss-chain-sub', text: String(one.relation).replace(/"/g, '') })
        : null,
      node('span', { class: 'ss-chain-marks' },
        typeof one.certified === 'boolean' && ['metric', 'dataset', 'model'].includes(kind)
          ? node('span', { class: 'ss-cert', 'data-certified': flag(one.certified),
            text: one.certified ? `✓ ${say('certified')}` : `○ ${say('not certified')}` }) : null,
        ['model', 'seed', 'source'].includes(kind) ? testBadge(one.tests || []) : null),
      one.note ? node('span', { class: 'ss-chain-note', text: one.note }) : null);
  }));
  const where = url || (model ? `/sharpsight/data-models/?model=${encodeURIComponent(model)}` : null);
  return node('div', {}, list,
    (flags || []).length ? node('ul', { class: 'ss-flags' }, flags.map(one => node('li', { text: one }))) : null,
    where ? node('a', { class: 'ss-btn', 'data-weight': 'quiet', href: where, 'data-command': 'data-models',
      text: say('Open in Data models') }) : null);
}

function whereFrom(slot, own, commands) {
  const project = state.payload.project.project_id;
  const asked = own.metric ? lineageOf('chart', `${project}:${slot}`) : null;
  let found = asked && asked !== 'reading' ? stepsOf(asked, own) : null;
  if (asked === null) {
    const older = datasetLineage(own.dataset, commands);
    found = older && older !== 'reading' ? stepsOf(older, own) : older === 'reading' ? 'reading' : null;
  }
  const box = node('div', { class: 'ss-where' }, node('h4', { text: say('Where this number comes from') }));
  if (asked === 'reading' || found === 'reading') {
    box.appendChild(node('p', { class: 'ss-note', text: say('Reading where it comes from…') }));
  } else if (!found || !found.steps.length) {
    box.appendChild(node('p', { class: 'ss-note', text: say('The engine could not say where this number comes from.') }));
  } else {
    box.appendChild(chainNode(found.steps, found.flags, found.model, found.url));
  }
  return box;
}

/* ── the copilot ──────────────────────────────────────────────────────────────────────────────────────────
 * It proposes and never changes anything by itself. It offers only the suggestions it recognises (the
 * engine writes them, and reads each one back before offering it), says « Not understood » with examples when
 * it does not understand, and shows Apply only when something is proposed.
 */
const MOVES_IN_WORDS = /\b(wider|narrower|taller|shorter|bigger|smaller|move .* (up|down|left|right))\b/i;

function chips() {
  // a layout move the engine does not serve would be refused: such a suggestion is not offered
  const sizes = act.moveAllowed('width').enabled || act.moveAllowed('height').enabled;
  return (state.payload.ask || []).filter(one => sizes || !MOVES_IN_WORDS.test(one));
}

function copilot(commands) {
  const body = node('div', { class: 'ss-body' });
  if (state.said.length) {
    body.appendChild(node('div', { class: 'ss-chat' }, state.said.map(said =>
      node('div', { class: 'ss-said', 'data-who': said.who, text: said.text }))));
  }
  const shown = state.proposal && !(state.alterFor && state.alterFor === state.selected)
    && !(state.addFor && state.addFor === state.adding) ? state.proposal : null;
  if (shown) body.appendChild(proposalCard(shown, commands));
  if (!shown && !state.thinking) {
    const offered = chips();
    if (offered.length) {
      body.appendChild(node('div', { class: 'ss-chips' }, offered.map(example =>
        node('button', { class: 'ss-chip', type: 'button', text: example, on: { click: () => commands.propose(example) } }))));
    }
  }
  const box = node('textarea', { class: 'ss-ask', rows: 2, id: 'ss-ask', 'aria-label': say('Copilot'),
    placeholder: say('Ask for a change in your own words, then press Enter.'), disabled: state.thinking,
    on: { keydown: event => {
      if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); ask(box.value, commands); }
    } } });
  body.appendChild(box);
  body.appendChild(node('div', { class: 'ss-askrow' },
    button(state.thinking ? say('Reading…') : say('Ask'), () => ask(box.value, commands),
      { 'data-command': 'ask', disabled: state.thinking }),
    state.said.length ? button(say('Clear'), () => { state.said = []; state.proposal = null; redraw(); },
      { 'data-weight': 'quiet' }) : null));
  return node('section', { class: 'ss-card ss-copilot', 'aria-label': say('Copilot') },
    node('header', {}, icon('ai', { class: 'ss-head-icon' }), node('span', { text: say('Copilot') })), body);
}

function ask(text, commands) {
  if (!String(text || '').trim()) {
    toast(say('Type what you want changed, then press Enter.'));
    const box = document.getElementById('ss-ask');
    if (box) box.focus();
    return;
  }
  commands.propose(text);
}

function proposalCard(made, commands, { compact = false, applyLabel = null, after = null } = {}) {
  const validation = made.validation || {};
  const failures = (validation.failures || []).map(String);
  const proposes = Boolean(made.spec) && (made.changes || []).length !== 0;
  const understood = made.understood !== false && (proposes || Boolean(made.answer));
  const dismiss = () => { state.proposal = null; if (after) after(); redraw(); };
  if (!understood) {
    const examples = (made.examples && made.examples.length ? made.examples : chips()).slice(0, 2);
    return node('div', { class: 'ss-proposal', 'data-kind': 'refused' },
      node('h4', { text: say('Not understood') }),
      (made.unresolved || []).length ? node('p', { class: 'ss-note', text: made.unresolved.join(' ') })
        : made.summary ? node('p', { class: 'ss-note', text: made.summary }) : null,
      examples.length && !compact ? node('div', {}, node('p', { class: 'ss-faint', text: say('Try one of these:') }),
        node('div', { class: 'ss-chips' }, examples.map(example => node('button', { class: 'ss-chip', type: 'button',
          text: example, on: { click: () => commands.propose(example) } })))) : null,
      node('div', { class: 'ss-askrow' }, button(t('Dismiss'), dismiss, { 'data-weight': 'quiet' })));
  }
  return node('div', { class: 'ss-proposal' },
    node('h4', { text: made.answer && !proposes ? say('An answer') : say('Proposed') }),
    made.answer ? node('p', { text: made.answer }) : null,
    (made.changes || []).length ? node('ul', { class: 'ss-changes' },
      made.changes.map(change => node('li', { text: change.says }))) : null,
    made.summary && !made.answer && !compact ? node('p', { class: 'ss-note', text: made.summary }) : null,
    (made.unresolved || []).length ? node('p', { class: 'ss-note', text: made.unresolved.join(' ') }) : null,
    failures.length ? node('div', { class: 'ss-callout', 'data-kind': 'bad' },
      node('div', { text: say('This would not pass the checks, so it cannot be applied:') }),
      failures.map(one => node('div', { text: one }))) : null,
    node('div', { class: 'ss-askrow' },
      proposes && validation.passed !== false
        ? button(applyLabel || say('Apply to the draft'), () => {
          act.apply(made);
          state.alterFor = null;
          if (after) after();
          redraw();
        }, { 'data-weight': 'primary', 'data-command': 'apply' }) : null,
      button(t('Dismiss'), dismiss, { 'data-weight': 'quiet' })));
}

/* ── Engineer: the left pane — components, the template, the outline ─────────────────────────────────── */
const LIBRARY = [['Charts', ['line', 'bar', 'area', 'pie', 'map', 'table', 'histogram']], ['KPIs', ['big_number']]];
const matches = text => !state.search || String(text || '').toLowerCase().includes(state.search.toLowerCase());

function leftPane(commands) {
  // the library is what may be ADDED: someone who may not edit is shown the template and the outline only
  const tabs = [...(act.editable() ? [['components', 'Components']] : []), ['templates', 'Templates'],
    ['outline', 'Outline']];
  const which = tabs.some(([key]) => key === state.pane) ? state.pane : tabs[0][0];
  const body = node('div', { class: 'ss-body' });
  body.appendChild(node('input', { class: 'ss-search', id: 'ss-search', type: 'search', value: state.search,
    placeholder: '/', 'aria-label': say(tabs.find(([key]) => key === which)[1]),
    on: { input: event => { state.search = event.target.value; redraw(); } } }));
  ({ components: componentsTab, templates: templatesTab, outline: outlineTab }[which])(body, commands);
  return node('section', { class: 'ss-card ss-pane ss-left' },
    node('header', {}, node('div', { class: 'ss-tabs', role: 'tablist' }, tabs.map(([key, label]) =>
      node('button', { type: 'button', role: 'tab', text: say(label), 'aria-selected': which === key,
        disabled: which === key, on: { click: () => { state.pane = key; redraw(); } } })))),
    body);
}

function shelf(body, title, cards) {
  if (!cards.length) return;
  body.appendChild(node('h3', { class: 'ss-group-head', text: title }));
  body.appendChild(node('div', { class: 'ss-cards' }, cards));
}

function componentsTab(body, commands) {
  const library = state.payload.visualizations || [];
  const free = freeSlots();
  const editable = act.editable();
  const card = kind => {
    const room = free.filter(one => (one.accepts || []).includes(kind.id));
    const installed = kind.status === 'available' || kind.status === undefined;
    const ready = installed && room.length && editable;
    return node('button', { class: 'ss-kind', type: 'button', 'data-kind': kind.id,
      'data-state': !installed ? 'absent' : room.length ? 'free' : 'full', disabled: !ready,
      title: !installed ? `${kind.id}: not installed in this BI engine` : room.length
        ? `${room.length} free: ${room.map(one => purposeOf(one.slot)).join(', ')}` : `no free slot takes a ${kind.id}`,
      on: { click: () => gallery(room[0].slot, kind.id, commands) } },
    icon(kind.id, { class: 'ss-kind-icon' }), node('span', { class: 'ss-kind-name', text: kind.id }),
    node('span', { class: 'ss-kind-state', text: !installed ? 'not installed' : `${room.length} free` }));
  };
  const named = new Set(LIBRARY.flatMap(([, kinds]) => kinds));
  LIBRARY.forEach(([family, kinds]) => shelf(body, family, kinds.map(id => library.find(one => one.id === id))
    .filter(kind => kind && matches(kind.id)).map(card)));
  shelf(body, 'Other charts', library.filter(kind => !named.has(kind.id) && matches(kind.id)).map(card));
  const options = (state.payload.filter_options || []).filter(one => matches(one.label) || matches(one.column));
  const used = state.spec.filters || [];
  if (editable) {
    shelf(body, say('Filters'), options.slice(0, 12).map(option => node('button', { class: 'ss-kind', type: 'button',
      'data-kind': option.role, 'data-state': used.includes(option.column) ? 'on' : 'free',
      'aria-pressed': used.includes(option.column),
      title: used.includes(option.column) ? `Take ${option.column} off the dashboard's filters`
        : `Put ${option.column} on the dashboard as a filter`,
      on: { click: () => act.setFilter(option.column, !used.includes(option.column)) } },
    icon(option.role === 'time' ? 'date' : 'dropdown', { class: 'ss-kind-icon' }),
    node('span', { class: 'ss-kind-name', text: option.label || option.column }),
    node('span', { class: 'ss-kind-state', text: used.includes(option.column) ? 'on' : 'add' }))));
  }
}

function templatesTab(body) {
  const template = templateOf();
  body.appendChild(node('div', { class: 'ss-panel' },
    node('h4', { text: `${template.name || template.id} · v${template.version}` }),
    node('ul', { class: 'ss-gov' }, pair('Id', template.id),
      pair('Grid', `${(template.grid || {}).columns || 12} columns`),
      pair('Sections', (template.sections || []).length),
      pair('Slots', Object.keys(template.slots || {}).length),
      pair(say('Filters'), `≤ ${(template.filters || {}).max || '—'}`))));
  (template.sections || []).forEach(section => {
    const slots = Object.entries(template.slots || {}).filter(([slot]) => sectionOfSlot(slot) === section.id)
      .filter(([slot, defined]) => matches(slot) || matches(defined.purpose));
    if (!slots.length) return;
    body.appendChild(node('div', { class: 'ss-panel' }, node('h4', { text: section.title || section.id }),
      node('ul', { class: 'ss-gov' }, slots.map(([slot, defined]) => pair(defined.purpose,
        `${(defined.accepts || []).join(', ')}${defined.mandatory ? ' · mandatory' : ''}`
        + `${(state.spec.components || []).some(one => one.slot === slot) ? '' : ' · free'}`)))));
  });
}

function outlineTab(body, commands) {
  const tree = node('ul', { class: 'ss-tree' });
  (templateOf().sections || []).forEach(section => {
    const charts = (state.spec.components || []).filter(one => sectionOfSlot(one.slot) === section.id
      && (matches(chartTitle(one.slot)) || matches(one.metric)));
    if (!charts.length) return;
    tree.appendChild(node('li', { class: 'ss-section-head', text: section.title || section.id }));
    charts.forEach(one => tree.appendChild(node('li', { class: 'ss-sub', 'aria-selected': state.selected === one.slot },
      node('button', { class: 'ss-name', type: 'button', text: chartTitle(one.slot),
        on: { click: () => { state.adding = null; commands.select(one.slot); } } }),
      node('span', { class: 'ss-cert', 'data-certified': flag((act.described(one.slot).governance || {}).metric_certified),
        text: '●' }))));
  });
  const free = freeSlots();
  tree.appendChild(node('h3', {}, node('span', { text: 'Free slots' }), node('span', { text: String(free.length) })));
  free.filter(one => matches(one.purpose)).forEach(one => tree.appendChild(node('li', { class: 'ss-sub' },
    act.editable() ? node('button', { class: 'ss-name', type: 'button', text: `${say('+ Add a chart here')} · ${one.purpose}`,
      on: { click: () => { state.selected = null; state.adding = one.slot; state.addFor = null; redraw(); } } })
      : node('span', { class: 'ss-name', text: one.purpose }),
    one.mandatory ? node('span', { class: 'ss-faint', text: 'mandatory' }) : null)));
  // a chart « parked » by an earlier Studio is still in the specification: said, so it is not lost
  const parked = (state.spec.sections || []).flatMap(section => section.parked || []);
  if (parked.length) {
    tree.appendChild(node('h3', {}, node('span', { text: 'Kept off the dashboard' }), node('span', { text: String(parked.length) })));
    parked.forEach(one => tree.appendChild(node('li', { class: 'ss-sub' },
      node('span', { class: 'ss-name', text: one.title || metricName(one.metric) }))));
  }
  body.appendChild(tree);
}

/* ── Engineer: the Filters, Interactions and Parameters tabs ─────────────────────────────────────────── */
function filtersArea() {
  const offered = state.payload.filter_options || [];
  const used = state.spec.filters || [];
  const template = templateOf();
  const filters = template.filters || { max: 0, allowed_roles: [] };
  const body = node('div', { class: 'ss-body' });
  body.appendChild(node('p', { class: 'ss-note', text: `${used.length} of ${filters.max} this template allows, in the `
    + `roles it permits (${(filters.allowed_roles || []).join(', ')}). A filter is a column of a dataset this dashboard `
    + 'already reads; one that is not on every dataset will not reach every chart.' }));
  if (!offered.length) {
    body.appendChild(node('p', { class: 'ss-callout', text: 'No column of this dashboard’s datasets may be filtered on '
      + 'under this template.' }));
  }
  body.appendChild(node('div', { class: 'ss-pick' }, offered.map(option => node('label', {},
    act.editable() ? node('input', { type: 'checkbox', checked: used.includes(option.column),
      on: { change: event => act.setFilter(option.column, event.target.checked) } })
      : node('span', { class: 'ss-cert', 'data-certified': flag(used.includes(option.column)), text: used.includes(option.column) ? '✓' : '○' }),
    node('span', { class: 'ss-what' }, node('strong', { text: option.label || option.column }),
      node('span', { class: 'ss-faint', text: ` ${option.column} · ${option.role}` }),
      node('div', { class: 'ss-faint', text: option.reaches_every_chart ? 'on every dataset this dashboard reads'
        : `only on ${(option.datasets || []).join(', ')}` }))))));
  return node('section', { class: 'ss-card' }, node('header', {}, say('Filters')), body);
}

function interactionsArea() {
  const used = state.spec.filters || [];
  const sections = templateOf().sections || [];
  return node('section', { class: 'ss-card' }, node('header', {}, say('Interactions')),
    node('div', { class: 'ss-body' },
      node('p', { class: 'ss-note', text: 'What a specification carries about interaction is scope: which charts a '
        + 'filter reaches. Cross-filtering, drill-through and a chart’s own emitted filters are Superset’s own, set '
        + 'on the dashboard there; a commit does not undo them, because a specification never claimed them.' }),
      node('h4', { text: 'The dashboard’s filters' }),
      used.length ? node('ul', { class: 'ss-gov' }, used.map(column => pair(column, 'every chart whose dataset has it')))
        : node('p', { class: 'ss-note', text: 'none' }),
      node('h4', { text: 'Sections' }),
      node('ul', { class: 'ss-gov' }, sections.map(section => {
        const own = (state.spec.sections || []).find(one => one.id === section.id) || {};
        return pair(section.title || section.id, (own.filters || []).length
          ? `its own filters: ${own.filters.join(', ')}` : 'the dashboard’s filters only');
      }))));
}

function parametersArea() {
  const template = templateOf();
  const grains = [...new Set((state.spec.components || []).map(one => (one.options || {}).time_grain).filter(Boolean))];
  return node('section', { class: 'ss-card' }, node('header', {}, say('Parameters')),
    node('div', { class: 'ss-body' },
      node('ul', { class: 'ss-gov' },
        pair('Template', `${template.id} v${template.version} · ${template.name || ''}`),
        pair('Grid', `${(template.grid || {}).columns || 12} columns, ${(template.grid || {}).row_unit_px || '—'}px a row unit`),
        pair('Read at', (template.viewports || []).map(one => `${one.name || ''} ${one.width}px`).join(', ') || '—'),
        pair('Theme', (state.spec.theme || {}).brand || 'SharpSight'),
        pair('Time grains in use', grains.join(', ') || 'each chart’s own'),
        pair('Refresh', 'a tag on the dashboard in Superset (refresh:06:30, refresh:30m, refresh:off)')),
      node('p', { class: 'ss-note', text: 'There are no Jinja parameters: a governed query is a dbt model and a '
        + 'registered metric, built before a dashboard asks for it, so nothing here templates SQL.' })));
}

/* ── Engineer: the Data screen ────────────────────────────────────────────────────────────────────────────
 * The governed datasets, their columns, the lineage chain drawn as one, their tests with what dbt recorded,
 * and the metrics valid on them with their expression. Read-only, and never a row of data (ADR 0013).
 */
const DATA_TABS = [['columns', 'Columns'], ['lineage', 'Lineage'], ['tests', 'Tests'], ['metrics', 'Metrics']];
const schemaAsked = new Set();

function chosenDataset() {
  return state.modelAsset || (state.spec.components || []).map(one => one.dataset).find(Boolean)
    || ((state.datasets || [])[0] || {}).id || null;
}

function dataScreen(client, commands) {
  const chosen = chosenDataset();
  return node('div', { class: 'ss-layout', 'data-screen': 'model', 'data-mode': 'engineer' },
    datasetTree(chosen, commands), datasetMiddle(chosen, commands), datasetDetails(chosen, commands));
}

function datasetTree(chosen, commands) {
  const body = node('div', { class: 'ss-body' });
  body.appendChild(node('input', { class: 'ss-search', id: 'ss-search', type: 'search', value: state.search,
    placeholder: '/', 'aria-label': say('Datasets'),
    on: { input: event => { state.search = event.target.value; redraw(); } } }));
  const byDomain = {};
  (state.datasets || []).filter(one => matches(one.id) || matches(one.name) || matches(one.domain)).forEach(one => {
    (byDomain[one.domain || 'other'] = byDomain[one.domain || 'other'] || []).push(one);
  });
  const tree = node('ul', { class: 'ss-tree' });
  Object.entries(byDomain).forEach(([domain, found]) => {
    tree.appendChild(node('li', { class: 'ss-section-head', text: domain }));
    found.forEach(one => tree.appendChild(node('li', { class: 'ss-sub', 'aria-selected': chosen === one.id },
      node('button', { class: 'ss-name', type: 'button', text: one.id, title: one.description || '',
        disabled: chosen === one.id, on: { click: () => commands.openAsset(one.id) } }),
      node('span', { class: 'ss-cert', 'data-certified': flag(one.certified), text: one.certified ? '✓' : '○' }))));
  });
  if (!(state.datasets || []).length) {
    tree.appendChild(node('li', { class: 'ss-faint', text: 'no governed dataset you may read' }));
  }
  body.appendChild(tree);
  return node('section', { class: 'ss-card ss-pane ss-left' },
    node('header', {}, node('span', { text: say('Datasets') }), node('span', { class: 'ss-spacer' }),
      node('span', { class: 'ss-faint', text: String((state.datasets || []).length) })), body);
}

/** The dataset's chain: the lineage call first, the dataset's own lineage when the engine does not serve it. */
function datasetChain(chosen, commands) {
  const asked = lineageOf('dataset', chosen);
  if (asked === 'reading') return 'reading';
  if (asked) return stepsOf(asked, null);
  const older = datasetLineage(chosen, commands);
  if (older === 'reading') return 'reading';
  return older ? stepsOf(older, null) : null;
}

function datasetMiddle(chosen, commands) {
  const dataset = datasetOf(chosen) || { id: chosen };
  const tab = DATA_TABS.some(([key]) => key === state.dataTab) ? state.dataTab : 'columns';
  const body = node('div', { class: 'ss-body' });
  if (!chosen) {
    body.appendChild(node('p', { class: 'ss-note', text: 'no governed dataset you may read' }));
  } else if (tab === 'columns') {
    const schema = state.schema[chosen];
    if (schema === undefined) {
      // asked once: openAsset reads the columns and draws the page again when they come
      if (!schemaAsked.has(chosen) && state.modelAsset !== chosen) {
        schemaAsked.add(chosen);
        setTimeout(() => commands.openAsset(chosen), 0);
      }
      body.appendChild(node('p', { class: 'ss-note', text: '…' }));
    } else if (!schema) {
      body.appendChild(node('p', { class: 'ss-note', text: 'The engine could not read this dataset’s columns.' }));
    } else {
      body.appendChild(node('table', { class: 'ss-table' },
        node('tr', {}, ['Column', 'Type', 'Role', 'Classification', 'You may read it'].map(h => node('th', { text: h }))),
        Object.entries(schema.columns || {}).filter(([name]) => matches(name)).map(([name, column]) => node('tr', {},
          node('td', { text: name }), node('td', { text: column.physical_type || column.type || '—' }),
          node('td', { text: column.role || '—' }), node('td', { text: column.classification || '—' }),
          node('td', {}, node('span', { class: 'ss-cert', 'data-certified': flag(column.readable !== false),
            text: column.readable === false ? '○' : '✓' }))))));
      body.appendChild(node('p', { class: 'ss-note', text: 'These are the columns, not the data: no sample is shown '
        + 'anywhere in this workspace.' }));
    }
  } else {
    const found = datasetChain(chosen, commands);
    if (found === 'reading') {
      body.appendChild(node('p', { class: 'ss-note', text: say('Reading where it comes from…') }));
    } else if (!found || !found.steps.length) {
      body.appendChild(node('p', { class: 'ss-note', text: say('The engine could not say where this number comes from.') }));
    } else if (tab === 'lineage') {
      body.appendChild(chainNode(found.steps, found.flags, found.model, found.url));
    } else if (tab === 'tests') {
      const tested = found.steps.filter(one => ['model', 'seed', 'source'].includes(one.kind));
      const rows = tested.flatMap(one => testsOf(one.tests || []).items.map(item => ({ on: one.label || one.id, ...item })));
      body.appendChild(rows.length ? node('ul', { class: 'ss-checks' }, rows.map(item =>
        node('li', { 'data-status': statusOf(item.status) }, node('b', { text: item.status }),
          node('span', {}, node('span', { text: item.name }), node('div', { class: 'ss-faint', text: item.on })))))
        : node('p', { class: 'ss-note', text: 'dbt recorded no test on these models.' }));
    } else if (tab === 'metrics') {
      const asked = lineageAsked[`dataset:${chosen}`];
      const valid = (asked && asked.metrics) || ((state.lineage[chosen] || {}).metrics) || [];
      const shown = (state.metrics || []).filter(one => (!valid.length || valid.includes(one.id)) && (matches(one.id) || matches(one.name)));
      body.appendChild(node('table', { class: 'ss-table' },
        node('tr', {}, ['Metric', 'Expression', 'Owner', 'Certified'].map(h => node('th', { text: h }))),
        shown.map(one => node('tr', {}, node('td', {}, node('strong', { text: one.name || one.id }),
          node('div', { class: 'ss-faint', text: one.id })),
        node('td', {}, node('code', { text: one.expression || '—' })), node('td', { text: one.owner || '—' }),
        node('td', {}, node('span', { class: 'ss-cert', 'data-certified': flag(one.certified),
          text: one.certified ? `✓ ${say('certified')}` : `○ ${say('not certified')}` }))))));
    }
  }
  return node('section', { class: 'ss-card' },
    node('header', {}, node('span', { text: dataset.name || dataset.id || say('Data') }), node('span', { class: 'ss-spacer' }),
      node('span', { class: 'ss-cert', 'data-certified': flag(dataset.certified),
        text: dataset.certified ? `✓ ${say('certified')}` : `○ ${say('not certified')}` })),
    node('div', { class: 'ss-tabs ss-tabs-in', role: 'tablist' }, DATA_TABS.map(([key, label]) =>
      node('button', { type: 'button', role: 'tab', text: say(label), 'aria-selected': tab === key,
        disabled: tab === key, on: { click: () => { state.dataTab = key; redraw(); } } }))),
    body);
}

function datasetDetails(chosen, commands) {
  const dataset = datasetOf(chosen) || { id: chosen };
  const used = (state.spec.components || []).filter(one => one.dataset === chosen);
  const found = chosen ? datasetChain(chosen, commands) : null;
  const model = found && found !== 'reading' ? found.model : null;
  return node('div', { class: 'ss-pane ss-stack' },
    node('section', { class: 'ss-card' }, node('header', {}, dataset.id || say('Dataset')),
      node('div', { class: 'ss-body' },
        node('ul', { class: 'ss-gov' }, pair(say('Owner'), dataset.owner), pair('Domain', dataset.domain),
          pair('Grain', (dataset.grain || []).join(', ')), pair(say('dbt model'), model),
          pair('Relation', dataset.relation)),
        dataset.description ? node('p', { class: 'ss-note', text: dataset.description }) : null,
        model ? node('a', { class: 'ss-btn', 'data-weight': 'quiet', href: (found && found.url)
          || `/sharpsight/data-models/?model=${encodeURIComponent(model)}`, text: say('Open in Data models') }) : null)),
    node('section', { class: 'ss-card' }, node('header', {}, 'Used by this dashboard'),
      node('div', { class: 'ss-body' }, used.length
        ? node('ul', { class: 'ss-gov' }, used.map(one => pair(chartTitle(one.slot), metricName(one.metric))))
        : node('p', { class: 'ss-note', text: 'no chart of this dashboard reads it' }))));
}

/* ── Engineer: the Versions screen ───────────────────────────────────────────────────────────────────────
 * Each version with its step, approvals and history, its package and Export; what changed; what Superset
 * holds now; the last run's report; and Publish to <target> where the engine says the person may.
 */
let reportAsked = false;

function versionsScreen(client, commands, table) {
  const versions = state.payload.versions || [];
  if (versions.length && !state.report && !reportAsked) {
    reportAsked = true;
    setTimeout(() => commands.report(), 0);
  }
  if (!state.payload.publish_targets && state.targets === null && !versionsScreen.asked) {
    versionsScreen.asked = true;
    setTimeout(() => commands.deployments(), 0);
  }
  return node('div', { class: 'ss-layout', 'data-screen': 'release', 'data-mode': 'engineer' },
    node('div', { class: 'ss-stack' }, versionsList(client), whatChanged(commands)),
    node('div', { class: 'ss-pane ss-stack' }, publishCard(commands, table), reportCard(), checksCard()));
}

function packageOf(version) {
  if (version.package) return { file: version.package, sha256: version.sha256 || null };
  const report = state.report;
  const pack = report && report.version === version.version && report.package;
  return pack && pack.file ? { file: pack.file, sha256: pack.sha256 || null } : null;
}

function versionsList(client) {
  const versions = [...(state.payload.versions || [])].reverse();
  const latest = versions.length ? versions[0].version : null;
  const body = node('div', { class: 'ss-body' });
  if (!versions.length) {
    body.appendChild(node('p', { class: 'ss-note', text: say('This project has no version yet: Submit for review makes '
      + 'the first one.') }));
  }
  body.appendChild(node('ul', { class: 'ss-versions' }, versions.map(version => {
    const found = stepOf(version, latest);
    const pack = packageOf(version);
    const approvals = version.approvals || [];
    const history = version.history || [];
    return node('li', { 'data-version': version.version },
      node('div', { class: 'ss-version-head' },
        node('strong', { text: `v${version.version}` }), stepChip(found, true),
        found.detail ? node('span', { class: 'ss-detail', text: found.detail }) : null,
        node('span', { class: 'ss-spacer' }),
        pack ? node('a', { class: 'ss-btn', 'data-weight': 'quiet', 'data-command': 'export', href: client.packageUrl(version.version),
          download: pack.file, title: pack.sha256 ? `sha256 ${pack.sha256}` : pack.file, text: t('Export (.ssbi)') })
          : node('span', { class: 'ss-faint', text: say('no package') })),
      node('div', { class: 'ss-faint', text: [version.created_by, version.created_at ? new Date(version.created_at).toLocaleString() : '',
        (version.contributors || []).length ? `${say('Contributors')}: ${version.contributors.join(', ')}` : '']
        .filter(Boolean).join(' · ') }),
      pack ? node('div', { class: 'ss-faint ss-sha', text: `${say('Package')} ${pack.file}${pack.sha256 ? ` · sha256 ${pack.sha256}` : ''}` }) : null,
      approvals.length ? node('ul', { class: 'ss-gov' }, approvals.map(one => pair(`${one.target || ''} ${one.decision || ''}`,
        `${one.by || ''}${one.comment ? ` — ${one.comment}` : ''}`))) : null,
      history.length ? node('details', { class: 'ss-history' }, node('summary', { text: `${say('History')} (${history.length})` }),
        node('ul', { class: 'ss-gov' }, history.map(one => pair(one.status, `${one.by || ''} · ${one.at ? new Date(one.at).toLocaleString() : ''}`
          + `${one.note ? ` — ${one.note}` : ''}`)))) : null);
  })));
  return node('section', { class: 'ss-card' }, node('header', {}, say('Versions of this dashboard')), body);
}

function whatChanged(commands) {
  const body = node('div', { class: 'ss-body' });
  const changed = state.payload.what_changed;
  if (changed) {
    body.appendChild(node('p', { class: 'ss-note', text: changed.said || (changed.against
      ? `v${changed.of} against v${changed.against}${changed.live ? ', the last version its audience saw' : ''}:`
      : `v${changed.of}:`) }));
    if ((changed.changes || []).length) body.appendChild(node('ul', { class: 'ss-changes' }, changed.changes.map(one => node('li', { text: one }))));
  }
  const diff = state.payload.diff || [];
  if (state.payload.editing === 'draft') {
    body.appendChild(node('p', { class: 'ss-note', text: `What the draft changes about v${state.payload.project.version || '—'}:` }));
    body.appendChild(diff.length ? node('ul', { class: 'ss-changes' }, diff.map(one => node('li', { text: one })))
      : node('p', { class: 'ss-faint', text: t('Nothing changed against the last version.') }));
  } else if (!changed) {
    body.appendChild(node('p', { class: 'ss-note', text: 'There is no draft: what is shown is the committed version.' }));
  }
  body.appendChild(node('h4', { text: say('What Superset holds now') }));
  body.appendChild(button(say('Compare with Superset'), commands.changes, { 'data-command': 'changes' }));
  if (state.changes) {
    const found = state.changes;
    body.appendChild(node('p', {}, node('strong', { text: found.same_as_validated ? 'Superset shows the validated version.'
      : 'Superset shows something else.' }), found.why_not ? node('span', { class: 'ss-note', text: ` ${found.why_not}` }) : null));
    const edited = (found.charts || []).filter(chart => Object.keys(chart.changed || {}).length || (chart.refused || []).length);
    if (edited.length) {
      body.appendChild(node('ul', { class: 'ss-checks' }, edited.map(chart =>
        node('li', { 'data-status': (chart.refused || []).length ? 'fail' : 'warn' },
          node('b', { text: (chart.refused || []).length ? 'refused' : 'edited' }),
          node('span', {}, node('span', { text: chart.title || chart.slot }),
            node('div', { class: 'ss-note', text: Object.entries(chart.changed || {})
              .map(([name, change]) => `${name}: ${change.specification} → ${change.superset}`).join('; ')
              + (chart.refused || []).join('; ') }))))));
    }
  }
  return node('section', { class: 'ss-card' }, node('header', {}, say('What changed')), body);
}

function publishCard(commands, table) {
  const body = node('div', { class: 'ss-body' });
  const listed = state.payload.publish_targets;
  if (Array.isArray(listed)) {
    listed.filter(one => one.may_publish).forEach(one => body.appendChild(node('div', { class: 'ss-publish' },
      button(t('Publish to {target}', { target: one.name }), () => commands.publish(one.name),
        { 'data-weight': 'primary', 'data-command': `publish-${one.name}`, disabled: state.deciding }),
      node('span', { class: 'ss-faint', text: one.kind || '' }))));
    const others = listed.filter(one => one.kind !== 'this Superset' && one.name !== 'PROD');
    if (!others.length) body.appendChild(node('p', { class: 'ss-note', text: say('No other Superset is configured for this kit.') }));
    others.filter(one => !one.may_publish).forEach(one => body.appendChild(node('p', { class: 'ss-note' },
      node('strong', { text: `${one.name}: ` }), one.why_not || '')));
  } else if (Array.isArray(state.targets) && state.targets.length) {
    state.targets.forEach(one => body.appendChild(node('p', { class: 'ss-note' }, node('strong', { text: `${one.name}: ` }),
      'the engine running here does not say yet who may publish to it; the command line does (bash ai-bi.sh publish).')));
  } else {
    body.appendChild(node('p', { class: 'ss-note', text: say('No other Superset is configured for this kit.') }));
  }
  if (act.may('restore').enabled) {
    body.appendChild(node('p', { class: 'ss-note', text: `Restore is the command line’s: bash ai-bi.sh restore `
      + `${state.payload.project.project_id} <version>.` }));
  }
  return node('section', { class: 'ss-card' }, node('header', {}, say('Publish')), body);
}

function reportCard() {
  const body = node('div', { class: 'ss-body' });
  const report = state.report;
  if (!(state.payload.versions || []).length) {
    body.appendChild(node('p', { class: 'ss-note', text: say('This project has no version yet: Submit for review makes the first one.') }));
  } else if (!report) {
    body.appendChild(node('p', { class: 'ss-note', text: say('Reading the report…') }));
  } else {
    // `checks` is a count in a version's summary and a list in a full report: both are read, neither is assumed
    const validation = report.validation || {};
    const checks = Array.isArray(validation.checks) ? validation.checks : [];
    const by = {};
    if (validation.by_category && typeof validation.by_category === 'object') {
      Object.entries(validation.by_category).forEach(([name, counts]) => { by[name] = counts || {}; });
    } else {
      checks.forEach(check => {
        const name = check.category || check.name || '—';
        by[name] = by[name] || {};
        by[name][check.status] = (by[name][check.status] || 0) + 1;
      });
    }
    const total = typeof validation.checks === 'number' ? validation.checks : checks.length;
    const failures = typeof validation.failures === 'number' ? validation.failures
      : checks.filter(check => check.status === 'fail').length;
    const found = stepOf(report);
    body.appendChild(node('p', {}, node('strong', { text: `v${report.version} · ${say(found.step)}` }),
      ` — ${total} checks, ${failures} failed · ${report.created_by || ''}`
      + `${report.created_at ? `, ${new Date(report.created_at).toLocaleString()}` : ''}`));
    if (Object.keys(by).length) {
      body.appendChild(node('table', { class: 'ss-table' },
        node('tr', {}, ['Level', 'Passed', 'Warned', 'Failed'].map(head => node('th', { text: head }))),
        Object.entries(by).map(([name, counts]) => node('tr', {}, node('td', { text: name }),
          node('td', { text: String(counts.pass || 0) }), node('td', { text: String(counts.warn || 0) }),
          node('td', { text: String(counts.fail || 0) })))));
    }
    const notable = checks.filter(check => check.status !== 'pass');
    if (notable.length) {
      body.appendChild(node('ul', { class: 'ss-checks' }, notable.map(check => node('li', { 'data-status': statusOf(check.status) },
        node('b', { text: check.status }), node('span', {}, node('span', { text: `${check.category || ''} · ${check.name || ''}` }),
          check.detail ? node('div', { class: 'ss-note', text: check.detail }) : null)))));
    }
    if (report.package && report.package.sha256) {
      body.appendChild(node('p', { class: 'ss-faint ss-sha', text: `${report.package.file || ''} · sha256 ${report.package.sha256}` }));
    }
  }
  return node('section', { class: 'ss-card' }, node('header', {}, say('The last run’s report')), body);
}

function checksCard() {
  const body = node('div', { class: 'ss-body' });
  const report = state.validation;
  const checks = (report && Array.isArray(report.checks)) ? report.checks : [];
  if (!report) {
    body.appendChild(node('p', { class: 'ss-note', text: 'A save runs the level-1 checks — the slots, the visualizations, '
      + 'the metrics, the datasets and your clearance for each — and they are shown here.' }));
  } else {
    const summary = report.summary || {};
    body.appendChild(node('p', {}, node('strong', { text: summary.passed ? '✓ passed' : '✗ failed' }),
      ` — ${summary.checks || checks.length} checks, ${summary.failures || 0} failed, ${summary.warnings || 0} warned`));
    const shown = checks.filter(check => check.status !== 'pass');
    if (shown.length) {
      body.appendChild(node('ul', { class: 'ss-checks' }, shown.map(check => node('li', { 'data-status': statusOf(check.status) },
        node('b', { text: check.status }), node('span', {}, node('span', { text: check.name }),
          check.subject ? node('span', { class: 'ss-faint', text: ` — ${check.subject}` }) : null,
          check.detail ? node('div', { class: 'ss-note', text: check.detail }) : null)))));
    }
  }
  return node('section', { class: 'ss-card' }, node('header', {}, say('Checks of the last save')), body);
}

/* ── the gallery: a chart for a free slot, from Engineer's library or the « a » key ───────────────────── */
export function gallery(wanted, kind, commands) {
  if (!act.editable()) {
    toast(act.commandsFor().save.reason || t('You may not edit this project.'), { kind: 'bad' });
    return;
  }
  const free = freeSlots();
  if (!free.length) {
    toast('Every slot of this template already holds a chart.', { kind: 'bad' });
    return;
  }
  const chosen = { slot: (free.find(one => one.slot === wanted) || free[0]).slot, metric: null, type: kind || null };
  const body = node('div', {});
  const paint = () => {
    body.textContent = '';
    const slot = free.find(one => one.slot === chosen.slot) || {};
    body.appendChild(field('Where it goes', select(chosen.slot,
      free.map(one => [one.slot, `${one.purpose} — ${one.section || ''}${one.mandatory ? ' (mandatory)' : ''}`]),
      value => { chosen.slot = value; chosen.type = null; paint(); })));
    body.appendChild(field(say('What it shows'), node('div', { class: 'ss-pick' }, (state.metrics || []).map(metric =>
      node('label', {}, node('input', { type: 'radio', name: 'ss-metric', value: metric.id, checked: chosen.metric === metric.id,
        on: { change: () => { chosen.metric = metric.id; } } }),
      node('span', { class: 'ss-what' }, node('strong', { text: metric.name || metric.id }),
        node('span', { class: 'ss-faint', text: ` ${metric.id}` })),
      node('span', { class: 'ss-cert', 'data-certified': flag(metric.certified), text: metric.certified ? '✓' : '○' }))))));
    body.appendChild(field('Drawn as', select(chosen.type || '', [['', 'let the registry choose'], ...(slot.accepts || [])],
      value => { chosen.type = value || null; })));
  };
  paint();
  modal({ title: t('Add a chart'), body, footer: [button(t('Cancel'), close), button('Propose', async () => {
    if (!chosen.metric) { toast(say('Choose a metric…'), { kind: 'bad' }); return; }
    close();
    state.selected = null;
    state.adding = chosen.slot;
    state.addFor = chosen.slot;
    state.addMetric = chosen.metric;
    const wanted_ = { slot: chosen.slot, metric: chosen.metric };
    if (chosen.type) wanted_.type = chosen.type;
    await commands.compose(wanted_);
  }, { 'data-weight': 'primary' })] });
}

export function help() {
  modal({ title: t('Keyboard shortcuts'), body: node('ul', { class: 'ss-gov' }, KEYS.map(([keys, what]) => pair(keys, what))) });
}
