"""WHO MAY OPEN A REPORT, AND WHICH LINES THEY SEE IN IT. Both are said with Superset's own roles, both travel by role
name in the exported files, so what was decided in the dev kit is what the platform applies.

  · RIGHTS are on a report:  {"Région Nord": "view", "Équipe radio": "edit"}. None: nothing was decided, and the older
    rule holds (shared or not, clients or team). Once decided, only these roles, the owner and an administrator get in.
  · ROWS are on a view, because a view is what is read, by whichever report or request:
      {"column": "region", "roles": {"Région Nord": ["Tanger", "Tétouan"], "Direction": "*"}}
    Several roles add up. A role that is not named sees nothing. An administrator sees everything.

ONE column per view, on purpose: with two, somebody holding « Nord, 4G » and « Sud, 5G » would be shown « Nord, 5G »,
which nobody opened to them.

IT CLOSES WHEN IN DOUBT. A view with rows to keep apart cannot be compiled until a reader's roles were looked at (`seen_by`),
so a route that forgets to ask gets a refusal, not everybody's lines.
"""

from __future__ import annotations

from .compiler import Refused

LEVELS = ("view", "edit")
MAX_ROLES, MAX_VALUES = 200, 500
#: Never named: an administrator is not restricted here, and Public is whoever is not signed in.
RESERVED = ("Admin", "Public")
BIND = "atlrls"


def _role(name) -> str:
    name = " ".join(str(name or "").split())
    if not name or name in RESERVED:
        raise Refused(f"« {name or '?'} » ne peut pas recevoir de droits ici.")
    return name


def clean_rights(raw) -> dict | None:
    """What a form or a file says about a report, or a refusal. None is « nothing decided », {} is « nobody »."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw) > MAX_ROLES:
        raise Refused("« access » attend une ligne par rôle : view ou edit.")
    out = {}
    for name, level in raw.items():
        if level not in LEVELS:
            raise Refused(f"Droit inconnu pour « {name} » : « {level} ». Écrivez view ou edit.")
        out[_role(name)] = level
    return dict(sorted(out.items()))


def level(rights: dict | None, roles) -> str | None:
    """The widest of what this person's roles were given."""
    given = {(rights or {}).get(r) for r in roles}
    return "edit" if "edit" in given else "view" if "view" in given else None


def clean_rows(raw, columns: list | None = None) -> dict | None:
    """The rows a view keeps apart, or a refusal. `columns`, when known, must hold the one it speaks of."""
    if not raw:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("roles"), dict) or not raw.get("column"):
        raise Refused("« rows » attend une colonne (column) et des rôles (roles).")
    column, out = str(raw["column"]), {}
    if columns is not None:
        found = next((c for c in columns if c.get("name") == column), None)
        if not found:
            raise Refused(f"Cette vue n’a pas de colonne « {column} ».")
        if found.get("type") == "date":
            raise Refused(f"« {column} » est une date. Choisissez une colonne de texte ou de nombres.")
    if not raw["roles"] or len(raw["roles"]) > MAX_ROLES:
        raise Refused("Indiquez au moins un rôle : une vue filtrée par rôle ne s’ouvre à personne d’autre.")
    for name, values in raw["roles"].items():
        if values != "*":
            if not isinstance(values, list):
                raise Refused(f"« {name} » attend une liste de valeurs, ou * pour toutes les lignes.")
            values = sorted({str(v) for v in values if v is not None and str(v) != ""})
            if not values or len(values) > MAX_VALUES:
                raise Refused(f"« {name} » : entre 1 et {MAX_VALUES} valeurs, ou * pour toutes les lignes.")
        out[_role(name)] = values
    return {"column": column, "roles": dict(sorted(out.items()))}


def seen_by(view: dict | None, roles, everything: bool = False) -> dict | None:
    """The view as this person may read it: `only` is None for every line, else the values they may see."""
    if not view or not view.get("rules"):
        return view
    given = [v for r, v in view["rules"]["roles"].items() if r in roles]
    only = None if everything or "*" in given else sorted({x for v in given for x in v})
    return dict(view, only=only)


def where(view: dict, quoted: str) -> tuple[list, dict, list]:
    """What every statement on this view adds to its conditions: (conditions, values, lists)."""
    rules = view.get("rules")
    if not rules:
        return [], {}, []
    if "only" not in view:
        raise Refused("Les lignes ouvertes à votre rôle n’ont pas pu être établies. Rien n’a été lu.", 403)
    if view["only"] is None:
        return [], {}, []
    column = next((c for c in view.get("columns") or [] if c.get("name") == rules["column"]), None)
    if column is None:
        raise Refused(f"Ces données sont filtrées par rôle sur « {rules['column']} », qui n’existe plus. "
                      "Contactez votre administrateur.", 403)
    values = view["only"]
    if not values:
        raise Refused("Aucune ligne de ces données n’est ouverte à votre rôle.", 403)
    if column.get("type") == "number":
        try:
            values = [float(v) for v in values]
        except ValueError:
            raise Refused(f"La règle par rôle de « {rules['column']} » contient une valeur qui n’est pas un nombre.", 403) from None
    return [f"{quoted} in :{BIND}"], {BIND: values}, [BIND]
