import pytest
from fastapi.testclient import TestClient

from shield import api, corrections


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIELD_DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setenv("SHIELD_LLM", "simulation")
    api.get_db.cache_clear()
    return TestClient(api.app)


def test_source_sonde_refusee(client):
    r = client.post("/alertes", json={"message": "DNS KO", "source": "sonde"})
    assert r.status_code == 422


def test_alerte_puis_validation(client, faux_labo, monkeypatch):
    faux_labo["panne"] = "dns-down"
    r = client.post("/alertes?attendre=true", json={"message": "DNS KO", "source": "utilisateur"})
    assert r.status_code == 202
    inc = r.json()
    assert inc["statut"] == "attente_validation"
    cid = inc["corrections"][0]["id"]

    # L'injecteur est simulé : on vérifie l'appel, puis le re-test voit le DNS réparé
    appels = []

    class FausseReponse:
        status_code = 200

        @staticmethod
        def json():
            return {"ok": True, "commande": "restore dns-down"}

    def faux_post(url, json, headers, timeout):
        appels.append(json)
        faux_labo["panne"] = None
        return FausseReponse()

    monkeypatch.setattr(corrections.httpx, "post", faux_post)
    r = client.post(f"/corrections/{cid}/valider", json={"decide_par": "technicien"})
    assert r.status_code == 200 and r.json()["statut"] == "resolue"
    assert appels == [{"action": "redemarrer_dnsmasq", "cible": "target-dns", "port": None}]
    assert client.get(f"/incidents/{inc['id']}").json()["statut"] == "resolu"

    # Une correction ne s'exécute qu'une fois
    assert client.post(f"/corrections/{cid}/valider", json={"decide_par": "x"}).status_code == 409

    rapport = client.get(f"/incidents/{inc['id']}/rapport").text
    assert "redemarrer_dnsmasq" in rapport and "resolue" in rapport


def test_refus(client, faux_labo):
    faux_labo["panne"] = "netem"
    inc = client.post("/alertes?attendre=true", json={"message": "lent"}).json()
    cid = inc["corrections"][0]["id"]
    r = client.post(f"/corrections/{cid}/refuser", json={"decide_par": "chef", "motif": "test"})
    assert r.json()["statut"] == "refusee"


def test_alerte_invalide(client):
    assert client.post("/alertes", json={"message": ""}).status_code == 422
    assert client.get("/incidents/999").status_code == 404
