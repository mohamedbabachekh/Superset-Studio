/* The Review panel and the Publish panel: what a reviewer or a release manager decides on, inside Superset
 * (ADR 0026, « Role panels, not modes »).
 *
 * WHAT IT SHOWS. The version the decision is about, where it stands, what it changes against the last version
 * its audience saw, its checks, who submitted it and who else saved it, the approvals so far, its history, and
 * the sha256 of the package that would be decided on. Everything is read from the payload the page was opened
 * with: this panel computes nothing the engine has not said.
 *
 * WHAT IT OFFERS. A button exists only where the payload's `may_*` flag is true — the flag policy_engine.explain()
 * wrote, the same code that judges the click — and the engine's own sentence is printed where it is false. A
 * mode never changes that: Analyst and Engineer see the same decisions, Engineer only adds the raw gate on hover.
 *
 * WHAT A CLICK DOES. Each decision opens a sheet that says what will happen and takes what the engine needs (a
 * comment, a confirmation, the person's password for what reaches the audience). It posts, follows the run when
 * there is one, and shows in the sheet what the engine answered: the step the version is now at, or the
 * engine's refusal in its own words. A refusal keeps the sheet open, so a mistyped password is typed again
 * rather than the whole decision started over, and nothing on the page pretends it moved.
 *
 * WHY IT BINDS TO WHAT WAS OPENED. The version and the sha256 sent are the ones this panel was drawn with, never
 * the ones the page holds by the time the button is pressed. If someone submits a newer version in between, the
 * engine refuses with 409, the sheet says « This version changed since you opened it. Reload. », and nothing is
 * decided — which is the point: a reviewer approves what they read, not what replaced it.
 *
 * It is loaded only when the panel is opened (studio.js::mountReview): someone who never decides never loads
 * it, and the page works without it.
 */
import { decisionOf, may, publishTo, state } from './state.js';
import { button, close, locale, modal, node, t } from './ui.js';

const BASE = '/extensions/sharpsight/bi';
const sleep = ms => new Promise(done => setTimeout(done, ms));

/* ── the words this file adds ─────────────────────────────────────────────────────────────────────────────
 * The English sentence is the key, as in ui.js and view.js, so a sentence not translated yet is still shown, in
 * English. What the engine says — a refusal, a reason, a change — is shown as the engine wrote it.
 */
