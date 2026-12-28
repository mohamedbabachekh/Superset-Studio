# Modifier un rapport dans VS Code

Un rapport de l’Atelier est un fichier YAML, et chaque requête en est un autre. Vous les prenez, vous les
modifiez, vous les renvoyez. Superset doit tourner sur ce poste (`http://127.0.0.1:3002`).

## Avec VS Code

1. **Terminal ▸ Run Task ▸ Atelier : prendre des rapports**, puis un nom ou un dossier (`COS`, par exemple).
   Les fichiers arrivent dans `atelier-code/` : `rapports/` pour les rapports, `vues/` pour le SQL.
   En tête de chaque rapport, une ligne donne le fichier de chacune de ses requêtes.
2. **Atelier : envoyer à chaque enregistrement**, et gardez-le ouvert. Chaque Ctrl+S est envoyé.
3. Actualisez le rapport dans le navigateur.

Sans l’envoi automatique : **Atelier : vérifier mes changements** n’écrit rien, **Atelier : envoyer mes
changements** (Ctrl+Maj+B) les enregistre.

| Commande | Effet |
|---|---|
| `node tools/atelier/code.mjs list COS` | Liste les rapports |
| `node tools/atelier/code.mjs pull COS` | Écrit leurs fichiers (`--all` pour tous) |
| `node tools/atelier/code.mjs check` | Essaie vos changements sans rien écrire |
| `node tools/atelier/code.mjs push` | Les envoie |
| `node tools/atelier/code.mjs watch` | Envoie à chaque enregistrement |

## Avec la page Rapports

Cochez des rapports, puis **Exporter** : un seul donne un YAML, plusieurs donnent un zip. **Importer** reprend
l’un ou l’autre et montre ce qui va changer avant de l’enregistrer.

## À savoir

- Une colonne ajoutée dans le SQL doit aussi être ajoutée sous `columns` de la vue, puis dans le tableau du rapport.
- Pour un nouveau rapport, créez un fichier sans ligne `id`. Elle est ajoutée au premier envoi.
- Si le rapport a changé dans Superset depuis que vous l’avez pris, l’envoi est refusé. `--force` l’écrase.
- Si la base ne répond pas depuis ce poste, le SQL est enregistré avec la mention « non essayée ».
- Supprimer un fichier ne supprime pas le rapport.
- `atelier-code/` contient le SQL du client : il est ignoré par git.

## Une colonne calculée dans le fichier

```yaml
columns:
  - name: region
    label: Région
    agg: none
  - name: taux
    label: Taux de coupure (%)
    formula: '[coupures] / [appels] * 100'
    decimals: 2
```

Entre crochets, le `name` d’une autre colonne du même tableau. Fonctions : `SI`, `ARRONDI`, `ABS`, `MIN`, `MAX`,
`VIDE`, `SIVIDE`, `ET`, `OU`, `NON`, avec « ; » entre les arguments.

Sur les lignes du tableau : `SOMME`, `MOYENNE`, `MINI`, `MAXI`, `NOMBRE`, `NOMBREDISTINCT`, `PREMIER`, `DERNIER`.
Avec `; TOUT`, la fonction porte sur toutes les lignes de la requête : `[trafic] / SOMME([trafic]; TOUT)` donne la part
du total. `LIGNE()` numérote les lignes. Texte et dates : `TEXTE([jour]; "dd/MM")`, `GAUCHE`, `DROITE`, `EXTRAIRE`,
`REMPLACER`, `MAJUSCULE`, `AUJOURDHUI()`, `AJOUTJOURS`, `JOUR`, `MOIS`, `ANNEE`.

## Affichage d’une colonne

```yaml
  - name: evolution
    label: VAR (j/j-1)
    formula: '([trafic] - [veille]) / [veille]'
    decimals: 1
    percent: true          # 0,065 s’affiche 6,5 %
    empty_is_zero: true    # une case vide compte pour 0 dans la formule, comme dans SSRS
    hidden: true           # la colonne sert aux calculs, aux filtres et au tri sans être affichée
```

## Couleurs d’une colonne

```yaml
  - name: taux
    label: Taux
    fill: 'SI([taux] < 95; "Red"; SI([taux] < 98; "Gold"; "Lime"))'     # le fond de la case
    ink: 'SI([rang] = 1; "#1E40AF")'                                    # le texte
```

