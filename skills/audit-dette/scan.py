#!/usr/bin/env python3
"""Skill audit-dette : scan de la dette silencieuse de l'ecosysteme.

Audite la dette technique non couverte par les hooks runtime (pre-check
binaires, marqueurs debug oublies). Le schema scanne (nom du workspace,
dossier de notes, prefixe des notes) est externalise en constantes
surchargeables par variables d'environnement (cf bloc CONFIG) : aucun chemin
specifique en dur, le scanner fonctionne pour n'importe quel dev / workspace.

Modes :
  --summary  : stats compactes
  --full     : rapport markdown complet dans dette-reports/
  --selftest : auto-verification du detecteur de corruption (0 vert, 1 echec,
               2 ABORT : canari non vu, exception, parc reel absent ou vide)
  --summary et --full rendent le code 2 quand l'audit est incomplet (ligne
  [skip-anomalie]) : canari muet, racine des skills absente ou illisible, scan
  vide, partiel ou incomplet, manifest des purgees introuvable ou illisible,
  miroir perso declare introuvable.

Sources scannees (resolues au runtime depuis l'environnement du dev courant) :
  ~/.claude/skills/*/SKILL.md             : pre-check absents, drift hash,
                                            frontmatter mismatch, content anomaly
  ~/.claude/skills/**/*.md                : corruption interne des dossiers
  <workspace>/.claude/rules/              : refs path:line mortes
  <dossier de notes>/<prefixe>*.md        : refs path:line mortes
  <workspace>/.claude/dette-tracker.jsonl : TODO/marqueurs debug

Sortie :
  --summary -> stdout
  --full    -> ecrit dette-report-YYYY-MM-DD.md + stdout chemin

Detections skills (defense en profondeur, 4 niveaux complementaires) :
  1. detect_skill_drift          : hash bit-pour-bit identique entre 2 skills
  2. detect_frontmatter_mismatch : pas de --- ou name != nom_dossier
  3. detect_skill_content_anomaly: shebang, imports Python, contenu non-markdown
  4. scan_skill_file_corruption  : fichier d'un dossier ecrase par un voisin
     (S1 copie d'un SKILL.md, S2 step decale, S3 copie du SKILL.md du dossier,
     S3b paire de freres identiques), jumeau du garde bash de la sync des skills
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple


# --- CONFIG : schema de scan externalise (multi-dev / depot partage) ---
# Defauts = schema de l'auteur ; surchargeables par variables d'environnement
# (renseignees via le profil dev local). Aucun littéral confidentiel ici : les
# valeurs par defaut restent generiques (un dossier de notes, un prefixe).
WORKSPACE_NAME = os.environ.get("AUDIT_DETTE_WORKSPACE_NAME", "wincorp-workspace")
MEMORY_DIRNAME = os.environ.get("AUDIT_DETTE_MEMORY_DIRNAME", "memory")
NOTE_PREFIX = os.environ.get("AUDIT_DETTE_NOTE_PREFIX", "feedback_")
PROJECT_SLUG_SUFFIX = os.environ.get(
    "AUDIT_DETTE_SLUG_SUFFIX", "-Documents-" + WORKSPACE_NAME
)
# Racine des skills scannees (vide = ~/.claude/skills).
SKILLS_ROOT_OVERRIDE = os.environ.get("AUDIT_DETTE_SKILLS_ROOT", "")
# Manifest des skills purgees : resolu a l'appel par purged_manifest_path() (variable
# AUDIT_DETTE_PURGED_MANIFEST, sinon miroir perso declare par le profil dev local).
PROFILE_PATH = os.path.join(os.path.expanduser("~"), ".claude", "profile.env")


# Binaires sous enforcement (miroir du hook de pre-check des binaires)
ENFORCED_BINARIES = [
    "obsidian", "gh", "node", "npm", "npx", "pnpm", "yarn", "tsc",
    "python", "python3", "pip", "pip3", "pytest", "mypy", "ruff",
    "eslint", "prettier", "jq", "sops", "age", "docker",
    "docker-compose", "psql", "mysql",
]

BASH_BLOCK_REGEX = re.compile(r"```(?:bash|sh)\n(.*?)```", re.DOTALL)
BYPASS_REGEX = re.compile(r"precheck-handled(?:-elsewhere)?", re.IGNORECASE)
# path doit commencer par `.` (ex: .claude/hooks/X.py) ou `\w`
# (ex: repo-exemple/...). Lookbehind exclut `/`, `\w`, `.`, `-` pour eviter de matcher
# au milieu d'un autre path (ex: `repo-exemple/...` matchait aussi `exemple/...` apres `-`,
# `repo.exemple/...` matchait aussi `sous/...` apres `.`). Apres le 1er char, autoriser `()`
# (Next.js Route Groups: app/(payload)/api/...).
PATH_LINE_REGEX = re.compile(
    r"(?<![/\w.\-])([\.\w][\w./\-()]*\.(?:md|py|ts|tsx|js|jsx|sh|json|yaml|yml)):(\d+)"
)
WIKILINK_REGEX = re.compile(r"\[\[([\w_\-]+)(?:\|[^\]]+)?\]\]")
TRACKED_TODO_REGEX = re.compile(
    r"\b(?:TODO|FIXME|HACK|XXX)\(\d{4}-\d{2}-\d{2}\s*,\s*[^\)]+\)"
)

# Paths où console.log/debugger/pdb sont l'output legit (output legitime dans scripts CLI / workers / tests).
# Pas appliqué aux TODO/FIXME/HACK/XXX qui restent dette partout (sauf tests).
LEGIT_DEBUG_PATH_PATTERNS = (
    "/scripts/", "\\scripts\\", "scripts/",  # CLI tools (relatif ou absolu)
    "/cli/", "\\cli\\",
    "/bin/", "\\bin\\",
    "/worker/", "\\worker\\",
    "/__tests__/", "\\__tests__\\",
    "/tests/", "\\tests\\",
    ".test.", ".spec.",
)


def is_legit_debug_path(file_path: str) -> bool:
    """True si console.log/debugger/pdb dans ce fichier est l'output legit (chemins CLI/scripts/workers/tests)."""
    if not file_path:
        return False
    norm = file_path.replace("\\", "/").lower()
    # Tests : pattern .test. / .spec. ou répertoire dédié
    if "/__tests__/" in norm or "/tests/" in norm:
        return True
    if ".test." in norm or ".spec." in norm:
        return True
    # CLI / scripts / workers
    if "/scripts/" in norm or norm.startswith("scripts/"):
        return True
    if "/cli/" in norm or norm.startswith("cli/"):
        return True
    if "/bin/" in norm or norm.startswith("bin/"):
        return True
    if "/worker/" in norm or norm.startswith("worker/"):
        return True
    # Seeds Prisma (prisma/seed.ts) : batch one-off, console.log = output legit
    if "/prisma/" in norm or norm.startswith("prisma/"):
        return True
    # Scripts build/setup/post/emit (.mjs/.cjs hors src/) : tooling, jamais applicatif
    if norm.endswith((".mjs", ".cjs")) and "/src/" not in norm:
        return True
    # Outils CLI (package *-cli, fichier *-cli.* ou cli.*) : console.log = output principal
    if "-cli/" in norm or "-cli." in norm or "/cli." in norm or norm.startswith("cli."):
        return True
    # Throwaway / expérimentations ponctuelles (chantiers/)
    if "/chantiers/" in norm or norm.startswith("chantiers/"):
        return True
    # Infra Claude Code & sync : les hooks DEFINISSENT ces patterns (faux positif self),
    # skills/scan = outillage, pas du code produit.
    if (".claude/" in norm or "/hooks/" in norm or "hooks-snapshot" in norm
            or "claude-sync-source/" in norm):
        return True
    return False


# console.warn / console.error sont des channels production legit (Sentry, Coolify logs).
# Le hook detect-debt-markers les filtre desormais (regex log|debug|info uniquement),
# mais les anciennes entrees dans dette-tracker.jsonl ont type=console.log pour tous
# les console.X. On filtre par contexte pour les anciennes entrees.
CONSOLE_LEGIT_CHANNEL_REGEX = re.compile(r"console\.(warn|error)\s*\(")


def is_legit_debug_entry(entry: dict) -> bool:
    """True si entry est un faux positif debug (faux positif debug + channels production)."""
    if is_legit_debug_path(entry.get("file", "")):
        return True
    # console.warn/error = channels production legit (pas debug oublie)
    if entry.get("type") == "console.log":
        ctx = entry.get("context", "") or ""
        if CONSOLE_LEGIT_CHANNEL_REGEX.search(ctx):
            return True
    return False


# --- Scan LIVE des debug markers (robuste vs dette-tracker.jsonl append) ---
# Le tracker accumule des entrées historiques (console.log depuis supprimés du
# code) → sur-rapport chronique. Le scan live reflète l'état RÉEL du code.
DEBUG_SCAN_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py")
DEBUG_PRUNE_DIRS = {
    "node_modules", "dist", ".next", "build", "coverage", "out",
    ".git", ".turbo", "__pycache__", ".venv", "venv", ".cache",
}
CONSOLE_LOG_RE = re.compile(r"console\.log\s*\(")
DEBUGGER_RE = re.compile(r"(?:^|[\s;{])debugger\s*;?\s*$")
PDB_RE = re.compile(r"pdb\.set_trace\s*\(|(?:^|\s)breakpoint\s*\(\s*\)")
ESLINT_DISABLE_NOCONSOLE_RE = re.compile(r"eslint-disable.*no-console")


def scan_debug_markers_live(workspace_root: str) -> "tuple[Counter, dict]":
    """Scan live des debug markers oubliés dans le code applicatif.

    Source de vérité = le code réel (PAS dette-tracker.jsonl qui accumule des
    entrées stale). Exclut : chemins CLI (scripts/worker/cli/bin/tests),
    console.warn/error (channels prod), console.log justifié par
    `eslint-disable no-console` (pattern légitime du codebase). Cf conventions de chemins CLI/tests.
    """
    counts: Counter = Counter()
    hits: dict = {"console.log": [], "debugger": [], "pdb.set_trace": []}
    for root, dirs, files in os.walk(workspace_root):
        dirs[:] = [d for d in dirs if d not in DEBUG_PRUNE_DIRS]
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in DEBUG_SCAN_EXTS:
                continue
            fpath = os.path.join(root, fn)
            rel = os.path.relpath(fpath, workspace_root).replace("\\", "/")
            if is_legit_debug_path(rel):
                continue
            try:
                with open(fpath, encoding="utf-8", errors="replace") as fh:
                    file_lines = fh.read().splitlines()
            except OSError:
                continue
            is_py = ext == ".py"
            for idx, line in enumerate(file_lines):
                if is_py:
                    if PDB_RE.search(line):
                        counts["pdb.set_trace"] += 1
                        hits["pdb.set_trace"].append(f"{rel}:{idx + 1}")
                    continue
                if CONSOLE_LOG_RE.search(line):
                    prev = file_lines[idx - 1] if idx > 0 else ""
                    if not (ESLINT_DISABLE_NOCONSOLE_RE.search(line)
                            or ESLINT_DISABLE_NOCONSOLE_RE.search(prev)):
                        counts["console.log"] += 1
                        hits["console.log"].append(f"{rel}:{idx + 1}")
                if DEBUGGER_RE.search(line):
                    counts["debugger"] += 1
                    hits["debugger"].append(f"{rel}:{idx + 1}")
    return counts, hits


def home() -> str:
    return os.path.expanduser("~")


def find_workspace_root() -> str:
    """Trouve le workspace en partant de cwd, fallback HOME/Documents/<name>."""
    cwd = os.getcwd()
    home_dir = home()
    p = cwd
    while True:
        if os.path.basename(p) == WORKSPACE_NAME:
            return p
        # `.claude/settings.json` marque un workspace de projet — mais exclure le
        # `.claude` GLOBAL de HOME (~/.claude), qui n'est PAS un workspace projet.
        if p != home_dir and os.path.isfile(
            os.path.join(p, ".claude", "settings.json")
        ):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    fallback = os.path.join(home_dir, "Documents", WORKSPACE_NAME)
    if os.path.isdir(fallback):
        return fallback
    return cwd


def has_precheck(content: str, binary: str) -> bool:
    patterns = [
        rf"\bcommand\s+-v\s+{re.escape(binary)}\b",
        rf"\bwhich\s+{re.escape(binary)}\b",
        rf"\btype\s+-p\s+{re.escape(binary)}\b",
        rf"\b{re.escape(binary)}\s+--help\b",
        rf"\b{re.escape(binary)}\s+--version\b",
    ]
    return any(re.search(p, content) for p in patterns)


