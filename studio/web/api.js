/* What the Studio asks, and of whom.
 *
 * Every call goes to the extension's own backend inside Superset — same origin, the person's Superset
 * session — which asks the SharpSight engine FOR THAT PERSON and applies the registry's rules to them
 * (governance/registry/security/rbac.yaml). Nothing here knows the engine's address or holds a secret, and nothing here
 * decides anything: a refusal is the engine's, in the engine's words, and is shown as it came.
 *
 * As it came means the SENTENCE, not the envelope. A refusal reaches the page wrapped in Superset's JSON, and
 * sometimes wrapped twice (the extension's « message » holding the engine's {"error": …}, or Superset's own
 * « Issue 1011 » error list); a person was shown all of it. What is shown now is the sentence inside, in one
 * notice (ui.js), and a sentence of the page's own, in the person's language, when there is none to find.
 */
import { node, notice, whenPictureFails } from './ui.js';

const BASE = '/extensions/sharpsight/bi';
const slot = value => encodeURIComponent(value);
let csrf = null;

/* Superset refuses a write without its token (the extension's API sets csrf_exempt = False). The page is
 * given one by Flask; a panel of an extension would ask the host for it, and this is not one. */
async function token(el) {
  if (csrf) return csrf;
  if (el && el.dataset.csrf) return (csrf = el.dataset.csrf);
  try {
    csrf = await window.superset.authentication.getCSRFToken();
  } catch (error) {
    const answer = await fetch('/api/v1/security/csrf_token/', { credentials: 'same-origin' });
    csrf = (await answer.json()).result;
  }
  return csrf;
}

/* ── what a refusal says ─────────────────────────────────────────────────────────────────────────────────
 * The language is the one Superset's own top bar is drawn in (its bootstrap data), so the few sentences the
 * page says itself match the bar above them. The engine's own sentences are passed on as they are.
 */
function language() {
  let locale = '';
  try {
    const boot = document.querySelector('[data-bootstrap]');
    locale = ((JSON.parse(boot.dataset.bootstrap) || {}).common || {}).locale || '';
  } catch (error) { locale = ''; }
  locale = locale || document.documentElement.lang || (navigator.language || '');
  return /^fr/i.test(locale) ? 'fr' : 'en';
}

const SAID = {
  expired: { fr: 'Votre session a expiré, rechargez la page', en: 'Your session expired, reload the page' },
  403: { fr: 'Vous n’avez pas accès à ceci.', en: 'You do not have access to this.' },
  409: { fr: 'Ceci a changé entre-temps : rechargez la page.', en: 'This changed in the meantime: reload the page.' },
  other: { fr: 'Refusé', en: 'Refused' },
  picture: { fr: 'Image non affichée', en: 'Picture not shown' },
};
export const say = (what, status) => (SAID[what] && what !== 'other' ? SAID[what][language()]
  : `${SAID.other[language()]} (${status}).`);

// the refusals a person is shown in the notice: who they are, what they may do, what changed under them
const NOTICED = { 401: 'bad', 403: 'bad', 409: 'warn' };
const JSONISH = /^\s*[[{]/;
const ISSUE = /\s*[([]?\s*Issue \d+[^.)\]]*[.)\]]?/gi;
const QUOTED = /['"](?:error|message|detail|msg)['"]\s*:\s*(['"])((?:(?!\1).)+)\1/;

/** The sentence inside whatever came back: a string, Superset's {message}, the engine's {error} or {detail},
 *  FastAPI's [{msg}], Superset's {errors: [{message}]}, or any of those serialised into the first's string. */
function inside(value, depth = 0) {
  if (value === null || value === undefined || depth > 4) return '';
  if (typeof value === 'string') {
    const text = value.trim();
    if (!JSONISH.test(text)) return text;
    try { return inside(JSON.parse(text), depth + 1); } catch (error) {
      // the extension writes the engine's body with Python's str(): {'error': '…'} is not JSON
      const quoted = text.match(QUOTED);
      return quoted ? quoted[2] : '';
    }
  }
  if (Array.isArray(value)) return inside(value[0], depth + 1);
  if (typeof value === 'object') {
    for (const key of ['message', 'error', 'detail', 'msg', 'errors']) {
      const found = inside(value[key], depth + 1);
      if (found) return found;
    }
    return '';
  }
  return String(value);
}

