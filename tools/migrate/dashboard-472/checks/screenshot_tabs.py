"""Screenshot every tab of a dashboard as the refresher's own account (read-only: it only opens pages)."""
import os
import sys
import time

sys.path.insert(0, "/app/pythonpath")
from devkit_refresh import REFRESH_USER, refresh_password  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = os.environ.get("DEVKIT_SUPERSET_URL", "http://superset-refresh-api:8088").rstrip("/")
DASH = sys.argv[1]
OUT = sys.argv[2]
TABS = sys.argv[3].split("|")
os.makedirs(OUT, exist_ok=True)
pw = refresh_password(os.environ["SUPERSET_SECRET_KEY"])
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
    ctx = b.new_context(viewport={"width": 1600, "height": 1100}, locale="fr-FR", device_scale_factor=1)
    page = ctx.new_page()
    page.goto(f"{BASE}/login/", timeout=60000)
    page.fill("#username", REFRESH_USER)
    page.fill("#password", pw)
    page.click("[data-test=login-button]")
    page.wait_for_load_state("networkidle", timeout=60000)
    status = []
    page.on("response", lambda r: status.append(r.status) if "/api/v1/chart/data" in r.url else None)
    page.goto(f"{BASE}/superset/dashboard/{DASH}/?standalone=0", timeout=120000)
    page.wait_for_timeout(15000)
    for i, tab in enumerate(TABS):
        if i:
            page.get_by_role("tab", name=tab).first.click()
            page.wait_for_timeout(12000)
        page.screenshot(path=f"{OUT}/{i}.png", full_page=True)
    print("chart data answers:", {s: status.count(s) for s in set(status)})
    b.close()
