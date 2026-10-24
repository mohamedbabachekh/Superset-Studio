/* The pieces every pane is drawn with: a node maker, buttons, toasts, a modal, a sheet, the words, and the
 * keyboard.
 *
 * No framework and no build step (studio.js says why). What a framework would give and this does not is a
 * virtual DOM; what replaces it is that a redraw is cheap — a dozen tiles — and that the two places where it
 * would be felt (a resize drag, a text field being typed in) are handled without one: the drag moves CSS
 * variables and commits once, and a field commits on `change`, not on every keystroke.
 *
 * Nothing here touches the page when the module is loaded, only when it is used: state.js imports it, and
 * state.js is also loaded by `node --test` to check the command table, where there is no document at all.
 */

/* ── the words: French or English, from the page's data-locale ────────────────────────────────────────────
 * Superset's top bar is French in this kit, and a page under it that answers in English reads as a second
 * application. The English sentence is the key, so a sentence nobody has translated yet is still shown, in
 * English, rather than as a code. `{name}` in a sentence is filled from `values`.
 */
const FR = {
  'Analyst': 'Analyste',
  'Engineer': 'Ingénieur',
  'Switch to Engineer': 'Passer en mode Ingénieur',
  'Switch to Analyst': 'Passer en mode Analyste',
  'Save': 'Enregistrer',
  'Saving…': 'Enregistrement…',
  'Saved': 'Enregistré',
  'Saved · checks passed': 'Enregistré · contrôles réussis',
  'Saved · {n} problems ▸': 'Enregistré · {n} problèmes ▸',
  'Saved · 1 problem ▸': 'Enregistré · 1 problème ▸',
  'Not saved yet': 'Pas encore enregistré',
  'Submit for review': 'Soumettre pour revue',
  'Submit': 'Soumettre',
  'Preview': 'Aperçu',
  'Undo': 'Annuler',
  'Redo': 'Rétablir',
  'Cancel': 'Annuler',
  'Close': 'Fermer',
  'Dismiss': 'Fermer',
  'Discard draft': 'Abandonner le brouillon',
  'Discard': 'Abandonner',
  'Remove chart': 'Retirer le graphique',
  'Reset layout to the template': 'Rétablir la disposition du modèle',
  'Keyboard shortcuts': 'Raccourcis clavier',
  'Approve for UAT': 'Approuver pour UAT',
  'Approve for PROD': 'Approuver pour PROD',
  'Approve': 'Approuver',
  'Send back': 'Renvoyer',
  'Publish to {target}': 'Publier vers {target}',
  'Publish': 'Publier',
  'Review': 'Revue',
  'Open the review panel': 'Ouvrir le panneau de revue',
  'Reviewing is not available': 'La revue n’est pas disponible',
  'Export (.ssbi)': 'Exporter (.ssbi)',
  'Commands': 'Commandes',
  'Type a command, or a chart…': 'Tapez une commande, ou un graphique…',
  'Command palette': 'Palette de commandes',
  'nothing by that name': 'rien de ce nom',
  'Do': 'Faire',
  'View': 'Affichage',
  'Go to': 'Aller à',
  'Chart': 'Graphique',
  'Decide': 'Décider',
  'Free slot': 'Emplacement libre',
  'Add a chart': 'Ajouter un graphique',
  'Take the tiles again': 'Reprendre les vignettes',
  'Dark or light': 'Sombre ou clair',
  'The explorer': 'L’explorateur',
  'The copilot': 'Le copilote',
  'The builder': 'La construction',
  'The data': 'Les données',
  'The versions': 'Les versions',
  'This field is required.': 'Ce champ est obligatoire.',
  'A note for the reviewer': 'Une note pour le relecteur',
  'What changed': 'Ce qui change',
  'Nothing changed against the last version.': 'Rien n’a changé depuis la dernière version.',
  'Your password': 'Votre mot de passe',
  'Comment': 'Commentaire',
  'Why is it sent back?': 'Pourquoi est-il renvoyé ?',
  'Not saved: {why}': 'Non enregistré : {why}',
  'Reload': 'Recharger',
  'Someone else saved this draft since you opened it. Nothing of yours was saved.':
    'Quelqu’un d’autre a enregistré ce brouillon depuis son ouverture. Rien de vos modifications '
    + 'n’a été enregistré.',
  'Nothing was submitted: your unsaved changes could not be saved first.':
    'Rien n’a été soumis : vos modifications n’ont pas pu être enregistrées d’abord.',
  'Nothing was submitted: {why}': 'Rien n’a été soumis : {why}',
  'Submitted: the version awaits a reviewer.': 'Soumis : la version attend un relecteur.',
  'The submission failed: {why}': 'La soumission a échoué : {why}',
  'Mode kept in this browser only: {why}': 'Mode conservé dans ce navigateur seulement : {why}',
  'You may not edit this project.': 'Vous ne pouvez pas modifier ce projet.',
  'The engine did not say that you may do this.': 'Le moteur n’a pas indiqué que vous pouvez le faire.',
  'Nothing waits on you here.': 'Rien n’attend votre décision ici.',
  ['This dashboard is Live: in this kit a next version would change what its audience sees before anyone '
    + 'approved it, and a DEV copy per version is not built yet.']:
    'Ce tableau de bord est en production : dans ce kit, une version suivante changerait ce que voit son public '
    + 'avant toute approbation, et une copie DEV par version n’est pas encore construite.',
  'This move is not offered for this template: the commit’s visual QA would refuse it.':
    'Ce déplacement n’est pas proposé pour ce modèle : le contrôle visuel de la validation le refuserait.',
  'No dashboard has been built for this project yet.': 'Aucun tableau de bord n’a encore été construit pour ce projet.',
  'There is nothing to undo.': 'Il n’y a rien à annuler.',
  'There is nothing to redo.': 'Il n’y a rien à rétablir.',
  'There is no draft to discard: what you see is the last committed version.':
    'Il n’y a pas de brouillon à abandonner : vous voyez la dernière version validée.',
  'Select a chart first.': 'Sélectionnez d’abord un graphique.',
  'This slot may not be left empty in this template.': 'Ce modèle ne permet pas de laisser cet emplacement vide.',
  'The dashboard already has the template’s layout.': 'Le tableau de bord a déjà la disposition du modèle.',
  'No version of this project has a package yet.': 'Aucune version de ce projet n’a encore de paquet.',
  'The layout is the template’s again.': 'La disposition est de nouveau celle du modèle.',
  '{name} is removed from the dashboard.': '{name} est retiré du tableau de bord.',
  'Applied to the draft.': 'Appliqué au brouillon.',
  'The data and the versions are shown in Engineer mode.': 'Les données et les versions s’affichent en mode Ingénieur.',
  'A reviewer will see this version, its checks and your note. It stays in Draft until it is sent.':
    'Un relecteur verra cette version, ses contrôles et votre note. Elle reste en brouillon tant qu’elle n’est pas '
    + 'envoyée.',
  'What does this version change, and why?': 'Que change cette version, et pourquoi ?',
  'Checking and committing the draft…': 'Contrôle et validation du brouillon…',
  'This version cannot be reviewed: it has no package.': 'Cette version ne peut pas être revue : elle n’a pas de paquet.',
  'This version cannot be published: it has no package.': 'Cette version ne peut pas être publiée : elle n’a pas de paquet.',
  'Approving {v} for PROD lets the release manager publish it to its audience. Nothing is published now.':
    'Approuver {v} pour PROD permet au responsable des mises en production de la publier. Rien n’est publié maintenant.',
  'Approving {v} for UAT puts it in UAT at once, where its testers see it.':
    'Approuver {v} pour UAT la met aussitôt en UAT, où ses testeurs la voient.',
  'No other Superset is configured for this kit.': 'Aucun autre Superset n’est configuré pour ce kit.',
  'Version {v}': 'Version {v}',
  'Package sha256 {sha}': 'Paquet sha256 {sha}',
  '{v} is approved for PROD, waiting to be published.': '{v} est approuvée pour PROD, en attente de publication.',
  '{v} is approved and in UAT.': '{v} est approuvée et en UAT.',
  '{v} goes back to Draft, and the person who submitted it sees your comment.':
    '{v} revient en brouillon, et la personne qui l’a soumise voit votre commentaire.',
  '{v} is sent back.': '{v} est renvoyée.',
  'Publishing {v} to {target} makes it what its audience sees. The package is checked again before anything moves.':
    'Publier {v} vers {target} en fait ce que voit son public. Le paquet est vérifié de nouveau avant tout mouvement.',
  'Approved for PROD by {who}': 'Approuvée pour PROD par {who}',
  '{v} is published to {target}.': '{v} est publiée vers {target}.',
  'The draft, and every change saved in it since the last submitted version, is thrown away.':
    'Le brouillon, et chaque modification enregistrée depuis la dernière version soumise, est abandonné.',
  'Kept: version {v}, as it was committed.': 'Conservé : la version {v}, telle qu’elle a été validée.',
  'The draft is gone. The last committed version is kept, and so is what Superset holds.':
    'Le brouillon est abandonné. La dernière version validée est conservée, ainsi que ce que Superset détient.',
  'Kept: the specification this project started from.': 'Conservé : la spécification de départ de ce projet.',
  'Kept: what Superset holds now — nothing in Superset changes.':
    'Conservé : ce que Superset détient — rien ne change dans Superset.',
};

