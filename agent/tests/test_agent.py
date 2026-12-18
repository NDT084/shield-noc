"""Boucle complète avec le LLM simulé sur les 4 pannes (sorties d'outils simulées)."""
import pytest

from shield.agent import diagnostiquer
from shield.config import Settings

ATTENDU = {
    "container-down": ("redemarrer_conteneur", "injoignable"),
    "dns-down": ("redemarrer_dnsmasq", "dnsmasq"),
    "port-drop": ("supprimer_regle_filtrage", "filtré"),
    "netem": ("supprimer_netem", "dégradé"),
}


@pytest.mark.parametrize("panne", list(ATTENDU))
def test_quatre_pannes(panne, db, faux_labo):
    faux_labo["panne"] = panne
    inc_id = db.creer_incident("Le site web.lab.local ne répond plus", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="simulation"))
    action, mot = ATTENDU[panne]
    assert inc["statut"] == "attente_validation"
    assert [c["action"] for c in inc["corrections"]] == [action]
    assert mot in inc["diagnostic"]
    assert inc["nb_appels"] <= 6 and inc["appels_outils"]
    assert inc["appels_outils"][0]["outil"] == "ping"  # méthode de bas en haut


def test_sans_panne(db, faux_labo):
    inc_id = db.creer_incident("Contrôle de routine", "api")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="simulation"))
    assert inc["statut"] == "diagnostique" and inc["corrections"] == []
    assert "aucune panne" in inc["diagnostic"]


def test_erreur_llm_journalisee(db):
    class ClientEnPanne:
        class beta:
            class messages:
                @staticmethod
                def create(**_):
                    raise ConnectionError("pas d'Internet")

    inc_id = db.creer_incident("test", "api")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="simulation"), client=ClientEnPanne())
    assert inc["statut"] == "echec"
    assert any("pas d'Internet" in e["contenu"] for e in inc["etapes"])
