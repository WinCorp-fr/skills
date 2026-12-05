#!/usr/bin/env python3
"""verif-livrable : controle deterministe d'un livrable PDF, Word (.docx) ou Excel (.xlsx).

@spec verif-livrable.spec.md v1.0 (spec WinCorp, plan amont du 05/12/2026)

Le script CONSTATE, il ne corrige rien. Il cherche les defauts visibles par le lecteur
(reperes oublies, residus Markdown, tirets cadratins, erreurs de calcul, colonnes en ###,
sommes incompletes, ecarts non nuls, pages vides ou orphelines, montants absents de la
source) et produit l'image PNG de chaque page, a relire avant de declarer le livrable fait.

Word et Excel sont convertis en PDF par LibreOffice (soffice --headless, profil isole) :
c'est le rendu que verra le lecteur, et LibreOffice recalcule les formules que openpyxl
ecrit sans valeur. Aucune dependance absente n'est passee sous silence : code 2.

Codes de sortie : 0 aucun defaut bloquant, 1 defauts bloquants, 2 erreur d'outil ou
d'usage, 4 plafond de tours atteint (escalade humaine).

Usage :
    python verif_livrable.py LIVRABLE [--source F ...] [--montants-stricts]
        [--rendu DOSSIER] [--sans-rendu] [--autoriser-tirets] [--tour N] [--json]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

CODE_PROPRE = 0
CODE_DEFAUTS = 1
CODE_OUTIL = 2
CODE_PLAFOND = 4

PLAFOND_TOURS = 3
SEUIL_SURCHARGE = 5000  # caracteres par page (R8)
SEUIL_ORPHELINE = 2  # lignes de texte au plus (R7)
TOLERANCE_EQUILIBRE = 0.005  # R10
DELAI_SOFFICE = 180  # secondes par conversion
DPI_RENDU = 110
MAX_LISTE_MONTANTS = 20

BLOQUANT = "bloquant"
ALERTE = "alerte"

FORMATS = {".pdf", ".docx", ".xlsx"}
FORMATS_SOURCE = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md"}

# --- Motifs de texte (R1 a R4) -------------------------------------------------------

MOTIFS_REPERES: list[tuple[str, re.Pattern[str]]] = [
    ("a completer", re.compile(r"\[\s*[aàAÀ]\s+compl[eéEÉ]ter[^\]\n]{0,40}\]", re.I)),
    ("XXX", re.compile(r"\bXXX+\b")),
    ("TODO", re.compile(r"\bTODO\b")),
    ("TBD", re.compile(r"\bTBD\b")),
    ("accolades", re.compile(r"\{\{[^}\n]{0,60}\}\}")),
    ("balise modele", re.compile(r"<%.{0,60}?%>")),
    ("lorem ipsum", re.compile(r"lorem\s+ipsum", re.I)),
    ("???", re.compile(r"\?\?\?")),
    (
        "crochet de saisie",
        re.compile(
            r"\[\s*(?:nom|pr[eé]nom|date|montant|adresse|ville|client|soci[eé]t[eé]|jj/mm/aaaa)"
            r"[^\]\n]{0,40}\]",
            re.I,
        ),
    ),
]

MOTIFS_MARKDOWN: list[tuple[str, re.Pattern[str]]] = [
    ("gras", re.compile(r"\*\*[^*\n]+?\*\*")),
    ("titre", re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+\S")),
    ("code", re.compile(r"`[^`\n]+`")),
    ("lien", re.compile(r"\[[^\]\n]+\]\((?:https?://|/|\.|#)[^)\s]*\)")),
    ("case a cocher", re.compile(r"(?m)^[ \t]*[-*][ \t]+\[[ xX]\]")),
    ("ligne de tableau", re.compile(r"(?m)^[ \t]*\|[^|\n]*\|[^|\n]*\|[ \t]*$")),
]

# R5 : LibreOffice remplit une cellule trop etroite d'autant de # qu'il en tient (## a 3
# caracteres de large, ### au-dela) ; un mot isole fait seulement de # suffit.
MOTIF_DIESES = re.compile(r"(?<!\S)#{2,}(?!\S)")

MOTIF_TIRETS = re.compile(r"[\u2014\u2013]")

MOTIF_ERREURS = re.compile(
    # Espace (insecable) toleree avant ! et ? : LibreOffice en francais rend « #DIV/0 ! ».
    r"#REF[   ]?!|#VALUE[   ]?!|#DIV/0[   ]?!|#N/A\b"
    r"|#NAME[   ]?\?|#NUM[   ]?!|#NULL[   ]?!"
    r"|#VALEUR[   ]?!|#NOM[   ]?\?|#NOMBRE[   ]?!|#NUL[   ]?!|#CALC[   ]?!|#SPILL[   ]?!|#PROPAGATION[   ]?!|Err:5\d\d"
)

MOTIF_LIBELLE_EQUILIBRE = re.compile(
    r"\b(?:[eé]carts?|diff[eé]rences?|d[eé]s[eé]quilibre|[eé]quilibre)\b",
    re.I,
)

# Postes du PCG dont le solde n'a pas a etre nul (ecarts de conversion 476/477, ecarts de
# reevaluation 105, differences de change) : jamais une ligne d'equilibre.
MOTIF_LIBELLE_PAS_EQUILIBRE = re.compile(
    r"[eé]carts? (?:de |d')(?:conversion|r[eé][eé]valuation|acquisition|change)"
    r"|diff[eé]rences? (?:de |d')(?:conversion|change)",
    re.I,
)

MOTIF_SOMME = re.compile(
    r"^=\s*SUM\(\s*\$?([A-Z]{1,3})\$?(\d+)\s*:\s*\$?([A-Z]{1,3})\$?(\d+)\s*\)\s*$", re.I
)

# Montant : partie entiere (avec separateurs de milliers ou non), decimales a la virgule
# ou au point (1 ou 2 chiffres), devise optionnelle. Jamais suivi d'un pourcentage.
MOTIF_MONTANT = re.compile(
    r"(?<![\w,.])-?"
    r"(?P<ent>\d{1,3}(?:[ \u00a0\u202f.]\d{3})+|\d+)"
    r"(?:(?P<sep>[,.])(?P<dec>\d{1,2}))?"
    r"(?!\d)"
    r"(?P<dev>[ \u00a0\u202f]?(?:€|EUR\b))?"
    r"(?![ \u00a0\u202f]?%)"
)


class ErreurOutil(Exception):
    """Erreur d'outil ou d'usage : le controle ne peut pas conclure (code 2)."""


@dataclass
class Constat:
    """Un defaut ou une alerte, localise."""

    regle: str
    lieu: str
    extrait: str
    gravite: str


@dataclass
class Options:
    """Options du controle (cf spec section 2)."""

    sources: list[Path] = field(default_factory=list)
    montants_stricts: bool = False
    rendu: Path | None = None
    sans_rendu: bool = False
    autoriser_tirets: bool = False
    tour: int = 1


@dataclass
class Rapport:
    """Resultat du controle."""

    livrable: str
    tour: int
    defauts: list[Constat] = field(default_factory=list)
    alertes: list[Constat] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    non_fait: list[str] = field(default_factory=list)
    code: int = CODE_PROPRE
    message: str = ""

    def ajouter(self, constat: Constat) -> None:
        """Ajoute un constat sans doublon (meme regle, lieu, extrait)."""
        cible = self.defauts if constat.gravite == BLOQUANT else self.alertes
        cle = (constat.regle, constat.lieu, constat.extrait)
        if all((c.regle, c.lieu, c.extrait) != cle for c in cible):
            cible.append(constat)


# --- Dependances ---------------------------------------------------------------------


def _importer(module: str, paquet: str) -> Any:
    """Importe un module Python ou leve ErreurOutil avec la commande d'installation."""
    try:
        return __import__(module)
    except ImportError as exc:
        raise ErreurOutil(
            f"module Python '{module}' absent : pip install {paquet}"
        ) from exc


