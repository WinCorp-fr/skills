---
name: audit-dette
description: "Audit dette silencieuse : scan SKILL.md (pre-check des binaires, drift), corruption interne des dossiers de skills (fichiers .md écrasés par un voisin), refs path:line mortes, dette-tracker.jsonl, garde anti-drift des templates SDD (sync-spec-template). Génère rapport actionnable. Use: audit dette, dette report, dette tracker, scan dette, corruption skills."
allowed-tools: Bash, Read, Write
tier: shared
shared_since: 2026-06-09
---

# Workflow "Audit dette" — couche d'audit du système dette-zéro

## Objectif

Scanner l'écosystème pour les dettes silencieuses non couvertes par les hooks runtime (pre-check des binaires externes, détection de marqueurs debug). Génère un rapport actionnable `dette-report-YYYY-MM-DD.md`.

## Quand l'invoquer

- **Auto** : le rituel de début de session affiche un résumé court ; déclenche l'audit complet si le dernier rapport date de plus d'un jour.
- **Manuel** : à tout moment via `/audit-dette` (audit complet immédiat).
- **Avant une fin de session** d'un chantier majeur : pour énumérer les dettes ajoutées.

## Configuration (multi-dev)

Le scanner résout son schéma au runtime depuis l'environnement du dev courant. Variables surchargeables — à renseigner dans le profil dev local si votre arborescence diffère :

| Variable | Rôle | Défaut |
|---|---|---|
| `AUDIT_DETTE_WORKSPACE_NAME` | nom du dossier workspace | `wincorp-workspace` |
| `AUDIT_DETTE_MEMORY_DIRNAME` | dossier des notes de mémoire | `memory` |
| `AUDIT_DETTE_NOTE_PREFIX` | préfixe des notes scannées pour refs mortes | `feedback_` |
| `AUDIT_DETTE_SLUG_SUFFIX` | suffixe du slug projet (dossier mémoire) | `-Documents-<workspace>` |
| `AUDIT_DETTE_SKILLS_ROOT` | racine des skills scannées | `~/.claude/skills` |
| `AUDIT_DETTE_PURGED_MANIFEST` | manifest des skills purgées (un nom de dossier par ligne) : une copie de leur SKILL.md reste détectée | `~/Documents/<workspace>/<miroir perso>/.claude/skills-snapshot/.purged.txt` (workspace canonique, jamais le répertoire courant), miroir déduit de `DEV_PERSONAL_REPO` (environnement, puis `~/.claude/profile.env`) ; rien de déclaré : non configuré, signalé au résumé et au rapport ; manifest explicite introuvable, miroir déclaré introuvable ou manifest illisible : `[skip-anomalie]` |

## Procédure — Exécuter dans l'ordre

### Étape 1 — Lancer le scan

```bash
SKILL_DIR="$HOME/.claude/skills/audit-dette"
SCAN_PY="$SKILL_DIR/scan.py"

if [ ! -f "$SCAN_PY" ]; then
  echo "[skip-anomalie] scan.py absent dans $SKILL_DIR : skill non installé correctement"
  exit 1
fi

# Interpréteur : sonde RÉELLE (exécution ET version utile), `python` d'abord puis `python3`.
# `command -v` prouve la présence, pas l'exécution : sous Windows, python3 peut être l'alias du
# Store (il pend ou refuse), et un vieux `python` en tête du PATH ne doit pas masquer un python3 valable.
_PROBE='import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'
_TO=""
if timeout 1 true >/dev/null 2>&1; then _TO="timeout 5"; fi   # vrai timeout GNU ; le timeout.exe de Windows échoue ici
PY=""
for _cand in python python3; do
  command -v "$_cand" >/dev/null 2>&1 || continue   # absent : candidat suivant
  $_TO "$_cand" -c "$_PROBE" >/dev/null 2>&1 && { PY="$_cand"; break; }   # pend, refuse ou trop ancien : candidat suivant
done
unset _cand _TO _PROBE
if [ -z "$PY" ]; then
  echo "[skip-anomalie] aucun interpréteur Python 3.9+ exécutable (python, python3)"
  exit 1
fi

# Mode : --summary (stats compactes) | --full (rapport markdown complet, défaut)
#        | --selftest (auto-vérification du détecteur de corruption, cf section dédiée).
# AUDIT_DETTE_MODE prime sur $1 : un agent qui lance ce bloc n'a pas d'argument positionnel.
# Code retour 2 (ligne [skip-anomalie]) : détecteur de corruption inopérant, racine des skills
# absente ou illisible, scan vide, partiel ou incomplet, manifest des purgées introuvable ou
# illisible, miroir perso déclaré introuvable. Le rapport est produit quand même.
MODE="${AUDIT_DETTE_MODE:-${1:---full}}"
"$PY" "$SCAN_PY" "$MODE"
```