export function locale() {
  if (typeof document === 'undefined') return 'en';
  const host = document.getElementById('sharpsight-studio');
  const said = (host && host.dataset.locale) || document.documentElement.getAttribute('lang') || 'en';
  return String(said).toLowerCase().startsWith('fr') ? 'fr' : 'en';
}

export function t(text, values = {}) {
  const said = (locale() === 'fr' && FR[text]) || text;
  return said.replace(/\{(\w+)\}/g, (whole, name) => (values[name] === undefined ? whole : String(values[name])));
}

export const node = (tag, attrs = {}, ...children) => {
  const made = document.createElement(tag);
  Object.entries(attrs).forEach(([key, value]) => {
    // `aria-pressed="false"` is not the same as no aria-pressed: the first says « a toggle, and it is off »,
    // the second says nothing at all. So a false is kept for aria, and dropped everywhere else.
    const aria = key.startsWith('aria-');
    if (value === undefined || value === null || (value === false && !aria)) return;
    if (key === 'on') Object.entries(value).forEach(([event, handler]) => made.addEventListener(event, handler));
    else if (key === 'text') made.textContent = value;
    else if (key === 'style') made.setAttribute('style', value);
    else if (aria) made.setAttribute(key, String(Boolean(value) === value ? value : value));
    else made.setAttribute(key, value === true ? '' : String(value));
  });
  children.flat().forEach(child => child === null || child === undefined || child === false ? null
    : made.appendChild(typeof child === 'string' || typeof child === 'number'
      ? document.createTextNode(String(child)) : child));
  return made;
};

