"""Superset in French (owner, 2026-09-26): the translations the release image ships, compiled at image build.

    python sharpsight_translations.py [locale ...]        (default: fr — run by the Dockerfile, as root)

WHY A STEP OF OUR OWN. apache/superset is published as a LEAN build (BUILD_TRANSLATIONS=false): each locale ships its
source catalogue `messages.po` and nothing else. Superset reads two compiled forms of it, and without them setting
BABEL_DEFAULT_LOCALE changes nothing on the page:

  * `messages.mo` — the server's strings (menus, errors), read by Flask-Babel;
  * `messages.json` — the browser's (every button, filter panel and table control), served as the « language pack »
    (superset/translations/utils.py) in the Jed 1.x shape its frontend reads.

The official build makes the JSON with the npm tool po2json; the image has no Node, and Babel — which Superset
already carries — reads the same catalogue.

FUZZY ENTRIES ARE KEPT WHEN THEIR PLACEHOLDERS MATCH. Superset 6.1's French catalogue marks 1 633 of 4 597 strings
« fuzzy » (unconfirmed); leaving them out, as po2json does, gave 2 879 strings — a page half in English, which is
what the owner asked to end. Most are right (« Formatage conditionnel », « Tout réduire »); a few are not, and a
fuzzy string whose %s / %d / %(name)s / {name} differ from the English could break the sentence it formats, so
those are dropped. OVERRIDES, last, are SharpSight's own reading of the strings a reader of our dashboards sees —
the ones a review found in English or wrong (2026-09-26); add to them rather than editing the catalogue.
"""
from __future__ import annotations

import json
import os
import re
import sys

DOMAIN = "superset"
_PLACEHOLDER = re.compile(r"%\([^)]+\)[sdif]|%[sdif]|\{[^{}]*\}")

