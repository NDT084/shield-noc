"""Rapport d'incident en PDF, fabriqué dans la console à partir de l'incident lu sur l'API.

Deux niveaux de lecture : l'incident raconté simplement (phrases.py), puis les détails techniques.
Bibliothèque fpdf2 (libre, sans service extérieur) et police DejaVu (accents, flèches).
Ce module ne dépend pas de Streamlit : il est testé seul (tests/test_rapport_pdf.py).
"""
from __future__ import annotations

import os
import re

from fpdf import FPDF
from fpdf.fonts import FontFace, TTFFont

import phrases
import shield_ui as ui

DOSSIER = os.path.dirname(os.path.abspath(__file__))
POLICES = os.environ.get("SHIELD_POLICES", "/usr/share/fonts/truetype/dejavu")

NUIT, CYAN, TEXTE, DOUX = (11, 49, 64), (12, 125, 150), (25, 32, 44), (95, 107, 124)
FOND, LIGNE = (241, 245, 249), (203, 213, 225)
COULEURS = {"green": (22, 128, 84), "orange": (180, 95, 6), "red": (190, 38, 60),
            "blue": (29, 90, 180), "violet": (110, 60, 170), "gray": (95, 107, 124)}

RUBRIQUES = [("alerte_fr", "Alerte comprise par l'agent"), ("cause", "Cause probable"), ("preuves", "Preuves"),
             ("eliminees", "Hypothèses éliminées"), ("correction", "Correction proposée")]


def _date(iso: str | None) -> str:
    """'2026-12-18T13:56:48+00:00' -> '18/12/2026 à 13:56:48 UTC'."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T", iso or "")
    return f"{m[3]}/{m[2]}/{m[1]} à {ui.heure(iso)} UTC" if m else "?"


def _arguments(appel: dict) -> str:
    """Les arguments de l'appel ; ceux d'une proposition sont détaillés dans « Corrections »."""
    args = ui.lire_json(appel.get("arguments"))
    if appel.get("outil") == "proposer_correction":
        args = {k: args[k] for k in ("action", "cible", "port") if args.get(k)}
    return ui.arguments_lisibles(args) or "-"


AVIS = {"bon": ("Bon", COULEURS["green"]), "lent": ("Lent", COULEURS["orange"]),
        "probleme": ("Problème", COULEURS["red"]), "info": ("Pour info", DOUX)}


def _retest(texte: str) -> str:
    """Une phrase pour le re-test, dont la sortie est celle d'un outil de diagnostic."""
    res = ui.lire_json(texte)
    for cle, outil in (("domaine", "dns_lookup"), ("emis", "ping"), ("ports", "scan_ports")):
        if cle in res:
            return " ".join(f"{question} {reponse}" for question, reponse, _ in phrases.verifications(
                [{"outil": outil, "succes": 1, "sortie": texte}]))
    return ui.apercu(texte, 300)