export const button = (label, onClick, attrs = {}) =>
  node('button', { class: 'ss-btn', type: 'button', ...attrs, on: { click: onClick, ...(attrs.on || {}) } }, label);

export const tag = (text, kind) => node('span', { class: 'ss-tag', 'data-kind': kind, text });

/* ── icons ───────────────────────────────────────────────────────────────────────────────────────────────
 * One line of SVG per kind of chart, drawn from the same 24-grid so a shelf of them reads as one set. They
 * are what a kind looks like, not what a chart looks like: the chart itself is a photograph of the real one
 * (aibi/picture.py). Inline, because this page loads no icon font and no second asset.
 */
const PATHS = {
  big_number: 'M4 17h4V7H4zM11 17h3V11h-3zM17 17h3V4h-3z',
  line: 'M3 17l5-6 4 3 5-8 4 5',
  area: 'M3 17l5-6 4 3 5-8 4 5v6H3z',
  bar: 'M4 19V9h4v10zM10 19V5h4v14zM16 19v-7h4v7z',
  pie: 'M12 3a9 9 0 109 9h-9z',
  histogram: 'M3 19V13h3v6zM7 19V9h3v10zM11 19V5h3v14zM15 19V11h3v8zM19 19v-4h2v4z',
  table: 'M3 5h18v14H3zM3 10h18M9 10v9M15 10v9',
  map: 'M9 4L3 6v14l6-2 6 2 6-2V4l-6 2z M9 4v14 M15 6v14',
  other: 'M4 4h16v16H4zM4 9h16M9 9v11',
  home: 'M4 11l8-7 8 7v8a1 1 0 01-1 1h-5v-6H10v6H5a1 1 0 01-1-1z',
  projects: 'M3 7a1 1 0 011-1h5l2 2h9a1 1 0 011 1v9a1 1 0 01-1 1H4a1 1 0 01-1-1z',
  datasets: 'M4 7c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 7v10c0 1.7 3.6 3 8 3s8-1.3 8-3V7',
  charts: 'M4 19V9h4v10zM10 19V5h4v14zM16 19v-7h4v7z',
  dashboards: 'M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z',
  sql: 'M5 7h14M5 12h14M5 17h9M17 15l3 2-3 2',
  ai: 'M12 3l2 5 5 2-5 2-2 5-2-5-5-2 5-2zM18 15l1 2 2 1-2 1-1 2-1-2-2-1 2-1z',
  quality: 'M12 3l8 4v5c0 4.4-3.1 8.3-8 9-4.9-.7-8-4.6-8-9V7zM9 12l2 2 4-4',
  releases: 'M4 6h16v4H4zM4 14h16v4H4zM8 8h.01M8 16h.01',
  impact: 'M6 6h4v4H6zM14 14h4v4h-4zM10 8h4a2 2 0 012 2v4',
  audit: 'M6 3h9l4 4v14H6zM15 3v4h4M9 12h6M9 16h6',
  dbt: 'M12 3a9 9 0 019 9 9 9 0 01-9 9 9 9 0 01-9-9 9 9 0 019-9zM12 8v8M8 12h8',
  studio: 'M4 5h16v11H4zM9 20h6M12 16v4M7 8h4M7 11h7',
  desktop: 'M3 5h18v11H3zM8 20h8M12 16v4',
  tablet: 'M6 3h12v18H6zM11 18h2',
  mobile: 'M8 2h8v20H8zM11 19h2',
  // the rail and the component library of the four screens
  metrics: 'M4 20V10M10 20V4M16 20v-8M4 20h16',
  modeling: 'M12 3l8 4-8 4-8-4zM4 12l8 4 8-4M4 17l8 4 8-4',
  deployments: 'M12 3l7 4v6c0 4-3 7-7 8-4-1-7-4-7-8V7zM12 9v6M9 12l3-3 3 3',
  settings: 'M12 9a3 3 0 100 6 3 3 0 000-6zM4 12h2M18 12h2M12 4v2M12 18v2M6.5 6.5l1.5 1.5M16 16l1.5 1.5'
    + 'M17.5 6.5L16 8M8 16l-1.5 1.5',
  search: 'M11 4a7 7 0 100 14 7 7 0 000-14zM16 16l4 4',
  bell: 'M12 4a5 5 0 00-5 5v4l-2 3h14l-2-3V9a5 5 0 00-5-5zM10 19a2 2 0 004 0',
  grid: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  back: 'M15 5l-7 7 7 7',
  gauge: 'M4 17a8 8 0 1116 0M12 17l4-5',
  progress: 'M3 10h18v4H3zM3 12h11',
  date: 'M4 6h16v14H4zM4 10h16M9 4v4M15 4v4',
  dropdown: 'M4 7h16v10H4zM9 11l3 3 3-3',
  range: 'M4 12h16M8 9v6M16 9v6',
  row: 'M4 6h16v5H4zM4 13h16v5H4z',
  column: 'M5 5h5v14H5zM14 5h5v14h-5z',
  container: 'M4 4h16v16H4zM8 8h8v8H8z',
  text: 'M5 6h14M9 6v12M7 18h4M15 11h5M17 11v7M15 18h4',
  image: 'M4 5h16v14H4zM8 11a1.5 1.5 0 100-3 1.5 1.5 0 000 3zM4 16l5-4 4 3 3-2 4 3',
  divider: 'M4 12h16M7 8h10M7 16h10',
};

