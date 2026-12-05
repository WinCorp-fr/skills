---
tier: shared
---

# verif-livrable : workflow

## Goal

Ne jamais déclarer « fait » un PDF, un Word ou un Excel destiné à un lecteur sans (1) un contrôle déterministe à zéro défaut bloquant et (2) la relecture de l'image de chaque page. Le script constate ; c'est l'agent (ou la personne) qui corrige le fichier source puis régénère.

## CRITICAL RULES

- MANDATORY: Execute ALL steps IN EXACT ORDER
- HALT immediately when halt-conditions are met
- Each action within a step is REQUIRED to complete that step
- Le code de sortie fait foi : `0` aucun défaut bloquant, `1` défauts, `2` outil (aucun verdict : le livrable n'est PAS contrôlé), `4` plafond atteint.
- Plafond dur : 3 tours de correction. Au tour 4 le script refuse (code 4) : remettre la liste des défauts restants à une personne, ne pas boucler.
- Un code 2 n'est jamais un succès. `--sans-rendu` n'est permis que si LibreOffice ne peut pas être installé, et se signale tel quel dans le compte rendu (`[skip-bypass]`).
- Aucun jugement « ça a l'air bon » à la place du script ; aucune image déclarée relue sans l'avoir ouverte.

## INITIALIZATION

### Configuration Loading
- `communication_language` = FR
- `script` = `verif_livrable.py`, dans le dossier de cette skill (installée : `~/.claude/skills/verif-livrable/verif_livrable.py`)
- `livrable` = chemin du fichier produit (`.pdf`, `.docx`, `.xlsx`)
- `sources` = fichiers d'où viennent les chiffres, s'il y en a (`.xlsx`, `.csv`, `.pdf`, `.docx`, `.txt`, `.md`)

### Pré-requis environnement

```bash
command -v python >/dev/null 2>&1 || command -v python3 >/dev/null 2>&1 || echo "[skip-anomalie] python absent : installer Python 3.12+"
python -c "import fitz, openpyxl, docx" 2>/dev/null || echo "[skip-anomalie] dependances absentes : pip install -r requirements.txt (dossier de la skill)"
command -v soffice >/dev/null 2>&1 || [ -f "/c/Program Files/LibreOffice/program/soffice.com" ] || echo "[skip-anomalie] LibreOffice absent : Windows winget install TheDocumentFoundation.LibreOffice ; Linux apt install libreoffice-calc libreoffice-writer"
```

Une ligne `[skip-anomalie]` affichée = installer avant d'aller plus loin (le script répondrait de toute façon code 2).

## EXECUTION

<workflow>

<step n="1" goal="Contrôler le livrable (tour 1)">
  <action>Lancer `python verif_livrable.py LIVRABLE --tour 1 [--source SOURCE ...] --rendu DOSSIER_RENDU`. Prendre pour DOSSIER_RENDU un dossier de travail, jamais le dossier client du livrable.</action>
  <check if="code 2">
    <output>ERREUR D'OUTIL : message affiché par le script</output>
    <action>Corriger la cause (dépendance, fichier, format) puis relancer ce step. HALT si la cause ne dépend pas de l'agent.</action>
  </check>
</step>

<step n="2" goal="Corriger les défauts bloquants">
  <action>Pour chaque défaut (règle, lieu, extrait) : corriger le fichier SOURCE du livrable (script de génération, gabarit, données), jamais le PDF à la main. Régénérer.</action>
  <action>Relancer avec `--tour 2`, puis `--tour 3` si besoin.</action>
  <check if="code 4 (tour 4 demandé) ou défauts restants au tour 3">
    <output>Liste des défauts restants avec leur lieu</output>
    <action>HALT : remettre la liste à une personne, ne pas déclarer fait.</action>
  </check>
</step>

<step n="3" goal="Regarder les alertes">
  <action>Chaque alerte (R7 page orpheline, R8 page surchargée, R11 montant absent, R12 police) est regardée et tranchée : corrigée, ou gardée avec sa raison en une ligne dans le compte rendu.</action>
</step>

<step n="4" goal="Relire le rendu">
  <action>Ouvrir CHAQUE image listée sous « Images à relire » (outil Read) et chercher ce que le script ne voit pas : montant coupé sur deux lignes, tableau qui déborde, logo déformé, titre seul en bas de page, mention interne dans un document client.</action>
  <check if="défaut visuel trouvé">
    <action>Retour au step 2 (le tour compte).</action>
  </check>
</step>

<step n="5" goal="Compte rendu">
  <action>Remplir `checklist.md` dans la réponse : code final, tour, alertes et leur sort, images relues (nombre), `non_fait` recopié tel quel.</action>
</step>

</workflow>

## Règles contrôlées (rappel)

R1 repère oublié · R2 résidu Markdown · R3 tiret cadratin (levable par `--autoriser-tirets`) · R4 erreur de calcul · R5 `###` · R6 page vide · R7 page orpheline (alerte) · R8 page surchargée (alerte) · R9 somme incomplète · R10 ligne d'équilibre non nulle · R11 montants (alerte, bloquant avec `--montants-stricts`) · R12 police non incorporée (alerte) · R13 fichier vide ou sans texte.

## Table de diagnostic

| Symptôme observé | Cause probable | Correction |
|---|---|---|
| Conversion qui ne rend jamais la main sous Windows (180 s) | `soffice.exe` est un lanceur graphique qui ne rend pas la main à un processus aux sorties capturées (mesuré le 05/12/2026) | Le script remplace `soffice.exe` par `soffice.com` (même dossier), y compris quand `VERIF_LIVRABLE_SOFFICE` est posé |
| Premier contrôle Word ou Excel lent (environ 45 s) | Création du profil LibreOffice dédié au premier appel | Normal ; les appels suivants réutilisent le profil (environ 7 s) |
| Rendu PDF qui montre « #DIV/0 ! » avec une espace | LibreOffice en français insère une espace avant `!` | Attrapé par R4, rien à faire côté script |
