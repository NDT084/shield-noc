"""Le rapport PDF : fabriqué sans réseau, puis relu avec pypdf."""
import io
import json
import re

import pytest
from pypdf import PdfReader

from rapport_pdf import COULEURS, rapport_pdf
from tests.conftest import incident_dns


def _lire(inc):
    donnees = rapport_pdf(inc)
    assert donnees.startswith(b"%PDF-")
    lecteur = PdfReader(io.BytesIO(donnees))
    return lecteur, " ".join(" ".join(p.extract_text() for p in lecteur.pages).split())


def test_contenu_complet():
    inc = incident_dns("resolu", "resolue")
    inc["corrections"][0].update(
        decide_par="Daniel", decide_le="2026-12-19T10:05:00+00:00",
        resultat_retest=json.dumps({"domaine": "web.lab.local", "verdict": "ok",
                                    "reponses": [{"nom": "web.lab.local.", "type": "A",
                                                  "valeur": "172.20.0.10"}]}))
    lecteur, texte = _lire(inc)
    assert lecteur.metadata.title == "Rapport d'incident SHIELD n° 7"
    for attendu in ("Rapport d'incident n° 7", "Résolu", "19/12/2026 à 10:04:12 UTC",
                    "Les utilisateurs n'arrivent plus à ouvrir web.lab.local",
                    "le service dnsmasq ne répond plus sur target-dns", "Hypothèses éliminées",
                    "Redémarrer le service DNS (dnsmasq) sur target-dns",
                    "Validée par Daniel, le 19/12/2026 à 10:05:00 UTC", "Il mène à l'adresse 172.20.0.10.",
                    "a donné son accord, et la réparation a été faite", "Les mots à connaître",
                    "dns_lookup", "Page 1 / "):
        assert attendu in texte, attendu


def test_refus_avec_motif():
    inc = incident_dns("diagnostique", "refusee")
    inc["corrections"][0].update(decide_par="Daniel", decide_le="2026-12-19T10:05:00+00:00",
                                 motif="maintenance prévue")
    _, texte = _lire(inc)
    assert "Refusée par Daniel" in texte and "maintenance prévue" in texte


@pytest.mark.parametrize("statut", ["en_cours", "echec"])
def test_incident_sans_conclusion(statut):
    inc = incident_dns(statut)
    inc.update(diagnostic=None, duree_s=None, nb_appels=None, modele=None,
               appels_outils=[], corrections=[])
    _, texte = _lire(inc)
    assert "Pas de conclusion" in texte
    assert "Aucune correction proposée" in texte and "Aucun outil appelé" in texte


def test_echec_explique():
    inc = incident_dns("echec")
    inc.update(diagnostic=None, corrections=[])
    inc["etapes"].append({"horodatage": "2026-12-19T10:04:16+00:00", "type": "erreur",
                          "contenu": "Limite gratuite de Groq atteinte."})
    _, texte = _lire(inc)
    assert "arrêtée sans conclusion : Limite gratuite de Groq atteinte." in texte


def test_alerte_en_wolof_et_sa_traduction():
    inc = incident_dns()
    inc["alerte"] = "Sit bi ubbikuwul, dafa yéex, jërëjëf teknisiyeŋ bi"
    inc["diagnostic"] = "ALERTE EN FRANÇAIS : le site ne s'ouvre pas\n" + inc["diagnostic"]
    _, texte = _lire(inc)
    assert inc["alerte"] in texte
    assert "Alerte comprise par l'agent le site ne s'ouvre pas" in texte
    assert "le service dnsmasq ne répond plus" in texte


def test_tableaux_sur_fond_blanc():
    """La couleur du statut ne doit pas déborder dans les tableaux."""
    inc = incident_dns("resolu", "resolue")
    lecteur, _ = _lire(inc)
    dessin = b"".join(p.get_contents().get_data() for p in lecteur.pages).decode("latin-1")
    vert = " ".join(f"{v / 255:.2f}" for v in COULEURS["green"])
    couleurs = re.findall(r"([\d.]+ [\d.]+ [\d.]+) rg", dessin)
    arrondies = [" ".join(f"{float(v):.2f}" for v in c.split()) for c in couleurs]
    assert arrondies.count(vert) == 2   # le statut en haut, puis le mot « Bon » du seul test réussi


def test_mise_en_forme_et_caracteres_inconnus():
    inc = incident_dns()
    inc["alerte"] = "Panne 🚨 <b>web</b> \x07 → œuvre"
    inc["diagnostic"] = ("CAUSE PROBABLE : **dnsmasq** est arrêté 🚨\n"
                         "PREUVES :\n- `ping target-dns` : 4/4 → joignable\n- port 53 **fermé**")
    _, texte = _lire(inc)
    assert "<b>web</b>" in texte and "→ œuvre" in texte
    assert "🚨" not in texte and "**" not in texte and "`" not in texte
    assert "ping target-dns : 4/4 : joignable" in texte   # plus de flèche dans le diagnostic


def test_long_rapport_sur_plusieurs_pages():
    inc = incident_dns()
    inc["diagnostic"] += "\n" + "une preuve assez longue " * 400 + "x" * 600
    inc["appels_outils"] *= 25
    lecteur, texte = _lire(inc)
    assert len(lecteur.pages) > 2
    assert f"Page {len(lecteur.pages)} / {len(lecteur.pages)}" in texte


def test_panne_restante_dans_le_pdf():
    inc = incident_dns("partiel", "resolue")
    inc["pannes_restantes"] = ["le port 80 de target-web est filtré"]
    _, texte = _lire(inc)
    assert "Réparé en partie" in texte and "l'entrée du site (port 80) est bloquée" in texte


def test_premiere_page_sans_jargon():
    """Tout le monde doit comprendre la première page : ni flèche, ni nom d'outil ou de conteneur."""
    inc = incident_dns("resolu", "resolue")
    inc["diagnostic"] = ("CAUSE PROBABLE : dnsmasq arrêté\n"
                         "PREUVES : ping target-dns → perte 0 % ; dns_lookup → échec")
    inc["corrections"][0]["decide_par"] = "Daniel"
    lecteur, texte = _lire(inc)
    page = " ".join(lecteur.pages[0].extract_text().split())
    for jargon in ("→", "ping", "dns_lookup", "scan_ports", "target-", "dnsmasq", "conteneur"):
        assert jargon not in page, jargon
    for attendu in ("Le service DNS était arrêté", "Daniel a donné son accord", "Panne réparée",
                    "4 messages envoyés, 4 réponses reçues", "moins d'une milliseconde", "Problème"):
        assert attendu in page, attendu
    assert "→" not in texte
