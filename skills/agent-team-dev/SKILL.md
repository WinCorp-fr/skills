---
tier: shared
name: agent-team-dev
description: >
  Templates Agent Teams pour le développement WinCorp : 3 agents par défaut,
  2 tours de correction au maximum. Utiliser quand le travail se découpe en
  parties indépendantes menées en même temps : refactoring cross-repo, bug
  multi-couche, feature dont le code et les tests avancent séparément. Pas pour
  un travail qui s'enchaîne, même sur plusieurs fichiers.
---

# Agent Teams — Templates de développement WinCorp

Prérequis : `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` dans `~/.claude/settings.json`.

## Quand utiliser

Le travail contient au moins deux parties qui avancent en même temps sans s'attendre :

- Refactoring cross-repo (ex: wincorp-mimir + wincorp-heimdall + wincorp-bifrost)
- Bug multi-couche (API + Web + DB), une hypothèse par couche
- Nouvelle feature dont le contrat est écrit : le code et les tests partent de lui séparément

Le nombre de fichiers ne suffit pas à justifier une équipe.

## Quand NE PAS utiliser

- Travail qui s'enchaîne (chaque étape attend la précédente), même sur plusieurs fichiers :
  une seule session, puis une relecture à la fin
- Fix simple, tâche mono-fichier
- Création de skill/agent
- Tâches métier d'un domaine client (comptabilité, fiscalité, juridique…) — utiliser les skills/subagents dédiés
- Tâches purement exploratoires (utiliser Agent Explore)

## Critère de scission — à vérifier AVANT de composer l'équipe

Ne scinder le travail en plusieurs teammates QUE si au moins un critère est vrai :

- **Parties indépendantes** (ex : deux repos adaptés en même temps au même contrat)
- **Outils/permissions différents** (ex : l'un écrit le code, l'autre est en lecture seule pour la review)
- **Modèle différent** (ex : Sonnet build vs Opus review)
- **Garde-fous différents** (ex : producteur vs challenger à mandat adverse)

Sinon : UN teammate qui boucle. Une mécanique séquentielle (« chercher → extraire → résumer »)
= 1 teammate, jamais 3 — scinder par étape mécanique est de la sur-ingénierie, pas de la rigueur.

## Règle 80/20 — la spec de la tâche prime sur le persona

80 % de l'effort dans la description de la tâche et sa sortie attendue, 20 % dans le rôle.
Un persona affûté ne rattrape jamais un mandat flou. Chaque teammate spawné reçoit OBLIGATOIREMENT :

- **1 tâche = 1 objectif** — jamais « analyse ET corrige ET documente » dans un même mandat
- **Sortie attendue explicite** : format (fichier, diff, liste), structure (sections attendues),
  marqueurs de qualité (path:line, preuves, tests référencés)

Les blocs « Sortie attendue par teammate » des templates ci-dessous sont à adapter, jamais à supprimer.

## Plafonds — valables pour tous les templates

- **3 agents par défaut.** 4 ou 5 seulement si l'utilisateur le demande ou l'accepte ; jamais plus de 5
  sans son accord.
- **Une seule relecture, une fois le travail produit**, pas après chaque étape.
- **2 tours de correction au maximum.** Le relecteur ne revérifie que ce qui a été corrigé. Après le
  2e tour, l'équipe s'arrête et la session remet à l'utilisateur les objections restantes, avec leur preuve.
- **Même échec deux fois** : changer d'approche ou s'arrêter, jamais une 3e tentative identique.

---

## Template 1 — Production + Relecture (standard, 3 agents)

Pour une feature ou un module. La session principale écrit d'abord le contrat (interfaces, flux de
données, arbitrages tranchés) : les deux producteurs partent de lui sans s'attendre.

