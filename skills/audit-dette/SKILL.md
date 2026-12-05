---
name: audit-dette
description: "Audit dette silencieuse : scan SKILL.md (pre-check, skips typés, drift), refs path:line mortes, dette-tracker.jsonl, garde anti-drift des templates SDD (sync-spec-template), code mort et dépendances npm inutilisées d'un dépôt TypeScript/JavaScript (fallow). Génère rapport actionnable. Use: audit dette, dette report, dette tracker, scan dette, dépendances inutilisées, code mort, qu'est-ce qui ne sert plus."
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

## Procédure — Exécuter dans l'ordre

### Étape 1 — Lancer le scan

```bash
SKILL_DIR="$HOME/.claude/skills/audit-dette"
SCAN_PY="$SKILL_DIR/scan.py"

if [ ! -f "$SCAN_PY" ]; then
  echo "[skip-anomalie] scan.py absent dans $SKILL_DIR — skill non installé correctement"
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[skip-anomalie] python3 absent — installer Python 3.10+"
  exit 1
fi

# Mode : --summary (stats compactes) | --full (rapport markdown complet, défaut)
MODE="${1:---full}"
python3 "$SCAN_PY" "$MODE"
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

### Étape 1ter : code mort et dépendances inutilisées (fallow), sur demande

Quand : toute question « qu'est-ce qui ne sert plus ? » sur un dépôt TypeScript/JavaScript (dépendances npm, fichiers, exports, doublons, cycles d'import), ou `/audit-dette --fallow <dossier du dépôt>`. Jamais dans le passage automatique du rituel de début de session : 30 s à 1 min 30 par dépôt. Sans objet pour un dépôt Python (heimdall, mimir, odin). Pourquoi fallow plutôt qu'une recherche à la main : mesure du 05/12/2026 sur bifrost, 32 s et 11 dépendances trouvées sur 11, contre 8 min et 7 sur 11 (`wincorp-workspace/chantiers/2026-12-codegraph-etat/RAPPORT.md`, section 8).

```bash
DEPOT="<dossier du dépôt>"   # racine du dépôt (ou de son worktree), là où est package.json
SORTIE="$(mktemp)"

if ! command -v npx >/dev/null 2>&1; then
  echo "[skip-anomalie] npx absent : installer Node 20+"
  exit 1
fi
if [ ! -f "$DEPOT/package.json" ]; then
  echo "[skip-attendu] $DEPOT sans package.json : fallow ne couvre que TypeScript/JavaScript"
  exit 0
fi

# Version figée (jamais npx sans version), télémétrie coupée, lecture seule.
# Un échec de fallow ne doit jamais passer pour un dépôt sain : sortie non nulle ou JSON vide = arrêt.
if ! ( cd "$DEPOT" && DO_NOT_TRACK=1 FALLOW_TELEMETRY_DISABLED=1 npx -y fallow@3.53.0 --format json --quiet ) > "$SORTIE"; then
  echo "[skip-anomalie] fallow a échoué sur $DEPOT : aucun résultat exploitable"
  exit 1
fi

python3 - "$SORTIE" <<'EOF'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError) as err:
    sys.exit(f"[skip-anomalie] sortie fallow illisible : {err}")
if not isinstance(d, dict) or "check" not in d:
    sys.exit("[skip-anomalie] sortie fallow sans section check : résultat non fiable")
for diag in d.get("workspace_diagnostics", []):
    if diag.get("degrades_analysis"):
        print("ANALYSE DÉGRADÉE", diag.get("path", ""), diag.get("message", ""))
# Toutes les catégories de check : dépendances, fichiers, exports, types, doublons d'export, cycles.
for categorie, constats in d["check"].items():
    if isinstance(constats, list):
        for x in constats:
            cible = x.get("package_name") or x.get("export_name") or x.get("files") or ""
            print(categorie, x.get("path", ""), cible)
# Code dupliqué : un groupe par ligne, avec ses fichiers.
for groupe in d.get("dupes", {}).get("clone_groups", []):
    fichiers = sorted({i.get("file") or i.get("path", "") for i in groupe.get("instances", [])})
    print("clone_group", groupe.get("line_count"), "lignes", fichiers)