OVERRIDES = {
    "fr": {
        "Filters and controls": "Filtres et contrôles",      # the catalogue's fuzzy « Contrôles supplémentaires »
        "Search by": "Rechercher par",
        "entries per page": "entrées par page",
        "Draft": "Brouillon",                                 # the catalogue says « VERSION PRÉLIMINAIRE »
        "No results were returned for this query": "Aucun résultat pour cette requête",
        "View as table": "Voir sous forme de tableau",
        "Inverse selection": "Inverser la sélection",
        "Retry": "Réessayer",                                 # the catalogue says « Créateur »
        "Aggregation": "Agrégation",
        # ── SharpSight's own pages and the Studio (ADR 0026) ─────────────────────────────────────────────────
        # The pages under SharpSight ▸ (studio/addon/sharpsight_bi.py, TEXT) read these through Flask-Babel, and
        # the Studio reads them from the same language pack Superset's frontend is given. {name} is filled in by
        # the page, so it must stay as it is in the English.
        # the three steps people are shown, and their detail lines
        "In review": "En revue",
        "Live · UAT": "En service · UAT",
        "Live · PROD": "En service · PROD",
        "Superseded": "Remplacée",
        "Checking…": "Vérification…",
        "Checks found problems": "Les vérifications ont trouvé des problèmes",
        "Waiting for a reviewer": "En attente d’un relecteur",
        "Sent back": "Renvoyée",
        "Approved for PROD, waiting to be published": "Approuvée pour la PROD, en attente de publication",
        # the Studio's switch and its buttons
        "Analyst": "Analyste",
        "Engineer": "Ingénieur",
        "Switch to Analyst": "Passer en mode Analyste",
        "Switch to Engineer": "Passer en mode Ingénieur",
        "Submit for review": "Soumettre pour revue",
        "Saved · checks passed": "Enregistré · vérifications réussies",
        "Discard draft": "Abandonner le brouillon",
        "Remove chart": "Retirer le graphique",
        "Undo": "Annuler l’action",
        "+ Add a chart here": "+ Ajouter un graphique ici",
        "Add to dashboard": "Ajouter au tableau de bord",
        "Reset layout to the template": "Rétablir la disposition du modèle",
        "Where this number comes from": "D’où vient ce chiffre",
        "Open in Data models": "Ouvrir dans Modèles de données",
        "Not understood": "Pas compris",
        "Approve for UAT": "Approuver pour l’UAT",
        "Approve for PROD": "Approuver pour la PROD",
        "Publish to PROD": "Publier en PROD",
        "Send back": "Renvoyer",
        "No other Superset is configured for this kit": "Aucun autre Superset n’est configuré pour ce kit",
        # the Projects page
        "Projects": "Projets",
        "Every BI project you may see, the step it is at, and what is waiting on you.":
            "Chaque projet BI que vous pouvez voir, l’étape où il en est, et ce qui vous attend.",
        "Waiting on you": "En attente de vous",
        "Nothing is waiting on you.": "Rien ne vous attend.",
        "All projects": "Tous les projets",
        "Show test projects ({count})": "Afficher les projets de test ({count})",
        "Project": "Projet",
        "Step": "Étape",
        "Open dashboard": "Ouvrir le tableau de bord",
        "Open in Studio": "Ouvrir dans le Studio",
        "Review": "Examiner",
        "Publish": "Publier",
        "A decision is yours to take": "Une décision vous revient",
        "No dashboard: the last generation failed — {error}":
            "Pas de tableau de bord : la dernière génération a échoué — {error}",
        "No dashboard yet: nothing has been made in Superset for it.":
            "Pas encore de tableau de bord : rien n’a été créé dans Superset pour ce projet.",
        "No dashboard yet: it is made when the draft is submitted for review.":
            "Pas encore de tableau de bord : il est créé quand le brouillon est soumis pour revue.",
        "There is no project yet.": "Il n’y a pas encore de projet.",
        "New dashboard": "Nouveau tableau de bord",
        "A new dashboard, from a request in words": "Un nouveau tableau de bord, à partir d’une demande en mots",
        "SharpSight drafts it from the governed metrics. Nothing is submitted or published: you see the draft and its "
        "checks in the Studio, then submit it for review.":
            "SharpSight en fait un brouillon à partir des mesures gouvernées. Rien n’est soumis ni publié : vous voyez "
            "le brouillon et ses vérifications dans le Studio, puis vous le soumettez pour revue.",
        "For example: QoE score and degraded users by region over the last 30 days":
            "Par exemple : score QoE et utilisateurs dégradés par région sur les 30 derniers jours",
        "Write at least 10 characters.": "Écrivez au moins 10 caractères.",
        "Drafting… {step}": "Brouillon en cours… {step}",
        "Drafting… the engine has started.": "Brouillon en cours… le moteur a commencé.",
        "Draft ready: opening the Studio.": "Brouillon prêt : ouverture du Studio.",
        "The draft was not made: {error}": "Le brouillon n’a pas été créé : {error}",
        "The engine finished without naming a project: open Projects again to find it.":
            "Le moteur a terminé sans nommer de projet : rouvrez Projets pour le retrouver.",
        "Another generation is running; this kit runs one at a time. Try again in a minute.":
            "Une autre génération est en cours ; ce kit n’en fait qu’une à la fois. Réessayez dans une minute.",
        "The engine stopped answering about this draft. Open Projects again in a moment: it is listed there once it "
        "is made.":
            "Le moteur ne répond plus au sujet de ce brouillon. Rouvrez Projets dans un instant : il y est listé dès "
            "qu’il est créé.",
        # what a refusal or a failure says
        "You may not see this. Your roles do not include it.":
            "Vous ne pouvez pas voir ceci : vos rôles ne le permettent pas.",
        "This was not found.": "Introuvable.",
        "This changed since you opened it. Open the page again.":
            "Ceci a changé depuis que vous l’avez ouvert. Rouvrez la page.",
        "The SharpSight engine did not answer. Try again in a minute.":
            "Le moteur SharpSight n’a pas répondu. Réessayez dans une minute.",
        "Something went wrong ({status}).": "Une erreur s’est produite ({status}).",
        "Loading…": "Chargement…",
        "The Projects page and the Studio are for the people who build, review and publish dashboards. Your roles "
        "hold none of that (bi.generate, bi.approve_uat, bi.approve_prod or bi.publish), so there is nothing here for "
        "you to open.":
            "La page Projets et le Studio sont destinés à ceux qui construisent, relisent et publient les tableaux de "
            "bord. Vos rôles n’en comportent aucun (bi.generate, bi.approve_uat, bi.approve_prod ou bi.publish) : il "
            "n’y a rien ici que vous puissiez ouvrir.",
        "The dashboards made for you are in Superset's Dashboards, and where their numbers come from is in Data "
        "models.":
            "Les tableaux de bord faits pour vous sont dans Tableaux de bord de Superset, et l’origine de leurs "
            "chiffres est dans Modèles de données.",
        "The Data models page shows the governed models behind the datasets your roles are granted. Your roles are "
        "granted none, so there is nothing here for you to read.":
            "La page Modèles de données montre les modèles gouvernés derrière les jeux de données accordés à vos "
            "rôles. Aucun ne leur est accordé : il n’y a rien ici que vous puissiez lire.",
        "Open Data models": "Ouvrir Modèles de données",
        # the Data models page
        "Data models": "Modèles de données",
        "The governed dbt models behind SharpSight's datasets, the metrics computed on them, and how either is "
        "changed.":
            "Les modèles dbt gouvernés derrière les jeux de données de SharpSight, les mesures calculées dessus, et "
            "comment modifier l’un ou l’autre.",
        "Overview": "Vue d’ensemble",
        "Metrics catalogue": "Catalogue des mesures",
        "How to change": "Comment modifier",
        "Last build": "Dernier build",
        "passed": "réussi",
        "No build has been recorded yet: the dbt-runner writes its status on every build (bash ai-bi.sh dbt-build).":
            "Aucun build n’a encore été enregistré : le dbt-runner écrit son état à chaque build "
            "(bash ai-bi.sh dbt-build).",
        "{kind} {name}: {message}": "{kind} {name} : {message}",
        "The last good build ({at}) is still what is published.":
            "Le dernier build réussi ({at}) reste celui qui est publié.",
        "Tests, production build: {passed} passed of {total}":
            "Tests du build de production : {passed} réussis sur {total}",
        "{count} failed": "{count} en échec",
        "AI dev branch, counted apart: {passed} passed of {total}":
            "Branche dev de l’IA, comptée à part : {passed} réussis sur {total}",
        "AI dev branch: not counted ({reason})": "Branche dev de l’IA : non comptée ({reason})",
        "dbt's documentation has not been published yet: it is written by the engine's production build (bash "
        "ai-bi.sh dbt-build).":
            "La documentation dbt n’a pas encore été publiée : elle est écrite par le build de production du moteur "
            "(bash ai-bi.sh dbt-build).",
        "Showing the model {name}.": "Modèle affiché : {name}.",
        "Back to the overview": "Retour à la vue d’ensemble",
        "dbt documentation": "Documentation dbt",
        "Search by metric, synonym or table name": "Rechercher par mesure, synonyme ou nom de table",
        "A table name copied from « View query » finds the metrics computed on it.":
            "Un nom de table copié depuis « Voir la requête » retrouve les mesures calculées dessus.",
        "No metric matches « {q} ».": "Aucune mesure ne correspond à « {q} ».",
        "{count} metrics": "{count} mesures",
        "Not certified": "Non certifiée",
        "Generated for {project}, not certified": "Générée pour {project}, non certifiée",
        "Expression": "Expression",
        "dbt model": "Modèle dbt",
        "Last tests": "Derniers tests",
        "Also called": "Aussi appelée",
        "not known": "inconnu",
        "Show in the dbt site": "Afficher dans le site dbt",
        "Add or change a metric": "Ajouter ou modifier une mesure",
        "Add or change a dbt model": "Ajouter ou modifier un modèle dbt",
        "Models the AI generated": "Les modèles générés par l’IA",
    },
}