### Étape 1bis — Garde anti-drift des templates SDD

Les copies de `wincorp-saga/SPEC-TEMPLATE.md` dans le parc re-driftent en silence quand le master évolue (constat 2026-08-15 : 2 générations de retard sur 10 copies). Check lecture seule :

```bash
WS_NAME="${AUDIT_DETTE_WORKSPACE_NAME:-wincorp-workspace}"
SYNC_TPL="$HOME/Documents/$WS_NAME/wincorp-saga/scripts/sync-spec-template.sh"

if [ ! -f "$SYNC_TPL" ]; then
  echo "[skip-anomalie] sync-spec-template.sh absent (wincorp-saga non cloné ou script déplacé)"
else
  bash "$SYNC_TPL"
fi
```

Reporter la sortie dans le récap de l'audit : chaque ligne `DRIFT` / `ABSENT` / `HORS-MANIFEST` est une dette actionnable (réparation en 1 commande : `--apply`, qui passe par PR — ruleset org). `RETARD-ASSUME` (forseti) est un état documenté (décision vault greffe-spec-kit 2026-08-15), pas une alerte.

### Étape 2 — Présenter le rapport

Si `--full` : le scan génère `<workspace>/.claude/dette-reports/dette-report-YYYY-MM-DD.md`. Le présenter en lecture brève + invitation à drill-down.

Si `--summary` : afficher les lignes de stats (TODO non tracés, drift skills, frontmatter mismatch, content anomalies, fichiers de skills corrompus avec le nombre de `.md` examinés et l'état du manifest des purgées, refs mortes, marqueurs debug).

Une ligne `[skip-anomalie]` sous le résumé (code retour 2) signale un détecteur de corruption qui ne mord plus, une racine des skills absente ou illisible, un scan vide, partiel (entrée illisible) ou incomplet (moins de `.md` lus que présents) : ne jamais conclure « parc sain », lancer le selftest pour le détail (étape 1 avec `AUDIT_DETTE_MODE=--selftest`). Une anomalie du manifest des purgées (introuvable, illisible, miroir déclaré introuvable) laisse le scan valable mais S1 des skills purgées non vérifié : corriger la variable ou le miroir, puis relancer.

### Étape 3 — Proposer 3 actions

1. **Sprint dette ciblé** : si > 30 entrées non tracées OU dette > 90 jours → chantier dédié de cleanup.
2. **Fix immédiat** : si dette critique (drift skills, fichier de skill corrompu, détecteur inopérant, ref path:line morte sur règle active) → fix dans la session courante.
3. **Tracer + ignorer** : si dette acceptable → ajouter une ref datée au TODO existant pour le tracer.

Ne jamais auto-fixer sans validation utilisateur explicite (sauf trivial : ajout de ref date sur un TODO).

## Périmètre du scan

| Cible | Détection |
|---|---|
| `~/.claude/skills/*/SKILL.md` | Commandes externes sans pre-check ; drift hash cross-skills ; frontmatter mismatch ; contenu non-markdown |
| tous les `.md` des dossiers de `~/.claude/skills` | Corruption interne (un fichier écrasé par le contenu d'un voisin lors d'une sync) : S1 copie d'un SKILL.md, S2 step décalé, S3 copie du SKILL.md du dossier, S3b paire de frères identiques (200 octets et plus). Mêmes signaux que le garde de sync des skills, `.md` seulement ; une signature SKILL seule, sans `name:` connu, n'est pas un signal |
| `<workspace>/.claude/rules/*.md` + notes de mémoire | Refs `path:line` ou wikilinks pointant vers des fichiers absents |
| `<workspace>/.claude/dette-tracker.jsonl` | TODO/FIXME/HACK/XXX non tracés |
| code applicatif du workspace (`.ts/.js/.py`) | Marqueurs debug oubliés (`console.log`, `debugger`, `pdb.set_trace`), hors chemins CLI/scripts/workers/tests |
| copies de `SPEC-TEMPLATE.md` du parc | Drift d'empreinte vs master saga (étape 1bis, garde `wincorp-saga/scripts/sync-spec-template.sh`) |

## Format du rapport

`<workspace>/.claude/dette-reports/dette-report-YYYY-MM-DD.md` :

```markdown
# Rapport audit dette du YYYY-MM-DD
## Résumé chiffré
## Skills sans pre-check
## Drift entre skills (hash compare)
## Frontmatter mismatch
## Content anomalies
## Fichiers de skills corrompus
## Refs path:line mortes
## TODO/FIXME non tracés : top 10 par âge
## Marqueurs debug oubliés
## Recommandation
```

## Auto-vérification du détecteur de corruption (`--selftest`)

Un détecteur cassé rend « 0 constat », exactement comme un parc sain. Deux gardes empêchent ce faux vert :

- **À chaque scan** (`--summary`, `--full`) : un canari planté dans un dossier temporaire (un fichier par signal S1, S2, S3 et S3b) doit être détecté exactement, chaque fichier attendu avec son signal et aucun autre, ses 7 `.md` lus ; la racine des skills doit exister et être lisible ; au moins un `.md` doit être lu ; toute entrée illisible est relevée ; le nombre de `.md` lus doit égaler un comptage indépendant de la racine ; le manifest des purgées déclaré doit être trouvé et lisible. Sinon : ligne `[skip-anomalie]`, code retour 2 et recommandation « Audit incomplet ».
- **À la demande**, après toute modification de `scan.py` ou quand le résumé porte une ligne `[skip-anomalie]` : relancer le bloc de l'étape 1 avec `AUDIT_DETTE_MODE=--selftest` en tête de commande (même résolution d'interpréteur). Codes : 0 = vert, 1 = au moins un cas en échec, 2 = ABORT (sentinelle non vue, exception, parc réel absent ou vide).

