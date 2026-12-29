"""Le bot comprend ce qu'on lui demande : réparer (et quoi), signaler, ou rien à voir."""
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

import bot as appli
import comprendre as cp
import shield_bot as sb
from tests.conftest import FausseApi, incident_dns
from tests.test_signalement import (EMPLOYE, INCONNU, TECH, Clic, cliquer, ctx,  # noqa: F401
                                    ecrire, run)


def boutons(clavier):
    return [b.callback_data for ligne in clavier.inline_keyboard for b in ligne] if clavier else []


def double_panne():
    inc = incident_dns()
    inc["corrections"].append({**inc["corrections"][0], "id": 4, "cible": "target-web", "port": 80,
                               "action": "supprimer_regle_filtrage"})
    return inc


def choisir(ctx, data, chat_id=TECH):  # noqa: F811
    q = Clic(data, chat_id)
    run(appli.bouton_corriger(SimpleNamespace(callback_query=q), ctx))
    return q


# --- Règles locales : phrases claires, sans IA -----------------------------
@pytest.mark.parametrize("texte, panne", [
    ("Corrige la panne du DNS", "adresse"), ("répare le serveur dns", "adresse"),
    ("Redémarre dnsmasq", "adresse"), ("Tu peux corriger la lenteur du site ?", "lent"),
    ("débloque le port 80", "charge"), ("Relance le serveur web", "injoignable"),
    ("Corrige la panne", None), ("Répare tout", None), ("CORRIGE", None),
    ("Valide la correction", None), ("répare le site stp", None),
    ("le site ne marche pas, répare-le", None), ("Règle le problème", None),
    ("corrige le DNS et la lenteur", None)])
def test_demande_de_reparation(texte, panne):
    assert cp.comprendre(texte) == cp.Compris(cp.CORRIGER, panne)


@pytest.mark.parametrize("texte, panne", [
    ("Le site ne s'ouvre plus", None), ("Rien ne s'affiche", None), ("Le site est très lent", "lent"),
    ("web.lab.local est introuvable", "adresse"), ("Le serveur DNS ne répond plus", "adresse"),
    ("Le site ne répond plus", "injoignable"), ("La page ne charge pas", "charge"),
    ("Je n'arrive plus à ouvrir le site", None), ("Sit bi dafa yeex", "lent"),
    ("Mënuma ubbi sit web bi", None), ("Sit bi tontuwul", "injoignable")])
def test_panne_signalee(texte, panne):
    assert cp.comprendre(texte) == cp.Compris(cp.SIGNALER, panne)


@pytest.mark.parametrize("texte", ["merci", "Bonjour", "ok", "?", "🤣🤣", "123", "Ne répare rien",
                                   "surtout pas réparer le site"])
def test_hors_sujet_sans_deranger_l_ia(ctx, texte):  # noqa: F811
    assert "seulement des pannes" in ecrire(ctx, TECH, texte).reponses[0][0]
    assert ctx.bot_data["api"].demandes_ia == []


@pytest.mark.parametrize("texte", ["Le site est très beau", "C'est quoi le wifi ?",
                                   "Quel est le prix d'internet ?", "Répare ma voiture",
                                   "Raconte-moi une blague", "Qui a gagné le match ?"])
def test_les_regles_hesitent(texte):
    assert cp.comprendre(texte).sur is False


# --- L'IA tranche les phrases douteuses --------------------------------------
@pytest.mark.parametrize("ia, attendu", [
    ({"intention": "hors_sujet", "panne": None}, "seulement des pannes"),
    ({"intention": "corriger", "panne": "adresse"}, "L'adresse du site est introuvable")])
def test_avis_de_l_ia(ctx, ia, attendu):  # noqa: F811
    ctx.bot_data["api"].ia = ia
    assert attendu in ecrire(ctx, TECH, "Le site est très beau").reponses[0][0]
    assert ctx.bot_data["api"].appels == []


