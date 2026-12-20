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
                    "Validée par Daniel, le 19/12/2026 à 10:05:00 UTC", "résolution OK : 172.20.0.10",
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
    assert arrondies.count(vert) == 1


def test_mise_en_forme_et_caracteres_inconnus():
    inc = incident_dns()
    inc["alerte"] = "Panne 🚨 <b>web</b> \x07 → œuvre"
    inc["diagnostic"] = ("CAUSE PROBABLE : **dnsmasq** est arrêté 🚨\n"
                         "PREUVES :\n- `ping target-dns` : 4/4 → joignable\n- port 53 **fermé**")
    _, texte = _lire(inc)
    assert "<b>web</b>" in texte and "→ œuvre" in texte
    assert "🚨" not in texte and "**" not in texte and "`" not in texte
    assert "ping target-dns : 4/4 → joignable" in texte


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
    assert "Réparé en partie" in texte and "le port 80 de target-web est filtré" in texte
