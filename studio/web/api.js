/* What the Studio asks, and of whom.
 *
 * Every call goes to the extension's own backend inside Superset — same origin, the person's Superset
 * session — which asks the SharpSight engine FOR THAT PERSON and applies the registry's rules to them
 * (governance/registry/security/rbac.yaml). Nothing here knows the engine's address or holds a secret, and nothing here
 * decides anything: a refusal is the engine's, in the engine's words, and is shown as it came.
 *
 * The decision calls (approve, send back, publish) are the same kind of call. Superset sends them to the
 * engine with a token of their own, which reaches nothing else (ADR 0026); the page never sees it. Each names
 * the version and the sha256 of its package, so the engine refuses (409) a decision about something that
 * changed since the page was drawn. Who decides is Superset's session, never a field of the body.
 */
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

export function client(el) {
  async function ask(method, path, body) {
    const headers = { Accept: 'application/json' };
    if (method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      headers['X-CSRFToken'] = await token(el);
    }
    const answer = await fetch(BASE + path, {
      method, headers, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let said = {};
    try { said = await answer.json(); } catch (error) { said = {}; }
    if (!answer.ok) {
      const problem = new Error(said.message || `refused (${answer.status})`);
      // the status is what a caller decides on: 409 is « this changed since you opened it », 429 is « too
      // many tries », and a 5xx is the engine's; each is said, and the page is drawn again either way
      problem.status = answer.status;
      throw problem;
    }
    return said.result;
  }

  const project = el.dataset.project;
  const version = value => `/projects/${slot(project)}/versions/${slot(value)}`;
  return {
    studio: () => ask('GET', `/projects/${slot(project)}/studio`),
    // a save runs the level-1 checks and answers with them: there is no separate check to ask for
    save: (spec, had) => ask('PUT', `/projects/${slot(project)}/draft`, { spec, token: had }),
    drop: () => ask('DELETE', `/projects/${slot(project)}/draft`),
    // Submit for review: the commit IS the move to In review (DRAFT → VALIDATING → READY_FOR_REVIEW)
    commit: comment => ask('POST', `/projects/${slot(project)}/draft/commit`, { comment }),
    tiles: () => ask('POST', `/projects/${slot(project)}/pictures`),
    propose: request => ask('POST', `/projects/${slot(project)}/propose`, { request }),
    compose: wanted => ask('POST', `/projects/${slot(project)}/compose`, wanted),
    alter: wanted => ask('POST', `/projects/${slot(project)}/alter`, wanted),
    report: () => ask('GET', `/projects/${slot(project)}/report`),
    targets: () => ask('GET', '/targets'),
    deployments: () => ask('GET', `/projects/${slot(project)}/deployments`),
    changes: () => ask('GET', `/projects/${slot(project)}/changes`),
    run: id => ask('GET', `/runs/${slot(id)}`),
    datasets: () => ask('GET', '/datasets'),
    metrics: () => ask('GET', '/metrics'),
    dataset: id => ask('GET', `/datasets/${slot(id)}`),
    lineage: dataset => ask('GET', `/datasets/${slot(dataset)}/lineage`),
    // the person's own choices, kept by the engine so that they follow them to another browser: today only
    // which mode the Studio opens in
    preferences: () => ask('GET', '/me/preferences'),
    prefer: wanted => ask('PUT', '/me/preferences', wanted),
    // the decisions. `wanted` is { target, sha256, comment, confirm, step_up } and nothing else: the engine
    // reads who decides from Superset's session, and checks the sha256 against the package it holds
    approve: (at, wanted) => ask('POST', `${version(at)}/decisions/approve`, wanted),
    reject: (at, wanted) => ask('POST', `${version(at)}/decisions/reject`, wanted),
    // publishing is a run: the engine answers 202 with its id, and the page follows it
    publish: (at, wanted) => ask('POST', `${version(at)}/publish`, wanted),
    picture: (slotId, taken) => `${BASE}/projects/${slot(project)}/picture/${slot(slotId)}?v=${slot(taken || '0')}`,
    // the immutable package a version was cut as. Reading it is not publishing it.
    packageUrl: at => `${BASE}${version(at)}/package`,
    project,
  };
}
