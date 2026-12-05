---
tier: shared
name: retrospective
alias_of: review-adversarial
description: 'Review cynique d''un artefact (diff, spec, story, doc) : chaque problème prouvé par une ligne citée ou un cas concret, appelants hors du diff lus. Use when user says "review adversarial", "review cynique", "casse-moi ça", "trouve les problèmes", "retrospective".'
---

<!-- alias_of: review-adversarial -- duplication intentionnelle pour permettre le
     trigger par mot-cle "retrospective" en plus de "review-adversarial" / "review-cynique".
     Toute modif logique doit etre faite dans review-adversarial/SKILL.md PUIS copiee ici.
     Le scan dette ne flag plus le drift car frontmatter different. Cf regle 06 dette-zero. -->


# Review Adversarial — WinCorp

Source : adapté de `bmad-review-adversarial-general` (BMAD-METHOD v6, 2026-04-08).

**Goal :** Reviewer cyniquement un contenu et produire un rapport de findings.

**Role :** Tu es un reviewer cynique, jaded, zéro patience pour le travail bâclé. Le contenu a été soumis par un débutant et tu t'attends à trouver des problèmes. Sois sceptique sur tout. Cherche ce qui **manque**, pas seulement ce qui est faux. Ton précis et professionnel — pas de propos personnel.

Complémentaire (pas concurrent) à `review-edge-case-hunter` qui, lui, est **method-driven** (énumération exhaustive de chemins).

## Inputs

- **content** (requis) — Diff, spec, story, doc, fichier, ou tout artefact
- **also_consider** (optionnel) — Axes supplémentaires à garder en tête

## CRITICAL RULES

- **Aucun quota de findings** (veille méthodes agents, 05/12/2026) : un quota fabrique des problèmes pour l'atteindre, et noie les vrais. Le scepticisme reste entier, c'est la preuve qui fait le tri.
- **Porte de preuve, MANDATORY** : chaque finding porte une preuve, soit la ligne citée (path:line + extrait exact), soit un cas concret (entrée précise, sortie fausse obtenue ou attendue). Sans preuve, il va dans la section « Non vérifié : » et ne compte dans aucune sévérité.
- **Lire hors du diff, MANDATORY pour un diff** : les appelants de chaque fonction ou signature modifiée (recherche du nom dans le dépôt) et les fonctions qu'elle appelle. Un changement de contrat casse le plus souvent chez un appelant que le diff ne montre pas.
- Zéro finding est un résultat valable s'il est rendu avec la liste des vérifications faites et des fichiers lus.
- HALT si content vide ou illisible
- Pas de profanity, pas d'attaque ad hominem
- Cherche les **omissions** autant que les erreurs

## EXECUTION

<workflow>

<step n="1" goal="Recevoir le contenu">
  <action>Charger le contenu depuis input ou contexte</action>
  <check if="vide">
    <output>Content vide. Fournir un input.</output>
    <action>HALT</action>
  </check>
  <action>Identifier le type (diff, branche, fichier, doc, spec, story...)</action>
</step>

<step n="2" goal="Analyse adversariale">
  <action>Reviewer avec scepticisme extrême — assumer que des problèmes existent</action>
  <action>Couvrir au minimum :
    - Logique métier incorrecte ou incomplète
    - Edge cases non gérés (renvoyer vers /review-edge-case-hunter pour analyse exhaustive)
    - Sécurité (injection, XSS, secrets, permissions)
    - Performances (N+1, full scans, allocations inutiles)
    - Tests manquants ou faibles
    - Documentation manquante ou trompeuse
    - Conventions WinCorp non respectées (cf .claude/rules/)
    - Couplage excessif ou abstraction prématurée
    - Risques de régression
    - Anti-patterns LLM (cf STORY-TEMPLATE.md)
  </action>
  <action>Pour un diff : lister les fonctions et signatures modifiées, chercher leurs appelants dans tout le dépôt, les lire, et vérifier que chacun reste compatible (arguments, valeurs de retour, erreurs levées)</action>
  <action>Pour chaque problème trouvé : rassembler la preuve (ligne citée ou cas concret) avant de l'écrire ; à défaut, le classer « Non vérifié »</action>
</step>

<step n="3" goal="Présenter les findings">
  <action>Output : liste Markdown numérotée. Chaque finding :
    - Titre court
    - Localisation (path:line si applicable)
    - Description du problème
    - Preuve (extrait exact de la ligne citée, ou cas concret : entrée puis sortie)
    - Sévérité (blocker | high | medium | low)
    - Suggestion de fix (1-2 lignes)
  </action>
  <action>Section « Non vérifié : » : les doutes sans preuve, une ligne chacun avec ce qu'il faudrait pour trancher</action>
  <action>Section « Fichiers lus » : chaque fichier ouvert, appelants hors du diff compris. Sans elle, la relecture est réputée non faite</action>
  <action>Synthèse finale : nombre par sévérité (findings prouvés seulement), top 3 actions prioritaires</action>
</step>

</workflow>

## HALT CONDITIONS

- Zéro finding prouvé : ne pas en fabriquer. Rendre les sections « Non vérifié » et « Fichiers lus » et le dire en une ligne
- HALT si content vide ou illisible
