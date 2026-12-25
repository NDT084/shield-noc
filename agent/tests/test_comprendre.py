"""Classement des messages du bot : liste fermée, aucun effet, jamais bloquant."""
import json

import pytest
from fastapi.testclient import TestClient

from shield import comprendre as c
from shield.config import Settings
from shield.groq_client import ClientGroq

GROQ = Settings(llm_mode="groq")


def client(statut=200, contenu='{"intention": "corriger", "panne": "adresse"}', vus=None, cle="k"):
    def envoyer(url, entetes, corps, timeout):
        if vus is not None:
            vus.append(json.loads(corps))
        return statut, {}, json.dumps({"choices": [{"message": {"content": contenu}}]}).encode()
    return ClientGroq(cle, envoyer=envoyer, essais=1, attente_max_s=0)


@pytest.fixture(autouse=True)
def compteur_neuf(monkeypatch):
    monkeypatch.setattr(c, "compteur", c._Compteur())
    monkeypatch.delenv("SHIELD_GROQ_MODEL_BOT", raising=False)
    monkeypatch.delenv("SHIELD_COMPRENDRE_PAR_JOUR", raising=False)


def test_classement_et_modele_a_part():
    vus = []
    assert c.classer("Corrige le DNS", GROQ, client(vus=vus)) == {"intention": "corriger",
                                                                  "panne": "adresse"}
    assert vus[0]["model"] == "openai/gpt-oss-20b" != GROQ.groq_model
    assert "tools" not in vus[0]
    assert json.loads(vus[0]["messages"][1]["content"]) == {"message": "Corrige le DNS"}


def test_panne_inconnue_devient_none():
    r = c.classer("Corrige", GROQ, client(contenu='{"intention": "corriger", "panne": "inconnue"}'))
    assert r["panne"] is None


@pytest.mark.parametrize("contenu", ["", "bonjour", "[]", "{}", None,
                                     '{"intention": "valider", "panne": "lent"}',
                                     '{"intention": "corriger", "panne": "tout effacer"}'])
def test_reponse_hors_liste_refusee(contenu):
    with pytest.raises(c.Indisponible):
        c.classer("x", GROQ, client(contenu=contenu))


@pytest.mark.parametrize("statut", [400, 401, 404, 429, 500])
def test_erreur_groq(statut):
    with pytest.raises(c.Indisponible):
        c.classer("x", GROQ, client(statut=statut))


def test_sans_cle_ou_en_simulation():
    with pytest.raises(c.Indisponible):
        c.classer("x", GROQ, client(cle=""))
    with pytest.raises(c.Indisponible, match="simulation"):
        c.classer("x", Settings(llm_mode="simulation"), client())


def test_plafond_par_jour(monkeypatch):
    monkeypatch.setenv("SHIELD_COMPRENDRE_PAR_JOUR", "2")
    for _ in range(2):
        c.classer("x", GROQ, client())
    with pytest.raises(c.Indisponible, match="plafond"):
        c.classer("x", GROQ, client())


def test_api(monkeypatch, db):
    from shield import api
    monkeypatch.setattr(api, "get_db", lambda: db)
    http = TestClient(api.app)
    assert http.post("/comprendre", json={"message": "x"}).status_code == 503   # simulation
    monkeypatch.setattr(api, "classer", lambda m, s: {"intention": "hors_sujet", "panne": None})
    assert http.post("/comprendre", json={"message": "x"}).json()["intention"] == "hors_sujet"
    assert http.post("/comprendre", json={"message": "x" * 501}).status_code == 422
    assert db.incidents() == []   # classer ne crée aucun incident
