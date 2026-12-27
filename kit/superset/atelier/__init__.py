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
import os

log = logging.getLogger("sharpsight.atelier")

CATEGORY = "SharpSight"

#: name, label, href, and who the entry is granted to. "client" is the reading audience; "analyst" is
#: the team that defines the views and writes the reports they read. An administrator keeps every entry.
MENU = (
    ("Atelier de rapports", "Atelier de rapports", "/sharpsight/atelier/", ("client", "analyst")),
    ("Rapports", "Rapports", "/sharpsight/atelier/rapports/", ("client", "analyst")),
    ("Vues publiées", "Configuration", "/sharpsight/atelier/config/", ("analyst",)),
)

def _roles(var: str, default: str) -> tuple[str, ...]:
    return tuple(r.strip() for r in os.environ.get(var, default).split(",") if r.strip())


#: Who may READ through the Atelier. The grant is `menu_access` on « Atelier de rapports », and
#: `api.may_read()` asks for exactly that before answering a reader call — so this list decides who may
#: read, not merely who sees a link. A role named here and absent from the database is skipped, so the
#: same value is safe on the dev kit and on .119.
#:
#: The default is deliberately NOT Superset's built-in Gamma: Gamma is handed out widely, and a layer that
#: reads client data on the reader's behalf should start with the role somebody chose on purpose.
CLIENT_ROLES = _roles("SHARPSIGHT_ATELIER_ROLES", "sharpsight_reader")

#: Who may DEFINE views and release reports. The analytics team: they publish a relation or write a SELECT,
#: build a report on it and share it. What they may NOT do is hand a view to the client audience, or touch
#: a connection Superset has not granted them — both are checked on the server, in `api.may_define`,
#: `may_release` and `_may_use_database`.
#:
#: The default is the role the BI Factory already uses for this team. Like CLIENT_ROLES it grants nothing
#: but menu entries: no `datasource_access`, no `schema_access`, no `can_sqllab`.
ANALYST_ROLES = _roles("SHARPSIGHT_ATELIER_ANALYST_ROLES", "sharpsight_bi_developer")


def install(app) -> None:  # noqa: ANN001
    """Register the pages, the API and the menu. Never raises: a reporting layer that fails to load must
    cost its own page and nothing else — this hook runs on someone's working Superset at every restart."""
    from . import api

    api.install(app)
