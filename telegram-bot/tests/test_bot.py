"""Gestionnaires Telegram et démarrage, avec de faux objets Telegram."""
import asyncio
from types import SimpleNamespace

import bot as appli
import shield_bot as sb
from tests.conftest import FauxBot

CHAT = 123456789


class FauxMessage:
    def __init__(self, chat_id, message_id=101):
        self.chat = SimpleNamespace(id=chat_id)
        self.message_id = message_id
        self.text_html = "Incident n° 7"
        self.reponses = []

    async def reply_text(self, texte, parse_mode=None):
        self.reponses.append(texte)


class FausseRequete:
    def __init__(self, data, chat_id):
        self.data = data
        self.message = FauxMessage(chat_id)
        self.from_user = SimpleNamespace(full_name="Daniel N.")
        self.reponses = []

    async def answer(self, texte=None, show_alert=False):
        self.reponses.append(texte)


def contexte(api, chat_id=CHAT):
    return SimpleNamespace(bot=FauxBot(), bot_data={
        "config": sb.Config(token="x", chat_id=chat_id), "api": api,
        "suivi": sb.Suivi(messages={3: (7, 101)})})


def test_start_donne_l_identifiant(api):
    msg = FauxMessage(555)
    maj = SimpleNamespace(effective_chat=msg.chat, effective_message=msg)
    asyncio.run(appli.cmd_start(maj, contexte(api, chat_id=None)))
    assert "TELEGRAM_CHAT_ID=555" in msg.reponses[0]


def test_etat(api):
    msg = FauxMessage(CHAT)
    maj = SimpleNamespace(effective_chat=msg.chat, effective_message=msg)
    asyncio.run(appli.cmd_etat(maj, contexte(api)))
    assert "API de l'agent : OK" in msg.reponses[0] and "n° 7 · À valider" in msg.reponses[0]


def test_bouton_valider(api):
    q = FausseRequete("valider:3", CHAT)
    ctx = contexte(api)
    asyncio.run(appli.bouton(SimpleNamespace(callback_query=q), ctx))
    assert api.appels == [("valider", 3, "Daniel N. (Telegram)")]
    assert q.reponses == ["Validation envoyée, exécution en cours…"]
    assert ctx.bot.editions[0].texte.startswith("Incident n° 7\n\n⏳")
    assert "Appliquée, panne résolue" in ctx.bot.editions[-1].texte


def test_bouton_d_un_autre_chat_refuse(api):
    q = FausseRequete("valider:3", 999)
    ctx = contexte(api)
    asyncio.run(appli.bouton(SimpleNamespace(callback_query=q), ctx))
    assert api.appels == [] and ctx.bot.editions == []
    assert "pas autorisé" in q.reponses[0]


def test_sans_jeton_le_bot_s_arrete_proprement(capsys, monkeypatch):
    construit = []
    monkeypatch.setattr(appli, "construire_application", lambda c: construit.append(c))
    assert appli.main({}) == 0
    assert construit == []
    assert "TELEGRAM_BOT_TOKEN est vide" in capsys.readouterr().out


def test_identifiant_de_chat_invalide(capsys):
    assert appli.main({"TELEGRAM_BOT_TOKEN": "1:A", "TELEGRAM_CHAT_ID": "abc"}) == 0
    assert "doit être un nombre" in capsys.readouterr().out


def test_application_construite_sans_reseau():
    app = appli.construire_application(sb.Config(token="123:ABC", chat_id=CHAT))
    assert {type(h).__name__ for h in app.handlers[0]} == \
        {"CommandHandler", "CallbackQueryHandler", "MessageHandler"}
    assert app.job_queue is not None
    asyncio.run(app.bot_data["api"].fermer())