@pytest.mark.parametrize("panne, attendu", [("lent", "🐢 Le site est très lent"),
                                            (None, "il y a un problème à vérifier")])
def test_l_ia_reconnait_une_panne(ctx, panne, attendu):  # noqa: F811
    ctx.bot_data["api"].ia = {"intention": "signaler", "panne": panne}
    reponse, clavier = ecrire(ctx, TECH, "La page est toute bizarre").reponses[0]
    assert f"J'ai compris : <b>{attendu}</b>" in reponse and clavier is None
    assert ctx.bot_data["api"].appels == [("alerter", "La page est toute bizarre")]


@pytest.mark.parametrize("ia", [None, {}, [], "corriger", {"intention": "valider", "panne": None},
                                {"intention": None}])
def test_sans_ia_ou_avis_illisible_le_tri_d_avant(ctx, ia):  # noqa: F811
    ctx.bot_data["api"].ia = ia
    reponse, clavier = ecrire(ctx, TECH, "Le site est très beau").reponses[0]
    assert "pas sûr" in reponse and "probleme:lent" in boutons(clavier)
    assert "seulement des pannes" in ecrire(ctx, TECH, "Qui a gagné le match ?").reponses[0][0]


def test_panne_inventee_par_l_ia_ignoree():
    assert cp.lire_avis({"intention": "corriger", "panne": "rm -rf"}) == cp.Compris(cp.CORRIGER)


def test_inconnu_ne_depense_pas_l_ia(ctx):  # noqa: F811
    assert "pas autorisé" in ecrire(ctx, INCONNU, "Le site est très beau").reponses[0][0]
    assert ctx.bot_data["api"].demandes_ia == []


# --- Quelle panne corriger ----------------------------------------------------
@pytest.mark.parametrize("texte", ["Corrige la panne du DNS", "Corrige la panne"])
def test_une_seule_reparation_en_attente(ctx, texte):  # noqa: F811
    ctx.bot_data["api"] = FausseApi(incident_dns())
    reponse, clavier = ecrire(ctx, TECH, texte).reponses[0]
    assert "Redémarrer le service DNS" in reponse and "sans ton clic" in reponse
    assert boutons(clavier) == ["valider:3", "refuser:3"]
    assert ctx.bot_data["api"].appels == []   # rien n'est réparé sans clic


def test_deux_reparations_laquelle(ctx):  # noqa: F811
    ctx.bot_data["api"] = FausseApi(double_panne())
    reponse, clavier = ecrire(ctx, TECH, "Corrige la panne").reponses[0]
    assert "Laquelle ?" in reponse
    assert boutons(clavier) == ["corriger:3", "corriger:4", "corriger:non"]
    choisir(ctx, "corriger:4")
    assert "règle de filtrage" in ctx.bot.editions[-1].texte
    assert boutons(ctx.bot.editions[-1].boutons) == ["valider:4", "refuser:4"]
    choisir(ctx, "corriger:non")
    assert "je ne répare rien" in ctx.bot.editions[-1].texte
    assert ctx.bot_data["api"].appels == []


def test_la_bonne_reparation_parmi_deux(ctx):  # noqa: F811
    ctx.bot_data["api"] = FausseApi(double_panne())
    assert boutons(ecrire(ctx, TECH, "répare le dns").reponses[0][1]) == ["valider:3", "refuser:3"]
    assert boutons(ecrire(ctx, TECH, "débloque le port 80").reponses[0][1]) == ["valider:4",
                                                                             "refuser:4"]


def test_autre_panne_que_celle_en_attente(ctx):  # noqa: F811
    ctx.bot_data["api"] = FausseApi(incident_dns())
    reponse, clavier = ecrire(ctx, TECH, "corrige la lenteur").reponses[0]
    assert "Aucune réparation prête" in reponse
    assert boutons(clavier) == ["corriger:3", "corriger:non"]


