import os, sys
sys.path.insert(0, "/app/pythonpath")
from devkit_refresh import REFRESH_USER, refresh_password
from playwright.sync_api import sync_playwright
BASE = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-refresh-api:8088").rstrip("/")
U = f"{BASE}/superset/dashboard/planification-ml-user-tp/"
pw = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
STATE = """() => { const nav = document.querySelector('.dashboard-component-tabs > .ant-tabs > .ant-tabs-nav'); const hd = document.querySelector('[data-test="dashboard-header-wrapper"]');
  const act = document.querySelector('.dashboard-component-tabs .ant-tabs-tab-active'); const se = document.scrollingElement;
  const scrollers = [...document.querySelectorAll('*')].filter(n => { const o = getComputedStyle(n).overflowY; return (o == 'auto' || o == 'scroll') && n.scrollHeight > n.clientHeight + 5 && n.clientHeight > 300; }).map(n => n.tagName + '.' + (typeof n.className == 'string' ? n.className.split(' ')[0] : '') + ' ' + n.scrollTop + '/' + n.scrollHeight);
  return 'url=' + location.pathname + location.search + location.hash + ' | active=' + (act && act.innerText) + ' | docScroll=' + se.scrollTop + '/' + se.scrollHeight + ' | nav.top=' + Math.round(nav.getBoundingClientRect().top) + ' nav.h=' + Math.round(nav.getBoundingClientRect().height) + ' | header.top=' + Math.round(hd.getBoundingClientRect().top) + ' | header.position=' + getComputedStyle(hd.parentElement).position + ' | inner scrollers=' + scrollers.join(' ; '); }"""
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    page = b.new_context(viewport={"width": 1600, "height": 1000}, locale="fr-FR").new_page()
    page.goto(f"{BASE}/login/"); page.fill("#username", REFRESH_USER); page.fill("#password", pw)
    page.click("[data-test=login-button]"); page.wait_for_load_state("networkidle")
    page.goto(U, timeout=120000); page.wait_for_timeout(12000)
    print("open      ", page.evaluate(STATE))
    page.click("text=Attachés par techno"); page.wait_for_timeout(5000)
    print("click tab ", page.evaluate(STATE))
    page.mouse.move(900, 700); page.mouse.wheel(0, 900); page.wait_for_timeout(2500)
    print("scrolled  ", page.evaluate(STATE))
    page.screenshot(path="/shot/out/ux-scrolled.png")
    page.goto(U + "#TAB-tech", timeout=120000); page.wait_for_timeout(10000)
    print("deep link ", page.evaluate(STATE))
    for i, t in enumerate(["Vue d'ensemble", "Prévision 5 min", "Pic journalier", "Débit par attaché", "Attachés par techno", "Modèle"]):
        page.click(f".dashboard-component-tabs .ant-tabs-tab >> text={t}"); page.wait_for_timeout(5000)
        page.mouse.wheel(0, -5000); page.wait_for_timeout(800)
        page.screenshot(path=f"/shot/out/tab{i}.png", full_page=True)
    b.close()