export function icon(kind, attrs = {}) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.6');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  Object.entries(attrs).forEach(([key, value]) => svg.setAttribute(key, String(value)));
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', PATHS[kind] || PATHS.other);
  svg.appendChild(path);
  return svg;
}

export const field = (label, control) => node('label', { class: 'ss-field' }, node('span', { text: label }), control);

export const pair = (name, value) => node('li', {}, node('span', { text: name }),
  node('span', { text: value === null || value === undefined || value === '' ? '—' : String(value) }));

export const select = (value, options, onChange, attrs = {}) =>
  node('select', { ...attrs, on: { change: event => onChange(event.target.value) } },
    options.map(option => {
      const [key, label] = Array.isArray(option) ? option : [option, option || '—'];
      return node('option', { value: key, selected: (value || '') === key }, label);
    }));

/* ── toasts: what happened, without stopping what is being done ──────────────────────────────────────────── */
let toasts = null;

export function toast(said, { kind = 'plain', action = null, label = '', seconds = 6 } = {}) {
  // without a page (node --test) a toast has nowhere to go, and the caller still gets something to remove
  if (typeof document === 'undefined') return { remove() {} };
  if (!toasts) toasts = node('div', { class: 'ss-toasts', role: 'status', 'aria-live': 'polite' });
  if (!toasts.isConnected) document.body.appendChild(toasts);
  const made = node('div', { class: 'ss-toast', 'data-kind': kind }, node('span', { text: said }),
    action && node('button', { type: 'button', text: label, on: { click: () => { made.remove(); action(); } } }),
    node('button', { type: 'button', text: '✕', 'aria-label': t('Dismiss'), on: { click: () => made.remove() } }));
  toasts.appendChild(made);
  if (seconds) setTimeout(() => made.remove(), seconds * 1000);
  return made;
}

