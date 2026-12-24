"""Le vocabulaire simple du rapport : une question, une réponse, un avis."""
import json

import pytest

import phrases
from tests.conftest import incident_dns


def _verif(outil, **sortie):
    return phrases.verifications([{"outil": outil, "succes": 1, "sortie": json.dumps(sortie)}])[0]


@pytest.mark.parametrize("outil, sortie, extrait, avis", [
    ("ping", {"cible": "target-web", "verdict": "injoignable", "emis": 4, "recus": 0}, "aucune réponse", "probleme"),
    ("ping", {"cible": "target-web", "verdict": "degrade", "emis": 4, "recus": 3, "perte_pct": 25.0,
              "rtt_moyen_ms": 301.2}, "C'est lent : 301 ms en moyenne. 25 % des messages se perdent", "lent"),
    ("dns_lookup", {"domaine": "web.lab.local", "verdict": "echec", "erreur": "délai dépassé"},
     "aucune réponse", "probleme"),
    ("dns_lookup", {"domaine": "web.lab.local", "verdict": "ok", "statut": "NOERROR",
                    "reponses": [{"valeur": "172.20.0.250"}]}, "mauvaise adresse", "probleme"),
    ("scan_ports", {"cible": "target-web", "ports": [{"port": 80, "etat": "filtre"}]}, "pare-feu", "probleme"),
    ("scan_ports", {"cible": "target-web", "ports": [{"port": 443, "etat": "ferme"}]}, "Non", "info"),
    ("lire_logs", {"source": "dnsmasq", "lignes": ["a", "b"]}, "2 lignes relues", "info"),
    ("traceroute", {"cible": "target-web", "destination_atteinte": True}, "Oui", "bon"),
])
def test_verifications(outil, sortie, extrait, avis):
    question, reponse, avis_lu = _verif(outil, **sortie)
    assert extrait in reponse and avis_lu == avis
    assert "à le " not in question and "de le " not in question


def test_test_rate_ou_illisible():
    ligne = phrases.verifications([{"outil": "lire_logs", "succes": 0, "sortie": '{"erreur": "x"}'}])[0]
    assert ligne[2] == "info" and "pas donné de résultat" in ligne[1]


def test_sans_fleches():
    assert phrases.sans_fleches("ping web → perte 0 % -> bon") == "ping web : perte 0 % : bon"


@pytest.mark.parametrize("statut, correction, extrait", [
    ("attente_validation", "en_attente", "attend la décision"),
    ("diagnostique", "refusee", "Rien n'a été modifié"),
    ("echec", "echec", "toujours là"),
    ("resolu", "resolue", "Panne réparée"),
])
def test_resultat_suit_le_statut(statut, correction, extrait):
    assert extrait in dict(phrases.en_bref(incident_dns(statut, correction)))["Résultat"]


def test_aucune_panne():
    inc = {**incident_dns("diagnostique"), "corrections": [], "diagnostic":
           "CAUSE PROBABLE : aucune panne détectée\nCORRECTION PROPOSÉE : aucune"}
    bref = dict(phrases.en_bref(inc))
    assert bref["Ce que SHIELD a trouvé"].startswith("Aucune panne")
    assert bref["Résultat"] == "Rien à réparer."


@pytest.mark.parametrize("reste, simple", [
    ("le port 80 de target-web est filtré", "l'entrée du site (port 80) est bloquée"),
    ("le port 80 de target-web est fermé", "l'entrée du site (port 80) est fermée"),
    ("target-dns ne répond pas", "le serveur DNS ne répond pas"),
    ("le service DNS de target-dns ne répond pas", "le service DNS ne répond pas"),
    ("target-web est lent ou perd des paquets", "le serveur du site est lent ou perd des paquets"),
])
def test_panne_restante_dite_simplement(reste, simple):
    inc = {**incident_dns("partiel", "resolue"), "pannes_restantes": [reste]}
    assert f"il en reste une autre : {simple}." in dict(phrases.en_bref(inc))["Résultat"]


def test_alerte_traduite_seulement_si_elle_differe():
    inc = incident_dns()
    inc["diagnostic"] = f"ALERTE EN FRANÇAIS : {inc['alerte'].lower()}.\n" + inc["diagnostic"]
    assert dict(phrases.en_bref(inc))["Problème signalé"] == inc["alerte"]
    inc["alerte"] = "Sit bi ubbikuwul"
    assert "compris par SHIELD" in dict(phrases.en_bref(inc))["Problème signalé"]