def trouver_soffice() -> str | None:
    """Retourne le chemin de LibreOffice (soffice) ou None."""
    env = os.environ.get("VERIF_LIVRABLE_SOFFICE")
    trouve: str | None = env if env and Path(env).is_file() else None
    for nom in ("soffice", "libreoffice"):
        if trouve:
            break
        trouve = shutil.which(nom)
    if not trouve:
        for candidat in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        ):
            if Path(candidat).is_file():
                trouve = candidat
                break
    if trouve and trouve.lower().endswith("soffice.exe"):
        # Windows : soffice.exe est un lanceur graphique qui peut ne jamais rendre la main a
        # un processus aux sorties capturees (mesure 05/12/2026 : 180 s sans resultat).
        # soffice.com, a cote, est le lanceur console : conversion en 7 s profil chaud.
        console = Path(trouve).with_suffix(".com")
        if console.is_file():
            return str(console)
    return trouve


def _profil_libreoffice() -> Path:
    """Profil LibreOffice dedie, reutilise d'un appel a l'autre.

    Isole du profil de l'utilisateur (aucun reglage ni document ouvert partage). Reutilise :
    un profil neuf coute environ 45 s d'initialisation par appel, un profil chaud 7 s
    (mesure 05/12/2026). Chemin resolu en nom long (un nom court Windows de type
    TANFEU~1 dans l'URL du profil est a eviter).
    """
    profil = Path(tempfile.gettempdir()).resolve() / "verif-livrable-profil-libreoffice"
    profil.mkdir(parents=True, exist_ok=True)
    return profil