Le selftest commence par une sentinelle (anomalie plantée non vue = ABORT, aucun verdict fiable), puis rejoue :
- une matrice de cas : fixtures du harnais du garde de sync et bornes épinglées (name: en ligne 25 signalé et en ligne 26 non, paires de 200 octets signalées et de 199 non, `## Step` qui n'est pas un titre, décalage de step vers le bas, paire répartie dans deux sous-dossiers, deux signaux sur un même fichier, exemptions README, GEMINI, CLAUDE et AGENTS, `skill.md` en minuscules, `.MD` hors périmètre, lien symbolique et jonction jamais suivis) ;
- le manifest des purgées : lecture d'un fichier CRLF, déduction depuis le profil et l'environnement, priorités, workspace canonique quel que soit le répertoire courant, anomalies (explicite introuvable, miroir déclaré introuvable, illisible) jusque dans `--summary` et `--full` ;
- les lectures impossibles : fichiers, dossier et racine verrouillés (scan partiel ou racine illisible, jamais de plantage) ;
- le branchement de la vivacité : détecteur neutralisé injecté, canari qui lève ou qui mord mal (rien lu, signal manquant, fichier en trop, signal faux), puis `--summary` et `--full` lancés en sous-processus comme par un appelant (code 2 et « Audit incomplet » sur racine vide, recommandation de fix immédiat sur un parc corrompu, « Statut OK » sur un parc sain, sortie sans plantage quel que soit l'encodage de la console) ;
- le parc réel : scan non vide, couverture égale au comptage indépendant, lu en entier.

Les bancs d'essai (verrou d'illisibilité, lien symbolique, jonction) rendent trois états : posé, indisponible (primitive absente du système : `[skip-attendu]`), en échec (banc cassé : FAIL, jamais un skip).

Là où le garde de sync des skills est installé, son harnais compare en plus les dossiers signalés par Python et bash sur ses propres fixtures.

## Règles

- Ne JAMAIS modifier de fichier sans validation user (lecture seule par défaut).
- Le rapport markdown est versionné dans le workspace pour traçabilité historique.
- `dette-tracker.jsonl` est append-only — l'audit lit, ne réécrit pas.
- Premier passage (tracker absent) : message neutre, pas d'alerte.
- Interpréteur résolu par sonde réelle (`python` puis `python3`, Python 3.9 au minimum, 5 s par candidat quand un `timeout` GNU est disponible) : si aucun ne convient, skip-anomalie. Jamais `command -v` seul comme preuve.
