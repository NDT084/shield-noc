"""La page Streamlit avec une fausse API (streamlit.testing, sans navigateur)."""
import os

from streamlit.testing.v1 import AppTest

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")


def _app():
    at = AppTest.from_file(APP, default_timeout=10)
    at.run()
    assert not at.exception, at.exception
    return at


def _textes(at):
    return " ".join(m.value for m in at.markdown) + " ".join(b.label for b in at.button)


def test_affiche_incident_et_correction(fausse_api):
    at = _app()
    texte = _textes(at)
    assert "Incident n° 7" in texte
    assert "le service dnsmasq ne répond plus sur target-dns" in texte
    assert "Redémarrer le service DNS (dnsmasq)" in texte
    assert "**ping**" in texte and "**dns_lookup**" in texte
    assert any(b.label == "Valider et exécuter" for b in at.button)


def test_valider(fausse_api):
    at = _app()
    next(b for b in at.button if b.label == "Valider et exécuter").click().run()
    assert ("valider", 3, "technicien") in fausse_api.appels
    assert not at.exception
    assert any("panne est résolue" in s.value for s in at.success)
    assert not any(b.label == "Valider et exécuter" for b in at.button)


def test_envoyer_alerte(fausse_api):
    at = _app()
    next(b for b in at.button if b.label == "Envoyer l'alerte").click().run()
    assert fausse_api.appels[0] == ("alerte", "Le site web.lab.local ne répond plus", "utilisateur")
    assert at.session_state["selection"] == 8


def test_api_injoignable(monkeypatch):
    import shield_ui

    class ApiMorte(shield_ui.Api):
        def _requete(self, *a, **k):
            raise shield_ui.ApiErreur("L'API de l'agent ne répond pas sur http://x.")

    monkeypatch.setattr(shield_ui, "Api", ApiMorte)
    at = _app()
    assert any("ne répond pas" in e.value for e in at.error)
