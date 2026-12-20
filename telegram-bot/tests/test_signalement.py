"""Panne signalée par un employé depuis Telegram, en français ou en wolof."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from telegram.error import Forbidden

import bot as appli
import shield_bot as sb
from tests.conftest import FausseApi, FauxBot, incident_dns

TECH, EMPLOYE, INCONNU = 123456789, 555, 999
WOLOF = "Mënuma ubbi sit web bi"


def run(coro):
    return asyncio.run(coro)


class Message:
    def __init__(self, chat_id, texte=""):
        self.chat, self.text, self.reponses = SimpleNamespace(id=chat_id), texte, []

    async def reply_text(self, texte, parse_mode=None, reply_markup=None):
        self.reponses.append((texte, reply_markup))
        return SimpleNamespace(message_id=50)


class Clic:
    def __init__(self, data, chat_id):
        self.data, self.reponses = data, []
        self.message = SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=50)
        self.from_user = SimpleNamespace(full_name="Employé")

    async def answer(self, texte=None, show_alert=False):
        self.reponses.append(texte)


@pytest.fixture
def ctx():
    return SimpleNamespace(bot=FauxBot(), args=[], bot_data={
        "config": sb.Config(token="x", chat_id=TECH, chats_employes=frozenset({EMPLOYE})),
        "api": FausseApi(), "suivi": sb.Suivi()})


def ecrire(ctx, chat_id, texte):
    m = Message(chat_id, texte)
    run(appli.message_libre(SimpleNamespace(effective_chat=m.chat, effective_message=m), ctx))
    return m


def cliquer(ctx, data, chat_id):
    q = Clic(data, chat_id)
    run(appli.bouton_signaler(SimpleNamespace(callback_query=q), ctx))
    return q


def test_liste_des_employes():
    c = sb.Config.depuis_env({"TELEGRAM_CHAT_ID": "1", "TELEGRAM_CHATS_EMPLOYES": "2, 3;-4"})
    assert c.chats_employes == {2, 3, -4}
    assert [c.peut_signaler(x) for x in (1, 2, -4, 5)] == [True, True, True, False]
    assert not sb.Config.depuis_env({}).peut_signaler(5)
    with pytest.raises(sb.ConfigErreur, match="TELEGRAM_CHATS_EMPLOYES"):
        sb.Config.depuis_env({"TELEGRAM_CHATS_EMPLOYES": "@moi"})


def test_message_libre_attend_la_confirmation(ctx):
    m = ecrire(ctx, EMPLOYE, WOLOF)
    assert m.reponses[0][1] is not None and ctx.bot_data["api"].appels == []
    cliquer(ctx, "signaler:oui", EMPLOYE)
    assert ctx.bot_data["api"].appels == [("alerter", WOLOF)]
    assert "jot nañu" in ctx.bot.editions[-1].texte and "bien reçu" in ctx.bot.editions[-1].texte
    cliquer(ctx, "signaler:oui", EMPLOYE)   # double clic : pas de deuxième enquête
    assert len(ctx.bot_data["api"].appels) == 1


def test_non_ne_signale_rien(ctx):
    ecrire(ctx, EMPLOYE, "merci")
    cliquer(ctx, "signaler:non", EMPLOYE)
    assert ctx.bot_data["api"].appels == []
    assert "rien n'est signalé" in ctx.bot.editions[-1].texte


def test_inconnu_refuse_partout(ctx):
    assert "pas autorisé" in ecrire(ctx, INCONNU, WOLOF).reponses[0][0]
    m, ctx.args = Message(INCONNU), WOLOF.split()
    run(appli.cmd_panne(SimpleNamespace(effective_chat=m.chat, effective_message=m), ctx))
    assert "pas autorisé" in m.reponses[0][0]
    assert "pas autorisé" in cliquer(ctx, "signaler:oui", INCONNU).reponses[0]
    assert ctx.bot_data["api"].appels == []


def test_employe_ne_peut_pas_valider(ctx):
    ctx.bot_data["api"] = FausseApi(incident_dns())
    q = Clic("valider:3", EMPLOYE)
    run(appli.bouton(SimpleNamespace(callback_query=q), ctx))
    assert ctx.bot_data["api"].appels == [] and "pas autorisé" in q.reponses[0]


def test_commande_panne_et_un_seul_signalement(ctx):
    m, ctx.args = Message(EMPLOYE), WOLOF.split()
    maj = SimpleNamespace(effective_chat=m.chat, effective_message=m)
    run(appli.cmd_panne(maj, ctx))
    run(appli.cmd_panne(maj, ctx))
    assert ctx.bot_data["api"].appels == [("alerter", WOLOF)]
    assert "encore en cours" in m.reponses[1][0]


def test_message_vide_trop_long_ou_api_en_panne(ctx):
    api, suivi = ctx.bot_data["api"], ctx.bot_data["suivi"]
    assert "Décris" in run(sb.signaler(api, suivi, EMPLOYE, "  "))
    assert "trop long" in run(sb.signaler(api, suivi, EMPLOYE, "a" * 501))
    assert api.appels == []
    api.panne = True
    assert "injoignable" in run(sb.signaler(api, suivi, EMPLOYE, WOLOF))
    assert suivi.signalements == {}


def test_employe_tenu_au_courant_jusqu_a_la_reparation(ctx):
    api, suivi, bot = ctx.bot_data["api"], ctx.bot_data["suivi"], ctx.bot
    run(sb.signaler(api, suivi, EMPLOYE, WOLOF))
    suivre = lambda: run(sb.prevenir_employes(bot, api, suivi, TECH))  # noqa: E731
    suivre()
    assert bot.envois == []                       # enquête en cours
    api.donnees[1] = incident_dns(id_=1)
    suivre(); suivre()                            # noqa: E702  une seule annonce
    assert len(bot.envois) == 1 and "technicien doit valider" in bot.envois[0].texte
    run(api.valider(3, "Daniel"))
    suivre(); suivre()                            # noqa: E702
    assert len(bot.envois) == 2 and "C'est réparé" in bot.envois[1].texte
    assert {e.chat_id for e in bot.envois} == {EMPLOYE} and bot.envois[1].boutons is None
    assert suivi.signalements == {} and suivi.attente_dite == set()


@pytest.mark.parametrize("statut", ["diagnostique", "echec", "incomplet"])
def test_jamais_repare_si_ce_n_est_pas_vrai(ctx, statut):
    api, suivi = ctx.bot_data["api"], ctx.bot_data["suivi"]
    run(sb.signaler(api, suivi, EMPLOYE, WOLOF))
    api.donnees[1]["statut"] = statut
    run(sb.prevenir_employes(ctx.bot, api, suivi, TECH))
    assert "pas encore réglé" in ctx.bot.envois[0].texte and suivi.signalements == {}


def test_employe_qui_bloque_le_bot(ctx):
    api, suivi = ctx.bot_data["api"], ctx.bot_data["suivi"]
    run(sb.signaler(api, suivi, EMPLOYE, WOLOF))
    api.donnees[1]["statut"] = "echec"

    async def bloque(*a, **k):
        raise Forbidden("bot was blocked by the user")
    ctx.bot.send_message = bloque
    run(sb.prevenir_employes(ctx.bot, api, suivi, TECH))
    assert suivi.signalements == {}


def test_technicien_voit_l_original_et_la_traduction():
    inc = incident_dns()
    inc["alerte"] = WOLOF
    inc["diagnostic"] = "ALERTE EN FRANÇAIS : je n'arrive pas à ouvrir le site\n" + inc["diagnostic"]
    t = sb.texte_incident(inc)
    assert WOLOF in t and "Compris par l'agent :</b> je n'arrive pas" in t
    assert "Cause probable :</b> le service dnsmasq" in t


def test_source_telegram_envoyee_a_l_api():
    recu = []

    def repondre(requete):
        recu.append(requete.content.decode())
        return httpx.Response(202, json={"incident_id": 12})

    async def essai():
        api = sb.ApiAgent("http://x", transport=httpx.MockTransport(repondre))
        try:
            return await api.alerter(WOLOF)
        finally:
            await api.fermer()
    assert run(essai()) == 12 and "telegram" in recu[0]


# --- tout va bien, ou limite gratuite de l'IA (incident 53) ---------------------
def appel(outil, succes=1, **sortie):
    return {"outil": outil, "succes": succes, "sortie": json.dumps(sortie)}


PING = appel("ping", verdict="joignable", perte_pct=0.0)
DNS = appel("dns_lookup", verdict="ok")
WEB = appel("scan_ports", ip="172.20.0.10", ports=[{"port": 80, "etat": "ouvert"}])
RIEN = ("ALERTE EN FRANÇAIS : le site ne marche plus\nCAUSE PROBABLE : Aucune panne détectée\n"
        "PREUVES : ping, DNS et port 80 bons\nCORRECTION PROPOSÉE : aucune")


def incident_sain(**k):
    return {"id": 1, "alerte": "Le site ne marche plus", "statut": "diagnostique",
            "diagnostic": RIEN, "corrections": [], "etapes": [],
            "appels_outils": [PING, DNS, WEB], **k}


def prevenu(ctx, inc):
    """Ce que l'employé reçoit quand l'enquête se termine ainsi."""
    run(sb.signaler(ctx.bot_data["api"], ctx.bot_data["suivi"], EMPLOYE, inc["alerte"]))
    ctx.bot_data["api"].donnees[1] = inc
    run(sb.prevenir_employes(ctx.bot, ctx.bot_data["api"], ctx.bot_data["suivi"], TECH))
    assert ctx.bot_data["suivi"].signalements == {}
    return ctx.bot.envois[-1].texte


def test_aucune_panne_tout_est_correct(ctx):
    texte = prevenu(ctx, incident_sain())
    assert "Tout est correct, aucune panne trouvée" in texte and "Lépp baax na" in texte
    tech = sb.texte_incident(incident_sain())
    assert tech.startswith("✅") and "Tout est correct" in tech and "port 80 bons" in tech


@pytest.mark.parametrize("change", [
    {"appels_outils": []},
    {"appels_outils": [PING, DNS]},
    {"appels_outils": [appel("ping", verdict="degrade"), DNS, WEB]},
    {"appels_outils": [PING, appel("dns_lookup", verdict="echec"), WEB]},
    {"appels_outils": [PING, DNS, appel("scan_ports", ip="172.20.0.10",
                                        ports=[{"port": 80, "etat": "filtre"}])]},
    {"appels_outils": [PING, DNS, {"outil": "scan_ports", "succes": 1, "sortie": "{coupé"}]},
    {"diagnostic": "CAUSE PROBABLE : dnsmasq arrêté\nCORRECTION PROPOSÉE : aucune"},
    {"diagnostic": RIEN.replace(": aucune", ": redémarrer target-web")},
    {"statut": "incomplet"},
])
def test_jamais_tout_est_correct_dans_le_doute(ctx, change):
    inc = incident_sain(**change)
    assert "pas encore réglé" in prevenu(ctx, inc)
    assert "Tout est correct" not in sb.texte_incident(inc)


@pytest.mark.parametrize("fin, delai", [("réessayer dans 31 s, ou passer", "dans 31 s"),
                                        ("réessayer plus tard, ou passer", "plus tard")])
def test_limite_gratuite_expliquee(ctx, fin, delai):
    inc = incident_sain(statut="echec", diagnostic=None, etapes=[
        {"type": "erreur", "contenu": "ErreurGroq : limite gratuite de Groq atteinte "
                                      f"(requêtes ou jetons) : {fin}"}])
    texte = prevenu(ctx, inc)
    assert "limite gratuite" in texte and "pas encore réglé" not in texte
    assert f"réessayer {delai}" in sb.texte_incident(inc)