/* ── one modal at a time: the chart gallery, the shortcuts, a sheet ──────────────────────────────────────── */
let open = null;
let closing = null;

export function modal({ title, body, footer, onClose = null }) {
  close();
  const scrim = node('div', { class: 'ss-scrim', role: 'dialog', 'aria-modal': 'true', 'aria-label': title,
    on: { click: event => { if (event.target === scrim) close(); } } },
    node('div', { class: 'ss-modal' },
      node('header', {}, node('span', { text: title }), node('span', { class: 'ss-spacer' }),
        button('✕', () => close(), { 'data-weight': 'quiet', 'aria-label': t('Close') })),
      node('div', { class: 'ss-body' }, body),
      footer && node('footer', {}, footer)));
  document.body.appendChild(scrim);
  open = scrim;
  closing = onClose;
  // what a person came to type into, before the button that closes it
  const first = scrim.querySelector('.ss-body input, .ss-body select, .ss-body textarea')
    || scrim.querySelector('.ss-body button') || scrim.querySelector('button');
  if (first) first.focus();
  return scrim;
}

export function close() {
  if (open) open.remove();
  open = null;
  // whoever opened it is told it went, however it went: the ✕, the scrim, Escape, or another modal
  const told = closing;
  closing = null;
  if (told) told();
}