class _Document(FPDF):
    def __init__(self, numero: int):
        super().__init__(format="A4")
        self.numero = numero
        self.set_margins(18, 16)
        self.set_auto_page_break(True, margin=20)
        self.add_font("dejavu", "", os.path.join(POLICES, "DejaVuSans.ttf"))
        self.add_font("dejavu", "B", os.path.join(POLICES, "DejaVuSans-Bold.ttf"))
        self.add_font("mono", "", os.path.join(POLICES, "DejaVuSansMono.ttf"))
        dejavu, mono = self.fonts["dejavu"], self.fonts["mono"]
        assert isinstance(dejavu, TTFFont) and isinstance(mono, TTFFont)
        self._connus = set(dejavu.cmap) & set(mono.cmap)
        self.set_title(f"Rapport d'incident SHIELD n° {numero}")
        self.set_creator("SHIELD Console")
        self.set_lang("fr")

    def propre(self, texte) -> str:
        """Retire ce que la police ne sait pas dessiner (émojis, caractères de contrôle)."""
        texte = "".join(c for c in str(texte or "").replace("\t", " ")
                        if c == "\n" or ord(c) in self._connus)
        # espace insécable : pas de « » », « : » ou « ? » seul en début de ligne
        return re.sub(r" (?=[»:;?!])|(?<=«) ", "\u00a0", texte)

    def footer(self):
        self.set_y(-14)
        self.set_font("dejavu", "", 7.5)
        self.set_text_color(*DOUX)
        self.cell(0, 5, f"SHIELD · Rapport d'incident n° {self.numero}")
        self.set_x(self.l_margin)
        self.cell(0, 5, f"Page {self.page_no()} / {{nb}}", align="R")

    def titre(self, texte: str):
        if self.will_page_break(24):  # pas de titre seul en bas de page
            self.add_page()
        self.ln(5)
        self.set_font("dejavu", "B", 12.5)
        self.set_text_color(*CYAN)
        self.cell(0, 8, texte, new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*LIGNE)
        self.line(self.l_margin, self.y, self.w - self.r_margin, self.y)
        self.ln(2.5)

    def sous_titre(self, texte: str):
        if self.will_page_break(14):
            self.add_page()
        self.set_font("dejavu", "B", 9.5)
        self.set_text_color(*TEXTE)
        self.cell(0, 6, self.propre(texte), new_x="LMARGIN", new_y="NEXT")

    def texte(self, contenu: str):
        """Le peu de Markdown qu'écrit l'agent : listes, **gras** et `code`."""
        marge = self.l_margin
        self.set_text_color(*TEXTE)
        for ligne in self.propre(contenu).splitlines():
            if not ligne.strip():
                continue
            puce = re.match(r"\s*[-*•]\s+", ligne)
            if puce:
                ligne = ligne[puce.end():]
                self.set_font("dejavu", "", 9.5)
                self.set_x(marge + 1)
                self.cell(4, 5.2, "•")
                self.set_left_margin(marge + 5)
            for bout in re.split(r"(\*\*.+?\*\*|`[^`]+`)", ligne.strip()):
                if len(bout) > 4 and bout.startswith("**"):
                    self.set_font("dejavu", "B", 9.5)
                    bout = bout[2:-2].replace("`", "")
                elif len(bout) > 2 and bout.startswith("`"):
                    self.set_font("mono", "", 9)
                    bout = bout[1:-1]
                else:
                    self.set_font("dejavu", "", 9.5)
                if bout:
                    self.write(5.2, bout)
            self.set_left_margin(marge)
            self.ln(5.8)

    def fiche(self, lignes: list[tuple[str, str]]):
        """Tableau à deux colonnes : intitulé, valeur."""
        self.set_font("dejavu", "", 9)
        self.set_text_color(*TEXTE)
        self.set_draw_color(*LIGNE)
        self.set_fill_color(255, 255, 255)
        with self.table(col_widths=(27, 73), first_row_as_headings=False, line_height=5.2,
                        borders_layout="HORIZONTAL_LINES", text_align="LEFT", padding=1) as t:
            for nom, valeur in lignes:
                r = t.row()
                r.cell(nom, style=FontFace(emphasis="BOLD", color=DOUX))
                r.cell(self.propre(valeur) or "-")

    def controles(self, lignes: list[tuple[str, str, str]]):
        """Tableau des tests : question, réponse, avis en couleur et en toutes lettres."""
        self.set_font("dejavu", "", 9)
        self.set_text_color(*TEXTE)
        self.set_draw_color(*LIGNE)
        self.set_fill_color(255, 255, 255)
        entete = FontFace(emphasis="BOLD", color=TEXTE, fill_color=FOND)
        with self.table(col_widths=(39, 46, 15), headings_style=entete, line_height=5.2,
                        borders_layout="HORIZONTAL_LINES", text_align="LEFT", padding=1) as t:
            t.row(["Question", "Réponse", "Avis"])
            for question, reponse, avis in lignes:
                mot, couleur = AVIS[avis]
                r = t.row()
                r.cell(self.propre(question))
                r.cell(self.propre(reponse))
                r.cell(mot, style=FontFace(emphasis="BOLD", color=couleur))


