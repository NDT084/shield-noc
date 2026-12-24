"""La page Streamlit avec une fausse API (streamlit.testing, sans navigateur)."""
import os

from streamlit.testing.v1 import AppTest

from tests.conftest import incident_dns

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
    assert at.session_state["selection"] is None   # on suit le plus récent


def test_suit_une_alerte_venue_de_telegram(fausse_api):
    at = _app()
    next(b for b in at.button if b.label == "Envoyer l'alerte").click().run()
    fausse_api.incident_courant = {**fausse_api.incident_courant, "id": 9, "statut": "en_cours",
                                   "corrections": [], "diagnostic": None, "duree_s": None}
    at.run()
    assert "Incident n° 9" in _textes(at)
    assert any('class="carte actif"' in m.value for m in at.markdown)
    # Cliquer sur le plus récent ne fige pas la page dessus
    next(b for b in at.button if "#9" in b.label).click().run()
    assert at.session_state["selection"] is None


def test_rapport_telechargeable_en_pdf(fausse_api):
    at = _app()
    noms = [b.label for b in at.download_button]
    assert noms == ["Télécharger en PDF", "Télécharger en Markdown"]


def test_pdf_en_echec_garde_le_markdown(fausse_api, monkeypatch):
    import rapport_pdf

    def rate(inc):
        raise OSError("police absente")

    monkeypatch.setattr(rapport_pdf, "rapport_pdf", rate)
    fausse_api.incident_courant = {**fausse_api.incident_courant, "duree_s": 9.99}  # hors du cache
    at = _app()
    assert [b.label for b in at.download_button] == ["Télécharger en Markdown"]
    assert any("PDF n'a pas pu" in c.value for c in at.caption)


def test_api_injoignable(monkeypatch):
    import shield_ui

    class ApiMorte(shield_ui.Api):
        def _requete(self, *a, **k):
            raise shield_ui.ApiErreur("L'API de l'agent ne répond pas sur http://x.")

    monkeypatch.setattr(shield_ui, "Api", ApiMorte)
    at = _app()
    assert any("ne répond pas" in e.value for e in at.error)


def test_valider_mais_une_autre_panne_reste(fausse_api, monkeypatch):
    def valider(self, correction_id, decide_par):
        inc = fausse_api.incident_courant = incident_dns("partiel", "resolue")
        inc["pannes_restantes"] = ["target-web ne répond pas"]
        return {"id": correction_id, "statut": "resolue",
                "pannes_restantes": inc["pannes_restantes"]}
    monkeypatch.setattr(fausse_api, "valider", valider)
    at = _app()
    next(b for b in at.button if b.label == "Valider et exécuter").click().run()
    assert not at.exception and not any("résolue" in s.value for s in at.success)
    assert any("il en reste une autre (target-web ne répond pas)" in w.value for w in at.warning)
