"""Statut d'un incident à plusieurs corrections, décision unique, choix du client."""
import pytest

from shield import corrections
from shield.agent import creer_client
from shield.config import Settings
from shield.corrections import CorrectionRefusee, refuser, statut_incident, valider
from shield.db import Database
from shield.groq_client import ClientGroq
from shield.simulation import ClientSimule


class _Reponse:
    status_code = 200

    @staticmethod
    def json():
        return {"ok": True, "commande": "restore"}


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "c.db"))


@pytest.fixture
def injecteur(monkeypatch, faux_labo):
    appels = []

    def faux_post(url, json, headers, timeout):
        appels.append(json["action"])
        return _Reponse()

    monkeypatch.setattr(corrections.httpx, "post", faux_post)
    monkeypatch.setattr(corrections.time, "sleep", lambda s: None)
    faux_labo["panne"] = None  # après réparation, le re-test voit le labo sain
    return appels


def _incident_a_deux_corrections(db):
    inc = db.creer_incident("Le site ne s'ouvre plus du tout", "api")
    a = db.ajouter_correction(inc, "redemarrer_dnsmasq", "target-dns", None, "DNS arrêté", "dig")
    b = db.ajouter_correction(inc, "supprimer_netem", "target-web", None, "latence", "ping")
    db.maj_incident(inc, statut="attente_validation")
    return inc, a, b


def test_valider_une_correction_sur_deux_ne_clot_pas_l_incident(db, injecteur):
    inc, a, b = _incident_a_deux_corrections(db)
    assert valider(a, "technicien", db)["statut"] == "resolue"
    assert db.incident(inc)["statut"] == "attente_validation"
    assert valider(b, "technicien", db)["statut"] == "resolue"
    assert db.incident(inc)["statut"] == "resolu"
    assert injecteur == ["redemarrer_dnsmasq", "supprimer_netem"]


def test_refuser_une_correction_sur_deux(db, injecteur):
    inc, a, b = _incident_a_deux_corrections(db)
    refuser(b, "chef", "pas maintenant", db)
    assert db.incident(inc)["statut"] == "attente_validation"
    valider(a, "technicien", db)
    assert db.incident(inc)["statut"] == "resolu"


def test_tout_refuser_revient_a_diagnostique(db):
    inc, a, b = _incident_a_deux_corrections(db)
    refuser(a, "chef", "non", db)
    refuser(b, "chef", "non", db)
    assert db.incident(inc)["statut"] == "diagnostique"


def test_un_echec_l_emporte(db):
    inc, a, b = _incident_a_deux_corrections(db)
    db.maj_correction(a, statut="resolue")
    db.maj_correction(b, statut="echec")
    assert statut_incident(db, inc) == "echec"


def test_decision_unique(db, injecteur):
    inc, a, _ = _incident_a_deux_corrections(db)
    assert db.decider_correction(a, "executee", "console") is True
    assert db.decider_correction(a, "executee", "telegram") is False  # 2e clic simultané
    with pytest.raises(CorrectionRefusee, match="executee"):
        valider(a, "telegram", db)
    with pytest.raises(CorrectionRefusee):
        refuser(a, "chef", "trop tard", db)
    assert injecteur == []  # rien n'a été envoyé deux fois
    assert db.correction(a)["decide_par"] == "console"


def test_client_cree_selon_le_mode(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "cle-de-test")
    client = creer_client(Settings(llm_mode="auto", groq_model_secours="secours"))
    assert isinstance(client, ClientGroq) and client.modele_secours == "secours"
    assert isinstance(creer_client(Settings(llm_mode="simulation")), ClientSimule)