/* ── a sheet: the one way the Studio asks something before it acts ───────────────────────────────────────
 * It replaces the browser's prompt and confirm boxes, which cannot be styled under Superset's bar, cannot be
 * translated and cannot list what changed. A sheet says what will happen, lists what it rests on, takes the
 * fields the engine needs (a note, a comment, a password for a step-up) and resolves to their values — or to
 * null when the person closed it. A required field left empty is said under the fields, and nothing is sent.
 *
 *   sheet({ title, lead, items, fields: [{ name, label, kind, required, placeholder, value }], confirm, kind })
 */
export function sheet({ title, lead = '', items = [], fields = [], confirm = 'OK', kind = 'primary',
  cancel = t('Cancel') } = {}) {
  return new Promise(resolve => {
    let settled = false;
    const finish = values => { if (!settled) { settled = true; resolve(values); } };
    const controls = [];
    const said = node('div', { class: 'ss-note', role: 'alert', 'data-sheet': 'problem',
      style: 'color: var(--ss-error-ink); min-height: 1em' });
    const body = node('div', { class: 'ss-sheet', style: 'display: grid; gap: 10px; min-width: min(460px, 86vw)' },
      lead ? node('p', { style: 'margin: 0', text: lead }) : null,
      items.length ? node('ul', { class: 'ss-sheet-items',
        style: 'margin: 0; padding-left: 18px; max-height: 40vh; overflow: auto' },
      items.map(item => node('li', { text: String(item) }))) : null,
      fields.map(wanted => {
        const control = wanted.kind === 'textarea'
          ? node('textarea', { rows: 3, name: wanted.name, placeholder: wanted.placeholder || '',
            style: 'width: 100%; font: inherit' })
          : node('input', { type: wanted.kind === 'password' ? 'password' : 'text', name: wanted.name,
            autocomplete: wanted.kind === 'password' ? 'current-password' : 'off',
            placeholder: wanted.placeholder || '', style: 'width: 100%; font: inherit' });
        if (wanted.value) control.value = wanted.value;
        controls.push({ control, wanted });
        return field(wanted.label, control);
      }),
      said);
    const submit = () => {
      const values = {};
      for (const { control, wanted } of controls) {
        // a password is taken as typed: a space in it is part of it
        values[wanted.name] = wanted.kind === 'password' ? control.value : control.value.trim();
        if (wanted.required && !values[wanted.name]) {
          said.textContent = `${wanted.label}: ${t('This field is required.')}`;
          control.focus();
          return;
        }
      }
      finish(values);
      close();
    };
    // Enter in a one-line field is the confirm button, as in any form; in a note it is a new line
    body.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target.tagName === 'INPUT') { event.preventDefault(); submit(); }
    });
    modal({ title, body, onClose: () => finish(null),
      footer: node('div', { style: 'display: flex; gap: 8px; justify-content: flex-end; width: 100%' },
        button(cancel, () => close(), { 'data-weight': 'quiet', 'data-sheet': 'cancel' }),
        button(confirm, submit, { 'data-weight': kind, 'data-sheet': 'confirm' })) });
  });
}

export const isOpen = () => Boolean(open);

/* ── the theme: light by default, dark by choice ─────────────────────────────────────────────────────────
 * Light is the default because this is a page for reading data and Superset's own shell around it is light.
 * The choice is kept in the browser, per person, and the page is drawn from tokens so the two themes are one
 * stylesheet. Storage can throw (a private window, blocked site data), so every touch of it is guarded and
 * the page renders without it.
 */
const THEME = 'sharpsight-studio-theme';

