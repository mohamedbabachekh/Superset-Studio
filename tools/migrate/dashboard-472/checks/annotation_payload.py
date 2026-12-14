import os, sys, json
sys.path.insert(0, "/app/pythonpath")
from devkit_refresh import REFRESH_USER, refresh_password
from playwright.sync_api import sync_playwright
BASE = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-refresh-api:8088").rstrip("/")
pw = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    page = b.new_context(viewport={"width": 1600, "height": 1000}, locale="fr-FR").new_page()
    st = []
    def ann(r):
        if "/api/v1/chart/data" in r.url and "13665" in r.url:
            try:
                for q in r.json()["result"]: print("ANN CAN:", q.get("annotation_data", {}).get("CAN 2025"), "| cached:", q.get("is_cached"), q.get("cached_dttm"))
            except Exception as e: print("ANN err", e)
    page.on("response", ann)
    page.on("response", lambda r: st.append((r.status, json.loads(r.request.post_data or "{}").get("form_data", {}).get("slice_id"))) if "/api/v1/chart/data" in r.url else None)
    page.goto(f"{BASE}/login/"); page.fill("#username", REFRESH_USER); page.fill("#password", pw)
    page.click("[data-test=login-button]"); page.wait_for_load_state("networkidle")
    page.goto(f"{BASE}/superset/dashboard/planification-ml-user-tp/", timeout=120000); page.wait_for_timeout(10000)
    page.screenshot(path="/shot/out/t-vue.png", clip={"x": 0, "y": 120, "width": 1600, "height": 500})
    page.click(".ant-tabs-tab >> text=Pic journalier"); page.wait_for_timeout(9000)
    page.screenshot(path="/shot/out/t-sans.png")
    page.click(".ant-tabs-tab >> text=Avec calendrier Maroc"); page.wait_for_timeout(9000)
    page.mouse.move(1000, 900); page.wait_for_timeout(800)
    page.screenshot(path="/shot/out/t-avec.png")
    page.set_viewport_size({"width": 1100, "height": 900}); page.wait_for_timeout(3000)
    page.screenshot(path="/shot/out/t-rail.png", clip={"x": 0, "y": 180, "width": 1100, "height": 420})
    print("chart data:", sorted(set(st)))
    b.close()
