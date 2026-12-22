"""Liste de problèmes à choisir, et messages qui ne parlent pas d'une panne."""
import asyncio
from types import SimpleNamespace

import pytest

import bot as appli
import shield_bot as sb
from tests.test_signalement import (EMPLOYE, INCONNU, TECH, WOLOF, Clic, Message, cliquer, ctx,  # noqa: F401
                                    ecrire, run)


def boutons(clavier):
    return [b.callback_data for ligne in clavier.inline_keyboard for b in ligne]


def choisir(ctx, cle, chat_id=EMPLOYE):  # noqa: F811
    q = Clic(f"probleme:{cle}", chat_id)
    run(appli.bouton_probleme(SimpleNamespace(callback_query=q), ctx))
    return q


@pytest.mark.parametrize("texte", ["idiot", "merci", "bonjour", "tu es bête", "ça marche", "ok",
                                   "Jërëjëf", "raconte une blague", "?", "🤣🤣", "visite", "parasite"])
def test_hors_sujet_propose_la_liste(ctx, texte):  # noqa: F811
    reponse, clavier = ecrire(ctx, EMPLOYE, texte).reponses[0]
    assert "seulement des pannes" in reponse and "Est-ce une panne" not in reponse
    assert boutons(clavier) == ["probleme:injoignable", "probleme:adresse", "probleme:charge",
                                "probleme:lent", "probleme:autre", "probleme:aucun"]
    assert ctx.bot_data["api"].appels == [] and ctx.bot_data["suivi"].brouillons == {}


@pytest.mark.parametrize("texte", [
    "le site ne s'ouvre plus", "Problème DNS", "INTERNET est coupé", "le réseau est lent",
    "ça ne marche pas", "ça marche plus", "rien ne fonctionne  plus", "impossible, page blanche",
    WOLOF, "Sit bi ubbikuwul", "Sit bi dafa yeex", "am na jafe-jafe"])
def test_vraie_panne_demande_confirmation(ctx, texte):  # noqa: F811
    reponse, clavier = ecrire(ctx, EMPLOYE, texte).reponses[0]
    assert "Est-ce une panne" in reponse
    assert boutons(clavier) == ["signaler:oui", "signaler:non"]


@pytest.mark.parametrize("cle", list(sb.PROBLEMES))
@pytest.mark.parametrize("chat_id", [EMPLOYE, TECH])
def test_choix_lance_l_enquete(ctx, cle, chat_id):  # noqa: F811
    choisir(ctx, cle, chat_id)
    assert ctx.bot_data["api"].appels == [("alerter", sb.PROBLEMES[cle][1])]
    assert "bien reçu" in ctx.bot.editions[-1].texte
    choisir(ctx, cle, chat_id)   # double clic : pas de deuxième enquête
    assert len(ctx.bot_data["api"].appels) == 1


def test_autre_probleme_accepte_tout_texte(ctx):  # noqa: F811
    choisir(ctx, "autre")
    assert "Écris ton problème" in ctx.bot.editions[-1].texte and ctx.bot_data["api"].appels == []
    assert "Est-ce une panne" in ecrire(ctx, EMPLOYE, "mon écran est noir").reponses[0][0]
    cliquer(ctx, "signaler:oui", EMPLOYE)
    assert ctx.bot_data["api"].appels == [("alerter", "mon écran est noir")]
    # Une seule fois : le message suivant est de nouveau trié
    assert "seulement des pannes" in ecrire(ctx, EMPLOYE, "merci").reponses[0][0]


def test_aucun_probleme(ctx):  # noqa: F811
    choisir(ctx, "autre")
    choisir(ctx, "aucun")
    assert "rien n'est signalé" in ctx.bot.editions[-1].texte
    assert ctx.bot_data["suivi"].a_decrire == set() and ctx.bot_data["api"].appels == []


def test_inconnu_ne_peut_pas_choisir(ctx):  # noqa: F811
    assert "pas autorisé" in choisir(ctx, "lent", INCONNU).reponses[0]
    assert "pas autorisé" in ecrire(ctx, INCONNU, "idiot").reponses[0][0]
    assert ctx.bot_data["api"].appels == [] and ctx.bot.editions == []


def test_panne_seul_et_start_montrent_la_liste(ctx):  # noqa: F811
    for commande in (appli.cmd_panne, appli.cmd_start):
        for chat_id, attendu in ((EMPLOYE, True), (INCONNU, False)):
            recu = []

            async def reply_text(texte, parse_mode=None, reply_markup=None):
                recu.append(reply_markup)
            m = SimpleNamespace(reply_text=reply_text)
            run(commande(SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id),
                                         effective_message=m), ctx))
            assert (recu[0] is not None) is attendu


def test_deux_clics_en_meme_temps(ctx):  # noqa: F811
    api, suivi = ctx.bot_data["api"], ctx.bot_data["suivi"]
    appels = []

    async def alerter(message):
        appels.append(message)
        await asyncio.sleep(0.01)
        return 7
    api.alerter = alerter

    async def deux():
        return await asyncio.gather(*(sb.signaler(api, suivi, EMPLOYE, "Le site est lent")
                                      for _ in range(2)))
    reponses = run(deux())
    assert len(appels) == 1 and "encore en cours" in reponses[1] and suivi.envois == set()