export function theme(wanted) {
  if (wanted) {
    document.documentElement.setAttribute('data-ss-theme', wanted);
    try { window.localStorage.setItem(THEME, wanted); } catch (error) { /* a page without storage still draws */ }
    return wanted;
  }
  let kept = null;
  try { kept = window.localStorage.getItem(THEME); } catch (error) { kept = null; }
  const now = kept || 'light';
  document.documentElement.setAttribute('data-ss-theme', now);
  return now;
}

export const themeNow = () => document.documentElement.getAttribute('data-ss-theme') || 'light';

/* ── the command palette: everything the workspace can do, by name ───────────────────────────────────────
 * Linear's idea, and the reason it is here: a workspace with three panes, a drawer and thirty actions is
 * faster to drive by name than by hunting. It lists the same commands the bar and the panes offer — it adds
 * no power a person does not already have, and no command that is refused elsewhere is offered here.
 */
export function palette(entries) {
  const box = node('input', { class: 'ss-search', placeholder: t('Type a command, or a chart…'),
    'aria-label': t('Command palette') });
  const list = node('div', { class: 'ss-palette', role: 'listbox' });
  let shown = entries;
  let at = 0;

  const run = entry => { close(); entry.run(); };
  const paint = () => {
    list.textContent = '';
    if (!shown.length) {
      list.appendChild(node('div', { class: 'ss-note', style: 'padding: 10px 2px', text: t('nothing by that name') }));
      return;
    }
    shown.forEach((entry, n) => list.appendChild(node('button', {
      class: 'ss-palette-row', type: 'button', role: 'option', 'aria-selected': n === at,
      on: { click: () => run(entry), mousemove: () => { if (at !== n) { at = n; paint(); } } },
    }, node('span', { class: 'ss-where', text: entry.where }), node('span', { text: entry.label }),
      entry.keys ? node('span', { class: 'ss-key', text: entry.keys }) : null)));
    const chosen = list.children[at];
    if (chosen && chosen.scrollIntoView) chosen.scrollIntoView({ block: 'nearest' });
  };

  box.addEventListener('input', () => {
    const wanted = box.value.trim().toLowerCase();
    shown = !wanted ? entries : entries.filter(entry =>
      `${entry.where} ${entry.label}`.toLowerCase().includes(wanted));
    at = 0;
    paint();
  });
  box.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown') { at = Math.min(at + 1, shown.length - 1); paint(); event.preventDefault(); }
    else if (event.key === 'ArrowUp') { at = Math.max(at - 1, 0); paint(); event.preventDefault(); }
    else if (event.key === 'Enter' && shown[at]) { run(shown[at]); event.preventDefault(); }
  });
  paint();
  modal({ title: t('Commands'), body: node('div', {}, box, list) });
}

/* ── the keyboard: every move the mouse can make, and a card that lists them ─────────────────────────────── */
export function shortcuts(map) {
  window.addEventListener('keydown', event => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test((event.target || {}).tagName || '');
    const combo = [event.metaKey || event.ctrlKey ? 'mod' : '', event.shiftKey ? 'shift' : '', event.key]
      .filter(Boolean).join('+');
    const handler = map[combo] || map[event.key];
    if (!handler) return;
    if (typing && !/mod/.test(combo) && event.key !== 'Escape') return;
    if (handler(event) !== false) event.preventDefault();
  });
}

export const KEYS = [
  ['mod+k', 'the command palette'],
  ['?', 'this card'],
  ['mod+s', 'save the draft, and run its checks'],
  ['mod+z / mod+shift+z', 'undo / redo'],
  ['← →', 'select the chart before or after'],
  ['shift+← →', 'move the selected chart along its row, where the template allows it'],
  ['shift+↑ ↓', 'move its row up or down, where the template allows it'],
  ['Backspace', 'remove the selected chart, where its slot may be empty'],
  ['a', 'add a chart'],
  ['1 2 3 4', 'the builder · the assistant · the data · the releases'],
  ['/', 'search'],
  ['Escape', 'deselect, or close this'],
];