def test_rien_en_attente_on_propose_de_chercher(ctx):  # noqa: F811
    reponse, clavier = ecrire(ctx, TECH, "Corrige la panne du DNS").reponses[0]
    assert "je dois d'abord trouver la panne" in reponse
    assert boutons(clavier) == ["signaler:oui", "signaler:non"] and ctx.bot_data["api"].appels == []
    cliquer(ctx, "signaler:oui", TECH)
    assert ctx.bot_data["api"].appels == [("alerter", sb.PROBLEMES["adresse"][1])]


def test_rien_en_attente_et_panne_non_dite(ctx):  # noqa: F811
    reponse, clavier = ecrire(ctx, TECH, "Corrige la panne").reponses[0]
    assert "Quelle panne" in reponse and "probleme:lent" in boutons(clavier)


@pytest.mark.parametrize("cree_le, attendu", [
    (datetime.now(timezone.utc).isoformat(), "est en cours"),
    ("2026-12-19T10:04:12+00:00", "je dois d'abord trouver"),   # enquête coupée : ne bloque pas
    (None, "je dois d'abord trouver")])
def test_enquete_en_cours(ctx, cree_le, attendu):  # noqa: F811
    inc = {**incident_dns(statut="en_cours"), "corrections": [], "cree_le": cree_le}
    ctx.bot_data["api"] = FausseApi(inc)
    assert attendu in ecrire(ctx, TECH, "Corrige la panne").reponses[0][0]


def test_employe_ne_voit_jamais_les_reparations(ctx):  # noqa: F811
    ctx.bot_data["api"] = FausseApi(double_panne())
    reponse, clavier = ecrire(ctx, EMPLOYE, "Corrige la panne du DNS").reponses[0]
    assert "Seul le technicien" in reponse and boutons(clavier) == ["signaler:oui", "signaler:non"]
    assert "Seul le technicien" in choisir(ctx, "corriger:3", EMPLOYE).reponses[0]
    assert ctx.bot.editions == [] and ctx.bot_data["api"].appels == []


def test_api_injoignable(ctx):  # noqa: F811
    ctx.bot_data["api"].panne = True
    assert "ne répond pas" in ecrire(ctx, TECH, "Corrige la panne").reponses[0][0]
    choisir(ctx, "corriger:3")
    assert "ne répond pas" in ctx.bot.editions[-1].texte


@pytest.mark.parametrize("decide_le, texte, attendu", [
    (datetime.now(timezone.utc).isoformat(), "Corrige la panne du DNS", "déjà réparé (incident n° 7)"),
    (datetime.now(timezone.utc).isoformat(), "Corrige la panne", "déjà réparé (incident n° 7)"),
    (datetime.now(timezone.utc).isoformat(), "Corrige la lenteur", "je dois d'abord trouver"),
    ("2026-12-19T10:05:01+00:00", "Corrige la panne du DNS", "je dois d'abord trouver")])
def test_reparee_a_l_instant(ctx, decide_le, texte, attendu):  # noqa: F811
    inc = incident_dns(statut="resolu", statut_correction="resolue")
    inc["corrections"][0]["decide_le"] = decide_le
    ctx.bot_data["api"] = FausseApi(inc)
    assert attendu in ecrire(ctx, TECH, texte).reponses[0][0]


def test_boutons_courts():
    textes = [b.text for ligne in sb.clavier_recherche().inline_keyboard for b in ligne]
    assert max(map(len, textes)) <= 16


def test_reparation_deja_traitee(ctx):  # noqa: F811
    ctx.bot_data["api"] = FausseApi(incident_dns(statut="resolu", statut_correction="resolue"))
    choisir(ctx, "corriger:3")
    assert "déjà été traitée" in ctx.bot.editions[-1].texte


