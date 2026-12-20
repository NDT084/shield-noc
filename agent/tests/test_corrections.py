"""Statut d'un incident à plusieurs corrections, décision unique, choix du client."""
import pytest

from shield import corrections
from shield.agent import creer_client
from shield.config import Settings
from shield.corrections import CorrectionRefusee, refuser, statut_incident, valider
from shield.db import Database
from shield.groq_client import ClientGroq
from shield.report import rapport_markdown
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


# --- Vérification complète avant de clore (pannes doubles) -------------------
def _une_correction(db, action="redemarrer_dnsmasq", cible="target-dns"):
    inc = db.creer_incident("Le site ne s'ouvre plus", "api")
    return inc, db.ajouter_correction(inc, action, cible, None, "cause", "preuve")


def test_reparation_seule_verifiee_puis_resolue(db, injecteur):
    inc, c = _une_correction(db)
    assert valider(c, "technicien", db)["pannes_restantes"] == []
    d = db.detail_incident(inc)
    assert d["statut"] == "resolu" and d["pannes_restantes"] == []
    assert "sont bons" in d["etapes"][-1]["contenu"]


@pytest.mark.parametrize("action,cible,autre,reste", [
    ("redemarrer_dnsmasq", "target-dns", "port-drop", "le port 80 de target-web est filtré"),
    ("redemarrer_dnsmasq", "target-dns", "container-down", "target-web ne répond pas"),
    ("redemarrer_dnsmasq", "target-dns", "netem", "target-web est lent ou perd des paquets"),
    ("redemarrer_conteneur", "target-web", "dns-container-down", "target-dns ne répond pas"),
    ("redemarrer_conteneur", "target-web", "dns-down", "le service DNS de target-dns ne répond pas"),
    ("redemarrer_conteneur", "target-web", "netem-dns", "target-dns est lent ou perd des paquets"),
])
def test_une_autre_panne_empeche_de_dire_resolu(db, injecteur, faux_labo, action, cible, autre, reste):
    faux_labo["panne"] = autre
    inc, c = _une_correction(db, action, cible)
    r = valider(c, "technicien", db)
    assert r["statut"] == "resolue"              # cette réparation-là a marché
    assert r["pannes_restantes"] == [reste]
    d = db.detail_incident(inc)
    assert d["statut"] == "partiel" and d["pannes_restantes"] == [reste]
    assert reste in rapport_markdown(d)


def test_service_lent_a_redemarrer_n_est_pas_une_panne(db, injecteur, faux_labo, monkeypatch):
    faux_labo["panne"] = "port-drop"
    monkeypatch.setattr(corrections.time, "sleep", lambda s: faux_labo.update(panne=None))
    inc, c = _une_correction(db)
    valider(c, "technicien", db)
    assert db.incident(inc)["statut"] == "resolu"


def test_verification_seulement_apres_la_derniere_decision(db, injecteur, faux_labo, monkeypatch):
    inc, a, b = _incident_a_deux_corrections(db)
    passages = []
    vraie = corrections.pannes_restantes
    monkeypatch.setattr(corrections, "pannes_restantes",
                        lambda ctx: passages.append(db.correction(a)["statut"]) or vraie(ctx))
    valider(a, "technicien", db)
    assert passages == []
    faux_labo["panne"] = "netem"                 # la panne refusée est toujours là
    refuser(b, "chef", "non", db)
    assert len(passages) == 1 and db.incident(inc)["statut"] == "partiel"


def test_correction_encore_en_cours_pendant_la_verification(db, injecteur, monkeypatch):
    inc, c = _une_correction(db)
    vus = []
    monkeypatch.setattr(corrections, "pannes_restantes",
                        lambda ctx: vus.append(db.correction(c)["statut"]) or [])
    valider(c, "technicien", db)
    assert vus == ["executee"]


def test_verification_impossible_ne_dit_pas_resolu(db, injecteur, monkeypatch):
    vrai = corrections.appeler_outil
    monkeypatch.setattr(corrections, "appeler_outil", lambda nom, args, ctx:
                        (False, {"erreur": "x"}) if nom == "scan_ports" else vrai(nom, args, ctx))
    inc, c = _une_correction(db)
    assert "n'a pas pu" in valider(c, "technicien", db)["pannes_restantes"][0]
    assert db.incident(inc)["statut"] == "partiel"