# SharpSight's pages reuse these as Superset's catalogue already translates them (« Annuler », « Créer », …):
# overriding them would change Superset's own screens for nothing.
SUPERSET_TRANSLATES = frozenset({"Cancel", "Certified", "Create", "Dashboard", "Dataset", "Owner", "Version",
                                 "failed", "running"})


def _forms(message) -> list[str]:
    return [str(f) for f in message.string] if isinstance(message.string, (list, tuple)) else [str(message.string)]


def _source(message) -> str:
    return message.id[0] if isinstance(message.id, (list, tuple)) else message.id


def same_placeholders(source: str, forms: list[str]) -> bool:
    wanted = sorted(_PLACEHOLDER.findall(source))
    return all(sorted(_PLACEHOLDER.findall(form)) == wanted for form in forms if form)


def usable(message) -> bool:
    """A translated entry, confirmed — or fuzzy with exactly the English placeholders."""
    if not message.id or not any(_forms(message)):
        return False
    return not message.fuzzy or same_placeholders(_source(message), _forms(message))


def language_pack(catalog, locale: str) -> dict:
    """The Jed 1.x document the frontend's Translator is configured with."""
    data = {"": {"domain": DOMAIN, "plural_forms": catalog.plural_forms, "lang": locale}}
    for message in catalog:
        if not usable(message):
            continue
        key = _source(message)                  # a plural is keyed by its singular, every form listed
        if message.context:
            key = f"{message.context}\u0004{key}"
        data[key] = _forms(message)
    for key, text in OVERRIDES.get(locale, {}).items():
        data[key] = [text]
    return {"domain": DOMAIN, "locale_data": {DOMAIN: data}}


