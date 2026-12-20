import asyncio
import logging

import httpx
import pytest

import shield_bot as sb
from tests.conftest import FausseApi, incident_dns

CHAT = 123456789


def run(coro):
    return asyncio.run(coro)


def callbacks(boutons):
    return [b.callback_data for ligne in boutons.inline_keyboard for b in ligne]


# --- configuration -----------------------------------------------------------
def test_config_depuis_env():
    c = sb.Config.depuis_env({"TELEGRAM_BOT_TOKEN": " abc ", "TELEGRAM_CHAT_ID": "-1001234",
                              "SHIELD_API_URL": "http://agent-api:8000/"})
    assert (c.token, c.chat_id, c.api_url, c.intervalle_s) == \
        ("abc", -1001234, "http://agent-api:8000", 5.0)


def test_config_vide_et_invalide():
    c = sb.Config.depuis_env({})
    assert c.token == "" and c.chat_id is None
    with pytest.raises(sb.ConfigErreur, match="TELEGRAM_CHAT_ID doit être un nombre"):
        sb.Config.depuis_env({"TELEGRAM_CHAT_ID": "@moi"})


def test_jeton_masque_dans_les_logs():
    rec = logging.LogRecord("x", logging.ERROR, "", 0, "The token `%s` was rejected", ("123:ABC",),
                            None)
    assert sb.FormatteurMasque("123:ABC", "%(message)s").format(rec) == \
        "The token `***` was rejected"


# --- mise en forme -------------------------------------------------------------
def test_texte_incident():
    t = sb.texte_incident(incident_dns())
    assert t.startswith("🚨 <b>Incident n° 7</b> · À valider")
    assert "le service dnsmasq ne répond plus sur target-dns" in t
    assert "Redémarrer le service DNS (dnsmasq) sur target-dns" in t
    assert "&lt;urgent&gt;" in t and "<urgent>" not in t   # texte échappé pour le HTML Telegram
    assert "Diagnostic en 3,42 s, 3 appel(s) d'outils." in t


def test_texte_incident_sans_conclusion():
    inc = incident_dns(statut="incomplet")
    inc.update(diagnostic=None, corrections=[])
    assert "pas rendu de conclusion" in sb.texte_incident(inc)


def test_boutons():
    assert callbacks(sb.clavier(3)) == ["valider:3", "refuser:3"]
    assert sb.lire_bouton("valider:3") == ("valider", 3)
    assert sb.lire_bouton("refuser:12") == ("refuser", 12)
    assert sb.lire_bouton("supprimer:3") is None and sb.lire_bouton(None) is None


def test_texte_start():
    t = sb.texte_start(42, None)
    assert "<code>42</code>" in t and "TELEGRAM_CHAT_ID=42" in t
    assert "reçoit déjà" in sb.texte_start(42, 42)


# --- suivi des incidents -------------------------------------------------------
def test_verifier_envoie_une_seule_fois(api, bot):
    suivi = sb.Suivi()
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 1
    envoi = bot.envois[0]
    assert envoi.chat_id == CHAT and callbacks(envoi.boutons) == ["valider:3", "refuser:3"]
    assert suivi.messages == {3: (7, 101)}
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 0       # pas de doublon
    assert len(bot.envois) == 1


def test_verifier_ignore_l_historique_et_attend_la_fin_de_l_enquete(bot):
    ancien = incident_dns(1, "resolu", "resolue", correction_id=1)
    api = FausseApi(ancien)
    suivi = sb.Suivi()
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 0      # historique non renvoyé
    api.donnees[2] = incident_dns(2, "en_cours", correction_id=2)
    api.donnees[2]["corrections"] = []
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 0      # enquête pas finie
    api.donnees[2] = incident_dns(2, "attente_validation", correction_id=2)
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 1
    assert "Incident n° 2" in bot.envois[0].texte


def test_verifier_incident_sans_correction_sans_boutons(bot):
    api = FausseApi()
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    inc = incident_dns(5, "incomplet")
    inc["corrections"] = []
    api.donnees[5] = inc
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 1
    assert bot.envois[0].boutons is None


def test_correction_decidee_dans_la_console(api, bot):
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    run(api.valider(3, "technicien"))                      # clic dans la console
    run(sb.verifier(bot, api, suivi, CHAT))
    edition = bot.editions[-1]
    assert edition.message_id == 101 and edition.boutons is None
    assert "Appliquée, panne résolue" in edition.texte and "technicien" in edition.texte
    assert suivi.messages == {}


def test_api_injoignable(api, bot, caplog):
    api.panne = True
    suivi = sb.Suivi()
    with caplog.at_level(logging.WARNING):
        assert run(sb.verifier(bot, api, suivi, CHAT)) == 0
        run(sb.verifier(bot, api, suivi, CHAT))
    assert len(caplog.records) == 1                        # un seul avertissement, pas de spam
    api.panne = False
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 1


# --- décisions -------------------------------------------------------------------
def test_valider(api, bot):
    suivi = sb.Suivi(messages={3: (7, 101)})
    notif = run(sb.decider(bot, api, suivi, CHAT, 101, "valider", 3, "Daniel (Telegram)",
                           texte_actuel="Incident n° 7"))
    assert api.appels == [("valider", 3, "Daniel (Telegram)")]
    assert notif == "Correction appliquée."
    assert "exécution puis re-test" in bot.editions[0].texte
    final = bot.editions[-1]
    assert final.boutons is None
    assert "Appliquée, panne résolue" in final.texte
    assert "validée par Daniel (Telegram) à 10:05:01" in final.texte
    assert suivi.messages == {}


