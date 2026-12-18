"""Données d'exemple au format de l'API de l'agent, et une fausse API pour la console."""
import json
import os
import sys

import pytest

UI = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, UI)

import shield_ui  # noqa: E402

DIAGNOSTIC = (
    "CAUSE PROBABLE : le service dnsmasq ne répond plus sur target-dns\n"
    "PREUVES : ping target-dns OK ; dns_lookup web.lab.local : connection refused\n"
    "HYPOTHÈSES ÉLIMINÉES : vérifié : ping target-web, ping target-dns\n"
    "CORRECTION PROPOSÉE : redemarrer_dnsmasq sur target-dns, en attente de validation humaine"
)


def incident_dns(statut="attente_validation", statut_correction="en_attente"):
    sortie_ping = {"cible": "target-web", "ip": "172.20.0.10", "emis": 4, "recus": 4,
                   "perte_pct": 0.0, "rtt_moyen_ms": 0.07, "verdict": "joignable"}
    sortie_dns = {"domaine": "web.lab.local", "serveur": "172.20.0.53", "statut": None,
                  "reponses": [], "erreur": "connection refused", "verdict": "echec"}
    return {
        "id": 7, "cree_le": "2026-12-19T10:04:12+00:00", "source": "utilisateur",
        "alerte": "Les utilisateurs n'arrivent plus à ouvrir web.lab.local",
        "statut": statut, "mode_llm": "simulation", "modele": "simulation",
        "diagnostic": DIAGNOSTIC, "duree_s": 3.42, "nb_appels": 3,
        "tokens_entree": 0, "tokens_sortie": 0, "termine_le": "2026-12-19T10:04:15+00:00",
        "etapes": [
            {"horodatage": "2026-12-19T10:04:12+00:00", "type": "raisonnement",
             "contenu": "Je commence par la couche IP : ping de target-web."},
            {"horodatage": "2026-12-19T10:04:13+00:00", "type": "appel_outil",
             "contenu": json.dumps({"outil": "ping", "arguments": {"host": "target-web", "count": 4},
                                    "succes": True})},
            {"horodatage": "2026-12-19T10:04:13+00:00", "type": "raisonnement",
             "contenu": "La couche IP est saine. Je vérifie la résolution DNS."},
            {"horodatage": "2026-12-19T10:04:14+00:00", "type": "appel_outil",
             "contenu": json.dumps({"outil": "dns_lookup",
                                    "arguments": {"domaine": "web.lab.local", "type": "A"},
                                    "succes": True})},
            {"horodatage": "2026-12-19T10:04:15+00:00", "type": "conclusion",
             "contenu": DIAGNOSTIC},
        ],
        "appels_outils": [
            {"outil": "ping", "arguments": "{}", "succes": 1, "sortie": json.dumps(sortie_ping),
             "duree_ms": 1530, "horodatage": "2026-12-19T10:04:13+00:00"},
            {"outil": "dns_lookup", "arguments": "{}", "succes": 1,
             "sortie": json.dumps(sortie_dns), "duree_ms": 12,
             "horodatage": "2026-12-19T10:04:14+00:00"},
        ],
        "corrections": [{
            "id": 3, "incident_id": 7, "action": "redemarrer_dnsmasq", "cible": "target-dns",
            "port": None, "cause": "dnsmasq arrêté", "justification": "ping OK, DNS KO",
            "statut": statut_correction, "decide_par": None, "decide_le": None, "motif": None,
            "resultat_execution": None, "resultat_retest": None,
        }],
    }


class FausseApi:
    """Remplace shield_ui.Api : mêmes méthodes, aucune requête réseau."""
    appels: list = []
    incident_courant: dict = {}

    def __init__(self, *a, **k):
        pass

    def sante(self):
        return {"ok": True, "mode_llm": "simulation", "modele": "simulation"}

    def incidents(self, limite=50):
        inc = FausseApi.incident_courant
        return [{k: v for k, v in inc.items()
                 if k not in ("etapes", "appels_outils", "corrections")}] if inc else []

    def incident(self, incident_id):
        return FausseApi.incident_courant

    def rapport(self, incident_id):
        return "# Rapport d'incident SHIELD n° 7"

    def alerte(self, message, source="utilisateur"):
        FausseApi.appels.append(("alerte", message, source))
        return 8

    def valider(self, correction_id, decide_par):
        FausseApi.appels.append(("valider", correction_id, decide_par))
        FausseApi.incident_courant = incident_dns("resolu", "resolue")
        return {"id": correction_id, "statut": "resolue"}

    def refuser(self, correction_id, decide_par, motif=""):
        FausseApi.appels.append(("refuser", correction_id, decide_par, motif))
        return {"id": correction_id, "statut": "refusee"}


@pytest.fixture
def fausse_api(monkeypatch):
    FausseApi.appels = []
    FausseApi.incident_courant = incident_dns()
    monkeypatch.setattr(shield_ui, "Api", FausseApi)
    return FausseApi