def apply_overrides(catalog, locale: str) -> None:
    """The overrides, into the server's catalogue. Babel's `Catalog.add` keeps the string of an id the catalogue
    already has — it merges locations and flags, not the translation — so an override of an existing string
    (« Draft », whose catalogue entry says « VERSION PRÉLIMINAIRE ») is written onto that entry instead."""
    for key, text in OVERRIDES.get(locale, {}).items():
        message = catalog.get(key)
        if message is None:
            catalog.add(key, text)
            continue
        message.string = (text,) * len(message.string) if isinstance(message.string, (list, tuple)) else text
        message.flags.discard("fuzzy")


def compile_locale(root: str, locale: str) -> tuple[int, int]:
    from babel.messages.mofile import write_mo
    from babel.messages.pofile import read_po

    folder = os.path.join(root, locale, "LC_MESSAGES")
    with open(os.path.join(folder, "messages.po"), "rb") as source:
        catalog = read_po(source, locale=locale, domain=DOMAIN)
    pack = language_pack(catalog, locale)
    # The server's strings follow the same rule as the browser's: a usable fuzzy entry is confirmed, a broken one
    # is emptied (an empty translation falls back to the English), and the overrides win.
    for message in catalog:
        if message.id and message.fuzzy:
            if usable(message):
                message.flags.discard("fuzzy")
            else:
                message.string = ("",) * len(message.string) if isinstance(message.string, tuple) else ""
    apply_overrides(catalog, locale)
    with open(os.path.join(folder, "messages.mo"), "wb") as target:
        write_mo(target, catalog, use_fuzzy=False)
    with open(os.path.join(folder, "messages.json"), "w", encoding="utf-8") as target:
        json.dump(pack, target, ensure_ascii=False)
    return len(catalog), len(pack["locale_data"][DOMAIN]) - 1


if __name__ == "__main__":
    # The installed package's folder, found WITHOUT importing it: at image build there is no configuration to load,
    # and importing `superset` would start reading one.
    import importlib.util
    root = os.path.join(importlib.util.find_spec("superset").submodule_search_locations[0], "translations")
    for locale in sys.argv[1:] or ["fr"]:
        total, translated = compile_locale(root, locale)
        print(f"sharpsight-translations: {locale}: {translated} of {total} strings translated, .mo and .json written")
        if translated < total // 2:
            raise SystemExit(f"{locale}: fewer than half the strings translated — refusing to ship a half-French UI")