def scan_skill_for_unprotected_binaries(skill_path: str) -> list[str]:
    try:
        with open(skill_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return []
    if BYPASS_REGEX.search(content):
        return []
    violations: list[str] = []
    for match in BASH_BLOCK_REGEX.finditer(content):
        block = match.group(1)
        for binary in ENFORCED_BINARIES:
            if binary in violations:
                continue
            usage = rf"(?m)^\s*(?:[A-Z_]+=\$\([^)]*\)\s*)?{re.escape(binary)}\b"
            if re.search(usage, block) and not has_precheck(content, binary):
                violations.append(binary)
    return violations


def hash_content(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except Exception:
        return ""


def detect_skill_drift(skills_root: str) -> list[tuple[str, str, int]]:
    """Detecte les SKILL.md identiques bit-a-bit ou >95% similaires en taille."""
    skills: dict[str, tuple[str, int]] = {}
    if not os.path.isdir(skills_root):
        return []
    for entry in sorted(os.listdir(skills_root)):
        skill_dir = os.path.join(skills_root, entry)
        skill_md = os.path.join(skill_dir, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        h = hash_content(skill_md)
        try:
            size = os.path.getsize(skill_md)
        except Exception:
            continue
        skills[entry] = (h, size)

    drifts: list[tuple[str, str, int]] = []
    by_hash: dict[str, list[str]] = defaultdict(list)
    for name, (h, _) in skills.items():
        if h:
            by_hash[h].append(name)
    for h, names in by_hash.items():
        if len(names) > 1:
            for i, a in enumerate(names):
                for b in names[i + 1:]:
                    drifts.append((a, b, skills[a][1]))
    return drifts


def detect_skill_content_anomaly(skills_root: str) -> list[tuple[str, str]]:
    """Detecte SKILL.md dont le contenu n'est PAS du markdown.

    Complementaire a detect_frontmatter_mismatch : dit POURQUOI un SKILL.md
    est corrompu (shebang, code Python, etc.) au lieu de juste "<no-frontmatter>".

    Complement utile quand un SKILL.md a ete ecrase par un script (shebang) ou
    par du code (imports Python) : sans ce check, on ne verrait que
    `<no-frontmatter>` sans pointer vers la cause reelle.

    Patterns suspects detectes (10 premieres lignes) :
    - shebang `#!/` en ligne 1 (script bash/python a la place d'un .md)
    - 1ere ligne non-vide ne commence pas par `---` (frontmatter), `#` (titre),
      ou `>` (blockquote) — SKILL.md doit etre du markdown
    - `from __future__` / `import os` / `import sys` dans les 10 premieres lignes

    Retourne liste de (skill_dir_name, reason).
    """
    anomalies: list[tuple[str, str]] = []
    if not os.path.isdir(skills_root):
        return anomalies
    for entry in sorted(os.listdir(skills_root)):
        skill_md = os.path.join(skills_root, entry, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        try:
            with open(skill_md, "r", encoding="utf-8") as f:
                first_lines: list[tuple[int, str]] = []
                for i, raw in enumerate(f):
                    if i >= 10:
                        break
                    line = raw.rstrip("\n").rstrip("\r")
                    first_lines.append((i, line))
        except Exception:
            continue
        if not first_lines:
            continue
        # Trouver la premiere ligne non-vide
        first_nonblank: tuple[int, str] | None = None
        for idx, line in first_lines:
            if line.strip():
                first_nonblank = (idx, line)
                break
        if first_nonblank is None:
            continue
        first_idx, first_line = first_nonblank
        # Check 1 : shebang en debut
        if first_line.startswith("#!/"):
            anomalies.append((entry, f"shebang ligne {first_idx + 1} : `{first_line[:60]}`"))
            continue
        # Check 2 : premier non-vide ne commence pas par marqueur markdown valide
        # (frontmatter `---`, titre `#`, blockquote `>`, separator HTML `<!--`)
        valid_starts = ("---", "#", ">", "<!--")
        if not any(first_line.startswith(s) for s in valid_starts):
            anomalies.append(
                (entry, f"ligne {first_idx + 1} non-markdown : `{first_line[:60]}`")
            )
            continue
        # Check 3 : import / class / def Python dans les 10 premieres lignes
        # (au cas ou shebang absent mais code Python present)
        python_markers = ("from __future__", "import os", "import sys", "import re")
        for idx, line in first_lines:
            stripped = line.lstrip()
            if any(stripped.startswith(m) for m in python_markers):
                anomalies.append(
                    (entry, f"Python import ligne {idx + 1} : `{line.strip()[:60]}`")
                )
                break
    return anomalies


def detect_frontmatter_mismatch(skills_root: str) -> list[tuple[str, str]]:
    """Detecte les SKILL.md avec `frontmatter name` qui ne correspond pas au dossier.

    Drift partiel (different du hash-identique) : un SKILL.md dont le frontmatter
    `name:` ne correspond plus au nom du dossier (contenu different mais
    frontmatter cassee), invisible pour detect_skill_drift (hash-different).

    Retourne liste de (skill_dir_name, actual_frontmatter_name).
    """
    mismatches: list[tuple[str, str]] = []
    if not os.path.isdir(skills_root):
        return mismatches
    for entry in sorted(os.listdir(skills_root)):
        skill_dir = os.path.join(skills_root, entry)
        skill_md = os.path.join(skill_dir, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        try:
            with open(skill_md, "r", encoding="utf-8") as f:
                first = f.readline().rstrip("\n").rstrip("\r")
                if first != "---":
                    # Pas de frontmatter — signaler comme mismatch (skill orpheline)
                    mismatches.append((entry, "<no-frontmatter>"))
                    continue
                # Parse frontmatter ligne par ligne jusqu'au --- de fermeture
                fm_name = ""
                for line in f:
                    line = line.rstrip("\n").rstrip("\r")
                    if line == "---":
                        break
                    if line.startswith("name:"):
                        fm_name = line.split(":", 1)[1].strip()
                        break
        except Exception:
            continue
        if fm_name and fm_name != entry:
            mismatches.append((entry, fm_name))
    return mismatches


# --- Corruption interne des dossiers de skills ---
# Classe d'incident : lors d'une sync, le contenu d'un fichier d'un dossier de skill
# ecrase son voisin (decalage [i]=[i+1]) alors que le SKILL.md peut rester sain. Ce
# detecteur est le jumeau Python du garde bash de la sync des skills
# (_scan_skills_corruption v4) : memes signaux, memes exemptions ; le harnais du garde
# compare les dossiers signales par les deux sur ses fixtures. Le signal S0 (SKILL.md
# decale) reste porte ici par detect_frontmatter_mismatch.
#   S1  .md hors SKILL.md dont le frontmatter (`---` en 1re ligne) porte, dans ses 25
#       premieres lignes, un `name:` (2e champ) egal au dossier ou a une skill connue
#       (dossier de la racine ou nom du manifest des skills purgees)
#   S2  step-NN-*.md dont la 1re ligne `# Step M` a M != NN
#   S3  .md hors SKILL.md identique octet a octet au SKILL.md du dossier
#   S3b deux .md freres identiques d'au moins 200 octets dans un meme dossier
# Exemptions (duplication assumee) : README.md, GEMINI.md, CLAUDE.md, AGENTS.md, et un
# en-tete `alias_of:` dont le `name:` est le dossier PROPRE (un alias_of qui voyage avec
# un name etranger est une charge corrompue). Elagage : noms .git* et __pycache__, liens
# et jonctions jamais suivis. Perimetre : fichiers .md seulement, comme le garde bash
# (etendre les deux ensemble). Une signature SKILL seule (disable-model-invocation ou
# allowed-tools sans name connu) n'est pas un signal, pas plus que cote bash.
# Divergences connues, cote bash, sans occurrence sur le parc au 27/09 : sa passe S1
# n'elague pas __pycache__, et devient muette si la racine est sous un dossier .git* ;
# sa passe S2 n'elague pas .git* ni __pycache__ au 1er niveau (find -mindepth 2) ; une
# racine terminee par // le fait planter ; une racine qui est elle-meme une jonction rend
# S0 et S2 muets ; son S0 lit le 1er `name:` du fichier entier au lieu du frontmatter et
# le coupe au 1er espace. Cas d'octets : un NUL avant `name:` donne un S1 cote bash seul,
# un NUL dans un step un S2 cote Python seul, un CR isole avant ou dans `name:` un S1
# cote Python seul.
# Lectures : un .md compte est un .md reellement lu ; un fichier ou un dossier illisible
# est releve dans `unreadable` (scan partiel), jamais passe sous silence.
CORRUPTION_SCAN_SUFFIXES = (".md",)
CORRUPTION_EXEMPT_BASENAMES = frozenset(
    {"SKILL.md", "README.md", "GEMINI.md", "CLAUDE.md", "AGENTS.md"}
)
CORRUPTION_HEADER_LINES = 25
CORRUPTION_PAIR_MIN_BYTES = 200
_STEP_TITLE_RE = re.compile(r"# Step ([0-9]+)")
_BLANKS_RE = re.compile(r"[ \t]+")
_DIGITS_RE = re.compile(r"[0-9]+")


class CorruptionScan(NamedTuple):
    """Resultat d'un scan de corruption interne.

    findings : (chemin relatif POSIX, motifs separes par "; "), un element par fichier
    signale, trie. examined : nombre de .md reellement lus. unreadable : entrees
    illisibles, chemin relatif POSIX (suffixe "/" pour un dossier) : scan partiel.
    """

    findings: list[tuple[str, str]]
    examined: int
    unreadable: list[str]


# Scanner injectable : le canari accepte aussi un simple couple (constats, lus), pour les
# detecteurs neutralises des tests ; le chemin normal exige un CorruptionScan complet.
CanaryScanner = Callable[..., "CorruptionScan | tuple[list[tuple[str, str]], int]"]
CorruptionScanner = Callable[..., CorruptionScan]


def resolve_skills_root() -> str:
    """Racine des skills scannees : AUDIT_DETTE_SKILLS_ROOT, sinon ~/.claude/skills."""
    return SKILLS_ROOT_OVERRIDE or os.path.join(home(), ".claude", "skills")


def _profile_value(key: str, profile_path: str) -> str:
    """Valeur d'une cle du profil dev local, lu sans etre source (guillemets retires)."""
    try:
        with open(profile_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip().replace('"', "").replace("'", "")
    except OSError:
        return ""  # profil absent ou illisible : cle non declaree
    return ""


def canonical_workspace() -> str:
    """Racine canonique du workspace (~/Documents/<nom>), celle des scripts du miroir perso.

    Jamais deduite du repertoire courant : lance depuis un worktree ou un autre depot,
    l'audit doit trouver le meme miroir.
    """
    return os.path.join(home(), "Documents", WORKSPACE_NAME)


def purged_manifest_path(
    workspace_base: str | None = None,
    environ: Mapping[str, str] | None = None,
    profile_path: str | None = None,
) -> str:
    """Chemin du manifest des skills purgees, ou "" si rien n'est configure.

    Ordre : AUDIT_DETTE_PURGED_MANIFEST, puis le miroir perso declare (DEV_PERSONAL_REPO,
    environnement puis profil dev local, comme personal-sync.sh) :
    <workspace canonique>/<nom du miroir>/.claude/skills-snapshot/.purged.txt. Aucun nom
    en dur ; `workspace_base` ne sert qu'aux tests.
    """
    env = os.environ if environ is None else environ
    explicit = env.get("AUDIT_DETTE_PURGED_MANIFEST", "")
    if explicit:
        return explicit
    repo = env.get("DEV_PERSONAL_REPO", "") or _profile_value(
        "DEV_PERSONAL_REPO", profile_path or PROFILE_PATH
    )
    name = repo.strip().rstrip("/").rsplit("/", 1)[-1]
    if not name:
        return ""
    base = workspace_base or canonical_workspace()
    return os.path.join(base, name, ".claude", "skills-snapshot", ".purged.txt")


def purged_manifest_alert(path: str, environ: Mapping[str, str] | None = None) -> str:
    """Anomalie du manifest des skills purgees, ou "" si rien a signaler.

    Manifest explicite introuvable, miroir perso declare mais absent, ou manifest
    present mais illisible : S1 des skills purgees ne serait pas verifie, et le dire.
    Un miroir present sans manifest est legitime (aucune skill purgee).
    """
    if not path:
        return ""
    env = os.environ if environ is None else environ
    if env.get("AUDIT_DETTE_PURGED_MANIFEST", ""):
        if not os.path.isfile(path):
            return (f"[skip-anomalie] manifest des skills purgees introuvable : {path} "
                    "(AUDIT_DETTE_PURGED_MANIFEST)")
    else:
        mirror = os.path.dirname(os.path.dirname(os.path.dirname(path)))
        if not os.path.isdir(mirror):
            return (f"[skip-anomalie] miroir perso declare introuvable : {mirror} "
                    "(DEV_PERSONAL_REPO) : manifest des skills purgees non lu")
    if os.path.isfile(path):
        try:
            with open(path, "rb") as fh:
                fh.read()
        except OSError as exc:
            return f"[skip-anomalie] manifest des skills purgees illisible : {path} ({exc})"
    return ""


def load_purged_names(manifest_path: str) -> set[str]:
    """Noms de dossiers du manifest des skills purgees (un par ligne).

    Meme filtre que le garde bash : lignes vides, commentaires `#`, noms avec `/`,
    `.` et `..` ignores. Le mode texte absorbe les fins de ligne CRLF. Manifest absent,
    illisible ou chemin vide : ensemble vide (l'anomalie eventuelle est portee par
    purged_manifest_alert).
    """
    names: set[str] = set()
    if not manifest_path:
        return names
    try:
        with open(manifest_path, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                name = raw.rstrip("\n")
                if not name or name.startswith("#") or "/" in name or name in (".", ".."):
                    continue
                names.add(name)
    except OSError:
        return set()  # absent ou illisible : aucun nom purge connu (anomalie : purged_manifest_alert)
    return names


def _corruption_pruned(name: str) -> bool:
    """Nom jamais lu par le scan de corruption : .git* et __pycache__, a tout niveau."""
    return name.startswith(".git") or name == "__pycache__"


def _is_link(path: str) -> bool:
    """Lien symbolique ou jonction NTFS : jamais parcouru (comme find sans -L)."""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)  # Python >= 3.12
    if isjunction is not None:
        return bool(isjunction(path))
    try:  # Python < 3.12 : jonction reconnue par son etiquette de point de montage
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _rel(path: str, root: str) -> str:
    """Chemin relatif a la racine, separateur POSIX (forme des constats)."""
    return os.path.relpath(path, root).replace(os.sep, "/")


def _header_lines(data: bytes) -> list[str]:
    """25 premieres lignes, tous les retours chariot retires (CRLF tolere)."""
    raw_lines = data.split(b"\n", CORRUPTION_HEADER_LINES)[:CORRUPTION_HEADER_LINES]
    return [raw.decode("utf-8", errors="replace").replace("\r", "") for raw in raw_lines]


def _header_name(header: list[str]) -> str:
    """Valeur de la 1re ligne `name:` : 2e champ separe par espaces ou tabulations."""
    for line in header:
        if line.startswith("name:"):
            fields = _BLANKS_RE.split(line.strip(" \t"))
            return fields[1] if len(fields) > 1 else ""
    return ""


def _alias_own(header: list[str], skill: str) -> bool:
    """Copie assumee : en-tete `alias_of:` ET `name:` egal au dossier propre."""
    return any("alias_of:" in line for line in header) and _header_name(header) == skill


def _step_mismatch(basename: str, data: bytes) -> str:
    """Motif S2 si la 1re ligne `# Step M` d'un step-NN-*.md a M != NN, sinon ""."""
    number = basename[len("step-"):].split("-", 1)[0].split(".", 1)[0]
    if not _DIGITS_RE.fullmatch(number):
        return ""  # numero non numerique : step non verifiable (couverture partielle assumee)
    expected = int(number)
    for line in data.decode("utf-8", errors="replace").split("\n"):
        match = _STEP_TITLE_RE.match(line)
        if match:
            found = int(match.group(1))
            if found == expected:
                return ""
            return f"S2 titre '# Step {found}' (attendu Step {expected})"
    return ""


def _scan_skill_dir(
    root: str,
    skill: str,
    known: set[str],
    motifs: dict[str, list[str]],
    unreadable: list[str],
) -> int:
    """Applique S1, S2, S3 et S3b aux .md d'un dossier de skill ; rend le nombre de .md lus."""
    base_dir = os.path.join(root, skill)
    md_files: list[tuple[str, str]] = []

    def walk_error(err: OSError) -> None:
        unreadable.append(_rel(err.filename or base_dir, root) + "/")

    for cur, dirs, files in os.walk(base_dir, onerror=walk_error):
        dirs[:] = sorted(
            d for d in dirs
            if not _corruption_pruned(d) and not _is_link(os.path.join(cur, d))
        )
        for fname in sorted(files):
            fpath = os.path.join(cur, fname)
            if (_corruption_pruned(fname) or not fname.endswith(CORRUPTION_SCAN_SUFFIXES)
                    or os.path.islink(fpath)):
                continue
            md_files.append((_rel(fpath, root), fpath))

    # Reference S3 : le SKILL.md au nom EXACT (casse comprise), pris dans le listage. Sous
    # Windows, isfile("SKILL.md") accepterait un "skill.md", ensuite compare a lui-meme.
    skill_digest = ""
    for rel, fpath in md_files:
        if rel == f"{skill}/SKILL.md":
            try:
                with open(fpath, "rb") as fh:
                    skill_digest = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                skill_digest = ""  # SKILL.md illisible : releve ci-dessous, S3 impossible
            break

    pairs: dict[str, list[str]] = defaultdict(list)
    examined = 0
    for rel, fpath in md_files:
        try:
            with open(fpath, "rb") as fh:
                data = fh.read()
        except OSError:
            unreadable.append(rel)  # illisible : releve, jamais compte comme lu
            continue
        examined += 1
        basename = rel.rsplit("/", 1)[-1]
        if basename.startswith("step-"):
            s2 = _step_mismatch(basename, data)
            if s2:
                motifs[rel].append(s2)
        if basename in CORRUPTION_EXEMPT_BASENAMES:
            continue
        digest = hashlib.sha256(data).hexdigest()
        header = _header_lines(data)
        own_alias = _alias_own(header, skill)
        if skill_digest and digest == skill_digest:
            if not own_alias:
                motifs[rel].append("S3 identique au SKILL.md du dossier")
            continue
        if len(data) >= CORRUPTION_PAIR_MIN_BYTES and not own_alias:
            pairs[digest].append(rel)
        if header[0] == "---" and not own_alias:
            name = _header_name(header)
            if name == skill:
                motifs[rel].append(f"S1 copie du SKILL.md du dossier (name: {name})")
            elif name and name in known:
                motifs[rel].append(f"S1 copie du SKILL.md de '{name}'")
    for rels in pairs.values():
        for other in rels[1:]:
            motifs[other].append(f"S3b identique a {rels[0]} (paire de freres)")
    return examined


def scan_skill_file_corruption(
    skills_root: str, purged_names: Iterable[str] | None = None
) -> CorruptionScan:
    """Scanne une racine de skills a la recherche de corruption interne des dossiers.

    Args:
        skills_root: racine contenant un dossier par skill (ex. ~/.claude/skills).
        purged_names: noms de skills purgees, connus pour S1 (manifest .purged.txt).

    Returns:
        CorruptionScan : constats, nombre de .md reellement lus (sentinelle de vivacite :
        un scan qui n'a rien lu n'est pas un parc sain) et entrees illisibles.
    """
    root = os.path.normpath(skills_root)
    if not os.path.isdir(root):
        return CorruptionScan([], 0, [])
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return CorruptionScan([], 0, ["./"])  # racine illisible : scan impossible, releve
    known = {
        e for e in entries
        if not e.startswith(".") and os.path.isdir(os.path.join(root, e))
    }
    known.update(name for name in (purged_names or ()) if name)
    motifs: dict[str, list[str]] = defaultdict(list)
    unreadable: list[str] = []
    examined = 0
    for entry in entries:
        path = os.path.join(root, entry)
        if _corruption_pruned(entry) or _is_link(path):
            continue
        if os.path.isdir(path):
            examined += _scan_skill_dir(root, entry, known, motifs, unreadable)
        elif entry.endswith(CORRUPTION_SCAN_SUFFIXES) and os.path.isfile(path):
            try:
                with open(path, "rb") as fh:
                    fh.read()
            except OSError:
                unreadable.append(entry)  # illisible : releve, jamais compte comme lu
                continue
            examined += 1  # fichier de tete : lu (vivacite), jamais signale (hors dossier de skill)
    findings = [(rel, "; ".join(parts)) for rel, parts in sorted(motifs.items())]
    return CorruptionScan(findings, examined, sorted(unreadable))


def detect_skill_file_corruption(
    skills_root: str, purged_names: Iterable[str] | None = None
) -> list[tuple[str, str]]:
    """Constats de corruption interne : (chemin relatif POSIX, motif).

    Contrat lu par le harnais du garde bash, qui compare les dossiers signales par les
    deux detecteurs sur ses fixtures.
    """
    return scan_skill_file_corruption(skills_root, purged_names).findings


def _fixture_put(root: str, rel: str, content: str) -> None:
    """Ecrit un fichier de fixture en octets exacts (aucune traduction de fin de ligne)."""
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content.encode("utf-8"))


def _fixture_skill(name: str, signature: bool = True) -> str:
    """Contenu type d'un SKILL.md, avec ou sans cle de signature `allowed-tools:`."""
    sig = "allowed-tools: Bash, Read\n" if signature else ""
    return f'---\nname: {name}\ndescription: "test"\n{sig}---\n\ncontenu de {name}\n'


# Canari : une anomalie plantee par signal. Constats attendus (fichier -> signal) et
# nombre exact de .md poses : un detecteur qui en rate un, en signale un de trop ou lit
# autre chose que tout le canari est refuse.
CANARY_EXPECTED = {
    "canari/checklist.md": "S3",
    "canari/docs/b.md": "S3b",
    "canari/refs/copie.md": "S1",
    "canari/steps/step-02-x.md": "S2",
}
CANARY_MD_COUNT = 7


def _plant_canary(root: str) -> None:
    """Pose le canari : S3, S1 (copie du SKILL d'une skill voisine), S2 et S3b."""
    pair = "# Paire canari\n" + "c" * 240 + "\n"
    _fixture_put(root, "temoin/SKILL.md", _fixture_skill("temoin"))
    _fixture_put(root, "canari/SKILL.md", _fixture_skill("canari"))
    _fixture_put(root, "canari/checklist.md", _fixture_skill("canari"))
    _fixture_put(root, "canari/refs/copie.md", _fixture_skill("temoin"))
    _fixture_put(root, "canari/steps/step-02-x.md", "# Step 9\n")
    _fixture_put(root, "canari/docs/a.md", pair)
    _fixture_put(root, "canari/docs/b.md", pair)


def corruption_canary_bites(scanner: CanaryScanner | None = None) -> bool:
    """Canari : une anomalie plantee par signal (S1, S2, S3, S3b) doit etre vue, exactement.

    Rejoue a chaque scan : un detecteur neutralise ou partiel (qui ne lit rien, rate un
    signal, signale un fichier sain ou ne lit pas tout) rend False au lieu d'un faux
    "0 constat".
    """
    scan = scanner or scan_skill_file_corruption
    with tempfile.TemporaryDirectory(prefix="audit-dette-canari-") as tmp:
        _plant_canary(tmp)
        result = scan(tmp)
    findings, examined = result[0], result[1]
    motifs = dict(findings)
    if examined != CANARY_MD_COUNT or set(motifs) != set(CANARY_EXPECTED):
        return False
    return all(
        any(part.startswith(signal + " ") for part in motifs[rel].split("; "))
        for rel, signal in CANARY_EXPECTED.items()
    )


def corruption_alerts(
    canary_ok: bool,
    examined: int,
    root: str,
    unreadable: Iterable[str] = (),
    expected: int | None = None,
    canary_error: str = "",
) -> list[str]:
    """Anomalies du scan de corruption (vides si le scan est vivant, complet et mord)."""
    alerts: list[str] = []
    blocked = list(unreadable)
    if not canary_ok:
        detail = f" ({canary_error})" if canary_error else ""
        alerts.append(
            "[skip-anomalie] detecteur de corruption inoperant : le canari plante n'est "
            f"pas detecte{detail} (lancer le selftest)"
        )
    root_blocked = "./" in blocked
    blocked = [entry for entry in blocked if entry != "./"]
    if not os.path.isdir(root):
        alerts.append(f"[skip-anomalie] scan de corruption impossible : racine absente ({root})")
    elif root_blocked:
        alerts.append(f"[skip-anomalie] scan de corruption impossible : racine illisible ({root})")
    elif examined == 0:
        alerts.append(
            f"[skip-anomalie] scan de corruption vide : 0 fichier .md examine sous "
            f"{root} (un scan qui n'a rien lu n'est pas un parc sain)"
        )
    if blocked:
        shown = ", ".join(blocked[:5]) + (" ..." if len(blocked) > 5 else "")
        alerts.append(
            f"[skip-anomalie] scan de corruption partiel : {len(blocked)} entree(s) "
            f"illisible(s) sous {root} ({shown})"
        )
    if expected is not None and os.path.isdir(root) and not root_blocked:
        accounted = examined + sum(1 for entry in blocked if not entry.endswith("/"))
        if accounted != expected:
            alerts.append(
                f"[skip-anomalie] couverture du scan de corruption : {examined} .md lus "
                f"sur {expected} presents sous {root}"
            )
    return alerts


def corruption_liveness(
    skills_root: str,
    purged_names: Iterable[str] | None = None,
    scanner: CorruptionScanner | None = None,
) -> tuple[CorruptionScan, list[str]]:
    """Chemin unique du scan normal : canari, scan, couverture, anomalies.

    Le canari qui leve devient une anomalie (jamais un plantage de l'audit) ; la
    couverture compare les .md lus a un comptage independant de la racine. Le scanner
    injecte (tests) rend un CorruptionScan.
    """
    scan = scanner or scan_skill_file_corruption
    canary_error = ""
    try:
        canary_ok = corruption_canary_bites(scan)
    except Exception as exc:  # canari non rejouable : anomalie signalee, l'audit continue
        canary_ok = False
        canary_error = f"{type(exc).__name__} : {exc}"
    result = scan(skills_root, purged_names)
    alerts: list[str] = []
    try:
        expected: int | None = _count_md_files(skills_root)
    except OSError as exc:  # oracle de couverture en echec : anomalie, jamais un plantage
        expected = None
        alerts.append(f"[skip-anomalie] couverture du scan de corruption non verifiable ({exc})")
    alerts[:0] = corruption_alerts(
        canary_ok, result.examined, skills_root, unreadable=result.unreadable,
        expected=expected, canary_error=canary_error,
    )
    return result, alerts


def load_dette_tracker(workspace_root: str) -> list[dict]:
    jsonl = os.path.join(workspace_root, ".claude", "dette-tracker.jsonl")
    if not os.path.isfile(jsonl):
        return []
    entries: list[dict] = []
    try:
        with open(jsonl, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return entries


def days_since(ts_str: str) -> int:
    try:
        ts = datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        now = datetime.datetime.now(datetime.timezone.utc)
        return (now - ts).days
    except Exception:
        return 0


def deduplicate_dette(entries: list[dict]) -> list[dict]:
    """Garde la premiere apparition de chaque (file, line, type, context)."""
    seen: set[tuple] = set()
    out: list[dict] = []
    for e in entries:
        key = (e.get("file", ""), e.get("line", 0), e.get("type", ""), e.get("context", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def scan_dead_refs(rules_root: str, memory_root: str) -> list[tuple[str, str]]:
    """Scanne les refs path:line dans rules/ et les notes de memoire.

    Retourne liste de (source_file, missing_ref).
    """
    dead: list[tuple[str, str]] = []
    sources: list[str] = []
    if os.path.isdir(rules_root):
        sources.extend(
            os.path.join(rules_root, f)
            for f in os.listdir(rules_root)
            if f.endswith(".md")
        )
    if os.path.isdir(memory_root):
        sources.extend(
            os.path.join(memory_root, f)
            for f in os.listdir(memory_root)
            if f.startswith(NOTE_PREFIX) and f.endswith(".md")
        )

    # Bases candidates pour resolution multi-format :
    # - workspace_root : refs CWD-relatif `<repo>/...` (format canonique)
    # - memory_root : refs vers une note du dossier de notes
    # - home : refs `../../../Documents/...` ou `../../../../Documents/...`
    # - dirname(src) : refs relatives au fichier source lui-meme
    workspace_root = os.path.dirname(os.path.dirname(rules_root))
    home_dir = os.path.expanduser("~")

    def _try_resolve(ref: str, src_dir: str) -> bool:
        """True si la ref se resout vers un fichier existant depuis n'importe quelle base."""
        bases = [workspace_root, memory_root, home_dir, src_dir]
        for base in bases:
            if not base:
                continue
            # normpath gere les '../' correctement (mais sur Windows convertit / en \)
            cand = os.path.normpath(os.path.join(base, ref))
            if os.path.isfile(cand):
                return True
        return False

    for src in sources:
        try:
            with open(src, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception:
            continue
        src_dir = os.path.dirname(src)
        for match in PATH_LINE_REGEX.finditer(content):
            ref_path = match.group(1)
            # Ignore les refs internes au dossier de notes (deja resolues par ref croisee)
            if ref_path.startswith(MEMORY_DIRNAME + "/") or ref_path.startswith(NOTE_PREFIX):
                candidate = os.path.join(memory_root, os.path.basename(ref_path))
                if not os.path.isfile(candidate):
                    dead.append((os.path.basename(src), ref_path))
                continue
            # Refs avec / -> tenter resolution multi-base avant de declarer mort
            if "/" in ref_path and not ref_path.startswith("wincorp-"):
                if not _try_resolve(ref_path, src_dir):
                    dead.append((os.path.basename(src), ref_path))
    return dead


def manifest_status(stats: dict, short: bool = False) -> str:
    """Etat du manifest des skills purgees, pour le resume (short) ou le rapport."""
    path = stats["purged_manifest"]
    if not path:
        if short:
            return "non configure"
        return ("non configure (ni AUDIT_DETTE_PURGED_MANIFEST ni DEV_PERSONAL_REPO) : "
                "copie du SKILL.md d'une skill purgee non detectable")
    if stats["purged_manifest_found"]:
        return f"{stats['purged_names']} noms" if short else (
            f"`{path}` ({stats['purged_names']} noms)")
    if short:
        return "absent"
    return f"absent : `{path}` (copie du SKILL.md d'une skill purgee non detectable)"


def render_summary(stats: dict) -> str:
    lines = [
        f"Dette totale : {stats['total']} entrees ({stats['total_tracked']} tracees, "
        f"{stats['total_untracked']} non tracees)",
        f"Plus ancienne dette : {stats['oldest_days']} jours",
        f"Skills sans pre-check : {stats['skills_no_precheck']}",
        f"Drift skills detectes : {stats['drifts']}",
        f"Frontmatter mismatch : {stats['frontmatter_mismatch']}",
        f"Content anomalies : {stats['content_anomalies']}",
        f"Fichiers de skills corrompus : {stats['skill_file_corruption']} "
        f"({stats['skill_files_examined']} .md examines ; manifest des purgees : "
        f"{manifest_status(stats, short=True)})",
        f"Refs path:line mortes : {stats['dead_refs']}",
        f"Marqueurs debug : console.log={stats['console_log']}, "
        f"debugger={stats['debugger']}, pdb={stats['pdb']}",
    ]
    lines.extend(stats["corruption_alerts"])
    lines.extend(stats["manifest_alerts"])
    return "\n".join(lines)


def render_full_report(stats: dict, today: str) -> str:
    lines = [f"# Rapport audit dette du {today}", ""]
    lines.append("## Resume chiffre")
    lines.append(f"- Dette totale : **{stats['total']}** entrees")
    lines.append(
        f"- Tracee (format conforme) : {stats['total_tracked']} / {stats['total']} "
        f"({stats['tracked_pct']}%)"
    )
    lines.append(f"- Non tracee : **{stats['total_untracked']}**")
    if stats["total"] > 0:
        lines.append(f"- Plus ancienne : {stats['oldest_days']} jours")
    lines.append("")

    lines.append("## Skills sans pre-check (violations Couche 2 residuelles)")
    if not stats["skills_violations"]:
        lines.append("- aucune (hook actif)")
    else:
        for skill, binaries in stats["skills_violations"]:
            lines.append(f"- `{skill}` : {', '.join(binaries)}")
    lines.append("")

    lines.append("## Drift entre skills (hash compare)")
    if not stats["drift_pairs"]:
        lines.append("- aucun drift detecte")
    else:
        for a, b, size in stats["drift_pairs"]:
            lines.append(f"- `{a}` == `{b}` (hash identique, {size} octets)")
    lines.append("")

    lines.append("## Frontmatter mismatch (drift partiel)")
    if not stats["frontmatter_mismatch_list"]:
        lines.append("- aucun (chaque SKILL.md a `name: <dossier>`)")
    else:
        for skill_dir, actual_name in stats["frontmatter_mismatch_list"]:
            lines.append(f"- `{skill_dir}/SKILL.md` -> `name: {actual_name}` (attendu: `{skill_dir}`)")
    lines.append("")

    lines.append("## Content anomalies (SKILL.md non-markdown)")
    if not stats["content_anomaly_list"]:
        lines.append("- aucune (chaque SKILL.md est du markdown valide)")
    else:
        for skill_dir, reason in stats["content_anomaly_list"]:
            lines.append(f"- `{skill_dir}/SKILL.md` -> {reason}")
    lines.append("")

    lines.append("## Fichiers de skills corrompus (decalage entre fichiers d'un dossier)")
    lines.append(
        f"- {stats['skill_files_examined']} fichiers .md examines sous "
        f"`{stats['skills_root']}` ; manifest des skills purgees : {manifest_status(stats)}"
    )
    for alert in stats["corruption_alerts"] + stats["manifest_alerts"]:
        lines.append(f"- {alert}")
    if stats["skill_file_corruption_list"]:
        for rel, motif in stats["skill_file_corruption_list"]:
            lines.append(f"- `{rel}` -> {motif}")
    elif stats["corruption_alerts"]:
        lines.append("- aucun constat, mais scan non fiable (anomalie ci-dessus) : "
                     "ne pas conclure a un parc sain")
    elif stats["manifest_alerts"]:
        lines.append("- aucun constat, mais S1 des skills purgees non verifie "
                     "(manifest indisponible, anomalie ci-dessus)")
    else:
        lines.append("- aucun (signaux S1, S2, S3 et S3b muets)")
    lines.append("")

    lines.append("## Refs path:line mortes")
    if not stats["dead_refs_list"]:
        lines.append("- aucune")
    else:
        for src, ref in stats["dead_refs_list"][:30]:
            lines.append(f"- `{src}` -> `{ref}` (introuvable)")
        if len(stats["dead_refs_list"]) > 30:
            lines.append(f"- ... et {len(stats['dead_refs_list']) - 30} autres")
    lines.append("")

    lines.append("## TODO/FIXME non traces : top 10 par age")
    untracked = stats["untracked_top"]
    if not untracked:
        lines.append("- aucun")
    else:
        lines.append("| Age | Type | Fichier | Ligne | Contexte |")
        lines.append("|-----|------|---------|-------|----------|")
        for e in untracked[:10]:
            ctx = (e.get("context") or "").replace("|", "\\|")[:80]
            lines.append(
                f"| {e['_age']}j | {e['type']} | `{e['file']}` | {e['line']} | `{ctx}` |"
            )
    lines.append("")

    lines.append("## Marqueurs debug oublies (scan live du code applicatif)")
    lines.append(f"- `console.log` : {stats['console_log']}")
    lines.append(f"- `debugger` : {stats['debugger']}")
    lines.append(f"- `pdb.set_trace` / `breakpoint` : {stats['pdb']}")
    debug_hits = stats.get("debug_hits", {})
    for marker in ("console.log", "debugger", "pdb.set_trace"):
        hit_list = debug_hits.get(marker, [])
        if hit_list:
            lines.append(f"\n  Localisation `{marker}` ({len(hit_list)}) :")
            for h in hit_list[:20]:
                lines.append(f"  - {h}")
            if len(hit_list) > 20:
                lines.append(f"  - … +{len(hit_list) - 20} autres")
    lines.append("")

    lines.append("## Recommandation")
    if stats["corruption_alerts"]:
        lines.append(
            "**Audit incomplet** : detecteur de corruption inoperant, racine absente ou "
            "illisible, scan vide, partiel ou incomplet. Corriger avant de conclure "
            "(selftest : scan.py --selftest)."
        )
    elif stats["manifest_alerts"]:
        lines.append(
            "**Audit incomplet** : manifest des skills purgees introuvable ou illisible, "
            "S1 des skills purgees non verifie. Corriger AUDIT_DETTE_PURGED_MANIFEST ou "
            "DEV_PERSONAL_REPO (ou cloner le miroir perso) avant de conclure."
        )
    elif stats["total_untracked"] > 30 or stats["oldest_days"] > 90:
        lines.append(
            "**Sprint dette dedie** recommande : > 30 entrees non tracees ou "
            "dette > 90j detectee."
        )
    elif (stats["skills_violations"] or stats["drift_pairs"]
          or stats["frontmatter_mismatch_list"] or stats["content_anomaly_list"]
          or stats["skill_file_corruption_list"]):
        lines.append(
            "**Fix immediat** recommande : drift skills, frontmatter mismatch, "
            "content anomaly, fichier de skill corrompu ou pre-check residuel detecte."
        )
    else:
        lines.append(
            "**Statut OK** : niveau dette acceptable. Continuer a tracer les "
            "TODO via format `(YYYY-MM-DD, project_*.md)`."
        )
    lines.append("")

    return "\n".join(lines)


def compute_stats() -> dict:
    workspace_root = find_workspace_root()
    skills_root = resolve_skills_root()
    rules_root = os.path.join(workspace_root, ".claude", "rules")

    # Memory root : slug Windows-friendly
    candidates_mem = [
        d for d in os.listdir(os.path.join(home(), ".claude", "projects"))
        if d.endswith(PROJECT_SLUG_SUFFIX)
    ] if os.path.isdir(os.path.join(home(), ".claude", "projects")) else []
    memory_root = ""
    if candidates_mem:
        memory_root = os.path.join(
            home(), ".claude", "projects", candidates_mem[0], "memory"
        )

    # Racine des skills illisible : les detections sur SKILL.md sont sautees (listes
    # vides) au lieu de faire planter l'audit ; le scan de corruption, lui, releve la
    # racine illisible et l'audit sort en code 2.
    try:
        skills_listable = os.path.isdir(skills_root) and os.listdir(skills_root) is not None
    except OSError:
        skills_listable = False

    # Skills sans pre-check
    skills_violations: list[tuple[str, list[str]]] = []
    if skills_listable:
        for entry in sorted(os.listdir(skills_root)):
            skill_md = os.path.join(skills_root, entry, "SKILL.md")
            if os.path.isfile(skill_md):
                viol = scan_skill_for_unprotected_binaries(skill_md)
                if viol:
                    skills_violations.append((entry, viol))

    # Drift hash skills
    drift_pairs = detect_skill_drift(skills_root) if skills_listable else []

    # Frontmatter mismatch (drift partiel)
    frontmatter_mismatch_list = detect_frontmatter_mismatch(skills_root) if skills_listable else []

    # Content anomaly (SKILL.md non-markdown)
    content_anomaly_list = detect_skill_content_anomaly(skills_root) if skills_listable else []

    # Corruption interne des dossiers de skills (tous les .md, pas seulement SKILL.md),
    # par le chemin unique corruption_liveness : canari rejoue a chaque scan, .md
    # reellement lus, entrees illisibles, couverture comparee a un comptage independant.
    # Le manifest des purgees se resout depuis le workspace canonique, jamais le cwd.
    purged_manifest = purged_manifest_path()
    purged_names = load_purged_names(purged_manifest)
    corruption, corruption_alerts_list = corruption_liveness(skills_root, purged_names)
    manifest_alert = purged_manifest_alert(purged_manifest)
    manifest_alerts_list = [manifest_alert] if manifest_alert else []

    # Refs path:line mortes
    dead_refs_list = scan_dead_refs(rules_root, memory_root) if memory_root else []

    # Dette tracker
    raw_entries = load_dette_tracker(workspace_root)
    entries = deduplicate_dette(raw_entries)

    todo_types = {"TODO", "FIXME", "HACK", "XXX"}

    # TODO/FIXME : dette partout SAUF tests (chemins CLI/scripts/workers/tests)
    todo_entries = [
        e for e in entries
        if e.get("type") in todo_types and not (
            "/__tests__/" in (e.get("file", "") or "").replace("\\", "/").lower()
            or "/tests/" in (e.get("file", "") or "").replace("\\", "/").lower()
            or ".test." in (e.get("file", "") or "").lower()
            or ".spec." in (e.get("file", "") or "").lower()
        )
    ]
    # Debug markers (console.log/debugger/pdb) : SCAN LIVE du code réel, PAS le
    # dette-tracker.jsonl (qui accumule des entrées stale → sur-rapport chronique).
    # Honore `eslint-disable no-console` (pattern légitime). Cf conventions de chemins CLI/tests.
    live_debug_counts, live_debug_hits = scan_debug_markers_live(workspace_root)
    total_debug = sum(live_debug_counts.values())

    tracked = sum(1 for e in todo_entries if e.get("tracked"))
    untracked_entries = [e for e in todo_entries if not e.get("tracked")]
    for e in untracked_entries:
        e["_age"] = days_since(e.get("ts", ""))
    untracked_entries.sort(key=lambda e: e["_age"], reverse=True)

    oldest_days = max((e["_age"] for e in untracked_entries), default=0)

    return {
        "workspace_root": workspace_root,
        "skills_violations": skills_violations,
        "drifts": len(drift_pairs),
        "drift_pairs": drift_pairs,
        "frontmatter_mismatch": len(frontmatter_mismatch_list),
        "frontmatter_mismatch_list": frontmatter_mismatch_list,
        "content_anomalies": len(content_anomaly_list),
        "content_anomaly_list": content_anomaly_list,
        "skills_root": skills_root,
        "skill_file_corruption": len(corruption.findings),
        "skill_file_corruption_list": corruption.findings,
        "skill_files_examined": corruption.examined,
        "skill_files_unreadable": corruption.unreadable,
        "corruption_alerts": corruption_alerts_list,
        "manifest_alerts": manifest_alerts_list,
        "purged_manifest": purged_manifest,
        "purged_manifest_found": bool(purged_manifest) and os.path.isfile(purged_manifest),
        "purged_names": len(purged_names),
        "dead_refs": len(dead_refs_list),
        "dead_refs_list": dead_refs_list,
        "total": len(todo_entries) + total_debug,
        "total_tracked": tracked,
        "total_untracked": len(untracked_entries),
        "tracked_pct": round(100 * tracked / max(len(todo_entries), 1), 1),
        "oldest_days": oldest_days,
        "skills_no_precheck": len(skills_violations),
        "untracked_top": untracked_entries,
        "console_log": live_debug_counts.get("console.log", 0),
        "debugger": live_debug_counts.get("debugger", 0),
        "pdb": live_debug_counts.get("pdb.set_trace", 0),
        "debug_hits": live_debug_hits,
    }


# --- Selftest : le detecteur de corruption se verifie lui-meme ---
# Un scanner de corpus casse rend "0 constat", exactement le verdict d'un parc sain. Le
# selftest commence donc par une sentinelle (le canari : une anomalie plantee par signal,
# toutes DOIVENT etre vues, sinon ABORT code 2), rejoue une matrice de cas (fixtures du
# harnais du garde bash plus des bornes : fenetre d'en-tete, seuil de paire, titres Step,
# exemptions, casse, liens, lectures impossibles), verifie le manifest des purgees et le
# branchement de la vivacite dans le chemin normal (en sous-processus, comme un appelant),
# puis juge le parc reel : le scan ne doit pas etre vide, et doit lire autant de .md qu'un
# comptage independant en trouve. Un banc qui ne sait pas poser son cas (lien, verrou) est
# un ECHEC, sauf primitive reellement absente du poste (alors [skip-attendu] motive).
SELFTEST_EXPECTED_DIRS = frozenset({
    "bravo", "hotel", "juliett", "mira", "november", "orion", "oscar", "oslo", "papa",
    "quebec", "rhea", "romeo", "sierra", "sigma", "tango", "umbra",
})
# Manifest ecrit sur disque en CRLF : commentaire, nom avec / et .. doivent etre ecartes.
SELFTEST_PURGED_MANIFEST = b"zulu\r\n#commentaire\r\nfoo/bar\r\n..\r\nyankee\r\n"
SELFTEST_ODD_CHAR = chr(0x141)  # hors cp1252 : la sortie ne doit jamais planter dessus


def _build_selftest_fixtures(root: str) -> int:
    """Pose les fixtures du selftest : miroir du harnais du garde bash, plus des bornes.

    Returns:
        Nombre de fichiers .md poses hors zones elaguees (.git*, __pycache__) :
        oracle de couverture independant du detecteur.
    """
    big = "x" * 220
    shared = '---\nname: quebec\ndescription: "t"\ntier: shared\nallowed-tools: Bash\n---\ncontenu quebec\n'
    double = "# Step 5\n" + "s" * 200 + "\n"  # step decale ET frere identique d'un refs/
    files = {
        # alpha : saine (workflow, step bien numerote)
        "alpha/SKILL.md": _fixture_skill("alpha"),
        "alpha/workflow.md": "# Workflow alpha\n",
        "alpha/steps/step-01-init.md": "# Step 1 : Init\n",
        # bravo : S1 (workflow = SKILL.md d'alpha) + S2 (step-02 titre Step 5)
        "bravo/SKILL.md": _fixture_skill("bravo"),
        "bravo/workflow.md": _fixture_skill("alpha"),
        "bravo/steps/step-02-profil.md": "# Step 5 : Mauvais numero\n",
        # charlie : saine
        "charlie/SKILL.md": _fixture_skill("charlie"),
        "charlie/checklist.md": "# Checklist charlie saine\n",
        # delta : S0 (SKILL.md name: echo), porte par detect_frontmatter_mismatch
        "delta/SKILL.md": _fixture_skill("echo"),
        "delta/workflow.md": "# Workflow delta\n",
        # foxtrot : exemptions (README, GEMINI, CLAUDE, AGENTS copies du SKILL, alias_of
        # propre, agent a nom composite)
        "foxtrot/SKILL.md": _fixture_skill("foxtrot"),
        "foxtrot/README.md": _fixture_skill("foxtrot"),
        "foxtrot/GEMINI.md": _fixture_skill("foxtrot"),
        "foxtrot/CLAUDE.md": _fixture_skill("foxtrot"),
        "foxtrot/AGENTS.md": _fixture_skill("foxtrot"),
        "foxtrot/notes.md": "---\nname: foxtrot\nalias_of: foxtrot-bis\nallowed-tools: Bash\n---\ncopie assumee\n",
        "foxtrot/agents/agent-x.md": "---\nname: foxtrot-agent-x\nallowed-tools: Glob\n---\n# Agent interne\n",
        # hotel : S1 via une skill purgee (zulu, connue par le seul manifest)
        "hotel/SKILL.md": _fixture_skill("hotel"),
        "hotel/workflow.md": _fixture_skill("zulu"),
        # india : name: en ligne 32, hors fenetre d'en-tete
        "india/SKILL.md": _fixture_skill("india"),
        "india/notes.md": "---\n" + "cle: valeur\n" * 30 + "name: alpha\n---\n",
        # juliett : S2 isole
        "juliett/SKILL.md": _fixture_skill("juliett"),
        "juliett/steps/step-03-chrome.md": "# Step 6 : Decale\n",
        # kilo : steps sains ou non verifiables (numero non numerique, sans titre Step) et
        # copie du SKILL en .MD majuscule (suffixe sensible a la casse : hors perimetre)
        "kilo/SKILL.md": _fixture_skill("kilo"),
        "kilo/steps/step-01-a.md": "# Step 1 : ok\n",
        "kilo/steps/step-2.md": "Intro\n# Step 2\n",
        "kilo/steps/step-03b-x.md": "# Step 9\n",
        "kilo/steps/step-04-sans-titre.md": "# Etape quatre\n",
        "kilo/NOTES.MD": _fixture_skill("kilo"),
        # lima : seul son SKILL.md est lu (copies sous .git*, __pycache__ et non-.md ci-dessous)
        "lima/SKILL.md": _fixture_skill("lima"),
        # mike : ligne name: sans frontmatter en 1re ligne, donc de la prose
        "mike/SKILL.md": _fixture_skill("mike"),
        "mike/notes.md": "Prose sans frontmatter\nname: alpha\n",
        # mira : S2 sur un titre Step place apres un frontmatter (pas en 1re ligne)
        "mira/SKILL.md": _fixture_skill("mira"),
        "mira/steps/step-03-x.md": "---\nname: etape\n---\n# Step 7\n",
        # november : S3 (checklist = SKILL.md du dossier)
        "november/SKILL.md": _fixture_skill("november"),
        "november/checklist.md": _fixture_skill("november"),
        # nova : `## Step 9` n'est pas un titre Step ; le 1er `# Step` (3) est juste
        "nova/SKILL.md": _fixture_skill("nova"),
        "nova/steps/step-03-y.md": "## Step 9\n# Step 3\n",
        # orion : S2 decalage vers le bas (step-03 titre Step 2)
        "orion/SKILL.md": _fixture_skill("orion"),
        "orion/steps/step-03-z.md": "# Step 2\n",
        # oscar : S1 sans cle de signature (copie du SKILL.md de victor)
        "oscar/SKILL.md": _fixture_skill("oscar"),
        "oscar/refs/guide.md": _fixture_skill("victor", signature=False),
        # oslo : S3b a la borne, paire identique de 200 octets pile
        "oslo/SKILL.md": _fixture_skill("oslo"),
        "oslo/refs/a.md": "z" * 199 + "\n",
        "oslo/refs/b.md": "z" * 199 + "\n",
        # papa : S3b paire de freres >= 200 o ; stubs courts identiques non signales
        "papa/SKILL.md": _fixture_skill("papa"),
        "papa/refs/a.md": "# Contenu duplique\n" + big + "\n",
        "papa/refs/b.md": "# Contenu duplique\n" + big + "\n",
        "papa/refs/stub1.md": "# TODO\n",
        "papa/refs/stub2.md": "# TODO\n",
        # pisa : sous la borne, paire identique de 199 octets, non signalee
        "pisa/SKILL.md": _fixture_skill("pisa"),
        "pisa/refs/a.md": "z" * 198 + "\n",
        "pisa/refs/b.md": "z" * 198 + "\n",
        # quebec : skill partagee corrompue (S3) : le detecteur ignore le tier
        "quebec/SKILL.md": shared,
        "quebec/checklist.md": shared,
        # rhea : name: en ligne 25, derniere ligne de la fenetre d'en-tete (S1)
        "rhea/SKILL.md": _fixture_skill("rhea"),
        "rhea/notes.md": "---\n" + "cle: valeur\n" * 23 + "name: alpha\n---\n",
        # romeo : alias_of qui voyage avec un name etranger = charge corrompue (S1)
        "romeo/SKILL.md": _fixture_skill("romeo"),
        "romeo/notes.md": "---\nname: alpha\nalias_of: alpha\nallowed-tools: Bash\n---\ncharge corrompue\n",
        # sierra : copie CRLF du SKILL.md du dossier (S1)
        "sierra/SKILL.md": _fixture_skill("sierra"),
        "sierra/notes.md": '---\r\nname: sierra\r\ndescription: "t"\r\nallowed-tools: Bash\r\n---\r\ncopie CRLF\r\n',
        # sigma : deux motifs sur un meme fichier (S2 et S3b), joints par "; "
        "sigma/SKILL.md": _fixture_skill("sigma"),
        "sigma/refs/copie.md": double,
        "sigma/steps/step-02-a.md": double,
        # sirius : name: en ligne 26, hors fenetre, non signale
        "sirius/SKILL.md": _fixture_skill("sirius"),
        "sirius/notes.md": "---\n" + "cle: valeur\n" * 24 + "name: alpha\n---\n",
        # tango : S3b sur une paire repartie dans deux sous-dossiers
        "tango/SKILL.md": _fixture_skill("tango"),
        "tango/refs/a.md": "# Paire\n" + "w" * 250 + "\n",
        "tango/docs/b.md": "# Paire\n" + "w" * 250 + "\n",
        # umbra : name: suivi d'un commentaire, seul le 2e champ compte (S1 alpha)
        "umbra/SKILL.md": _fixture_skill("umbra"),
        "umbra/notes.md": "---\nname: alpha # copie\n---\n",
        # victor : SKILL.md sans cle de signature, sain
        "victor/SKILL.md": _fixture_skill("victor", signature=False),
        # yoyo : un seul `skill.md` en minuscules, sans frontmatter : pas un SKILL.md
        "yoyo/skill.md": "# Notes sans frontmatter\n",
        # fichier de tete de la racine : lu, jamais signale (hors dossier de skill)
        "README.md": _fixture_skill("alpha"),
    }
    for rel, content in files.items():
        _fixture_put(root, rel, content)
    # Zones elaguees et fichier hors perimetre (.md seul, comme le garde bash)
    _fixture_put(root, "lima/.git/COPY.md", _fixture_skill("lima"))
    _fixture_put(root, "lima/.github/notes.md", _fixture_skill("alpha"))
    _fixture_put(root, "lima/__pycache__/x.md", _fixture_skill("lima"))
    _fixture_put(root, "lima/scripts/copie.py", _fixture_skill("lima"))
    return sum(1 for rel in files if rel.endswith(".md"))


def _is_link_entry(entry: os.DirEntry) -> bool:
    """Lien symbolique ou jonction NTFS (entree de os.scandir), sans suivre la cible."""
    if entry.is_symlink():
        return True
    is_junction = getattr(entry, "is_junction", None)  # Python >= 3.12
    if is_junction is not None:
        return bool(is_junction())
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _count_md_files(root: str) -> int:
    """Comptage independant des .md d'une racine (oracle de couverture).

    Ecrit sans les helpers du detecteur (os.scandir recursif, pas os.walk) : un elagage
    fautif du detecteur fait diverger les deux comptes. Meme specification : suffixe
    `.md` sensible a la casse, noms `.git*` et `__pycache__` ignores, liens et jonctions
    jamais suivis. Un dossier illisible n'est pas compte (le detecteur le signale).
    """
    total = 0
    pending = [root] if os.path.isdir(root) else []
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue  # dossier illisible : releve par le detecteur, pas par l'oracle
        for entry in entries:
            if entry.name.startswith(".git") or entry.name == "__pycache__":
                continue
            try:
                if _is_link_entry(entry):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False) and entry.name.endswith(".md"):
                    total += 1
            except OSError:
                continue  # entree disparue ou illisible pendant le parcours
    return total


def _make_dir_link(target: str, link: str, kind: str) -> tuple[str, str]:
    """Pose un lien de dossier ("symlink" ou "junction" NTFS).

    Returns:
        ("ok", ""), ("indisponible", raison) si la primitive manque vraiment sur ce poste
        (symlink sans le droit Windows, jonction hors Windows), ("echec", raison) sinon :
        banc casse, a traiter comme un echec et jamais comme un saut.
    """
    if kind == "symlink":
        try:
            os.symlink(target, link, target_is_directory=True)
            return "ok", ""
        except NotImplementedError:
            return "indisponible", "os.symlink non supporte"
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:  # ERROR_PRIVILEGE_NOT_HELD
                return "indisponible", "droit de lien symbolique absent (mode developpeur)"
            return "echec", f"{type(exc).__name__} : {exc}"
    try:
        import _winapi  # jonction NTFS, Windows seulement
    except ImportError:
        return "indisponible", "jonction NTFS hors Windows"
    try:
        _winapi.CreateJunction(target, link)
        return "ok", ""
    except OSError as exc:
        return "echec", f"{type(exc).__name__} : {exc}"


def _remove_dir_link(link: str) -> None:
    """Retire un lien de dossier sans toucher a sa cible."""
    if not os.path.lexists(link):
        return
    try:
        os.unlink(link)
    except OSError:
        os.rmdir(link)  # jonction ou lien de dossier sous Windows


def _hold_unreadable(path: str, is_dir: bool) -> tuple[str, Callable[[], None] | None, str]:
    """Rend un fichier ou un dossier illisible le temps d'un cas.

    Windows : handle ouvert sans partage (toute autre ouverture echoue), sans toucher aux
    droits. Ailleurs : chmod 000, inoperant pour le superutilisateur.

    Returns:
        ("ok", liberation, ""), ("indisponible", None, raison) si la primitive manque
        vraiment (superutilisateur POSIX), ("echec", None, raison) sinon : banc casse.
    """
    def readable() -> bool:
        try:
            if is_dir:
                os.listdir(path)
            else:
                with open(path, "rb"):
                    pass
            return True
        except OSError:
            return False

    try:
        import _winapi  # Windows seulement
    except ImportError:
        _winapi = None  # type: ignore[assignment]
    if _winapi is not None:
        flags = 0x02000000 if is_dir else 0  # FILE_FLAG_BACKUP_SEMANTICS pour un dossier
        try:
            handle = _winapi.CreateFile(path, 0x80000000, 0, 0, 3, flags, 0)  # lecture, existant
        except OSError as exc:
            return "echec", None, f"CreateFile : {exc}"
        if readable():
            _winapi.CloseHandle(handle)
            return "echec", None, "verrou pose mais le chemin reste lisible"
        return "ok", lambda: _winapi.CloseHandle(handle), ""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return "indisponible", None, "ni _winapi ni droits POSIX sur ce poste"
    if geteuid() == 0:
        return "indisponible", None, "superutilisateur : chmod ne bloque aucune lecture"
    mode = stat.S_IMODE(os.stat(path).st_mode)
    os.chmod(path, 0)
    if readable():
        os.chmod(path, mode)
        return "echec", None, "chmod 000 pose mais le chemin reste lisible"
    return "ok", lambda: os.chmod(path, mode), ""


def _run_summary(env: dict[str, str], cwd: str, skills_dir: str) -> tuple[int, str]:
    """Lance `scan.py --summary` en sous-processus (chemin de production d'un appelant)."""
    proc = subprocess.run(
        [sys.executable, os.path.abspath(__file__), "--summary"],
        cwd=cwd, env=dict(env, AUDIT_DETTE_SKILLS_ROOT=skills_dir),
        capture_output=True, timeout=120,
    )
    out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
    return proc.returncode, out


def _run_full(env: dict[str, str], cwd: str, skills_dir: str) -> tuple[int, str]:
    """Lance `scan.py --full` en sous-processus et rend (code, contenu du rapport ecrit)."""
    reports = os.path.join(cwd, ".claude", "dette-reports")
    for name in os.listdir(reports) if os.path.isdir(reports) else []:
        os.remove(os.path.join(reports, name))  # rapport du jour d'un cas precedent : jamais relu
    proc = subprocess.run(
        [sys.executable, os.path.abspath(__file__), "--full"],
        cwd=cwd, env=dict(env, AUDIT_DETTE_SKILLS_ROOT=skills_dir),
        capture_output=True, timeout=120,
    )
    names = sorted(os.listdir(reports)) if os.path.isdir(reports) else []
    if not names:
        return proc.returncode, ""
    with open(os.path.join(reports, names[-1]), encoding="utf-8") as fh:
        return proc.returncode, fh.read()


def _report_section(report: str, heading: str) -> str:
    """Texte d'une section `## ...` du rapport, jusqu'a la suivante ("" si absente).

    Un controle borne a sa section ne peut pas etre satisfait par le meme mot ailleurs
    (resume, recommandation, chemin affiche).
    """
    start = report.find(heading)
    if start < 0:
        return ""
    end = report.find("\n## ", start + len(heading))
    return report[start:] if end < 0 else report[start:end]


def run_selftest() -> int:
    """Auto-verification du detecteur de corruption interne des dossiers de skills.

    Returns:
        0 si tout est vert, 1 si au moins un cas echoue, 2 (ABORT) si aucun verdict
        n'est fiable : canari non vu, exception, parc reel absent ou scan vide.
    """
    print("=== audit-dette --selftest : detecteur de corruption interne des skills ===")
    try:
        return _run_selftest()
    except Exception as exc:  # sujet ou banc qui plante : aucun verdict possible, ABORT bruyant
        print(f"ABORT : exception {type(exc).__name__} : {exc}")
        return 2


def _run_selftest() -> int:
    """Corps du selftest (cf run_selftest)."""
    try:
        sentinel_ok = corruption_canary_bites()
    except Exception as exc:  # canari non rejouable : aucun verdict possible
        print(f"ABORT : le canari leve {type(exc).__name__} : {exc}")
        return 2
    if not sentinel_ok:
        print("ABORT : canari non detecte (une anomalie plantee par signal S1, S2, S3, S3b) : "
              "le detecteur ne mord pas, aucun verdict n'est fiable")
        return 2
    print("  PASS sentinelle : le canari (une anomalie par signal) est detecte en entier")
    passed, failed = 1, 0

    def check(ok: bool, label: str) -> None:
        nonlocal passed, failed
        if ok:
            passed += 1
            print(f"  PASS {label}")
        else:
            failed += 1
            print(f"  FAIL {label}")

    with tempfile.TemporaryDirectory(prefix="audit-dette-selftest-") as tmp:
        root = os.path.join(tmp, "parc")
        planted = _build_selftest_fixtures(root)
        manifest = os.path.join(tmp, "purged.txt")
        with open(manifest, "wb") as fh:
            fh.write(SELFTEST_PURGED_MANIFEST)
        purged = load_purged_names(manifest)
        # xray (lien symbolique) et wlink (jonction NTFS) : dossiers-liens vers une copie
        # corrompue HORS racine, jamais suivis (ni par le detecteur ni par le comptage)
        links = {}
        for name, kind in (("xray", "symlink"), ("wlink", "junction")):
            target = os.path.join(tmp, f"cible-{name}")
            _fixture_put(target, "SKILL.md", _fixture_skill(name))
            _fixture_put(target, "checklist.md", _fixture_skill(name))
            links[name] = (kind, *_make_dir_link(target, os.path.join(root, name), kind))
        # Appelant simule : workspace temporaire, manifest explicite, encodage non force
        ws = os.path.join(tmp, "ws-selftest")
        os.makedirs(ws, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        env.update({"AUDIT_DETTE_WORKSPACE_NAME": "ws-selftest",
                    "AUDIT_DETTE_PURGED_MANIFEST": manifest, "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            failed_before = failed
            _selftest_matrix(check, root, planted, purged, links)
            _selftest_manifest(check, tmp, env, ws)
            _selftest_unreadable(check, tmp, env, ws)
            _selftest_liveness(check, tmp, root, purged, planted, env, ws)
            if failed > failed_before:
                print("  (au moins un cas de la matrice est en echec : voir FAIL ci-dessus)")
        finally:
            for name in links:
                _remove_dir_link(os.path.join(root, name))

    print("--- parc reel")
    root_real = resolve_skills_root()
    if not os.path.isdir(root_real):
        print(f"ABORT : parc reel absent ({root_real}) : aucun verdict sur le parc")
        return 2
    real = scan_skill_file_corruption(
        root_real, purged_names=load_purged_names(purged_manifest_path())
    )
    if real.examined == 0:
        print(f"ABORT : scan du parc reel vide (0 .md lu sous {root_real}) : "
              "un scan qui n'a rien lu n'est pas un parc sain")
        return 2
    passed += 1  # garde ABORT ci-dessus : le parc est lu
    print(f"  PASS le scan du parc reel n'est pas vide : {real.examined} .md examines sous {root_real}")
    unreadable_files = [u for u in real.unreadable if not u.endswith("/")]
    independent = _count_md_files(root_real)
    check(real.examined + len(unreadable_files) == independent,
          f"couverture parc reel : {real.examined} .md lus (+ {len(unreadable_files)} illisibles) "
          f"= {independent} comptes independamment")
    check(not real.unreadable,
          "parc reel lu en entier" + (f" (illisibles : {', '.join(real.unreadable[:5])})"
                                      if real.unreadable else ""))
    print(f"  INFO parc reel : {len(real.findings)} fichier(s) signale(s)"
          + (" (detail : --full)" if real.findings else ""))
    print()
    print(f"Resultat : {passed} PASS / {failed} FAIL")
    return 0 if failed == 0 else 1


def _selftest_matrix(
    check: Callable[[bool, str], None],
    root: str,
    planted: int,
    purged: set[str],
    links: dict[str, tuple[str, str, str]],
) -> None:
    """Matrice des signaux, bornes et non-detections sur les fixtures."""
    result = scan_skill_file_corruption(root, purged_names=purged)
    nopurge = scan_skill_file_corruption(root)
    mismatch = dict(detect_frontmatter_mismatch(root))
    motifs = dict(result.findings)
    flagged = {rel.split("/", 1)[0] for rel in motifs}

    def hit(rel: str, signal: str, detail: str = "") -> bool:
        parts = motifs.get(rel, "").split("; ")
        return any(p.startswith(signal + " ") and detail in p for p in parts)

    print("--- detections attendues (fixtures du harnais du garde bash et bornes)")
    check(hit("bravo/workflow.md", "S1", "'alpha'"), "S1 : bravo/workflow.md = copie du SKILL.md d'alpha")
    check(hit("bravo/steps/step-02-profil.md", "S2", "Step 5"), "S2 : bravo/steps/step-02 titre '# Step 5'")
    check(hit("hotel/workflow.md", "S1", "'zulu'"), "S1 : hotel/workflow.md = SKILL.md de zulu, purgee (manifest lu sur disque)")
    check(hit("juliett/steps/step-03-chrome.md", "S2", "Step 6"), "S2 : juliett/steps/step-03 titre '# Step 6'")
    check(hit("mira/steps/step-03-x.md", "S2", "Step 7"), "S2 : titre Step place apres un frontmatter (mira)")
    check(hit("november/checklist.md", "S3"), "S3 : november/checklist.md identique au SKILL.md du dossier")
    check(hit("orion/steps/step-03-z.md", "S2", "Step 2"), "S2 : decalage vers le bas, step-03 titre '# Step 2' (orion)")
    check(hit("oscar/refs/guide.md", "S1", "'victor'"), "S1 sans cle de signature : oscar/refs/guide.md = SKILL.md de victor")
    check(hit("oslo/refs/b.md", "S3b"), "S3b a la borne : paire identique de 200 octets pile (oslo)")
    check(hit("papa/refs/b.md", "S3b", "papa/refs/a.md"), "S3b : papa/refs/b.md identique a papa/refs/a.md")
    check(hit("quebec/checklist.md", "S3"), "S3 : quebec (skill partagee) signalee, le detecteur ignore le tier")
    check(hit("rhea/notes.md", "S1", "'alpha'"), "S1 : name: en ligne 25, derniere ligne de la fenetre (rhea)")
    check(hit("romeo/notes.md", "S1", "'alpha'"), "S1 : romeo/notes.md, alias_of qui voyage avec un name etranger")
    check(hit("sierra/notes.md", "S1", "du dossier"), "S1 : sierra/notes.md, copie CRLF du SKILL.md du dossier")
    check(hit("sigma/steps/step-02-a.md", "S2", "Step 5") and hit("sigma/steps/step-02-a.md", "S3b", "sigma/refs/copie.md"),
          "deux motifs sur un meme fichier : S2 et S3b joints (sigma)")
    check(hit("tango/refs/a.md", "S3b") or hit("tango/docs/b.md", "S3b"),
          "S3b : paire repartie dans deux sous-dossiers (tango)")
    check(hit("umbra/notes.md", "S1", "'alpha'"), "S1 : name: suivi d'un commentaire, 2e champ seul (umbra)")
    check(flagged == SELFTEST_EXPECTED_DIRS,
          "ensemble exact des dossiers signales ("
          + (", ".join(sorted(flagged)) or "aucun") + ")")
    check({rel.split("/", 1)[0] for rel, _ in nopurge.findings} == SELFTEST_EXPECTED_DIRS - {"hotel"},
          "sans manifest des purgees : hotel n'est plus signale, le reste inchange")

    print("--- non-detections attendues")
    for name, why in (
        ("alpha", "saine, workflow et step bien numerote"),
        ("charlie", "saine"),
        ("delta", "S0 (SKILL.md decale) laisse a detect_frontmatter_mismatch"),
        ("foxtrot", "exemptions README, GEMINI, CLAUDE, AGENTS, alias_of propre, agent a nom composite"),
        ("india", "name: en ligne 32, hors fenetre"),
        ("kilo", "steps sains ou non verifiables, NOTES.MD hors perimetre (casse)"),
        ("lima", "copies sous .git*, __pycache__ et fichier non-.md hors perimetre "
                 "(le garde bash signale a tort la copie sous __pycache__ : divergence connue, cote bash)"),
        ("mike", "ligne name: sans frontmatter en 1re ligne"),
        ("nova", "'## Step 9' n'est pas un titre Step, le 1er '# Step' est juste"),
        ("pisa", "paire identique de 199 octets, sous la borne"),
        ("sirius", "name: en ligne 26, hors fenetre"),
        ("victor", "SKILL.md sans cle de signature mais sain"),
        ("yoyo", "un skill.md en minuscules n'est pas le SKILL.md du dossier"),
    ):
        check(name not in flagged, f"{name} non signale : {why}")
    created = 0
    for name, (kind, status, reason) in links.items():
        if status == "ok":
            created += 1
            check(name not in flagged, f"{name} non signale : {kind} de dossier jamais suivi")
        elif status == "indisponible":
            print(f"  [skip-attendu] {kind} de dossier : {reason} (cas {name} non joue)")
        else:
            check(False, f"banc casse : {kind} de dossier non pose ({reason})")
    check(created >= 1, f"au moins un lien de dossier pose et joue ({created})")
    check(mismatch.get("delta") == "echo", "S0 : delta couvert par detect_frontmatter_mismatch (name: echo)")
    check(not any("stub" in rel for rel in motifs), "seuil S3b : stubs identiques < 200 o non signales")
    check(result.examined == planted, f"couverture fixtures : {result.examined} .md lus = {planted} poses")
    counted = _count_md_files(root)
    check(counted == planted, f"comptage independant : {counted} .md comptes = {planted} poses")
    check(not result.unreadable, "aucune entree illisible sur les fixtures")


def _selftest_manifest(
    check: Callable[[bool, str], None], tmp: str, env: dict[str, str], ws: str
) -> None:
    """Manifest des purgees : lecture, deduction depuis le profil, anomalies, chemin normal."""
    print("--- manifest des purgees")
    manifest = os.path.join(tmp, "purged-lu.txt")
    with open(manifest, "wb") as fh:
        fh.write(SELFTEST_PURGED_MANIFEST)
    check(load_purged_names(manifest) == {"zulu", "yankee"},
          "manifest CRLF lu : commentaire, nom avec / et .. ecartes")
    profile = os.path.join(tmp, "profile.env")
    with open(profile, "w", encoding="utf-8") as fh:
        fh.write('DEV_NAME=x\n# DEV_PERSONAL_REPO=ancien/commente\nDEV_PERSONAL_REPO="owner/miroir-x"\r\n')
    base = os.path.join(tmp, "ws-canonique")

    def derived(name: str) -> str:
        return os.path.join(base, name, ".claude", "skills-snapshot", ".purged.txt")

    check(purged_manifest_path(base, environ={}, profile_path=profile) == derived("miroir-x"),
          "manifest deduit du miroir perso declare au profil (ligne commentee ignoree, guillemets retires)")
    check(purged_manifest_path(base, environ={"DEV_PERSONAL_REPO": "o/env-y"},
                               profile_path=profile) == derived("env-y"),
          "DEV_PERSONAL_REPO de l'environnement prime sur le profil")
    check(purged_manifest_path(base, environ={"AUDIT_DETTE_PURGED_MANIFEST": manifest,
                                              "DEV_PERSONAL_REPO": "o/env-y"},
                               profile_path=profile) == manifest,
          "AUDIT_DETTE_PURGED_MANIFEST prime sur le miroir perso")
    check(purged_manifest_path(base, environ={}, profile_path=os.path.join(tmp, "absent.env")) == "",
          "aucun miroir declare : manifest non configure, aucun nom en dur")
    fake_ws = os.path.join(tmp, "faux-ws")
    _fixture_put(fake_ws, ".claude/settings.json", "{}\n")  # repere de workspace pour find_workspace_root
    previous_cwd = os.getcwd()
    os.chdir(fake_ws)
    try:
        resolved = purged_manifest_path(environ={}, profile_path=profile)
    finally:
        os.chdir(previous_cwd)
    check(resolved == os.path.join(canonical_workspace(), "miroir-x", ".claude", "skills-snapshot", ".purged.txt"),
          "lance depuis un autre workspace : miroir cherche sous le workspace canonique, jamais le repertoire courant")

    # Nom neutre : un chemin qui contiendrait le mot cherche satisferait les controles a lui seul.
    explicit_missing = os.path.join(tmp, "manifest-manquant.txt")
    missing_alert = "[skip-anomalie] manifest des skills purgees introuvable"
    check(purged_manifest_alert(
        explicit_missing, environ={"AUDIT_DETTE_PURGED_MANIFEST": explicit_missing}).startswith(missing_alert),
        "manifest explicite introuvable : anomalie")
    check("miroir perso declare introuvable" in purged_manifest_alert(derived("miroir-x"), environ={}),
          "miroir perso declare mais absent du workspace : anomalie")
    os.makedirs(os.path.join(base, "miroir-x"), exist_ok=True)
    check(purged_manifest_alert(derived("miroir-x"), environ={}) == "",
          "miroir present sans manifest : etat legitime, aucune anomalie")
    check(purged_manifest_alert(manifest, environ={"AUDIT_DETTE_PURGED_MANIFEST": manifest}) == "",
          "manifest lisible : aucune anomalie")
    status, release, reason = _hold_unreadable(manifest, False)
    try:
        if status == "ok":
            check("illisible" in purged_manifest_alert(manifest, environ={"AUDIT_DETTE_PURGED_MANIFEST": manifest}),
                  "manifest present mais illisible : anomalie (jamais '0 noms' en silence)")
        elif status == "indisponible":
            print(f"  [skip-attendu] manifest illisible : {reason}")
        else:
            check(False, f"banc casse : verrou du manifest non pose ({reason})")
    finally:
        if release is not None:
            release()

    rc_missing, out_missing = _run_summary(dict(env, AUDIT_DETTE_PURGED_MANIFEST=explicit_missing), ws,
                                           os.path.join(tmp, "parc"))
    check(rc_missing == 2 and missing_alert in out_missing
          and "manifest des purgees : absent)" in out_missing,
          f"--summary avec un manifest explicite introuvable : code 2, anomalie affichee, "
          f"etat 'absent' (jamais '0 noms') (rc={rc_missing})")
    rc_full, report = _run_full(dict(env, AUDIT_DETTE_PURGED_MANIFEST=explicit_missing), ws,
                                os.path.join(tmp, "parc"))
    check(rc_full == 2 and "**Audit incomplet** : manifest des skills purgees" in report
          and "detecteur de corruption inoperant" not in report
          and "manifest des skills purgees : absent : " in report,
          f"--full avec un manifest introuvable : recommandation manifest, pas detecteur, "
          f"etat 'absent' (rc={rc_full})")
    empty_manifest_park = os.path.join(tmp, "parc-vide-manifest")
    os.makedirs(empty_manifest_park, exist_ok=True)
    rc_both, report_both = _run_full(dict(env, AUDIT_DETTE_PURGED_MANIFEST=explicit_missing), ws,
                                     empty_manifest_park)
    section = _report_section(report_both, "## Fichiers de skills corrompus")
    check(rc_both == 2 and "[skip-anomalie] scan de corruption vide" in section and missing_alert in section,
          f"--full avec deux anomalies (scan vide, manifest introuvable) : les deux dans la section "
          f"des fichiers corrompus (rc={rc_both})")


def _selftest_unreadable(
    check: Callable[[bool, str], None], tmp: str, env: dict[str, str], ws: str
) -> None:
    """Lectures impossibles : relevees, jamais comptees comme lues, scan dit partiel."""
    print("--- lectures impossibles")
    vroot = os.path.join(tmp, "parc-verrou")
    _fixture_put(vroot, "LOCK.md", "# Fichier de tete\n")
    _fixture_put(vroot, "zeta/SKILL.md", _fixture_skill("zeta"))
    _fixture_put(vroot, "zeta/refs/verrou.md", "# Verrou\n")
    _fixture_put(vroot, "zeta/cache/copie.md", _fixture_skill("zeta"))
    holds = [
        _hold_unreadable(os.path.join(vroot, "LOCK.md"), False),
        _hold_unreadable(os.path.join(vroot, "zeta", "refs", "verrou.md"), False),
        _hold_unreadable(os.path.join(vroot, "zeta", "cache"), True),
    ]
    try:
        statuses = {status for status, _, _ in holds}
        if statuses == {"ok"}:
            locked = scan_skill_file_corruption(vroot)
            check(set(locked.unreadable) == {"LOCK.md", "zeta/refs/verrou.md", "zeta/cache/"},
                  "illisibles releves : fichier de tete, fichier et dossier d'une skill "
                  f"({', '.join(locked.unreadable) or 'aucun'})")
            check(locked.examined == 1, f"seuls les .md reellement lus sont comptes ({locked.examined} = 1)")
            _, live = corruption_liveness(vroot)
            check(any("partiel" in a for a in live) and not any("couverture" in a for a in live),
                  "chemin normal sous verrou : scan partiel signale, aucune fausse alerte de couverture")
        elif "echec" in statuses:
            check(False, "banc casse : verrou de lecture non pose ("
                  + "; ".join(reason for status, _, reason in holds if status == "echec") + ")")
        else:
            print("  [skip-attendu] lectures impossibles : "
                  + "; ".join(sorted({reason for _, _, reason in holds if reason})))
    finally:
        for _, release, _ in holds:
            if release is not None:
                release()

    rroot = os.path.join(tmp, "parc-racine-verrou")
    _fixture_put(rroot, "alpha/SKILL.md", _fixture_skill("alpha"))
    status, release, reason = _hold_unreadable(rroot, True)
    try:
        if status == "ok":
            blocked = scan_skill_file_corruption(rroot)
            check(blocked.unreadable == ["./"] and blocked.examined == 0,
                  "racine illisible : relevee comme telle, rien de compte")
            check(any("racine illisible" in a for a in corruption_liveness(rroot)[1]),
                  "racine illisible : anomalie racine illisible")
            rc_root, out_root = _run_summary(env, ws, rroot)
            check(rc_root == 2 and "racine illisible" in out_root and "Traceback" not in out_root,
                  f"--summary sur racine illisible : code 2, anomalie, jamais de plantage (rc={rc_root})")
        elif status == "indisponible":
            print(f"  [skip-attendu] racine illisible : {reason}")
        else:
            check(False, f"banc casse : verrou de la racine non pose ({reason})")
    finally:
        if release is not None:
            release()


def _selftest_liveness(
    check: Callable[[bool, str], None],
    tmp: str,
    root: str,
    purged: set[str],
    planted: int,
    env: dict[str, str],
    ws: str,
) -> None:
    """Vivacite branchee : canari, corruption_liveness, puis --summary et --full en sous-processus."""
    print("--- vivacite branchee dans le chemin normal")
    check(not corruption_canary_bites(lambda *_args, **_kwargs: ([], 0)),
          "canari : un detecteur qui ne lit rien est refuse")
    check(not corruption_canary_bites(lambda *_args, **_kwargs: ([], CANARY_MD_COUNT)),
          "canari : un detecteur qui lit tout sans rien signaler est refuse")

    def canary_variant(
        drop: str = "",
        extra: tuple[str, str] | None = None,
        examined_delta: int = 0,
        relabel: bool = False,
    ) -> Callable[..., tuple[list[tuple[str, str]], int]]:
        def scan(path: str, purged_names: Iterable[str] | None = None) -> tuple[list[tuple[str, str]], int]:
            found = scan_skill_file_corruption(path, purged_names)
            findings = [(rel, motif) for rel, motif in found.findings if not motif.startswith(drop + " ")] \
                if drop else list(found.findings)
            if relabel:
                findings = [(rel, "S9 motif faux") for rel, _ in findings]
            if extra is not None:
                findings.append(extra)
            return findings, found.examined + examined_delta
        return scan

    check(not corruption_canary_bites(canary_variant(relabel=True)),
          "canari : les bons fichiers avec un mauvais signal sont refuses")

    check(not corruption_canary_bites(canary_variant(examined_delta=-6)),
          "canari : constats justes mais presque rien lu, refuse")
    check(not corruption_canary_bites(canary_variant(drop="S2")),
          "canari : un signal manquant (S2) suffit a refuser")
    check(not corruption_canary_bites(canary_variant(extra=("temoin/SKILL.md", "S3 x"))),
          "canari : un fichier sain signale en plus suffit a refuser")
    check(corruption_canary_bites(canary_variant()), "canari : le detecteur reel, relaye tel quel, est accepte")

    _, healthy = corruption_liveness(root, purged)
    check(not healthy, "parc de fixtures lisible et canari sain : aucune alerte"
          + (f" ({'; '.join(healthy)})" if healthy else ""))
    _, dead = corruption_liveness(
        root, purged, scanner=lambda *_args, **_kwargs: CorruptionScan([], 0, []))
    check(any("canari" in a for a in dead) and any("scan de corruption vide" in a for a in dead),
          "detecteur neutralise injecte : alertes canari et scan vide")

    def flaky(path: str, purged_names: Iterable[str] | None = None) -> CorruptionScan:
        if "audit-dette-canari-" in path:
            raise OSError("canari simule en echec")
        return scan_skill_file_corruption(path, purged_names)

    _, flaky_alerts = corruption_liveness(root, purged, scanner=flaky)
    check(any("canari" in a for a in flaky_alerts), "canari qui leve : alerte, jamais un plantage de l'audit")

    def underread(path: str, purged_names: Iterable[str] | None = None) -> CorruptionScan:
        found = scan_skill_file_corruption(path, purged_names)
        if "audit-dette-canari-" in path:
            return found
        return CorruptionScan(found.findings, found.examined - 1, found.unreadable)

    _, under_alerts = corruption_liveness(root, purged, scanner=underread)
    check(any("couverture" in a for a in under_alerts) and not any("canari" in a for a in under_alerts),
          "detecteur qui lit un .md de moins que presents : alerte de couverture")
    empty = os.path.join(tmp, "parc-vide")
    os.makedirs(empty, exist_ok=True)
    check(any("scan de corruption vide" in a for a in corruption_liveness(empty)[1]),
          "racine vide : alerte scan vide")
    check(any("racine absente" in a for a in corruption_liveness(os.path.join(tmp, "nulle-part"))[1]),
          "racine inexistante : alerte racine absente")

    print("--- chemin normal en sous-processus (comme un appelant)")
    odd_empty = os.path.join(tmp, "parc-vide-" + SELFTEST_ODD_CHAR)
    os.makedirs(odd_empty, exist_ok=True)
    rc_empty, out_empty = _run_summary(env, ws, odd_empty)
    check(rc_empty == 2 and "scan de corruption vide" in out_empty and "Traceback" not in out_empty,
          f"--summary sur racine vide (nom hors cp1252) : code 2, anomalie, pas de plantage (rc={rc_empty})")
    expected = len(scan_skill_file_corruption(root, purged_names=purged).findings)
    rc_ok, out_ok = _run_summary(env, ws, root)
    check(rc_ok == 0 and f"Fichiers de skills corrompus : {expected} ({planted} .md examines ; "
          "manifest des purgees : 2 noms)" in out_ok,
          f"--summary sur le parc de fixtures : code 0, {expected} fichiers, {planted} lus, 2 noms purges (rc={rc_ok})")
    rc_full, report = _run_full(env, ws, odd_empty)
    check(rc_full == 2 and "**Audit incomplet**" in report and "scan non fiable" in report
          and "scan de corruption vide" in report,
          f"--full sur racine vide : code 2, anomalie et 'Audit incomplet', jamais un parc sain (rc={rc_full})")
    corrupt_only = os.path.join(tmp, "parc-corrompu-seul")
    _fixture_put(corrupt_only, "november/SKILL.md", _fixture_skill("november"))
    _fixture_put(corrupt_only, "november/checklist.md", _fixture_skill("november"))
    rc_bad, report_bad = _run_full(env, ws, corrupt_only)
    check(rc_bad == 0 and "`november/checklist.md` -> S3" in report_bad and "**Fix immediat**" in report_bad,
          f"--full sur un parc seulement corrompu : constat liste et 'Fix immediat' (rc={rc_bad})")
    healthy_park = os.path.join(tmp, "parc-sain")
    _fixture_put(healthy_park, "alpha/SKILL.md", _fixture_skill("alpha"))
    _fixture_put(healthy_park, "alpha/workflow.md", "# Workflow alpha\n")
    rc_good, report_good = _run_full(env, ws, healthy_park)
    check(rc_good == 0 and "**Statut OK**" in report_good and "signaux S1, S2, S3 et S3b muets" in report_good,
          f"--full sur un parc sain : 'Statut OK' (rc={rc_good})")


def main() -> int:
    # Sortie robuste quel que soit l'encodage de la console (cp1252 sous Windows quand la
    # sortie est redirigee) : un caractere non representable ne doit jamais faire planter.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Affiche 5 lignes de stats (defaut /bonjour 6ter)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Genere rapport markdown complet dans dette-reports/ (defaut)",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="Auto-verification du detecteur de corruption (0 vert, 1 echec, 2 ABORT)",
    )
    args = parser.parse_args()

    if args.selftest:
        return run_selftest()

    stats = compute_stats()
    # Code 2 : audit incomplet, une ligne [skip-anomalie] le dit. Causes : canari muet,
    # racine des skills absente ou illisible, scan vide, partiel (entree illisible) ou
    # incomplet (couverture), manifest des purgees introuvable ou illisible, miroir perso
    # declare introuvable. Le rapport reste produit ; l'appelant qui teste le code le voit.
    exit_code = 2 if stats["corruption_alerts"] or stats["manifest_alerts"] else 0

    if args.summary:
        print(render_summary(stats))
        return exit_code

    today = datetime.date.today().isoformat()
    report = render_full_report(stats, today)

    out_dir = os.path.join(stats["workspace_root"], ".claude", "dette-reports")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"dette-report-{today}.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(report)

    print(f"Rapport ecrit : {out_path}")
    print()
    print(render_summary(stats))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