def test_refuser(api, bot):
    suivi = sb.Suivi(messages={3: (7, 101)})
    run(sb.decider(bot, api, suivi, CHAT, 101, "refuser", 3, "Daniel (Telegram)"))
    assert api.appels == [("refuser", 3, "Daniel (Telegram)", "Refusée depuis Telegram")]
    assert len(bot.editions) == 1 and "Refusée" in bot.editions[0].texte
    assert "refusée par Daniel (Telegram)" in bot.editions[0].texte


def test_decision_deja_prise(api, bot):
    run(api.valider(3, "technicien"))
    notif = run(sb.decider(bot, api, sb.Suivi(messages={3: (7, 101)}), CHAT, 101, "refuser", 3,
                           "Daniel (Telegram)"))
    assert notif.startswith("correction déjà traitée")
    t = bot.editions[-1].texte
    assert "⚠️ correction déjà traitée" in t and "Appliquée, panne résolue" in t
    assert bot.editions[-1].boutons is None


def test_decision_api_en_panne_garde_les_boutons(api, bot):
    api.panne = True
    suivi = sb.Suivi(messages={3: (7, 101)})
    run(sb.decider(bot, api, suivi, CHAT, 101, "valider", 3, "Daniel (Telegram)"))
    assert "ne répond pas" in bot.editions[-1].texte
    # la correction n'a pas pu être relue : on ne sait pas, donc pas de boutons remis à tort
    assert bot.editions[-1].boutons is None


# --- client HTTP ---------------------------------------------------------------
def test_client_http_erreurs():
    def repondre(requete):
        if requete.url.path == "/corrections/3/valider":
            return httpx.Response(409, json={"detail": "correction déjà traitée (statut : resolue)"})
        if requete.url.path == "/incidents":
            assert requete.url.params["limite"] == "20"
            return httpx.Response(200, json=[{"id": 1}])
        return httpx.Response(500, text="oups")

    async def scenario():
        api = sb.ApiAgent("http://agent", transport=httpx.MockTransport(repondre))
        assert await api.incidents() == [{"id": 1}]
        with pytest.raises(sb.ApiErreur, match="déjà traitée") as exc:
            await api.valider(3, "moi")
        assert exc.value.code == 409
        with pytest.raises(sb.ApiErreur, match="Erreur 500"):
            await api.sante()
        await api.fermer()

    run(scenario())


def test_client_http_injoignable():
    def couper(requete):
        raise httpx.ConnectError("refus")

    async def scenario():
        api = sb.ApiAgent("http://agent-api:8000", transport=httpx.MockTransport(couper))
        with pytest.raises(sb.ApiErreur, match="ne répond pas sur http://agent-api:8000"):
            await api.incidents()
        await api.fermer()

    run(scenario())


def test_double_clic_relit_l_incident(api, bot):
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    run(sb.decider(bot, api, suivi, CHAT, 101, "valider", 3, "Daniel (Telegram)"))
    run(sb.decider(bot, api, suivi, CHAT, 101, "refuser", 3, "Daniel (Telegram)"))
    t = bot.editions[-1].texte
    assert "Incident n° 7" in t and "déjà traitée" in t and "Appliquée, panne résolue" in t


def test_jeton_envoye_seulement_pour_decider():
    vus = []

    def repondre(requete):
        vus.append((requete.url.path, requete.headers.get("X-Validation-Token")))
        return httpx.Response(200, json=[])

    async def scenario():
        jeton = sb.Config.depuis_env({"SHIELD_VALIDATION_TOKEN": " secret "}).jeton_validation
        api = sb.ApiAgent("http://agent", transport=httpx.MockTransport(repondre), jeton=jeton)
        await api.incidents()
        await api.valider(3, "moi")
        await api.refuser(3, "moi")
        await api.fermer()

    run(scenario())
    assert vus == [("/incidents", None), ("/corrections/3/valider", "secret"),
                   ("/corrections/3/refuser", "secret")]


def _partiel():
    inc = incident_dns(7, "partiel", "resolue")
    inc["pannes_restantes"] = ["le port 80 de target-web est filtré"]
    return inc


def test_panne_restante_dite_apres_la_decision():
    inc = _partiel()
    texte = sb.texte_incident(inc) + sb.texte_decision(inc["corrections"][0], inc)
    assert "Réparé en partie" in texte and "il en reste une autre" in texte
    assert "port 80 de target-web est filtré" in texte and "Renvoyez une alerte" in texte
    resolu = incident_dns(7, "resolu", "resolue")
    assert "reste" not in sb.texte_decision(resolu["corrections"][0], resolu)


def test_employe_pas_prevenu_que_c_est_repare_si_une_panne_reste():
    import asyncio
    from types import SimpleNamespace
    envoyes = []

    async def envoyer(chat_id, texte, **k):
        envoyes.append(texte)
    suivi = sb.Suivi()
    suivi.signalements[7] = 55
    asyncio.run(sb.prevenir_employes(SimpleNamespace(send_message=envoyer), FausseApi(_partiel()),
                                     suivi, 1))
    assert len(envoyes) == 1 and "pas encore réglé" in envoyes[0]