const FR = {
  'Draft': 'Brouillon',
  'In review': 'En revue',
  'Live · UAT': 'En ligne · UAT',
  'Live · PROD': 'En ligne · PROD',
  'Superseded by {v}': 'Remplacée par {v}',
  'This project has no version yet: Submit for review makes the first one.':
    'Ce projet n’a pas encore de version : Soumettre pour revue crée la première.',
  'Version {v}': 'Version {v}',
  'What changed': 'Ce qui change',
  'Against {v}, the last version its audience saw.': 'Par rapport à {v}, la dernière version vue par son public.',
  'Against {v}, the version before it: no version of this dashboard has been Live yet.':
    'Par rapport à {v}, la version précédente : aucune version de ce tableau de bord n’a encore été en ligne.',
  'Nothing in the specification changed.': 'Rien n’a changé dans la spécification.',
  'Checks': 'Contrôles',
  '{n} checks, none failed.': '{n} contrôles, aucun en échec.',
  '{n} checks, {f} failed.': '{n} contrôles, {f} en échec.',
  '{w} warnings.': '{w} avertissements.',
  'The checks passed.': 'Les contrôles sont passés.',
  'The checks failed.': 'Les contrôles ont échoué.',
  'No check result is recorded on this version.': 'Aucun résultat de contrôle n’est enregistré sur cette version.',
  'Submitted by': 'Soumise par',
  '{who}, {when}': '{who}, {when}',
  'Also saved by {who}': 'Également enregistrée par {who}',
  // the detail lines the engine writes under a step (models.step), the fixed ones
  'Waiting for a reviewer': 'En attente d’un relecteur',
  'Checking…': 'Contrôle en cours…',
  'Approvals': 'Approbations',
  'None yet.': 'Aucune pour l’instant.',
  'Approved for {target} by {who}': 'Approuvée pour {target} par {who}',
  'Sent back from {target} by {who}': 'Renvoyée depuis {target} par {who}',
  'Published to {target} by {who}': 'Publiée vers {target} par {who}',
  'History': 'Historique',
  '{n} steps': '{n} étapes',
  'Package': 'Paquet',
  'The package being decided on (sha256):': 'Le paquet sur lequel porte la décision (sha256) :',
  'This version cannot be reviewed: no package.': 'Cette version ne peut pas être revue : elle n’a pas de paquet.',
  'Data this dashboard reads': 'Données lues par ce tableau de bord',
  'As the engine reads it:': 'Tel que le moteur le lit :',
  'Decision': 'Décision',
  'Nothing is waiting on a decision: version {v} is {step}.':
    'Aucune décision n’est attendue : la version {v} est {step}.',
  'Approve for UAT': 'Approuver pour UAT',
  'Approve for PROD': 'Approuver pour PROD',
  'Send back': 'Renvoyer',
  'Publish to {target}': 'Publier vers {target}',
  'Puts {v} in UAT at once, where its testers see it.': 'Met {v} en UAT aussitôt, où ses testeurs la voient.',
  'Lets the release manager publish {v} to PROD. Nothing is published now.':
    'Permet au responsable des mises en production de publier {v} en PROD. Rien n’est publié maintenant.',
  'Returns {v} to its author with your comment.': 'Rend {v} à son auteur avec votre commentaire.',
  'Makes {v} what the PROD audience sees.': 'Fait de {v} ce que voit le public de PROD.',
  'Takes {v} to {target}, another Superset.': 'Emmène {v} vers {target}, un autre Superset.',
  'It rests on: {said}': 'Elle repose sur : {said}',
  'no PROD approval is recorded': 'aucune approbation PROD n’est enregistrée',
  // the sheets
  'Approving {v} for UAT puts it in UAT at once, where its testers see it. The engine checks the package again first.':
    'Approuver {v} pour UAT la met aussitôt en UAT, où ses testeurs la voient. Le moteur vérifie d’abord le paquet de nouveau.',
  'Approving {v} for PROD lets the release manager publish it to its audience. Nothing is published now.':
    'Approuver {v} pour PROD permet au responsable des mises en production de la publier pour son public. Rien n’est publié maintenant.',
  '{v} goes back to its author, with your comment, and leaves review.':
    '{v} revient à son auteur, avec votre commentaire, et quitte la revue.',
  'Publishing {v} to {target} makes it what its audience sees. The package is checked again before anything moves.':
    'Publier {v} vers {target} en fait ce que voit son public. Le paquet est vérifié de nouveau avant tout mouvement.',
  'Package sha256 {sha}': 'Paquet sha256 {sha}',
  'Approved for PROD by {who}': 'Approuvée pour PROD par {who}',
  'Comment (optional)': 'Commentaire (facultatif)',
  'Comment': 'Commentaire',
  'Why is it sent back?': 'Pourquoi est-elle renvoyée ?',
  'Your Superset password': 'Votre mot de passe Superset',
  'The engine checks it with a fresh sign-in and keeps nothing of it.':
    'Le moteur le vérifie par une nouvelle connexion et n’en garde rien.',
  'I confirm that {v}, package {sha}, may be published to PROD.':
    'Je confirme que {v}, paquet {sha}, peut être publiée en PROD.',
  '{what}: this field is required.': '{what} : ce champ est obligatoire.',
  'Tick the confirmation first.': 'Cochez d’abord la confirmation.',
  'Approve': 'Approuver',
  'Publish': 'Publier',
  'Cancel': 'Annuler',
  'Close': 'Fermer',
  'Reload': 'Recharger',
  'Sending…': 'Envoi…',
  'Publishing… the engine checks the package, applies the marks and probes who gets in.':
    'Publication… le moteur vérifie le paquet, applique les marques et teste qui y a accès.',
  'This version changed since you opened it. Reload.': 'Cette version a changé depuis que vous l’avez ouverte. Rechargez.',
  'Nothing was decided.': 'Rien n’a été décidé.',
  'The engine said: {why}': 'Le moteur a dit : {why}',
  'Refused: {why}': 'Refusé : {why}',
  'Approved for UAT. Version {v} is now {step}.': 'Approuvée pour UAT. La version {v} est maintenant {step}.',
  'Approved for PROD. Version {v} is now {step}.': 'Approuvée pour PROD. La version {v} est maintenant {step}.',
  'Sent back. Version {v} is now {step}.': 'Renvoyée. La version {v} est maintenant {step}.',
  'Published to {target}. Version {v} is now {step}.': 'Publiée vers {target}. La version {v} est maintenant {step}.',
  'Published to {target}.': 'Publiée vers {target}.',
  'The publication ran, and version {v} is {step}: the engine did not leave it in PROD.':
    'La publication a tourné, et la version {v} est {step} : le moteur ne l’a pas laissée en PROD.',
  'Not published: {why}': 'Non publiée : {why}',
  'The run could not be read: {why}. The page shows where the version stands.':
    'L’exécution n’a pas pu être lue : {why}. La page montre où en est la version.',
  'The page is drawn again from what the engine now holds.':
    'La page est redessinée à partir de ce que le moteur détient maintenant.',
};

