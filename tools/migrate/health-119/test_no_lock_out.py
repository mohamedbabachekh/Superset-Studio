"""The Santé page must never be locked out by what fills it (2026-12-12).

health-sync.py emptied two tables with TRUNCATE while the page read a view joining them; Postgres found a circle of
locks and cancelled the page's read: « Lecture impossible : le serveur a répondu 500 » (14 times, 9–12 Dec). These
tests hold the rules that make that circle impossible, so a later edit cannot bring it back unnoticed:

    python -m pytest tools/migrate/health-119/test_no_lock_out.py

The live check, on .119 after a deployment (a sync in the background, 40 reads of the view meanwhile, 0 may fail):
    docker compose exec -T superset-devkit python /app/superset_home/health-sync.py &
    for i in $(seq 40); do docker compose exec -T devkit-db psql -U devkit -d superset -Atc \
        "select count(*) from health.platform_refresh" >/dev/null || echo FAIL; done; wait
"""
from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
WRITERS = [HERE / "health-sync.py", HERE / "app" / "platform_checks.py", HERE / "app" / "security_audit.py",
           HERE / "app" / "sharpsight_health.py"]


def _code(path: Path) -> str:
    """The file without its module docstring and its comments: what can reach Postgres (SQL in strings stays)."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r'^\s*"""[\s\S]*?"""', "", text, count=1)
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def test_no_exclusive_lock_on_what_the_page_reads():
    for path in WRITERS:
        code = _code(path).lower()
        for bad in ("truncate", "lock table", "alter table", "drop table", "drop materialized", "vacuum full", "cluster "):
            assert bad not in code, f"{path.name}: « {bad} » takes an ACCESS EXCLUSIVE lock the page's reads wait on"


def test_snapshots_refresh_concurrently_and_alone():
    code = _code(HERE / "health-sync.py").lower()
    refreshes = re.findall(r"refresh materialized view(\s+concurrently)?", code)
    assert refreshes, "health-sync.py no longer refreshes the error snapshots"
    assert all(c for c in refreshes), "REFRESH MATERIALIZED VIEW without CONCURRENTLY locks the page out"


def test_every_snapshot_has_the_unique_key_concurrently_needs():
    sql = (HERE / "platform-views.sql").read_text(encoding="utf-8").lower()
    for mv in re.findall(r"create materialized view\s+([\w.]+)", sql):
        assert re.search(rf"create unique index\s+\w+\s+on\s+{re.escape(mv)}\s*\(", sql), \
            f"{mv} has no unique index: REFRESH ... CONCURRENTLY refuses it"


def test_one_sync_at_a_time_and_no_waiting_in_front_of_readers():
    code = _code(HERE / "health-sync.py")
    assert "pg_try_advisory_lock" in code, "the cron and the page may run two syncs at once"
    assert re.search(r"set lock_timeout", code), "a sync waiting for a lock would queue in front of the page's reads"


def test_page_reads_again_after_a_passing_lock_error():
    code = _code(HERE / "app" / "sharpsight_health.py")
    assert '"40P01"' in code and '"55P03"' in code, "a deadlock or lock timeout would answer 500 at once"


def test_page_keeps_its_reading_on_a_server_error():
    js = (HERE / "app" / "web" / "health.js").read_text(encoding="utf-8")
    assert "load.fails" in js, "health.js blanks the page on the first server error"