def rapport_pdf(inc: dict) -> bytes:
    """Le PDF complet d'un incident (format de GET /incidents/{id})."""
    pdf = _Document(inc["id"])
    pdf.add_page()

    # Bandeau : logo, titre et statut
    pdf.set_fill_color(*NUIT)
    pdf.rect(0, 0, pdf.w, 34, style="F")
    pdf.image(os.path.join(DOSSIER, "logo.svg"), x=18, y=7, h=20)
    pdf.set_text_color(255, 255, 255)
    pdf.set_xy(41, 8)
    pdf.set_font("dejavu", "B", 16)
    pdf.cell(0, 9, f"Rapport d'incident n° {inc['id']}")
    pdf.set_xy(41, 18)
    pdf.set_font("dejavu", "", 9)
    pdf.cell(0, 6, "SHIELD · Agent IA de diagnostic réseau")
    statut, couleur = ui.libelle_incident(inc.get("statut"))
    pdf.set_font("dejavu", "B", 9)
    largeur = pdf.get_string_width(statut) + 8
    pdf.set_fill_color(*COULEURS.get(couleur, DOUX))
    pdf.set_xy(pdf.w - 18 - largeur, 13)
    pdf.cell(largeur, 8, statut, fill=True, align="C")
    pdf.set_xy(18, 40)

    pdf.fiche([("Reçu le", _date(inc.get("cree_le")))]
              + ([("Durée de l'enquête", f"{max(1, round(inc['duree_s']))} secondes")]
                 if inc.get("duree_s") is not None else []))

    # Première partie : pour tout le monde
    pdf.titre("En bref")
    pdf.fiche(phrases.en_bref(inc))

    pdf.titre("Ce que SHIELD a vérifié")
    controles = phrases.verifications(inc.get("appels_outils") or [])
    if controles:
        pdf.controles(controles)
    else:
        pdf.texte("Aucun test réalisé.")

    pdf.titre("Les mots à connaître")
    pdf.fiche(phrases.LEXIQUE)

    # Deuxième partie : pour le technicien
    pdf.add_page()
    pdf.titre("Détails techniques (pour le technicien)")
    modele = inc.get("modele") or "?"
    moteur = inc.get("mode_llm") or "?"
    pdf.fiche([
        ("Enquête", f"{ui._nombre(inc.get('duree_s'))} s, {inc.get('nb_appels') or 0} appel(s) d'outils"),
        ("Moteur", moteur if moteur == modele else f"{moteur} ({modele})"),
    ])

    pdf.titre("Diagnostic de l'IA")
    rubriques = ui.analyser_diagnostic(inc.get("diagnostic"))
    if not rubriques:
        erreur = next((e["contenu"] for e in reversed(inc.get("etapes") or [])
                       if e.get("type") == "erreur"), None)
        pdf.texte(f"L'enquête s'est arrêtée sans conclusion : {erreur}" if erreur
                  else "Pas de conclusion.")
    for cle, nom in RUBRIQUES:
        if rubriques.get(cle):
            pdf.sous_titre(nom)
            pdf.texte(phrases.sans_fleches(rubriques[cle]))
            pdf.ln(1.5)

    pdf.titre("Corrections et décision humaine")
    corrections = inc.get("corrections") or []
    if not corrections:
        pdf.texte("Aucune correction proposée.")
    for c in corrections:
        port = f", port {c['port']}" if c.get("port") else ""
        pdf.sous_titre(f"{ui.libelle_action(c['action'])} sur {c['cible']}{port}")
        lignes = [("Statut", ui.libelle_correction(c.get("statut"))[0]),
                  ("Justification", phrases.sans_fleches(c.get("justification") or "").replace("`", ""))]
        if c.get("decide_par"):
            verbe = "Refusée" if c.get("statut") == "refusee" else "Validée"
            motif = f" Motif : {c['motif']}" if c.get("motif") else ""
            lignes.append(("Décision", f"{verbe} par {c['decide_par']}, le {_date(c.get('decide_le'))}.{motif}"))
        if c.get("resultat_retest"):
            lignes.append(("Re-test", _retest(c["resultat_retest"])))
        pdf.fiche(lignes)
        pdf.ln(3)

    if inc.get("statut") == "partiel":
        pdf.texte(ui.texte_restes(inc))
        pdf.ln(3)

    pdf.titre("Enquête : les outils appelés")
    appels = inc.get("appels_outils") or []
    if not appels:
        pdf.texte("Aucun outil appelé.")
    else:
        pdf.set_font("dejavu", "", 8)
        pdf.set_text_color(*TEXTE)
        pdf.set_draw_color(*LIGNE)
        pdf.set_fill_color(255, 255, 255)
        entete = FontFace(emphasis="BOLD", color=TEXTE, fill_color=FOND)
        with pdf.table(col_widths=(14, 23, 31, 32), headings_style=entete, line_height=4.6,
                       borders_layout="HORIZONTAL_LINES", text_align="LEFT", padding=1) as t:
            t.row(["Heure UTC", "Outil", "Arguments", "Résultat"])
            for a in appels:
                t.row([pdf.propre(v) for v in (ui.heure(a.get("horodatage")), a.get("outil"),
                                               _arguments(a), ui.resume_appel(a))])
    return bytes(pdf.output())