function say(text, values = {}) {
  const own = locale() === 'fr' ? FR[text] : null;
  if (!own) return t(text, values);
  return own.replace(/\{(\w+)\}/g, (whole, name) => (values[name] === undefined ? whole : String(values[name])));
}

const when = at => {
  if (!at) return '';
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return String(at);
  return date.toLocaleString(locale() === 'fr' ? 'fr-FR' : 'en-GB',
    { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
};
// the step people are shown, in their words: « Superseded by <v> » carries the version that replaced it
const stepWord = step => {
  const superseded = /^Superseded by (.+)$/.exec(step || '');
  return superseded ? say('Superseded by {v}', { v: superseded[1] }) : say(step || '');
};
const engineer = () => state.mode === 'engineer';
const stepKind = step => (/^Live/.test(step || '') ? 'live' : step === 'In review' ? 'review'
  : /^Superseded/.test(step || '') ? 'old' : 'draft');

/* ── what the panel reads ────────────────────────────────────────────────────────────────────────────────
 * Pure: the payload in, what is drawn out. Kept apart from the drawing so that a test can hold the rules —
 * which decisions a version at a gate waits for, which buttons the flags allow, which reasons are printed —
 * without a page.
 */

/** The decisions a version at this gate is waiting for, in the order they are offered. A decision the
 *  engine allows on another gate is still offered (the flag is the engine's, not this table's); this only
 *  decides which refusals are worth a sentence. */
export function expected(gate) {
  if (gate === 'READY_FOR_REVIEW') return ['approve_uat', 'reject'];
  if (gate === 'UAT' || gate === 'APPROVED_FOR_UAT') return ['approve_prod', 'reject'];
  if (gate === 'APPROVED_FOR_PROD') return ['publish', 'reject'];
  return [];
}

/** The version under decision, from the payload the panel was opened with: its entry in `versions`, and the
 *  binding (version, sha256) state.js reads — the one place that says what a decision is about. */
export function subject(payload) {
  const bound = decisionOf(payload);
  if (!bound) return null;
  const entry = ((payload && payload.versions) || []).find(one => one.version === bound.version) || {};
  return { ...entry, ...bound, gate: entry.status || bound.gate,
    step: entry.step || (payload.project || {}).step, step_detail: entry.step_detail || (payload.project || {}).step_detail };
}

/** Every decision this person may take on it now, and the engine's sentences for those its gate waits for and
 *  they may not take. Each offer: { act, target, label, does }. */
export function decisions(payload, version) {
  const offers = [];
  const reasons = [];
  if (!version) return { offers, reasons };
  const v = version.version;
  const wanted = expected(version.gate);
  const add = (act, allowed, offer) => {
    if (allowed.enabled) offers.push({ act, ...offer });
    else if (wanted.includes(act) && allowed.reason && !reasons.includes(allowed.reason)) reasons.push(allowed.reason);
  };
  add('approve_uat', may('approve_uat', payload),
    { target: 'UAT', label: say('Approve for UAT'), does: say('Puts {v} in UAT at once, where its testers see it.', { v }) });
  add('approve_prod', may('approve_prod', payload),
    { target: 'PROD', label: say('Approve for PROD'),
      does: say('Lets the release manager publish {v} to PROD. Nothing is published now.', { v }) });
  add('publish', publishTo('PROD', payload),
    { target: 'PROD', label: say('Publish to {target}', { target: 'PROD' }),
      does: say('Makes {v} what the PROD audience sees.', { v }) });
  // another Superset: offered only where the engine said yes; where it said no, the Versions screen says why
  for (const entry of (payload.publish_targets || []).filter(one => one.name && one.name !== 'PROD')) {
    if (entry.may_publish) {
      offers.push({ act: 'publish', target: entry.name, label: say('Publish to {target}', { target: entry.name }),
        does: say('Takes {v} to {target}, another Superset.', { v, target: entry.name }) });
    }
  }
  add('reject', may('reject', payload),
    { label: say('Send back'), does: say('Returns {v} to its author with your comment.', { v }) });
  return { offers, reasons };
}

/** The PROD approval a publication rests on: the last one recorded on the version. */
export function restsOn(version) {
  const found = ((version && version.approvals) || [])
    .filter(one => one.target === 'PROD' && one.decision === 'approved').pop();
  return found || null;
}

/** What a refusal is said as. A 409 about the version or its package is the panel's own sentence — the
 *  person must reload to see what replaced it; anything else is the engine's sentence as it came. */
export function refusal(problem) {
  const why = (problem && problem.message) || String(problem || '');
  if (problem && problem.status === 409 && !/running on this BI engine|one at a time/i.test(why)) {
    return { changed: true, said: say('This version changed since you opened it. Reload.'), why };
  }
  return { changed: false, said: say('Refused: {why}', { why }), why: '' };
}

/* ── the panel ─────────────────────────────────────────────────────────────────────────────────────────── */
const section = (title, ...body) => node('section', { class: 'ssr-section' },
  node('h4', { class: 'ssr-h', text: title }), ...body);

const approvalLine = one => {
  const said = one.decision === 'rejected' ? 'Sent back from {target} by {who}'
    : one.decision === 'published' ? 'Published to {target} by {who}' : 'Approved for {target} by {who}';
  // the rules in force when it was taken, for Engineer mode's hover (read when hovered: the switch does not
  // draw this panel again)
  const rules = one.policy && Object.keys(one.policy).length ? JSON.stringify(one.policy) : '';
  return node('li', { 'data-decision': one.decision,
    on: { mouseenter: event => { event.currentTarget.title = engineer() ? rules : ''; } } },
  node('span', { text: say(said, { target: one.target, who: one.by }) }),
  node('span', { class: 'ssr-when', text: ` · ${when(one.at)}` }),
  one.comment ? node('div', { class: 'ssr-quote', text: one.comment }) : null);
};

function changesOf(payload) {
  const found = payload.what_changed;
  if (!found) return node('p', { class: 'ss-note', text: say('Nothing in the specification changed.') });
  const lines = [];
  if (found.against) {
    lines.push(node('p', { class: 'ss-note', text: found.live
      ? say('Against {v}, the last version its audience saw.', { v: found.against })
      : say('Against {v}, the version before it: no version of this dashboard has been Live yet.', { v: found.against }) }));
  }
  if (found.said) lines.push(node('p', { class: 'ss-note', 'data-said': '1', text: found.said }));
  // the engine's own sentence (« the first version… ») already says it when there is nothing to list
  if (Array.isArray(found.changes) && (found.changes.length || !found.said)) {
    lines.push(found.changes.length
      ? node('ul', { class: 'ssr-list ssr-changes' }, found.changes.map(line => node('li', { text: String(line) })))
      : node('p', { class: 'ss-note', text: say('Nothing in the specification changed.') }));
  }
  return lines;
}

function checksOf(version) {
  const found = version.validation || {};
  const count = typeof found.checks === 'number' ? found.checks : Array.isArray(found.checks) ? found.checks.length : null;
  const failed = typeof found.failures === 'number' ? found.failures
    : Array.isArray(found.failures) ? found.failures.length : null;
  const warned = typeof found.warnings === 'number' ? found.warnings
    : Array.isArray(found.warnings) ? found.warnings.length : 0;
  if (found.passed === undefined && count === null) {
    return node('p', { class: 'ss-note', text: say('No check result is recorded on this version.') });
  }
  const passed = found.passed !== false && !failed;
  const text = count !== null
    ? (failed ? say('{n} checks, {f} failed.', { n: count, f: failed }) : say('{n} checks, none failed.', { n: count }))
    : (passed ? say('The checks passed.') : say('The checks failed.'));
  return node('p', { class: 'ssr-checks', 'data-status': passed ? 'pass' : 'fail' },
    node('span', { class: 'ss-tag', 'data-kind': passed ? 'good' : 'bad', text }),
    warned ? node('span', { class: 'ss-note', text: ` ${say('{w} warnings.', { w: warned })}` }) : null);
}

/** What the dashboard reads that the engine flags — a relation outside the governed schema, a failing test.
 *  Asked once per version; an engine that does not serve lineage yet leaves the section out. */
const lineageAsked = {};
function dataFlags(projectId, version, into) {
  const key = `${projectId}@${version}`;
  if (lineageAsked[key] === undefined) {
    lineageAsked[key] = fetch(`${BASE}/lineage/dashboard/${encodeURIComponent(projectId)}`,
      { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(answer => (answer.ok ? answer.json() : null))
      .then(said => (said && (said.result || said)) || null)
      .catch(() => null);
  }
  lineageAsked[key].then(found => {
    const flags = (found && Array.isArray(found.flags) ? found.flags : []).filter(Boolean);
    if (!flags.length || !into.isConnected) return;
    into.appendChild(section(say('Data this dashboard reads'),
      node('p', { class: 'ss-note', text: say('As the engine reads it:') }),
      node('ul', { class: 'ssr-list ssr-flags' }, flags.map(line => node('li', { text: String(line) })))));
  });
}

export async function mount(frame, ctx) {
  const { payload } = ctx;
  frame.textContent = '';
  frame.classList.add('ssr');
  const version = subject(payload);
  if (!version) {
    frame.appendChild(node('p', { class: 'ss-note', 'data-review-state': 'nothing',
      text: say('This project has no version yet: Submit for review makes the first one.') }));
    return;
  }
  const v = version.version;
  frame.dataset.version = v;
  frame.dataset.sha256 = version.sha256 || '';

  // where it stands: the step people are shown, its detail, and the raw gate on hover in Engineer mode
  frame.appendChild(node('div', { class: 'ssr-head' },
    node('strong', { text: say('Version {v}', { v }) }),
    node('span', { class: 'ss-step', 'data-step': stepKind(version.step), 'data-review-step': version.step,
      text: stepWord(version.step),
      // the raw gate is Engineer mode's, and the switch does not draw this panel again: asked when hovered
      on: { mouseenter: event => { event.currentTarget.title = engineer() ? (version.gate || '') : ''; } } }),
    version.step_detail ? node('div', { class: 'ss-note ssr-detail', text: say(version.step_detail) }) : null));

  // the decision first: it is what the panel is for, and it is said in words when it is not this person's
  const { offers, reasons } = decisions(payload, version);
  const box = node('section', { class: 'ssr-section ssr-decide', 'data-review-state': offers.length ? 'decide' : 'none' },
    node('h4', { class: 'ssr-h', text: say('Decision') }));
  if (!version.sha256) {
    box.appendChild(node('p', { class: 'ss-callout', 'data-kind': 'bad', 'data-why': 'no-package',
      text: say('This version cannot be reviewed: no package.') }));
  } else {
    for (const offer of offers) {
      const rests = offer.act === 'publish' && offer.target === 'PROD' ? restsOn(version) : null;
      box.appendChild(node('div', { class: 'ssr-offer' },
        button(offer.label, () => open(offer, version, ctx), {
          'data-decision': offer.act === 'publish' ? `publish-${offer.target}` : offer.act.replace('_', '-'),
          'data-weight': offer.act === 'reject' ? 'quiet' : 'primary', 'data-kind': offer.act === 'reject' ? 'danger' : undefined }),
        node('div', { class: 'ss-note', text: offer.does }),
        offer.act === 'publish' && offer.target === 'PROD' ? node('div', { class: 'ss-note', 'data-rests': '1',
          text: say('It rests on: {said}', { said: rests
            ? `${say('Approved for PROD by {who}', { who: rests.by })}, ${when(rests.at)}`
            : say('no PROD approval is recorded') }) }) : null));
    }
    for (const reason of reasons) box.appendChild(node('p', { class: 'ssr-why', 'data-why': '1', text: reason }));
    if (!offers.length && !reasons.length) {
      box.appendChild(node('p', { class: 'ss-note', text: say('Nothing is waiting on a decision: version {v} is {step}.',
        { v, step: stepWord(version.step || version.gate) }) }));
    }
  }
  frame.appendChild(box);

  frame.appendChild(section(say('What changed'), changesOf(payload)));
  frame.appendChild(section(say('Checks'), checksOf(version)));

  const others = (version.contributors || []).filter(name => name && name !== version.created_by);
  frame.appendChild(section(say('Submitted by'),
    node('p', { class: 'ssr-who', 'data-submitter': version.created_by || '',
      text: say('{who}, {when}', { who: version.created_by || '—', when: when(version.created_at) }) }),
    others.length ? node('p', { class: 'ss-note', text: say('Also saved by {who}', { who: others.join(', ') }) }) : null));

  const approvals = version.approvals || [];
  frame.appendChild(section(say('Approvals'), approvals.length
    ? node('ul', { class: 'ssr-list ssr-approvals' }, approvals.map(approvalLine))
    : node('p', { class: 'ss-note', text: say('None yet.') })));

  const history = version.history || [];
  if (history.length) {
    frame.appendChild(node('details', { class: 'ssr-section ssr-history' },
      node('summary', { class: 'ssr-h', text: `${say('History')} · ${say('{n} steps', { n: history.length })}` }),
      node('ol', { class: 'ssr-list' }, history.map(one => node('li', {},
        node('span', { class: 'ssr-gate', text: one.status }),
        node('span', { text: ` ${one.by || ''}` }), node('span', { class: 'ssr-when', text: ` · ${when(one.at)}` }),
        one.note ? node('div', { class: 'ssr-quote', text: one.note }) : null)))));
  }

  frame.appendChild(section(say('Package'), version.sha256
    ? [node('p', { class: 'ss-note', text: say('The package being decided on (sha256):') }),
      node('code', { class: 'ssr-sha', 'data-sha': version.sha256, text: version.sha256 }),
      version.package ? node('p', { class: 'ss-faint', text: String(version.package) }) : null]
    : node('p', { class: 'ss-note', text: say('This version cannot be reviewed: no package.') })));

  dataFlags((payload.project || {}).project_id, v, frame);
}

export default mount;

/* ── a decision's sheet ──────────────────────────────────────────────────────────────────────────────────
 * Not ui.js's sheet, which closes as soon as it is answered: this one stays open while the engine works, and
 * shows its answer — the step the version reached, or the refusal — in the place the person is looking.
 */
function fieldsFor(offer, version) {
  const prod = offer.act === 'approve_prod';
  const short = `${(version.sha256 || '').slice(0, 12)}…`;
  if (offer.act === 'reject') {
    return [{ name: 'comment', label: say('Why is it sent back?'), kind: 'textarea', required: true }];
  }
  if (offer.act === 'approve_uat') return [{ name: 'comment', label: say('Comment (optional)'), kind: 'textarea' }];
  return [
    ...(prod ? [{ name: 'comment', label: say('Comment'), kind: 'textarea', required: true },
      { name: 'confirm', label: say('I confirm that {v}, package {sha}, may be published to PROD.', { v: version.version, sha: short }),
        kind: 'checkbox', required: true }] : []),
    { name: 'step_up', label: say('Your Superset password'), kind: 'password', required: true,
      hint: say('The engine checks it with a fresh sign-in and keeps nothing of it.') },
  ];
}

function leadFor(offer, version) {
  const v = version.version;
  if (offer.act === 'approve_uat') {
    return say('Approving {v} for UAT puts it in UAT at once, where its testers see it. The engine checks the package again first.', { v });
  }
  if (offer.act === 'approve_prod') {
    return say('Approving {v} for PROD lets the release manager publish it to its audience. Nothing is published now.', { v });
  }
  if (offer.act === 'reject') return say('{v} goes back to its author, with your comment, and leaves review.', { v });
  return say('Publishing {v} to {target} makes it what its audience sees. The package is checked again before anything moves.',
    { v, target: offer.target });
}

/** The body the engine takes for this decision: the version and its sha256 are the panel's, never a user. */
function bodyFor(offer, version, values) {
  if (offer.act === 'reject') return { sha256: version.sha256, comment: values.comment };
  if (offer.act === 'publish') return { target: offer.target, sha256: version.sha256, step_up: values.step_up };
  const wanted = { target: offer.target, sha256: version.sha256, comment: values.comment || '' };
  if (offer.act === 'approve_prod') { wanted.confirm = values.confirm === true; wanted.step_up = values.step_up; }
  return wanted;
}

function send(ctx, offer, version, body) {
  if (offer.act === 'reject') return ctx.api.reject(version.version, body);
  if (offer.act === 'publish') return ctx.api.publish(version.version, body);
  return ctx.api.approve(version.version, body);
}

/** Follow a publication's run until it ends. Three reads in a row that fail are said as such, not as a
 *  failed publication: the engine may still finish it, and the page drawn again shows where it stands. */
async function follow(ctx, id, onStep) {
  let misses = 0;
  for (let polled = 0; polled < 360; polled += 1) {
    await sleep(2000);
    try {
      const run = await ctx.api.run(id);
      misses = 0;
      if (run && run.status !== 'running') return run;
      onStep(run);
    } catch (problem) {
      misses += 1;
      if (misses >= 3) return { status: 'unknown', error: problem.message };
    }
  }
  return { status: 'unknown', error: 'it is still running' };
}

/** The engine's answer, in one sentence: where the version is now, or why it is not. */
export function outcome(offer, version, said, run = null) {
  const v = version.version;
  if (offer.act === 'publish') {
    if (!run || run.status === 'unknown') {
      return { ok: false, text: say('The run could not be read: {why}. The page shows where the version stands.',
        { why: (run && run.error) || '—' }) };
    }
    if (run.status !== 'succeeded') return { ok: false, text: say('Not published: {why}', { why: run.error || run.status }) };
    const summary = ((run.steps || [])[0] || {}).summary || {};
    if (offer.target === 'PROD' && summary.status && summary.status !== 'PROD') {
      return { ok: false, text: say('The publication ran, and version {v} is {step}: the engine did not leave it in PROD.',
        { v, step: stepWord(summary.step || summary.status) }) };
    }
    return { ok: true, text: summary.step
      ? say('Published to {target}. Version {v} is now {step}.', { target: offer.target, v, step: stepWord(summary.step) })
      : say('Published to {target}.', { target: offer.target }) };
  }
  const step = stepWord((said && (said.step || said.status)) || '');
  const words = { approve_uat: 'Approved for UAT. Version {v} is now {step}.',
    approve_prod: 'Approved for PROD. Version {v} is now {step}.', reject: 'Sent back. Version {v} is now {step}.' };
  return { ok: true, text: say(words[offer.act], { v, step }) };
}

function open(offer, version, ctx) {
  const controls = [];
  const status = node('div', { class: 'ssr-status', role: 'alert', 'data-sheet': 'problem' });
  const items = [say('Version {v}', { v: version.version }), say('Package sha256 {sha}', { sha: version.sha256 })];
  const rests = offer.act === 'publish' && offer.target === 'PROD' ? restsOn(version) : null;
  if (rests) items.push(`${say('Approved for PROD by {who}', { who: rests.by })}, ${when(rests.at)}`);
  const fields = fieldsFor(offer, version).map(wanted => {
    let control;
    if (wanted.kind === 'textarea') control = node('textarea', { rows: 3, name: wanted.name, maxlength: 1000 });
    else if (wanted.kind === 'checkbox') control = node('input', { type: 'checkbox', name: wanted.name });
    else control = node('input', { type: 'password', name: wanted.name, autocomplete: 'current-password', maxlength: 256 });
    controls.push({ control, wanted });
    if (wanted.kind === 'checkbox') {
      return node('label', { class: 'ssr-confirm' }, control, node('span', { text: wanted.label }));
    }
    return node('label', { class: 'ss-field ssr-field' }, node('span', { text: wanted.label }), control,
      wanted.hint ? node('small', { class: 'ss-faint', text: wanted.hint }) : null);
  });
  const body = node('div', { class: 'ssr-sheet', 'data-decision-sheet': offer.act },
    node('p', { class: 'ssr-lead', text: leadFor(offer, version) }),
    node('ul', { class: 'ssr-list ssr-items' }, items.map(item => node('li', { text: item }))),
    ...fields, status);

  let busy = false;
  let done = false;
  const cancel = button(say('Cancel'), () => close(), { 'data-weight': 'quiet', 'data-sheet': 'cancel' });
  const go = button(offer.act === 'reject' ? say('Send back') : offer.act === 'publish' ? say('Publish') : say('Approve'),
    () => submit(), { 'data-weight': offer.act === 'reject' ? 'danger' : 'primary', 'data-sheet': 'confirm' });
  const footer = node('div', { class: 'ssr-foot' }, cancel, go);

  const tell = (kind, text, extra = null) => {
    status.textContent = '';
    status.dataset.kind = kind;
    status.appendChild(node('p', { class: 'ssr-said', text }));
    if (extra) status.appendChild(extra);
  };
  const finish = () => {
    done = true;
    controls.forEach(({ control }) => { control.disabled = true; });
    go.remove();
    cancel.textContent = say('Close');
  };

  async function submit() {
    if (busy || done) return;
    const values = {};
    for (const { control, wanted } of controls) {
      values[wanted.name] = wanted.kind === 'checkbox' ? control.checked
        : wanted.kind === 'password' ? control.value : control.value.trim();
      if (wanted.required && !values[wanted.name]) {
        tell('bad', wanted.kind === 'checkbox' ? say('Tick the confirmation first.')
          : say('{what}: this field is required.', { what: wanted.label }));
        control.focus();
        return;
      }
    }
    busy = true;
    go.disabled = true;
    go.textContent = say('Sending…');
    tell('plain', say('Sending…'));
    let said = null;
    try {
      said = await send(ctx, offer, version, bodyFor(offer, version, values));
    } catch (problem) {
      busy = false;
      const refused = refusal(problem);
      // a password is never left in a field after the engine has answered: typed again, or not at all
      controls.filter(({ wanted }) => wanted.kind === 'password').forEach(({ control }) => { control.value = ''; });
      if (refused.changed) {
        finish();
        tell('bad', refused.said, node('div', {},
          node('p', { class: 'ss-note', text: `${say('Nothing was decided.')} ${say('The engine said: {why}', { why: refused.why })}` }),
          button(say('Reload'), () => { close(); ctx.refresh(); }, { 'data-weight': 'primary', 'data-sheet': 'reload' })));
      } else {
        go.disabled = false;
        go.textContent = offer.act === 'reject' ? say('Send back') : offer.act === 'publish' ? say('Publish') : say('Approve');
        tell('bad', refused.said);
      }
      return;
    }
    let run = null;
    if (said && said.run_id) {
      tell('plain', say('Publishing… the engine checks the package, applies the marks and probes who gets in.'));
      run = await follow(ctx, said.run_id, () => {});
    }
    busy = false;
    const ended = outcome(offer, version, said, run);
    finish();
    tell(ended.ok ? 'good' : 'bad', ended.text,
      node('p', { class: 'ss-note', text: say('The page is drawn again from what the engine now holds.') }));
    if (ctx.toast) ctx.toast(ended.text, { kind: ended.ok ? 'good' : 'bad', seconds: 12 });
    await ctx.refresh();
  }

  body.addEventListener('keydown', event => {
    if (event.key === 'Enter' && event.target.tagName === 'INPUT' && event.target.type !== 'checkbox') {
      event.preventDefault();
      submit();
    }
  });
  modal({ title: offer.label, body, footer });
}