```
Crée une agent team pour {description de la tâche}.
Contrat à respecter : {chemin du contrat ou de la spec}.

Équipe :
- Un teammate "implementeur" qui code les fonctions en respectant
  les conventions du repo ({conventions spécifiques}).
- Un teammate "testeur" qui écrit les tests à partir du contrat,
  en même temps que l'implémenteur, sans attendre son code.
- Un teammate "relecteur", en lecture seule, qui commence quand les deux
  autres ont fini : bugs, cas limites, erreurs logiques, failles de
  sécurité, écarts au contrat.

Sortie attendue par teammate (1 tâche = 1 objectif) :
- implementeur : code + liste des fichiers modifiés en path:line
- testeur : tests nommés d'après la règle vérifiée, rouges sans le code, verts avec
- relecteur : findings numérotés (fichier:ligne, symptôme, preuve reproductible),
  chacun classé majeur ou mineur

Règles :
- Seuls les findings majeurs ouvrent un tour de correction ; les mineurs sont listés
- 2 tours de correction au maximum, puis arrêt et liste des objections restantes
- Terminé = tous les tests passent et aucun finding majeur ouvert
- Conventions : {TypeScript strict | Python 3.12+ Ruff | etc.}
- Ne pas toucher aux fichiers hors scope : {liste des fichiers protégés}
```

Renfort possible, sur demande ou accord de l'utilisateur : un "architecte" qui écrit le contrat avant les
autres (arbitrages structurants encore ouverts), un second relecteur dédié à la sécurité (connexion,
droits, cloisonnement entre clients).

## Template 2 — Debug par hypothèses concurrentes

Pour les bugs difficiles multi-couche :

```
Crée une agent team pour investiguer {description du bug}.

Équipe investigation (hypothèses parallèles) :
- Un teammate "frontend" qui cherche la cause côté React/Next.js
  (state, rendering, fetch, cookies, middleware)
- Un teammate "backend" qui cherche la cause côté FastAPI/Python
  (endpoints, validation, auth, DB queries)
- Un teammate "data" qui cherche la cause côté Supabase/PostgreSQL
  (RLS policies, migrations, data integrity)

Sortie attendue par investigateur (1 tâche = 1 objectif) :
- hypothèse + verdict CONFIRMÉE / RÉFUTÉE + preuves sourcées
  (logs, requête, path:line) — jamais d'interprétation sans fait

Règles adversariales :
- Chaque investigateur doit non seulement prouver sa théorie mais
  CONTESTER celles des autres avec des arguments factuels, en un seul tour
- Quand une cause est prouvée, un investigateur implémente le fix
  et un autre vérifie que ça résout effectivement le bug
- Aucune cause prouvée après 2 tours : arrêt, avec les faits établis et
  les hypothèses écartées
- Produire un post-mortem à la fin : cause racine + fix + leçons (1 fichier .md)
```

## Template 3 — Refactoring cross-repo

Pour les refactorings qui touchent plusieurs repos wincorp :

```
Crée une agent team pour refactorer {description}.

Équipe :
- Un teammate "common" qui modifie wincorp-mimir (la librairie partagée)
  et s'assure que les tests passent (pytest)
- Un teammate "api" qui adapte wincorp-heimdall aux changements de common
  et vérifie les endpoints (pytest-asyncio)
- Un teammate "web" qui adapte wincorp-bifrost côté frontend
  et vérifie le build (vitest + next build)

Sortie attendue par teammate (1 tâche = 1 objectif) :
- common / api / web : diff + résultat des vérifications de son repo
  (commande exacte + exit code)

Ordre : common d'abord, puis api et web en même temps.
Web attend api seulement si le contrat de l'API change.
```

La session principale fait elle-même la vérification d'ensemble à la fin (tests end-to-end, commandes
rejouées et leur statut) : pas de 4e agent pour cela.

---

## Conventions à injecter

Selon le repo ciblé, injecter les conventions appropriées :

| Repo | Conventions |
|------|------------|
| wincorp-mimir | Python 3.12+, pytest, Ruff, Decimal pour les montants, typage strict |
| wincorp-heimdall | Python 3.12+, FastAPI, pytest-asyncio, Supabase asyncpg, JWT auth |
| wincorp-bifrost | TypeScript strict, Next.js 14 App Router, React 19, Tailwind, @supabase/ssr |
| wincorp-thor | TypeScript, Playwright, Claude Vision, profiles YAML |

## Consommation de tokens

Les Agent Teams consomment 3-10x plus qu'une session simple selon le nombre d'agents.
Nombre d'agents et nombre de tours : section « Plafonds ».