La formule répond un nom de couleur (`Red`, `Gold`, `Lime`…) ou un code `#FFC7CE`. Toute autre réponse, `White` et
`Transparent` laissent la case sans couleur. Le texte passe en foncé ou en blanc quand il serait illisible sur le fond.
Une case vide compte pour 0, comme dans SSRS : écrivez `SI(ET(NON(VIDE([taux])); [taux] < 95); "Red")` pour l’écarter.
Dans un rapport importé, la règle peut lire une colonne de la requête que le tableau n’affiche pas. Les couleurs vont aussi
dans Excel, pas dans le CSV. À l’écran : une colonne, puis « Colorer selon une valeur ».
Dans un tableau croisé, une case sans aucune ligne reste sans couleur, sauf si la règle dit quoi en faire :
`SI(VIDE([taux]); "#EEF2F7"; …)`.

## Nombre de lignes

`limit: 10000` lit 10 000 lignes au plus. Dans un tableau importé de SSRS, la même valeur veut dire « tout », jusqu’à 50 000 lignes,
ou moins si le tableau est très large. Une valeur plus basse est respectée partout.

## Date des données

La première ouverture de la journée lit la base ; les suivantes reçoivent la même réponse jusqu’à minuit, sauf si quelqu’un clique
sur « Actualiser les données ». Le lendemain, la première ouverture relit la base. La page et le classeur Excel disent quand elle a été lue. Changer une
formule ou une couleur ne relit pas la base ; changer la requête, un filtre ou un paramètre pose une nouvelle question.

## Tableau croisé, graphique

```yaml
    group: [zone, ville, jour]      # une ligne par valeur de ces colonnes
    pivot:
      rows: [zone, ville]           # à gauche
      cols: [jour]                  # en haut
      values: [trafic]              # dans les cases
      side: [evolution]             # une seule fois par ligne, à droite
    chart:
      type: line                    # line, area, column, bar, pie, pyramid ou funnel
      x: [jour]
```

`chart` dessine le tableau sur la page du rapport et dans Excel. « Tableau » y affiche les chiffres. Un bloc `lookup`, posé par
l’import d’un RDL, va chercher une valeur dans une autre requête du rapport, ou y compte des lignes (`count: true`) : laissez-le tel quel.
`rows_on` et `cols_on`, dans `pivot`, gardent séparées deux lignes ou colonnes dont le titre est identique.

## Paramètres demandés au lecteur

Un rapport peut demander un jour, une liste de zones ou un seuil en haut de la page, comme dans SSRS. Les questions
s’écrivent dans le rapport :

```yaml
    parameters:
      - name: Jour
        label: Jour analysé
        type: date                 # date, number, text ou bool
        default: ['AJOUTJOURS(AUJOURDHUI(); -1)']      # recalculé à chaque ouverture
      - name: Zones
        type: text
        multi: true                # plusieurs réponses
        options:                   # les choix : une liste, ou une vue et sa colonne
          view: rapports.v_zones
          value: zone
```

Autres réglages : `optional: true` (peut rester vide), `time: true` (la date se saisit avec l’heure), `hidden: true`
(calculé par `default`, jamais demandé), `hint` (exemple affiché dans la case vide).

Une recherche facultative (`op: '~'`, contient, ou `op: '^'`, commence par) laissée vide ne filtre rien.

La réponse se place dans le SQL de la vue, dans un filtre ou dans une formule :

```yaml
    sql: |
      select * from trafic where jour = {{ PARAMETRE("Jour") }}
        and zone in ({{ PARAMETRE("Zones") }})
        and semaine = '{{ TEXTE(PARAMETRE("Jour"); "yyyyMMdd") }}'
    filters:
      - name: trafic
        op: '>='
        value: {formula: 'PARAMETRE("Seuil")'}
```

Le texte saisi par le lecteur est transmis à la base comme valeur, jamais collé dans la requête. Une vue qui contient
`{{ … }}` ne s’ouvre que depuis un rapport qui pose les questions correspondantes. Les réponses restent dans l’adresse de la
page (`?p.Jour=2026-07-26`) : un lien envoyé à un collègue ouvre les mêmes chiffres. Le classeur Excel les rappelle dans
son sommaire.
