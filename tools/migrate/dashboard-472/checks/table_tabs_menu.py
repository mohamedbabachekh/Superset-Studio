import os, sys
sys.path.insert(0, "/app/pythonpath")
from devkit_refresh import REFRESH_USER, refresh_password
from playwright.sync_api import sync_playwright
BASE = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-refresh-api:8088").rstrip("/")
pw = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    page = b.new_context(viewport={"width": 1600, "height": 1000}, locale="fr-FR").new_page()
    page.goto(f"{BASE}/login/"); page.fill("#username", REFRESH_USER); page.fill("#password", pw)
    page.click("[data-test=login-button]"); page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/superset/dashboard/planification-ml-user-tp/", timeout=120000); page.wait_for_timeout(12000)
    print(page.evaluate("""() => { const o = [];
      const tbs = [...document.querySelectorAll('.dashboard-component-chart-holder table')]; o.push('tables: ' + tbs.map(t => t.className + ':' + t.querySelectorAll('tbody tr').length + 'rows/' + t.querySelectorAll('thead th').length + 'th').join(' | ')); const tb = tbs.find(t => t.querySelectorAll('tbody tr').length > 1); const rows = tb.querySelectorAll('tbody tr');
      for (const r of [rows[0], rows[1]]) { const td = r.querySelector('td'); o.push('tr class=' + r.className + ' tr.bg=' + getComputedStyle(r).backgroundColor + ' td.bg=' + getComputedStyle(td).backgroundColor + ' td.borderR=' + getComputedStyle(td).borderRight + ' td.boxShadow=' + getComputedStyle(td).boxShadow); }
      const th = document.querySelector('.dashboard-component-chart-holder thead th'); o.push('th class=' + th.className + ' borderR=' + getComputedStyle(th).borderRight + ' boxShadow=' + getComputedStyle(th).boxShadow + ' children=' + [...th.querySelectorAll('*')].map(n => n.tagName + '.' + (typeof n.className == 'string' ? n.className.split(' ')[0] : '')).join(','));
      o.push('table class=' + tb.className + ' parent=' + tb.parentElement.className);
      const a = document.querySelectorAll('.dashboard-component-tabs .anchor-link-container'); o.push('anchor links in tabs: ' + a.length + ' ' + (a[0] ? a[0].outerHTML.slice(0, 300) : ''));
      const t = document.querySelector('.dashboard-component-tabs .ant-tabs-tab-btn'); o.push('tab btn html: ' + t.innerHTML.slice(0, 600));
      const m = document.querySelector('[data-test="slice-header"] .ant-dropdown-trigger'); const r = m.getBoundingClientRect(); o.push('menu btn ' + Math.round(r.width) + 'x' + Math.round(r.height));
      const md = [...document.querySelectorAll('.dashboard-markdown')].find(n => n.innerText.includes('2,62')); o.push('md with 2,62: ' + !!md);
      return o.join('\\n'); }"""))
    b.close()