export function sentence(status, said) {
  const text = inside(said).replace(ISSUE, '').replace(/\s+/g, ' ').trim();
  // nothing a person can read was found, or only more of the envelope (JSON, a proxy's HTML page), or
  // Flask's one word for the status: the page says it in its own words instead
  if (!text || /[{}]/.test(text) || /^</.test(text) || /^(forbidden|unauthorized|conflict)\.?$/i.test(text)) {
    return status === 401 ? say('expired') : say(String(status), status);
  }
  return text;
}

async function heard(answer) {
  let raw = '';
  try { raw = await answer.text(); } catch (error) { raw = ''; }
  try { return JSON.parse(raw); } catch (error) { return raw; }
}

export function client(el, { tell = notice } = {}) {
  async function ask(method, path, body, again = true) {
    const headers = { Accept: 'application/json' };
    if (method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      headers['X-CSRFToken'] = await token(el);
    }
    const answer = await fetch(BASE + path, {
      method, headers, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const said = await heard(answer);
    if (!answer.ok) {
      // The assertion Superset signs for each call is short-lived: one that expired on the way is not the
      // person's session ending, and the next call carries a new one. So a 401 is asked once more, and only
      // a second one says the session is over. A 401 is refused before anything is done, so asking a write
      // again cannot do it twice.
      if (answer.status === 401 && again) return ask(method, path, body, false);
      const text = answer.status === 401 ? say('expired') : sentence(answer.status, said);
      if (NOTICED[answer.status]) tell(text, { kind: NOTICED[answer.status] });
      const problem = new Error(text);
      problem.status = answer.status;
      problem.noticed = Boolean(NOTICED[answer.status]);
      throw problem;
    }
    return said && typeof said === 'object' ? said.result : undefined;
  }

  // A tile the browser could not draw: ask why, once, and say the sentence in the notice. The tile itself
  // says only that its picture is not shown — the same sentence on every tile of a row would be noise.
  whenPictureFails(async picture => {
    const src = picture.getAttribute('src') || '';
    if (!src.startsWith(BASE) || !picture.isConnected) return;
    let answer;
    try {
      answer = await fetch(src, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    } catch (error) { return; }
    if (answer.ok) return;
    const status = answer.status;
    const text = status === 401 ? say('expired') : sentence(status, await heard(answer));
    if (NOTICED[status]) tell(text, { kind: NOTICED[status] });
    if (picture.isConnected) {
      picture.replaceWith(node('div', { class: 'ss-shot-missing', style: picture.getAttribute('style') || '',
        title: text, text: say('picture') }));
    }
  });

  const project = el.dataset.project;
  return {
    studio: () => ask('GET', `/projects/${slot(project)}/studio`),
    save: (spec, had) => ask('PUT', `/projects/${slot(project)}/draft`, { spec, token: had }),
    drop: () => ask('DELETE', `/projects/${slot(project)}/draft`),
    check: () => ask('POST', `/projects/${slot(project)}/draft/validate`),
    commit: comment => ask('POST', `/projects/${slot(project)}/draft/commit`, { comment }),
    tiles: () => ask('POST', `/projects/${slot(project)}/pictures`),
    propose: request => ask('POST', `/projects/${slot(project)}/propose`, { request }),
    compose: wanted => ask('POST', `/projects/${slot(project)}/compose`, wanted),
    alter: wanted => ask('POST', `/projects/${slot(project)}/alter`, wanted),
    report: () => ask('GET', `/projects/${slot(project)}/report`),
    targets: () => ask('GET', '/targets'),
    deployments: () => ask('GET', `/projects/${slot(project)}/deployments`),
    deploy: (version, wanted) => ask('POST',
      `/projects/${slot(project)}/versions/${slot(version)}/deploy`, wanted),
    changes: () => ask('GET', `/projects/${slot(project)}/changes`),
    run: id => ask('GET', `/runs/${slot(id)}`),
    datasets: () => ask('GET', '/datasets'),
    metrics: () => ask('GET', '/metrics'),
    dataset: id => ask('GET', `/datasets/${slot(id)}`),
    lineage: dataset => ask('GET', `/datasets/${slot(dataset)}/lineage`),
    picture: (slotId, taken) => `${BASE}/projects/${slot(project)}/picture/${slot(slotId)}?v=${slot(taken || '0')}`,
    // the immutable package a version was cut as. Reading it is not promoting it: a promotion is approved
    // by a second person, on the command line.
    packageUrl: version => `${BASE}/projects/${slot(project)}/versions/${slot(version)}/package`,
    project,
  };
}