def convertir(soffice: str, fichier: Path, extension: str, dossier: Path) -> Path:
    """Convertit `fichier` par LibreOffice (profil dedie) et retourne le fichier produit."""
    dossier = dossier.resolve()
    dossier.mkdir(parents=True, exist_ok=True)
    commande = [
        soffice,
        "--headless",
        "--norestore",
        "--nolockcheck",
        f"-env:UserInstallation={_profil_libreoffice().as_uri()}",
        "--convert-to",
        extension,
        "--outdir",
        str(dossier),
        str(fichier.resolve()),
    ]
    try:
        resultat = subprocess.run(
            commande, capture_output=True, text=True, timeout=DELAI_SOFFICE, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise ErreurOutil(
            f"LibreOffice n'a pas fini la conversion en {extension} en {DELAI_SOFFICE} s"
        ) from exc
    sortie = dossier / f"{fichier.stem}.{extension}"
    if resultat.returncode != 0 or not sortie.is_file():
        raise ErreurOutil(
            f"conversion LibreOffice en {extension} echouee (code {resultat.returncode}) : "
            f"stdout={resultat.stdout[-300:]!r} stderr={resultat.stderr[-300:]!r}"
        )
    return sortie


# --- Regles de texte -----------------------------------------------------------------


def _extrait(texte: str, debut: int, fin: int) -> str:
    return texte[debut:fin].strip()[:80]


def controler_texte(lieu: str, texte: str, options: Options) -> list[Constat]:
    """Regles R1 a R4 sur un texte localise."""
    constats: list[Constat] = []
    for _, motif in MOTIFS_REPERES:
        for m in motif.finditer(texte):
            constats.append(Constat("R1", lieu, _extrait(texte, m.start(), m.end()), BLOQUANT))
    for nom, motif in MOTIFS_MARKDOWN:
        for m in motif.finditer(texte):
            constats.append(
                Constat("R2", lieu, f"{nom} : {_extrait(texte, m.start(), m.end())}", BLOQUANT)
            )
    if not options.autoriser_tirets:
        for m in MOTIF_TIRETS.finditer(texte):
            debut, fin = max(0, m.start() - 20), min(len(texte), m.end() + 20)
            constats.append(Constat("R3", lieu, _extrait(texte, debut, fin), BLOQUANT))
    for m in MOTIF_ERREURS.finditer(texte):
        constats.append(Constat("R4", lieu, m.group(0), BLOQUANT))
    return constats


# --- Montants (R11) ------------------------------------------------------------------


def montants_texte(texte: str, point_decimal: bool = False) -> set[int]:
    """Montants en centimes (valeur absolue) trouves dans un texte.

    Args:
        texte: texte a analyser.
        point_decimal: accepter `1234.50` sans devise (exports de sources). Dans un
            livrable francais, un point suivi de chiffres est un numero de section
            (« 3.2 Objet ») : il n'est retenu que suivi de € ou EUR.
    """
    trouves: set[int] = set()
    for m in MOTIF_MONTANT.finditer(texte):
        if not (m.group("dec") or m.group("dev")):
            continue
        if m.group("sep") == "." and not m.group("dev") and not point_decimal:
            continue
        entier = re.sub(r"[ \u00a0\u202f.]", "", m.group("ent"))
        decimales = (m.group("dec") or "0").ljust(2, "0")
        trouves.add(int(entier) * 100 + int(decimales))
    trouves.discard(0)
    return trouves


def montant_cellule(valeur: Any, format_nombre: str, entiers: bool = False) -> int | None:
    """Montant en centimes d'une cellule Excel, ou None si ce n'est pas un montant.

    Args:
        valeur: valeur calculee de la cellule.
        format_nombre: format d'affichage de la cellule.
        entiers: retenir aussi un entier sans format monetaire (cellule d'une source).
    """
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
        return None
    if "%" in format_nombre:  # 0.2 au format 0.00% s'affiche 20 % : pas un montant
        return None
    monetaire = "€" in format_nombre or "0.00" in format_nombre or "0,00" in format_nombre
    if float(valeur).is_integer() and not monetaire and not entiers:
        return None
    centimes = round(abs(float(valeur)) * 100)
    return centimes or None


def _formater_centimes(centimes: int) -> str:
    entier, dec = divmod(centimes, 100)
    return f"{entier:,}".replace(",", " ") + f",{dec:02d}"


@dataclass
class MontantsSource:
    """Montants d'une source : `types` (decimales ou devise) et `tous` (entiers compris)."""

    types: set[int] = field(default_factory=set)
    tous: set[int] = field(default_factory=set)
    formules_sans_valeur: int = 0

    def ajouter_texte(self, texte: str) -> None:
        trouves = montants_texte(texte, point_decimal=True)
        self.types |= trouves
        self.tous |= trouves


MOTIF_ENTIER_SEUL = re.compile(r"-?\d{1,3}(?:[ \u00a0\u202f]\d{3})+|-?\d+")


def montants_source(chemin: Path, soffice: str | None) -> MontantsSource:
    """Montants d'un fichier source.

    Un montant tape dans la source (decimales ou devise) qui manque au livrable est
    signale ; un entier d'une source (champ CSV ou cellule purement numerique) ne sert
    qu'a ne pas declarer « invente » le meme montant ecrit avec ses centimes.
    """
    try:
        return _montants_source(chemin, soffice)
    except ErreurOutil:
        raise
    except Exception as exc:  # source corrompue : aucun verdict plutot qu'un faux propre
        raise ErreurOutil(f"source illisible : {chemin.name} : {type(exc).__name__}: {exc}") from exc


def _montants_source(chemin: Path, soffice: str | None) -> MontantsSource:
    suffixe = chemin.suffix.lower()
    if suffixe not in FORMATS_SOURCE:
        raise ErreurOutil(f"source de format non pris en charge : {chemin.name}")
    if not chemin.is_file():
        raise ErreurOutil(f"source introuvable : {chemin}")
    resultat = MontantsSource()
    if suffixe in {".txt", ".md"}:
        resultat.ajouter_texte(chemin.read_text(encoding="utf-8", errors="replace"))
        return resultat
    if suffixe == ".csv":
        texte = chemin.read_text(encoding="utf-8-sig", errors="replace")
        champs = []
        try:
            dialecte = csv.Sniffer().sniff(texte[:4096], delimiters=";,\t")
        except csv.Error:  # une seule colonne (ou fichier vide) : une ligne = un champ
            dialecte = None
        if dialecte is None:
            champs = texte.splitlines()
        else:
            for ligne in csv.reader(texte.splitlines(), dialecte):
                champs.extend(ligne)
        for champ in champs:
            champ = champ.strip()
            if MOTIF_ENTIER_SEUL.fullmatch(champ):
                centimes = abs(int(re.sub(r"[ \u00a0\u202f]", "", champ))) * 100
                if centimes:
                    resultat.tous.add(centimes)
            else:
                resultat.ajouter_texte(champ)
        return resultat
    if suffixe == ".pdf":
        fitz = _importer("fitz", "pymupdf")
        try:
            with fitz.open(chemin) as doc:
                resultat.ajouter_texte("\n".join(page.get_text() for page in doc))
        except Exception as exc:
            raise ErreurOutil(f"source pdf illisible : {chemin.name} : {exc}") from exc
        return resultat
    if suffixe == ".docx":
        resultat.ajouter_texte("\n".join(t for _, t in segments_docx(chemin)))
        return resultat
    openpyxl = _importer("openpyxl", "openpyxl")
    try:
        formules = openpyxl.load_workbook(chemin, data_only=False)
    except Exception as exc:
        raise ErreurOutil(f"source xlsx illisible : {chemin.name} : {exc}") from exc
    classeur = _charger_valeurs_xlsx(chemin, soffice, None)
    for feuille in classeur.worksheets:
        brutes = formules[feuille.title]
        for ligne in feuille.iter_rows():
            for cellule in ligne:
                brut = brutes[cellule.coordinate].value
                if cellule.value is None and isinstance(brut, str) and brut.startswith("="):
                    resultat.formules_sans_valeur += 1
                format_nombre = cellule.number_format or ""
                type_ = montant_cellule(cellule.value, format_nombre)
                if type_:
                    resultat.types.add(type_)
                    resultat.tous.add(type_)
                elif isinstance(cellule.value, str):
                    resultat.ajouter_texte(cellule.value)
                else:
                    entier = montant_cellule(cellule.value, format_nombre, entiers=True)
                    if entier:
                        resultat.tous.add(entier)
    return resultat


def controler_montants(montants_livrable: set[int], options: Options, soffice: str | None,
                       rapport: Rapport) -> None:
    """Regle R11 : montants inventes ou perdus par rapport aux sources."""
    if not options.sources:
        return
    types: set[int] = set()
    tous: set[int] = set()
    for source in options.sources:
        lu = montants_source(source, soffice)
        types |= lu.types
        tous |= lu.tous
        if lu.formules_sans_valeur:
            rapport.non_fait.append(
                f"R11 : {source.name} a {lu.formules_sans_valeur} formule(s) sans valeur calculee "
                "(rendu desactive) : leurs montants ne sont pas compares"
            )
    inventes = sorted(montants_livrable - tous)
    perdus = sorted(types - montants_livrable)
    gravite = BLOQUANT if options.montants_stricts else ALERTE
    for centimes in inventes[:MAX_LISTE_MONTANTS]:
        rapport.ajouter(Constat("R11", "livrable", f"absent des sources : {_formater_centimes(centimes)}", gravite))
    if len(inventes) > MAX_LISTE_MONTANTS:
        rapport.ajouter(Constat("R11", "livrable", f"et {len(inventes) - MAX_LISTE_MONTANTS} autres montants absents des sources", gravite))
    for centimes in perdus[:MAX_LISTE_MONTANTS]:
        rapport.ajouter(Constat("R11", "sources", f"absent du livrable : {_formater_centimes(centimes)}", ALERTE))
    if len(perdus) > MAX_LISTE_MONTANTS:
        rapport.ajouter(Constat("R11", "sources", f"et {len(perdus) - MAX_LISTE_MONTANTS} autres montants absents du livrable", ALERTE))


# --- Rendu (R5 a R8, R12) ------------------------------------------------------------


def controler_rendu(pdf: Path, options: Options, rapport: Rapport, *, excel: bool,
                    natif: bool) -> list[tuple[str, str]]:
    """Controle page par page d'un PDF et ecrit les images. Retourne [(lieu, texte)]."""
    fitz = _importer("fitz", "pymupdf")
    dossier = options.rendu or Path(tempfile.mkdtemp(prefix="verif-livrable-"))
    dossier.mkdir(parents=True, exist_ok=True)
    pages: list[tuple[str, str]] = []
    with fitz.open(pdf) as doc:
        nombre = doc.page_count
        for index, page in enumerate(doc, start=1):
            lieu = f"page {index}"
            texte = page.get_text()
            lignes = [ligne for ligne in texte.splitlines() if ligne.strip()]
            a_image = bool(page.get_images(full=False))
            a_dessin = bool(page.get_drawings())
            pages.append((lieu, texte))
            if not texte.strip() and not a_image and not a_dessin:
                rapport.ajouter(Constat("R6", lieu, "page vide", BLOQUANT))
            elif nombre >= 2 and len(lignes) <= SEUIL_ORPHELINE and not a_image:
                rapport.ajouter(Constat("R7", lieu, f"{len(lignes)} ligne(s) seulement : " + " / ".join(lignes)[:80], ALERTE))
            if len(texte) > SEUIL_SURCHARGE:
                rapport.ajouter(Constat("R8", lieu, f"{len(texte)} caracteres (seuil {SEUIL_SURCHARGE})", ALERTE))
            if excel and MOTIF_DIESES.search(texte):
                rapport.ajouter(Constat("R5", lieu, "### : colonne trop etroite pour sa valeur", BLOQUANT))
            if natif:
                for police in page.get_fonts(full=False):
                    if police[1] == "n/a":
                        rapport.ajouter(Constat("R12", lieu, f"police non incorporee : {police[3]}", ALERTE))
            image = dossier / f"{pdf.stem}-p{index}.png"
            page.get_pixmap(dpi=DPI_RENDU).save(image)
            rapport.images.append(str(image))
    return pages


# --- Word ----------------------------------------------------------------------------


def segments_docx(chemin: Path) -> list[tuple[str, str]]:
    """Texte localise d'un docx : paragraphes, tableaux, en-tetes et pieds de page."""
    docx = _importer("docx", "python-docx")
    try:
        document = docx.Document(str(chemin))
    except Exception as exc:  # fichier corrompu ou pas un docx
        raise ErreurOutil(f"docx illisible : {exc}") from exc
    segments: list[tuple[str, str]] = []
    for i, paragraphe in enumerate(document.paragraphs, start=1):
        if paragraphe.text.strip():
            segments.append((f"paragraphe {i}", paragraphe.text))
    for t, tableau in enumerate(document.tables, start=1):
        for r, ligne in enumerate(tableau.rows, start=1):
            for c, cellule in enumerate(ligne.cells, start=1):
                if cellule.text.strip():
                    segments.append((f"tableau {t} L{r}C{c}", cellule.text))
    for s, section in enumerate(document.sections, start=1):
        for nom, bloc in (("en-tete", section.header), ("pied de page", section.footer)):
            texte = "\n".join(p.text for p in bloc.paragraphs if p.text.strip())
            if texte:
                segments.append((f"{nom} section {s}", texte))
    return segments


# --- Excel ---------------------------------------------------------------------------


def _charger_valeurs_xlsx(chemin: Path, soffice: str | None, dossier: Path | None) -> Any:
    """Classeur en valeurs calculees ; recalcule par LibreOffice si `soffice` est fourni."""
    openpyxl = _importer("openpyxl", "openpyxl")
    cible = chemin
    if soffice:
        cible = convertir(soffice, chemin, "xlsx", dossier or Path(tempfile.mkdtemp(prefix="verif-livrable-calc-")))
    try:
        return openpyxl.load_workbook(cible, data_only=True)
    except Exception as exc:
        raise ErreurOutil(f"xlsx illisible : {exc}") from exc


def _lettre_vers_index(lettres: str) -> int:
    index = 0
    for lettre in lettres.upper():
        index = index * 26 + (ord(lettre) - 64)
    return index


def _est_donnee(valeur: Any) -> bool:
    """Vrai pour un nombre ou une formule autre qu'une somme (une ligne a totaliser)."""
    if isinstance(valeur, bool):
        return False
    if isinstance(valeur, (int, float)):
        return True
    return isinstance(valeur, str) and valeur.startswith("=") and not MOTIF_SOMME.match(valeur)


def controler_sommes(feuille: Any, rapport: Rapport) -> None:
    """Regle R9 : =SUM(...) sur une colonne ou une ligne qui laisse des donnees hors du total."""
    for ligne in feuille.iter_rows():
        for cellule in ligne:
            if not isinstance(cellule.value, str):
                continue
            m = MOTIF_SOMME.match(cellule.value)
            if not m:
                continue
            col_a, lig_a, col_b, lig_b = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
            ia, ib = _lettre_vers_index(col_a), _lettre_vers_index(col_b)
            oublies: list[str] = []
            if ia == ib == cellule.column and cellule.row > lig_b:
                # Bloc de donnees contigu juste au-dessus du debut de la plage (un en-tete
                # texte l'arrete), puis entre la fin de la plage et la cellule du total.
                r = lig_a - 1
                while r >= 1 and _est_donnee(feuille.cell(row=r, column=ia).value):
                    oublies.append(f"{col_a.upper()}{r}")
                    r -= 1
                for r in range(lig_b + 1, cellule.row):
                    if _est_donnee(feuille.cell(row=r, column=ia).value):
                        oublies.append(f"{col_a.upper()}{r}")
            elif lig_a == lig_b == cellule.row and cellule.column > ib:
                c = ia - 1
                while c >= 1 and _est_donnee(feuille.cell(row=lig_a, column=c).value):
                    oublies.append(feuille.cell(row=lig_a, column=c).coordinate)
                    c -= 1
                for c in range(ib + 1, cellule.column):
                    voisine = feuille.cell(row=lig_a, column=c)
                    if _est_donnee(voisine.value):
                        oublies.append(voisine.coordinate)
            if oublies:
                rapport.ajouter(Constat(
                    "R9", f"{feuille.title}!{cellule.coordinate}",
                    f"{cellule.value} laisse {', '.join(oublies)} hors du total", BLOQUANT))


def controler_xlsx(chemin: Path, options: Options, soffice: str | None,
                   rapport: Rapport) -> set[int]:
    """Regles propres a Excel (R1 a R4 par cellule, R9, R10) ; retourne les montants."""
    openpyxl = _importer("openpyxl", "openpyxl")
    try:
        formules = openpyxl.load_workbook(chemin, data_only=False)
    except Exception as exc:
        raise ErreurOutil(f"xlsx illisible : {exc}") from exc
    valeurs = _charger_valeurs_xlsx(chemin, None if options.sans_rendu else soffice, None)
    montants: set[int] = set()
    sans_valeur = 0
    a_du_texte = False
    for feuille in formules.worksheets:
        calculee = valeurs[feuille.title]
        controler_sommes(feuille, rapport)
        for ligne in feuille.iter_rows():
            libelle_equilibre = False
            valeurs_formules: list[tuple[str, Any]] = []
            for cellule in ligne:
                brut = cellule.value
                if brut is None:
                    continue
                a_du_texte = True
                lieu = f"{feuille.title}!{cellule.coordinate}"
                valeur = calculee[cellule.coordinate].value
                if isinstance(brut, str) and not brut.startswith("="):
                    for constat in controler_texte(lieu, brut, options):
                        rapport.ajouter(constat)
                    montants |= montants_texte(brut)
                    if (MOTIF_LIBELLE_EQUILIBRE.search(brut)
                            and not MOTIF_LIBELLE_PAS_EQUILIBRE.search(brut)):
                        libelle_equilibre = True
                if isinstance(brut, str) and brut.startswith("="):
                    if valeur is None:
                        sans_valeur += 1
                    valeurs_formules.append((lieu, valeur))
                elif isinstance(brut, (int, float)) and not isinstance(brut, bool):
                    valeurs_formules.append((lieu, brut))  # classeur exporte en valeurs
                if isinstance(valeur, str) and MOTIF_ERREURS.search(valeur):
                    rapport.ajouter(Constat("R4", lieu, valeur, BLOQUANT))
                montant = montant_cellule(valeur, cellule.number_format or "")
                if montant:
                    montants.add(montant)
            if libelle_equilibre and valeurs_formules:
                # Seule la derniere valeur de la ligne est l'ecart : sur « Total | 500 | 500 | 0 »
                # les deux totaux ne sont pas des ecarts.
                lieu, valeur = valeurs_formules[-1]
                if (isinstance(valeur, (int, float)) and not isinstance(valeur, bool)
                        and abs(valeur) >= TOLERANCE_EQUILIBRE):
                    rapport.ajouter(Constat("R10", lieu, f"ligne d'equilibre a {valeur} au lieu de 0", BLOQUANT))
    if not a_du_texte:
        rapport.ajouter(Constat("R13", "classeur", "aucune cellule remplie", BLOQUANT))
    if sans_valeur:
        rapport.non_fait.append(
            f"R4 et R10 : {sans_valeur} formule(s) sans valeur calculee (fichier jamais recalcule, "
            "rendu desactive) : non verifiees"
        )
    return montants


# --- Orchestration -------------------------------------------------------------------


def verifier(livrable: Path, options: Options) -> Rapport:
    """Controle un livrable et retourne le rapport (code de sortie dans `rapport.code`)."""
    rapport = Rapport(livrable=str(livrable), tour=options.tour)
    if options.tour > PLAFOND_TOURS:
        rapport.code = CODE_PLAFOND
        rapport.message = (
            f"plafond de {PLAFOND_TOURS} tours de correction atteint : arreter et remettre "
            "la liste des defauts restants a une personne"
        )
        return rapport
    try:
        _verifier(livrable, options, rapport)
    except ErreurOutil as exc:
        rapport.code = CODE_OUTIL
        rapport.message = str(exc)
        return rapport
    except Exception as exc:  # bug ou fichier inattendu : aucun verdict, jamais « propre »
        rapport.code = CODE_OUTIL
        rapport.message = f"erreur inattendue : {type(exc).__name__}: {exc}"
        return rapport
    rapport.code = CODE_DEFAUTS if rapport.defauts else CODE_PROPRE
    return rapport


def _verifier(livrable: Path, options: Options, rapport: Rapport) -> None:
    suffixe = livrable.suffix.lower()
    if suffixe not in FORMATS:
        raise ErreurOutil(f"format non pris en charge : {livrable.suffix or '(sans extension)'} (pdf, docx, xlsx)")
    if not livrable.is_file():
        raise ErreurOutil(f"fichier introuvable : {livrable}")
    if livrable.stat().st_size == 0:
        raise ErreurOutil(f"fichier vide : {livrable}")

    soffice: str | None = None
    besoin_soffice = suffixe in {".docx", ".xlsx"} and not options.sans_rendu
    besoin_soffice = besoin_soffice or any(s.suffix.lower() == ".xlsx" for s in options.sources) and not options.sans_rendu
    if besoin_soffice:
        soffice = trouver_soffice()
        if soffice is None:
            raise ErreurOutil(
                "LibreOffice (soffice) introuvable : l'installer (Windows : winget install "
                "TheDocumentFoundation.LibreOffice ; Linux : apt install libreoffice-calc "
                "libreoffice-writer) ou relancer avec --sans-rendu (rendu non verifie)"
            )
    if options.sans_rendu:
        rapport.non_fait.append(
            "[skip-bypass] R5 a R8 et images de rendu : --sans-rendu demande, rendu non verifie"
        )

    montants: set[int] = set()
    if suffixe == ".pdf":
        fitz = _importer("fitz", "pymupdf")
        try:
            with fitz.open(livrable) as doc:
                pages = [(f"page {i}", p.get_text()) for i, p in enumerate(doc, start=1)]
        except Exception as exc:
            raise ErreurOutil(f"pdf illisible : {exc}") from exc
        if not options.sans_rendu:
            pages = controler_rendu(livrable, options, rapport, excel=False, natif=True)
        segments = pages
    elif suffixe == ".docx":
        segments = segments_docx(livrable)
        if not options.sans_rendu and soffice:
            pdf = convertir(soffice, livrable, "pdf", Path(tempfile.mkdtemp(prefix="verif-livrable-pdf-")))
            segments = controler_rendu(pdf, options, rapport, excel=False, natif=False)
    else:
        segments = []
        montants = controler_xlsx(livrable, options, soffice, rapport)
        if not options.sans_rendu and soffice:
            pdf = convertir(soffice, livrable, "pdf", Path(tempfile.mkdtemp(prefix="verif-livrable-pdf-")))
            deja = {(c.regle, c.extrait) for c in rapport.defauts + rapport.alertes}
            for lieu, texte in controler_rendu(pdf, options, rapport, excel=True, natif=False):
                for constat in controler_texte(lieu, texte, options):
                    # R4 est deja verifie cellule par cellule ; un constat deja vu sur une
                    # cellule n'est pas recompte sur la page.
                    if constat.regle != "R4" and (constat.regle, constat.extrait) not in deja:
                        rapport.ajouter(constat)

    if suffixe != ".xlsx":
        if not any(texte.strip() for _, texte in segments):
            rapport.ajouter(Constat("R13", "document", "aucun texte", BLOQUANT))
        for lieu, texte in segments:
            for constat in controler_texte(lieu, texte, options):
                rapport.ajouter(constat)
            montants |= montants_texte(texte)
    controler_montants(montants, options, soffice, rapport)


# --- Sortie --------------------------------------------------------------------------


def formater(rapport: Rapport) -> str:
    """Rapport texte en francais."""
    nom = Path(rapport.livrable).name
    lignes = [f"verif-livrable : {nom} (tour {rapport.tour}/{PLAFOND_TOURS})"]
    if rapport.code == CODE_OUTIL:
        lignes.append(f"ERREUR D'OUTIL : {rapport.message}")
        lignes.append("Aucun verdict : le livrable n'est PAS controle.")
        return "\n".join(lignes)
    if rapport.code == CODE_PLAFOND:
        lignes.append(f"PLAFOND ATTEINT : {rapport.message}")
        return "\n".join(lignes)
    lignes.append("VERDICT : " + ("A CORRIGER" if rapport.defauts else "PROPRE"))
    lignes.append(f"Defauts bloquants ({len(rapport.defauts)}) :")
    lignes += [f"  - {c.regle} {c.lieu} : « {c.extrait} »" for c in rapport.defauts] or ["  (aucun)"]
    lignes.append(f"Alertes a regarder ({len(rapport.alertes)}) :")
    lignes += [f"  - {c.regle} {c.lieu} : « {c.extrait} »" for c in rapport.alertes] or ["  (aucune)"]
    if rapport.non_fait:
        lignes.append("Non fait :")
        lignes += [f"  - {n}" for n in rapport.non_fait]
    if rapport.images:
        lignes.append(f"Images a relire ({len(rapport.images)}) :")
        lignes += [f"  - {i}" for i in rapport.images]
        lignes.append("RENDU NON VU : relire chaque image avant de declarer le livrable fait.")
    if rapport.defauts and rapport.tour >= PLAFOND_TOURS:
        lignes.append("Dernier tour autorise : s'il reste des defauts, les remettre a une personne.")
    return "\n".join(lignes)


def en_json(rapport: Rapport) -> str:
    """Rapport JSON pour un agent."""
    donnees = asdict(rapport)
    donnees["verdict"] = {
        CODE_PROPRE: "propre", CODE_DEFAUTS: "a corriger",
        CODE_OUTIL: "erreur d'outil", CODE_PLAFOND: "plafond atteint",
    }[rapport.code]
    return json.dumps(donnees, ensure_ascii=False, indent=2)


def main(argv: list[str] | None = None) -> int:
    """Point d'entree CLI."""
    for flux in (sys.stdout, sys.stderr):
        reconfigurer = getattr(flux, "reconfigure", None)
        if reconfigurer:  # console Windows en cp1252 : les guillemets « » et accents passent
            reconfigurer(encoding="utf-8")
    parseur = argparse.ArgumentParser(description="Controle deterministe d'un livrable PDF, Word ou Excel.")
    parseur.add_argument("livrable", type=Path)
    parseur.add_argument("--source", type=Path, action="append", default=[])
    parseur.add_argument("--montants-stricts", action="store_true")
    parseur.add_argument("--rendu", type=Path)
    parseur.add_argument("--sans-rendu", action="store_true")
    parseur.add_argument("--autoriser-tirets", action="store_true")
    parseur.add_argument("--tour", type=int, default=1)
    parseur.add_argument("--json", action="store_true")
    args = parseur.parse_args(argv)
    if args.tour < 1:
        parseur.error("--tour doit valoir 1 ou plus")
    options = Options(
        sources=args.source, montants_stricts=args.montants_stricts, rendu=args.rendu,
        sans_rendu=args.sans_rendu, autoriser_tirets=args.autoriser_tirets, tour=args.tour,
    )
    rapport = verifier(args.livrable, options)
    print(en_json(rapport) if args.json else formater(rapport))
    return rapport.code


if __name__ == "__main__":
    sys.exit(main())
