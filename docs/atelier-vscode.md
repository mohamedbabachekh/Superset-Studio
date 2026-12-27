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

## Tableau croisé, graphique

```yaml
    group: [zone, ville, jour]      # une ligne par valeur de ces colonnes
    pivot:
      rows: [zone, ville]           # à gauche
      cols: [jour]                  # en haut
      values: [trafic]              # dans les cases
      side: [evolution]             # une seule fois par ligne, à droite
    chart:
      type: line                    # line, area, column, bar ou pie
      x: [jour]
```

`chart` dessine le tableau sur la page du rapport et dans Excel. « Tableau » y affiche les chiffres. Un bloc `lookup`, posé par
l’import d’un RDL, va chercher une valeur dans une autre requête du rapport : laissez-le tel quel.
