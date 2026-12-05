"""Tests de verif-livrable : un defaut plante par regle, verifie attrape ; un document propre
verifie a zero defaut (canari dans les deux sens).

@spec verif-livrable.spec.md v1.0

Les fichiers sont fabriques a la volee (aucun binaire versionne). Les tests de rendu Word et
Excel exigent LibreOffice : sans lui ils sont sautes [skip-attendu], sauf si
VERIF_LIVRABLE_EXIGER_SOFFICE=1 (CI) ou ils ECHOUENT, pour qu'un saut ne passe jamais pour
un succes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

ICI = Path(__file__).resolve().parent
SCRIPT = ICI.parent / "verif_livrable.py"
sys.path.insert(0, str(ICI.parent))

import verif_livrable as vl  # noqa: E402

fitz = pytest.importorskip("fitz")
openpyxl = pytest.importorskip("openpyxl")
docx = pytest.importorskip("docx")


# --- Fabriques -----------------------------------------------------------------------


def fabriquer_pdf(chemin: Path, pages: list[str], taille: float = 11) -> Path:
    """PDF A4, une chaine par page (chaine vide = page blanche)."""
    doc = fitz.open()
    for texte in pages:
        page = doc.new_page(width=595, height=842)
        y = 60.0
        for ligne in texte.splitlines():
            page.insert_text((50, y), ligne, fontsize=taille)
            y += taille * 1.25
    doc.save(chemin)
    doc.close()
    return chemin


def fabriquer_docx(chemin: Path, paragraphes: Sequence[str]) -> Path:
    document = docx.Document()
    for texte in paragraphes:
        document.add_paragraph(texte)
    document.save(chemin)
    return chemin


def fabriquer_xlsx(chemin: Path, cellules: dict[str, object], largeurs: dict[str, float] | None = None) -> Path:
    classeur = openpyxl.Workbook()
    feuille = classeur.active
    feuille.title = "Feuil1"
    for coordonnee, valeur in cellules.items():
        feuille[coordonnee] = valeur
    for colonne, largeur in (largeurs or {}).items():
        feuille.column_dimensions[colonne].width = largeur
    classeur.save(chemin)
    return chemin


def regles(constats: list[vl.Constat]) -> set[str]:
    return {c.regle for c in constats}


@pytest.fixture
def soffice() -> str:
    chemin = vl.trouver_soffice()
    if chemin is None:
        if os.environ.get("VERIF_LIVRABLE_EXIGER_SOFFICE") == "1":
            pytest.fail("LibreOffice exige (VERIF_LIVRABLE_EXIGER_SOFFICE=1) mais introuvable")
        pytest.skip("[skip-attendu] LibreOffice absent : tests de rendu Word/Excel non joues")
    return chemin


@pytest.fixture
def options(tmp_path: Path) -> vl.Options:
    return vl.Options(rendu=tmp_path / "rendu")


TEXTE_PROPRE = "Devis n 12 du 05/12/2026\nPrestation de conseil : 1 234,56 EUR\nTotal : 1 234,56 EUR\nMerci de votre confiance."


# --- EC1 : document propre ------------------------------------------------------------


def test_ec1_pdf_propre_zero_defaut_et_images(tmp_path: Path, options: vl.Options) -> None:
    pdf = fabriquer_pdf(tmp_path / "propre.pdf", [TEXTE_PROPRE])
    rapport = vl.verifier(pdf, options)
    assert rapport.code == vl.CODE_PROPRE, vl.formater(rapport)
    assert rapport.defauts == []
    assert len(rapport.images) == 1 and Path(rapport.images[0]).is_file()
    assert "RENDU NON VU" in vl.formater(rapport)


def test_ec1_docx_propre_rendu(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    fichier = fabriquer_docx(tmp_path / "propre.docx", TEXTE_PROPRE.splitlines())
    rapport = vl.verifier(fichier, options)
    assert rapport.code == vl.CODE_PROPRE, vl.formater(rapport)
    assert rapport.images


def test_ec1_xlsx_propre_rendu(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    fichier = fabriquer_xlsx(tmp_path / "propre.xlsx", {
        "A1": "Libelle", "B1": "Montant", "A2": "Loyer", "B2": 100, "A3": "Charges", "B3": 50,
        "A4": "Total", "B4": "=SUM(B2:B3)", "A5": "Ecart", "B5": "=B4-150",
    })
    rapport = vl.verifier(fichier, options)
    assert rapport.code == vl.CODE_PROPRE, vl.formater(rapport)


# --- R1 a R4 : regles de texte ---------------------------------------------------------


@pytest.mark.parametrize("texte", [
    "Objet : [A COMPLETER]", "Montant : [à compléter]", "Ref XXX", "TODO relire", "Delai TBD",
    "Bonjour {{prenom}}", "Date <% tp.date %>", "Lorem ipsum dolor", "Total ???",
    "Signature : [Nom du gerant]", "Fait le [JJ/MM/AAAA]",
])
def test_r1_reperes_oublies(texte: str) -> None:
    assert "R1" in regles(vl.controler_texte("t", texte, vl.Options()))


@pytest.mark.parametrize("texte", [
    "Voir **important** ici", "## Titre", "Lancer `make`", "voir [la page](https://exemple.fr)",
    "- [ ] tache", "| a | b |",
])
def test_r2_residus_markdown(texte: str) -> None:
    assert "R2" in regles(vl.controler_texte("t", texte, vl.Options()))


@pytest.mark.parametrize("texte", [
    "Calcul : 5 * 3 = 15", "Note * : hors taxes", "Tarif #1 du catalogue", "Page 2 | 3",
])
def test_ec6_pas_de_faux_positif_markdown(texte: str) -> None:
    assert "R2" not in regles(vl.controler_texte("t", texte, vl.Options()))


def test_r3_tirets_et_levee() -> None:
    texte = "Conseil — audit – paie"
    assert "R3" in regles(vl.controler_texte("t", texte, vl.Options()))
    assert "R3" not in regles(vl.controler_texte("t", texte, vl.Options(autoriser_tirets=True)))


@pytest.mark.parametrize("texte", [
    "#REF!", "#DIV/0!", "#DIV/0 !", "#N/A", "#NAME?", "#VALEUR!", "Err:502",
    "#NOMBRE!", "#NUL!", "#CALC!", "#SPILL!", "#PROPAGATION!",
])
def test_r4_erreurs_de_calcul(texte: str) -> None:
    assert "R4" in regles(vl.controler_texte("t", texte, vl.Options()))


def test_r1_r2_dans_un_pdf(tmp_path: Path, options: vl.Options) -> None:
    pdf = fabriquer_pdf(tmp_path / "d.pdf", [TEXTE_PROPRE, "Annexe\n[A COMPLETER]\n**gras oublie**"])
    rapport = vl.verifier(pdf, options)
    assert rapport.code == vl.CODE_DEFAUTS
    lieux = {(c.regle, c.lieu) for c in rapport.defauts}
    assert ("R1", "page 2") in lieux and ("R2", "page 2") in lieux


def test_r3_dans_un_docx_sans_rendu(tmp_path: Path) -> None:
    fichier = fabriquer_docx(tmp_path / "d.docx", ["Bilan — 2026", "Texte normal"])
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert rapport.code == vl.CODE_DEFAUTS
    assert [c.lieu for c in rapport.defauts if c.regle == "R3"] == ["paragraphe 1"]


def test_r1_docx_rendu_localise_par_page(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    fichier = fabriquer_docx(tmp_path / "d.docx", ["Lettre", "Objet : [A COMPLETER]"])
    rapport = vl.verifier(fichier, options)
    assert ("R1", "page 1") in {(c.regle, c.lieu) for c in rapport.defauts}
    assert rapport.images


def test_r4_xlsx_valeur_erreur_sans_rendu(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "e.xlsx", {"A1": "Taux", "B1": "#DIV/0!"})
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert "R4" in regles(rapport.defauts)


def test_r4_xlsx_formule_recalculee(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    fichier = fabriquer_xlsx(tmp_path / "e.xlsx", {"A1": "Taux", "B1": 10, "B2": "=B1/0"})
    rapport = vl.verifier(fichier, options)
    assert ("R4", "Feuil1!B2") in {(c.regle, c.lieu) for c in rapport.defauts}, vl.formater(rapport)


# --- R5 a R8 : rendu ----------------------------------------------------------------


def test_r5_colonne_trop_etroite(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    # Format a 2 decimales fixe : LibreOffice ne peut pas reduire l'affichage (sous Linux,
    # le format Standard passe en notation scientifique et n'affiche pas ###).
    fichier = fabriquer_xlsx(tmp_path / "c.xlsx", {"A1": "Montant", "B1": 98765432.12}, {"B": 5})
    openpyxl_classeur = openpyxl.load_workbook(fichier)
    openpyxl_classeur.active["B1"].number_format = "#,##0.00"
    openpyxl_classeur.save(fichier)
    rapport = vl.verifier(fichier, options)
    assert "R5" in regles(rapport.defauts), vl.formater(rapport)


def test_r6_page_vide(tmp_path: Path, options: vl.Options) -> None:
    pdf = fabriquer_pdf(tmp_path / "v.pdf", [TEXTE_PROPRE, ""])
    rapport = vl.verifier(pdf, options)
    assert ("R6", "page 2") in {(c.regle, c.lieu) for c in rapport.defauts}


def test_r7_page_orpheline(tmp_path: Path, options: vl.Options) -> None:
    pdf = fabriquer_pdf(tmp_path / "o.pdf", [TEXTE_PROPRE, "Fin du document"])
    rapport = vl.verifier(pdf, options)
    assert ("R7", "page 2") in {(c.regle, c.lieu) for c in rapport.alertes}
    assert rapport.code == vl.CODE_PROPRE  # alerte seulement


def test_r8_page_surchargee(tmp_path: Path, options: vl.Options) -> None:
    ligne = "Ligne de detail du releve de compte numero quarante deux, montant reporte."
    pdf = fabriquer_pdf(tmp_path / "s.pdf", ["\n".join([ligne] * 120)], taille=5)
    rapport = vl.verifier(pdf, options)
    assert "R8" in regles(rapport.alertes)


def test_ec4_sans_rendu_trace_le_bypass(tmp_path: Path) -> None:
    fichier = fabriquer_docx(tmp_path / "d.docx", ["Texte propre"])
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert rapport.code == vl.CODE_PROPRE
    assert any("[skip-bypass]" in n for n in rapport.non_fait)
    assert rapport.images == []


# --- R9, R10 : Excel ------------------------------------------------------------------


def test_r9_somme_incomplete_colonne(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "s.xlsx", {
        "A2": "a", "B2": 100, "A3": "b", "B3": 200, "A4": "c", "B4": 300, "A5": "d", "B5": 400,
        "A6": "Total", "B6": "=SUM(B2:B4)",
    })
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    r9 = [c for c in rapport.defauts if c.regle == "R9"]
    assert r9 and r9[0].lieu == "Feuil1!B6" and "B5" in r9[0].extrait


def test_r9_somme_incomplete_ligne_et_somme_complete(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "s.xlsx", {
        "A1": 1, "B1": 2, "C1": 3, "D1": "=SUM(A1:B1)",
        "A3": 5, "B3": 6, "C3": "=SUM(A3:B3)",
    })
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert [c.lieu for c in rapport.defauts if c.regle == "R9"] == ["Feuil1!D1"]


def test_r10_ligne_equilibre_non_nulle(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    fichier = fabriquer_xlsx(tmp_path / "q.xlsx", {
        "A1": "Debit", "B1": 600, "A2": "Credit", "B2": 599, "A3": "Ecart", "B3": "=B1-B2",
    })
    rapport = vl.verifier(fichier, options)
    assert ("R10", "Feuil1!B3") in {(c.regle, c.lieu) for c in rapport.defauts}, vl.formater(rapport)


def test_ec5_formules_sans_valeur_sans_rendu(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "q.xlsx", {"A1": "Ecart", "B1": "=2-1"})
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert any("sans valeur calculee" in n for n in rapport.non_fait)
    assert "R10" not in regles(rapport.defauts)


# --- R11 : montants -------------------------------------------------------------------


def test_r11_montants_inventes_et_perdus(tmp_path: Path, options: vl.Options) -> None:
    source = tmp_path / "source.csv"
    source.write_text("libelle;montant\nLoyer;1234.5\nCharges;80,00\nAssurance;45,00\n", encoding="utf-8")
    pdf = fabriquer_pdf(tmp_path / "l.pdf", ["Loyer 1 234,50 EUR\nCharges 80,00 EUR\nDivers 99,99 EUR"])
    options.sources = [source]
    rapport = vl.verifier(pdf, options)
    alertes = {c.extrait for c in rapport.alertes if c.regle == "R11"}
    assert "absent des sources : 99,99" in alertes
    assert "absent du livrable : 45,00" in alertes
    assert not any("1 234,50" in a for a in alertes)  # EC8 : 1234.5 = 1 234,50 EUR
    assert rapport.code == vl.CODE_PROPRE

    options.montants_stricts = True
    strict = vl.verifier(pdf, options)
    assert strict.code == vl.CODE_DEFAUTS
    assert "absent des sources : 99,99" in {c.extrait for c in strict.defauts}


def test_r11_pourcentages_et_dates_ignores() -> None:
    assert vl.montants_texte("TVA 20,00 % le 05/12/2026, page 3") == set()
    assert vl.montants_texte("Solde : -1 500,00 € et 12 EUR") == {150000, 1200}


# --- R12, R13 -------------------------------------------------------------------------


def test_r12_police_non_incorporee(tmp_path: Path, options: vl.Options) -> None:
    pdf = fabriquer_pdf(tmp_path / "p.pdf", [TEXTE_PROPRE])
    rapport = vl.verifier(pdf, options)
    assert "R12" in regles(rapport.alertes)


def test_r13_fichier_vide_code_outil(tmp_path: Path) -> None:
    vide = tmp_path / "vide.pdf"
    vide.write_bytes(b"")
    assert vl.verifier(vide, vl.Options()).code == vl.CODE_OUTIL


def test_r13_pdf_sans_texte(tmp_path: Path, options: vl.Options) -> None:
    pdf = fabriquer_pdf(tmp_path / "blanc.pdf", [""])
    rapport = vl.verifier(pdf, options)
    assert {"R13", "R6"} <= regles(rapport.defauts)


def test_r13_fichier_corrompu_code_outil(tmp_path: Path) -> None:
    faux = tmp_path / "faux.docx"
    faux.write_text("pas un docx", encoding="utf-8")
    assert vl.verifier(faux, vl.Options(sans_rendu=True)).code == vl.CODE_OUTIL


# --- EC2, EC3, EC7 et CLI -----------------------------------------------------------


def test_ec2_format_non_pris_en_charge(tmp_path: Path) -> None:
    fichier = tmp_path / "diapo.pptx"
    fichier.write_bytes(b"x")
    rapport = vl.verifier(fichier, vl.Options())
    assert rapport.code == vl.CODE_OUTIL and "non pris en charge" in rapport.message


def test_ec3_libreoffice_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vl, "trouver_soffice", lambda: None)
    fichier = fabriquer_docx(tmp_path / "d.docx", ["Texte"])
    rapport = vl.verifier(fichier, vl.Options())
    assert rapport.code == vl.CODE_OUTIL and "LibreOffice" in rapport.message
    assert "PAS controle" in vl.formater(rapport)


def test_ec7_plafond_de_tours(tmp_path: Path) -> None:
    pdf = fabriquer_pdf(tmp_path / "d.pdf", ["[A COMPLETER]"])
    assert vl.verifier(pdf, vl.Options(tour=4)).code == vl.CODE_PLAFOND


def test_cli_json_et_code_de_sortie(tmp_path: Path) -> None:
    pdf = fabriquer_pdf(tmp_path / "d.pdf", ["Objet : [A COMPLETER]"])
    resultat = subprocess.run(
        [sys.executable, str(SCRIPT), str(pdf), "--json", "--tour", "2", "--rendu", str(tmp_path / "r")],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert resultat.returncode == vl.CODE_DEFAUTS, resultat.stderr
    donnees = json.loads(resultat.stdout)
    assert donnees["verdict"] == "a corriger" and donnees["tour"] == 2
    assert donnees["defauts"][0]["regle"] == "R1"


# --- Corrections de la relecture Codex (PR #27) ------------------------------------


def test_r9_donnee_avant_le_debut_de_la_plage(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "s.xlsx", {
        "B1": "Montant", "B2": 10, "B3": 20, "B4": 30, "B5": 40, "B6": "=SUM(B3:B5)",
    })
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    r9 = [c for c in rapport.defauts if c.regle == "R9"]
    assert r9 and "B2" in r9[0].extrait and "B1" not in r9[0].extrait


def test_r10_constante_sur_ligne_equilibre(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "q.xlsx", {"A1": "Ecart", "B1": 123})
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert ("R10", "Feuil1!B1") in {(c.regle, c.lieu) for c in rapport.defauts}


def test_r11_pourcentage_excel_pas_un_montant() -> None:
    assert vl.montant_cellule(0.2, "0.00%") is None
    assert vl.montant_cellule(12.5, "#,##0.00") == 1250


def test_r11_source_csv_une_colonne(tmp_path: Path) -> None:
    source = tmp_path / "s.csv"
    source.write_text("Montant\n1234.50\n", encoding="utf-8")
    assert vl.montants_source(source, None).types == {123450}


def test_r1_texte_de_formule_excel_rendu(tmp_path: Path, options: vl.Options, soffice: str) -> None:
    fichier = fabriquer_xlsx(tmp_path / "f.xlsx", {"A1": "Statut", "B1": '="TO"&"DO"'})
    rapport = vl.verifier(fichier, options)
    assert any(c.regle == "R1" and c.lieu.startswith("page") for c in rapport.defauts), vl.formater(rapport)


def test_r5_motif_dieses() -> None:
    assert vl.MOTIF_DIESES.search("Montant ##")
    assert vl.MOTIF_DIESES.search("Montant\n###\n")
    assert not vl.MOTIF_DIESES.search("Tarif #1 du catalogue")


# --- Corrections de la relecture adverse du verificateur -----------------------------


def test_p1_source_pdf_corrompue_code_outil(tmp_path: Path) -> None:
    source = tmp_path / "s.pdf"
    source.write_bytes(b"%PDF-1.4 tronque")
    livrable = fabriquer_pdf(tmp_path / "l.pdf", [TEXTE_PROPRE])
    rapport = vl.verifier(livrable, vl.Options(sans_rendu=True, sources=[source]))
    assert rapport.code == vl.CODE_OUTIL, vl.formater(rapport)


def test_p1_exception_imprevue_code_outil(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    livrable = fabriquer_pdf(tmp_path / "l.pdf", [TEXTE_PROPRE])

    def boum(*_: object, **__: object) -> None:
        raise KeyError("inattendu")

    monkeypatch.setattr(vl, "controler_montants", boum)
    rapport = vl.verifier(livrable, vl.Options(sans_rendu=True))
    assert rapport.code == vl.CODE_OUTIL and "KeyError" in rapport.message


def test_r10_totaux_puis_ecart_nul(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "q.xlsx", {
        "A1": "Debit", "B1": 500, "A2": "Credit", "C2": 500,
        "A5": "Ecart", "B5": 500, "C5": 500, "D5": 0,
    })
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert "R10" not in regles(rapport.defauts), vl.formater(rapport)


def test_r10_ecart_de_conversion_pas_un_equilibre(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "q.xlsx", {"A1": "Ecarts de conversion actif", "B1": 1250.4})
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert "R10" not in regles(rapport.defauts)


def test_r11_numero_de_section_pas_un_montant() -> None:
    assert vl.montants_texte("3.2 Objet du contrat") == set()
    assert vl.montants_texte("Total 1234.50 EUR") == {123450}
    assert vl.montants_texte("3.2 Objet", point_decimal=True) == {320}


def test_r11_entier_source_pas_invente_ni_perdu(tmp_path: Path) -> None:
    source = tmp_path / "s.csv"
    source.write_text("libelle;montant\nLoyer;1200\nAnnee;2026\n", encoding="utf-8")
    livrable = fabriquer_pdf(tmp_path / "l.pdf", ["Loyer 1 200,00 EUR"])
    rapport = vl.verifier(livrable, vl.Options(sans_rendu=True, sources=[source]))
    assert not [c for c in rapport.alertes if c.regle == "R11"], vl.formater(rapport)


def test_r11_source_xlsx_formules_sans_valeur(tmp_path: Path) -> None:
    source = fabriquer_xlsx(tmp_path / "s.xlsx", {"A1": "Total", "B1": "=2+3"})
    livrable = fabriquer_pdf(tmp_path / "l.pdf", [TEXTE_PROPRE])
    rapport = vl.verifier(livrable, vl.Options(sans_rendu=True, sources=[source]))
    assert any("s.xlsx" in n and "sans valeur calculee" in n for n in rapport.non_fait)


def test_r1_r2_r3_dans_des_cellules_xlsx(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "t.xlsx", {
        "A1": "[A COMPLETER]", "A2": "**gras**", "A3": "Bilan \u2014 2026",
    })
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert {"R1", "R2", "R3"} <= set(regles(rapport.defauts)), vl.formater(rapport)


def test_r13_classeur_vide(tmp_path: Path) -> None:
    fichier = fabriquer_xlsx(tmp_path / "v.xlsx", {})
    rapport = vl.verifier(fichier, vl.Options(sans_rendu=True))
    assert "R13" in regles(rapport.defauts)
    assert rapport.code == vl.CODE_DEFAUTS