EOF
```

Chaque constat est un **candidat**, jamais une preuve. Avant tout retrait, le vérifier par recherche texte dans le dépôt (hors `node_modules`, verrous et `package.json`). Fausses alertes déjà rencontrées (05/12/2026) :

- police lue par chemin dans `node_modules` (`next/font/local`, `path: '../../node_modules/@fontsource-variable/...'`) : bifrost, 4 polices signalées à tort ;
- dépendance exigée par un cadre sans import direct (`graphql` pour Payload) : frigg-cms ;
- script lancé à la main ou en ligne de commande, vu comme fichier inutilisé : thor `scripts/_diag-*`, émetteurs de sindri ;
- modèle de site (`sites/_template-vitrine`) : ses dépendances servent aux sites créés à partir de lui.

Ne jamais lancer `fallow fix` sans validation, ni `fallow hooks install` (il pose ses propres crochets git, en conflit avec ceux de `deploy-git-hooks.sh`). fallow laisse un cache `.fallow/` qui s'exclut lui-même de git. Un retrait confirmé passe par une PR du dépôt concerné (build, lint et tests verts).

### Étape 2 — Présenter le rapport

Si `--full` : le scan génère `<workspace>/.claude/dette-reports/dette-report-YYYY-MM-DD.md`. Le présenter en lecture brève + invitation à drill-down.

Si `--summary` : afficher les lignes de stats (TODO non tracés, drift skills, frontmatter mismatch, content anomalies, templates corrompus, agents au nom divergent ou absent, refs mortes, marqueurs debug).

### Étape 3 — Proposer 3 actions

1. **Sprint dette ciblé** : si > 30 entrées non tracées OU dette > 90 jours → chantier dédié de cleanup.
2. **Fix immédiat** : si dette critique (drift skills, agent au nom divergent ou absent, ref path:line morte sur règle active) → fix dans la session courante. Un agent au nom divergent ou absent se restaure depuis l'historique git du miroir AVANT toute synchronisation : sinon la copie écrasée se propage aux autres postes.
3. **Tracer + ignorer** : si dette acceptable → ajouter une ref datée au TODO existant pour le tracer.

Ne jamais auto-fixer sans validation utilisateur explicite (sauf trivial : ajout de ref date sur un TODO).

## Périmètre du scan

| Cible | Détection |
|---|---|
| `~/.claude/skills/*/SKILL.md` | Commandes externes sans pre-check, redirections silencieuses, skips non typés ; drift hash cross-skills ; frontmatter mismatch ; contenu non-markdown ; templates corrompus |
| `~/.claude/agents/*.md` (fichiers à plat) | Champ `name:` du frontmatter différent du nom du fichier (casse comprise) : agent écrasé par le contenu d'un autre (signalé comme tel si ce nom est celui d'un autre agent présent) ou renommage inachevé ; frontmatter sans champ `name:`. Le résumé donne le nombre d'agents réellement lus |
| `<workspace>/.claude/rules/*.md` + notes de mémoire | Refs `path:line` ou wikilinks pointant vers des fichiers absents |
| `<workspace>/.claude/dette-tracker.jsonl` | TODO/FIXME/HACK/XXX non tracés |
| code applicatif du workspace (`.ts/.js/.py`) | Marqueurs debug oubliés (`console.log`, `debugger`, `pdb.set_trace`), hors chemins CLI/scripts/workers/tests |
| copies de `SPEC-TEMPLATE.md` du parc | Drift d'empreinte vs master saga (étape 1bis, garde `wincorp-saga/scripts/sync-spec-template.sh`) |
| dépôt TypeScript/JavaScript désigné (sur demande) | Dépendances npm inutilisées ou non déclarées, fichiers inutilisés, cycles d'import (étape 1ter, fallow 3.53.0 figé) |

## Format du rapport

`<workspace>/.claude/dette-reports/dette-report-YYYY-MM-DD.md` :

```markdown
# Rapport audit dette — YYYY-MM-DD
## Résumé chiffré
## Skills sans pre-check
## Drift entre skills (hash compare)
## Frontmatter mismatch
## Content anomalies
## Templates corrompus
## Agents : champ name différent du nom du fichier, ou absent
## Refs path:line mortes
## TODO/FIXME non tracés — top 10 par âge
## Marqueurs debug oubliés
## Recommandation
```

## Règles

- Ne JAMAIS modifier de fichier sans validation user (lecture seule par défaut).
- Le rapport markdown est versionné dans le workspace pour traçabilité historique.
- `dette-tracker.jsonl` est append-only — l'audit lit, ne réécrit pas.
- Premier passage (tracker absent) : message neutre, pas d'alerte.
- Pre-check `python3` obligatoire — si absent, skip-anomalie.
- Pre-check `npx` obligatoire pour l'étape 1ter : si absent, skip-anomalie.
