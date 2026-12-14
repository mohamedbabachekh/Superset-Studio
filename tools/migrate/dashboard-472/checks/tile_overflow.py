import os, sys
sys.path.insert(0, "/app/pythonpath")
from devkit_refresh import REFRESH_USER, refresh_password
from playwright.sync_api import sync_playwright
BASE = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-refresh-api:8088").rstrip("/")
pw = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
W = int(sys.argv[1]) if len(sys.argv) > 1 else 1600
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    page = b.new_context(viewport={"width": W, "height": 1000}, locale="fr-FR").new_page()
    page.goto(f"{BASE}/login/"); page.fill("#username", REFRESH_USER); page.fill("#password", pw)
    page.click("[data-test=login-button]"); page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/superset/dashboard/planification-ml-user-tp/", timeout=120000); page.wait_for_timeout(15000)
    print(W, page.evaluate("""() => [...document.querySelectorAll('[itemprop~="tile"]')].map(t => {
      const h = t.closest('.dashboard-component-chart-holder'); const name = h.querySelector('[data-test="slice-header"] .header-title a').textContent;
      const sc = [...h.querySelectorAll('*')].filter(n => { const o = getComputedStyle(n).overflowY; return (o == 'auto' || o == 'scroll') && n.scrollHeight > n.clientHeight + 1; })
        .map(n => n.tagName + '.' + (typeof n.className == 'string' ? n.className.split(' ')[0] : '') + ' ' + n.clientHeight + '/' + n.scrollHeight + ' pad ' + getComputedStyle(n).padding);
      const hb = h.querySelector('.handlebars'); const par = hb.parentElement;
      return name + ' | holder ' + Math.round(h.getBoundingClientRect().height) + ' | tile ' + Math.round(t.getBoundingClientRect().height) + ' | hb parent ' + par.clientHeight + '/' + par.scrollHeight + ' | overflowing: ' + (sc.join(' ; ') || 'none') }).join('\\n')"""))
    page.screenshot(path=f"/shot/out/fix1-{W}.png", clip={"x": 280, "y": 330, "width": W - 280, "height": 180})
    b.close()
