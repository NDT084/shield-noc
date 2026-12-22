"""Double panne : chaque message décrit une correction, et ses boutons n'agissent que sur elle."""
import asyncio

import pytest
from telegram.error import TelegramError

import shield_bot as sb
from tests.conftest import FausseApi, FauxBot, incident_dns

CHAT = 123456789
DNS, FILTRAGE = "Redémarrer le service DNS (dnsmasq) sur target-dns", \
    "Supprimer la règle de filtrage sur target-web, port 80"


def run(coro):
    return asyncio.run(coro)


def callbacks(message):
    return [b.callback_data for ligne in message.boutons.inline_keyboard for b in ligne] \
        if message.boutons else []


@pytest.fixture
def api():
    inc = incident_dns()
    inc["corrections"].append({**inc["corrections"][0], "id": 4, "cible": "target-web", "port": 80,
                               "action": "supprimer_regle_filtrage",
                               "justification": "port 80 filtré"})
    return FausseApi(inc)


def test_un_message_par_correction_avec_ses_propres_boutons(api, bot):
    suivi = sb.Suivi()
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 2
    premier, second = bot.envois
    assert DNS in premier.texte and FILTRAGE not in premier.texte
    assert callbacks(premier) == ["valider:3", "refuser:3"]
    assert FILTRAGE in second.texte and DNS not in second.texte
    assert callbacks(second) == ["valider:4", "refuser:4"]
    assert "(1 sur 2)" in premier.texte and "(2 sur 2)" in second.texte
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 0      # pas de doublon


@pytest.mark.parametrize("choix, message, texte, autre", [(3, 101, DNS, 4), (4, 102, FILTRAGE, 3)])
@pytest.mark.parametrize("action", ["valider", "refuser"])
def test_un_clic_ne_touche_que_la_correction_decrite(api, bot, action, choix, message, texte, autre):
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    run(sb.decider(bot, api, suivi, CHAT, message, action, choix, "Daniel (Telegram)"))
    assert [a[:2] for a in api.appels] == [(action, choix)]
    final = bot.editions[-1]
    assert final.message_id == message and final.boutons is None and texte in final.texte
    assert "Une autre correction attend votre décision" in final.texte
    # L'autre message garde ses boutons, et sa correction attend toujours
    assert list(suivi.messages) == [autre]
    assert all(e.message_id == message for e in bot.editions)
    assert api._correction(autre)[1]["statut"] == "en_attente"


def test_les_deux_corrections_se_valident_depuis_telegram(api, bot):
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    for correction_id, message in ((3, 101), (4, 102)):
        run(sb.decider(bot, api, suivi, CHAT, message, "valider", correction_id, "Daniel"))
    assert [c["statut"] for c in api.donnees[7]["corrections"]] == ["resolue", "resolue"]
    assert "Une autre correction" not in bot.editions[-1].texte
    assert "Résolu" in bot.editions[-1].texte and suivi.messages == {}


def test_ancien_bouton_ne_valide_pas_l_autre_correction(api, bot):
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    for _ in range(2):   # le second clic vient d'un bouton déjà utilisé
        run(sb.decider(bot, api, suivi, CHAT, 101, "valider", 3, "Daniel"))
    assert "déjà traitée" in bot.editions[-1].texte and DNS in bot.editions[-1].texte
    assert api._correction(4)[1]["statut"] == "en_attente"


def test_correction_decidee_dans_la_console(api, bot):
    suivi = sb.Suivi()
    run(sb.verifier(bot, api, suivi, CHAT))
    run(api.valider(3, "technicien"))
    run(sb.verifier(bot, api, suivi, CHAT))
    assert [e.message_id for e in bot.editions] == [101]
    assert DNS in bot.editions[0].texte and "Appliquée, panne résolue" in bot.editions[0].texte
    assert list(suivi.messages) == [4]


def test_apres_un_redemarrage_seule_la_correction_en_attente_est_renvoyee(api, bot):
    run(api.valider(3, "technicien"))
    assert run(sb.verifier(bot, api, sb.Suivi(), CHAT)) == 1
    assert FILTRAGE in bot.envois[0].texte and callbacks(bot.envois[0]) == ["valider:4", "refuser:4"]


def test_telegram_coupe_entre_les_deux_messages(api):
    class BotCoupe(FauxBot):
        coupe = True

        async def send_message(self, *args, **kwargs):
            if self.envois and self.coupe:
                raise TelegramError("réseau coupé")
            return await super().send_message(*args, **kwargs)

    bot, suivi = BotCoupe(), sb.Suivi()
    with pytest.raises(TelegramError):
        run(sb.verifier(bot, api, suivi, CHAT))
    bot.coupe = False
    assert run(sb.verifier(bot, api, suivi, CHAT)) == 1      # le premier n'est pas renvoyé
    assert [callbacks(e)[0] for e in bot.envois] == ["valider:3", "valider:4"]