def test_valider_depuis_le_message_demande_ferme_aussi_l_original(ctx):  # noqa: F811
    api, suivi, bot = FausseApi(incident_dns()), ctx.bot_data["suivi"], ctx.bot
    run(sb.verifier(bot, api, suivi, TECH))                      # message d'origine : 101
    run(sb.decider(bot, api, suivi, TECH, 500, "valider", 3, "Daniel"))
    assert bot.editions[-1].message_id == 500 and bot.editions[-1].boutons is None
    run(sb.verifier(bot, api, suivi, TECH))
    assert bot.editions[-1].message_id == 101 and bot.editions[-1].boutons is None
    assert suivi.messages == {} and [a[0] for a in api.appels] == ["valider"]


@pytest.mark.parametrize("action, cible, attendu", [
    ("redemarrer_conteneur", "target-dns", {"adresse"}),
    ("redemarrer_conteneur", "target-web", {"injoignable"}),
    ("supprimer_netem", "target-web", {"lent"}), ("inconnue", "x", set())])
def test_familles(action, cible, attendu):
    assert cp.familles({"action": action, "cible": cible}) == attendu


def test_demande_envoyee_a_l_agent():
    vu = []

    def repondre(req):
        vu.append((req.url.path, req.read().decode()))
        return httpx.Response(200, json={"intention": "hors_sujet", "panne": None})

    async def essai():
        api = sb.ApiAgent("http://x", transport=httpx.MockTransport(repondre))
        try:
            return await sb.comprendre(api, "Le site est très beau")
        finally:
            await api.fermer()
    assert run(essai()).intention == cp.HORS_SUJET and vu[0][0] == "/comprendre"


def test_bouton_corriger_branche():
    app = appli.construire_application(sb.Config(token="1:x", chat_id=TECH))
    motifs = [h.pattern.pattern for h in app.handlers[0] if getattr(h, "pattern", None)]
    assert any(m.startswith("^corriger") for m in motifs)


@pytest.mark.parametrize("texte, attendu", [
    ("Sit bi ubbikuwul", "le site ne s'ouvre pas"),
    ("le site ne s'ouvre plus", "le site ne s'ouvre pas"),
    ("je n'arrive pas à ouvrir le site", "le site ne s'ouvre pas"),
    ("Sit bi doxul", "le site ne marche pas"),
    ("le wifi ne marche plus", "la connexion ne marche pas"),
    ("ça ne marche pas", "quelque chose ne marche pas"),
    ("rien ne fonctionne  plus", "quelque chose ne marche pas"),
    ("Internet marche mais le site ne s'ouvre pas", "quelque chose ne s'ouvre pas"),
    ("am na jafe-jafe", "il y a un problème"),
    ("aucun problème", None), ("pas de panne", None),
    ("Sit bi ubbiku na", None), ("le site est très beau", None), ("mon écran est noir", None),
])
def test_redit_le_message_en_clair(texte, attendu):
    assert cp.en_clair(texte) == attendu


@pytest.mark.parametrize("texte", ["aucun problème", "pas de panne", "Il n'y a plus de problème",
                                   "le site n'est plus en panne", "Amul jafe-jafe"])
def test_tout_va_bien_ne_lance_rien(ctx, texte):  # noqa: F811
    assert cp.comprendre(texte) == cp.Compris(cp.HORS_SUJET)
    ecrire(ctx, EMPLOYE, texte)
    assert ctx.bot_data["api"].appels == []


@pytest.mark.parametrize("texte", ["C'est quoi une panne ?", "Tu connais les pannes ?",
                                   "Quelles pannes sais-tu trouver ?", "Sit bi ubbiku na"])
def test_question_ou_bonne_nouvelle_ne_lance_rien_sans_l_ia(ctx, texte):  # noqa: F811
    assert "pas sûr" in ecrire(ctx, EMPLOYE, texte).reponses[0][0]
    assert ctx.bot_data["api"].appels == []


def test_pas_de_probleme_mais_un_vrai_symptome():
    assert cp.comprendre("pas de problème de wifi mais le site est lent").intention == cp.SIGNALER
