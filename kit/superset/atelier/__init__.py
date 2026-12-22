"""ATELIER DE RAPPORTS — a governed tabular reporting layer, inside Superset.

WHY IT EXISTS. The client cannot be given SQL Lab. `tools/migrate/health-119/app/platform_checks.py:41`
lists `can_sqllab`, `datasource_access` and `schema_access` among UNSAFE_PERMS, and the platform refuses a
reader role holding any of them — that is the 503 remote_reader_unsafe of 2026-12-03. So a reader is never
handed a key. This layer reads on their behalf, and only through relations somebody published on purpose.

TWO AUDIENCES, THREE PAGES, ONE MENU.
  SharpSight ▸ Atelier de rapports   the client builds a table from published views
  SharpSight ▸ Rapports              every saved report: one's own, or everybody's for an administrator
  SharpSight ▸ Vues publiées         an administrator chooses what those views are

WHERE EACH THING LIVES. The SOURCE is a Superset database connection, created the normal way, with its
password in Superset's encrypted store — we never hold a credential. WHICH SCHEMAS AND RELATIONS of that
source a client may see is decided here, and recorded in our own table (store.py). The split matters: one
place for secrets, another for exposure, and neither can be changed by accident from the other.
"""

from __future__ import annotations

import logging

log = logging.getLogger("sharpsight.atelier")

CATEGORY = "SharpSight"
MENU = (
    ("Atelier de rapports", "Atelier de rapports", "/sharpsight/atelier/"),
    ("Rapports", "Rapports", "/sharpsight/atelier/rapports/"),
    ("Vues publiées", "Vues publiées", "/sharpsight/atelier/config/"),
)


def install(app) -> None:  # noqa: ANN001
    """Register the pages, the API and the menu. Never raises: a reporting layer that fails to load must
    cost its own page and nothing else — this hook runs on someone's working Superset at every restart."""
    from . import api

    api.install(app)
