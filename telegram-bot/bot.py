"""Point d'entrée du bot Telegram de SHIELD.

    python bot.py

Variables d'environnement (lues depuis .env par docker compose) :
    TELEGRAM_BOT_TOKEN    jeton donné par BotFather (obligatoire)
    TELEGRAM_CHAT_ID      chat qui reçoit les incidents (envoyer /start au bot pour le connaître)
    TELEGRAM_CHATS_EMPLOYES  chats autorisés à signaler une panne (nombres séparés par des virgules)
    TELEGRAM_INTERVALLE_S intervalle d'interrogation de l'API, 5 s par défaut
    SHIELD_API_URL        API de l'agent, http://localhost:8000 par défaut

Sans jeton, le bot s'arrête proprement (code 0) : le labo et la console continuent de marcher.
"""
from __future__ import annotations

import logging
import sys

from telegram import Update
from telegram.error import InvalidToken
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

import comprendre as cp
import shield_bot as sb

log = logging.getLogger("shield.telegram")


# --------------------------------------------------------------------------
# Gestionnaires Telegram
# --------------------------------------------------------------------------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: sb.Config = context.bot_data["config"]
    chat, message = update.effective_chat, update.effective_message
    if chat is None or message is None:
        return
    chat_id = chat.id
    log.info("/start reçu du chat %s", chat_id)
    texte = sb.texte_start(chat_id, config.chat_id, chat_id in config.chats_employes)
    if config.peut_signaler(chat_id):
        context.bot_data["suivi"].a_decrire.discard(chat_id)
        await message.reply_text(texte, parse_mode="HTML", reply_markup=sb.clavier_problemes())
    else:
        await message.reply_text(texte, parse_mode="HTML")


async def cmd_etat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: sb.Config = context.bot_data["config"]
    chat, message = update.effective_chat, update.effective_message
    if chat is None or message is None:
        return
    if chat.id != config.chat_id:
        await message.reply_text(
            "Ce chat n'est pas celui de SHIELD. Envoie /start pour connaître son identifiant.")
        return
    api: sb.ApiAgent = context.bot_data["api"]
    await message.reply_text(await sb.texte_etat(api), parse_mode="HTML")


NON_AUTORISE = ("Ce chat n'est pas autorisé à signaler une panne. Envoie /start et donne "
                "l'identifiant affiché au technicien.")


async def cmd_panne(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/panne <message> : l'enquête part tout de suite. /panne seul : la liste des problèmes."""
    config: sb.Config = context.bot_data["config"]
    chat, message = update.effective_chat, update.effective_message
    if chat is None or message is None:
        return
    if not config.peut_signaler(chat.id):
        await message.reply_text(NON_AUTORISE)
        return
    context.bot_data["suivi"].a_decrire.discard(chat.id)
    if not context.args:
        await message.reply_text(sb.CHOISIR, reply_markup=sb.clavier_problemes())
        return
    await message.reply_text(
        await sb.signaler(context.bot_data["api"], context.bot_data["suivi"], chat.id,
                          " ".join(context.args or [])), parse_mode="HTML")


async def message_libre(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Texte libre : réparation demandée, panne à signaler, ou hors sujet (liste des problèmes)."""
    config: sb.Config = context.bot_data["config"]
    chat, message = update.effective_chat, update.effective_message
    if chat is None or message is None or not message.text:
        return
    if not config.peut_signaler(chat.id):
        await message.reply_text(NON_AUTORISE)
        return
    suivi: sb.Suivi = context.bot_data["suivi"]
    decrit = chat.id in suivi.a_decrire
    suivi.a_decrire.discard(chat.id)
    compris = None if decrit else await sb.comprendre(context.bot_data["api"], message.text)
    if compris and compris.intention == cp.HORS_SUJET:
        await message.reply_text(sb.HORS_SUJET, reply_markup=sb.clavier_problemes())
        return
    if compris and compris.intention == cp.CORRIGER:
        r = await sb.repondre_reparation(context.bot_data["api"], compris.panne,
                                         chat.id == config.chat_id)
        envoye = await message.reply_text(r.texte, parse_mode="HTML", reply_markup=r.boutons)
        if r.brouillon:
            suivi.brouillons[(chat.id, envoye.message_id)] = r.brouillon
        return
    if compris and not compris.sur:
        await message.reply_text(sb.PAS_SUR, reply_markup=sb.clavier_problemes())
        return
    # Compris, ou décrit après « Autre problème » : l'enquête part tout de suite
    clair = sb.PROBLEMES[compris.panne][0] if compris and compris.panne \
        else cp.en_clair(message.text) or "il y a un problème à vérifier"
    recu = await sb.signaler(context.bot_data["api"], suivi, chat.id, message.text)
    await message.reply_text(f"J'ai compris : <b>{clair}</b>\n\n{recu}", parse_mode="HTML")


async def bouton_probleme(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Choix dans la liste : l'enquête part avec une alerte claire, écrite d'avance."""
    query = update.callback_query
    if query is None or query.message is None:
        return
    config: sb.Config = context.bot_data["config"]
    suivi: sb.Suivi = context.bot_data["suivi"]
    chat_id, message_id = query.message.chat.id, query.message.message_id
    if not config.peut_signaler(chat_id):
        await query.answer("Ce chat n'est pas autorisé à signaler une panne.", show_alert=True)
        return
    await query.answer()
    cle = (query.data or "").partition(":")[2]
    suivi.a_decrire.discard(chat_id)
    if cle == "autre":
        suivi.a_decrire.add(chat_id)
        reponse = sb.DECRIRE
    elif cle in sb.PROBLEMES:
        reponse = await sb.signaler(context.bot_data["api"], suivi, chat_id, sb.PROBLEMES[cle][1])
    else:
        reponse = "D'accord, rien n'est signalé."
    await sb.editer(context.bot, chat_id, message_id, reponse)


async def bouton_signaler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or query.message is None:
        return
    config: sb.Config = context.bot_data["config"]
    suivi: sb.Suivi = context.bot_data["suivi"]
    chat_id, message_id = query.message.chat.id, query.message.message_id
    if not config.peut_signaler(chat_id):
        await query.answer("Ce chat n'est pas autorisé à signaler une panne.", show_alert=True)
        return
    texte = suivi.brouillons.pop((chat_id, message_id), None)   # retiré : un double clic ne compte pas
    await query.answer()
    if query.data == "signaler:non":
        reponse = "D'accord, rien n'est signalé."
    elif texte is None:
        reponse = "Ce message a expiré. Écris ton problème à nouveau."
    else:
        reponse = await sb.signaler(context.bot_data["api"], suivi, chat_id, texte)
    await sb.editer(context.bot, chat_id, message_id, reponse)


async def bouton_corriger(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """« Laquelle ? » : montre la réparation choisie avec ses boutons Valider et Refuser."""
    query = update.callback_query
    if query is None or query.message is None:
        return
    config: sb.Config = context.bot_data["config"]
    chat_id, message_id = query.message.chat.id, query.message.message_id
    if config.chat_id is None or chat_id != config.chat_id:
        await query.answer("Seul le technicien peut choisir une réparation.", show_alert=True)
        return
    await query.answer()
    choix = (query.data or "").partition(":")[2]
    if choix == "non":
        r = sb.Reponse("D'accord, je ne répare rien.")
    else:
        try:
            attente = await sb.en_attente(context.bot_data["api"])
            r = next((sb.montrer_correction(i, c) for i, c in attente if c["id"] == int(choix)),
                     sb.Reponse("Cette réparation n'attend plus : elle a déjà été traitée."))
        except sb.ApiErreur as exc:
            r = sb.Reponse(f"⚠️ {sb._e(exc)}")
    await sb.editer(context.bot, chat_id, message_id, r.texte, r.boutons)


async def bouton(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    config: sb.Config = context.bot_data["config"]
    message = query.message
    # Seul le chat configuré peut décider : le bot est public, n'importe qui peut lui écrire.
    if message is None or config.chat_id is None or message.chat.id != config.chat_id:
        await query.answer("Ce chat n'est pas autorisé à valider les corrections SHIELD.",
                           show_alert=True)
        return
    choix = sb.lire_bouton(query.data)
    if choix is None:
        await query.answer("Bouton inconnu.")
        return
    action, correction_id = choix
    decide_par = sb.nom_validateur(query.from_user)
    log.info("Correction %s : %s par %s", correction_id, action, decide_par)
    await query.answer("Validation envoyée, exécution en cours…" if action == "valider"
                       else "Refus envoyé.")
    notification = await sb.decider(
        context.bot, context.bot_data["api"], context.bot_data["suivi"], config.chat_id,
        message.message_id, action, correction_id, decide_par,
        texte_actuel=getattr(message, "text_html", "") or "")
    log.info("Correction %s : %s", correction_id, notification)


async def job_verifier(context: ContextTypes.DEFAULT_TYPE) -> None:
    config: sb.Config = context.bot_data["config"]
    if config.chat_id is None:
        return
    await sb.verifier(context.bot, context.bot_data["api"], context.bot_data["suivi"],
                      config.chat_id)
    await sb.prevenir_employes(context.bot, context.bot_data["api"], context.bot_data["suivi"],
                               config.chat_id)


# --------------------------------------------------------------------------
# Construction et lancement
# --------------------------------------------------------------------------
def construire_application(config: sb.Config) -> Application:
    async def au_demarrage(app: Application) -> None:
        moi = await app.bot.get_me()
        log.info("Connecté à Telegram en tant que @%s.", moi.username)
        if config.chat_id is None:
            log.warning("TELEGRAM_CHAT_ID est vide : envoie /start au bot @%s dans Telegram pour "
                        "connaître l'identifiant du chat, mets-le dans .env, puis relance "
                        "« docker compose up -d telegram ». En attendant, aucun incident n'est "
                        "envoyé.", moi.username)
            return
        log.info("Incidents envoyés au chat %s, API interrogée toutes les %g s (%s).",
                 config.chat_id, config.intervalle_s, config.api_url)
        if app.job_queue is None:   # extra [job-queue] absent : voir requirements.txt
            log.error("JobQueue indisponible : installe python-telegram-bot[job-queue].")
            return
        app.job_queue.run_repeating(job_verifier, interval=config.intervalle_s, first=2,
                                    name="verifier")

    async def a_l_arret(app: Application) -> None:
        await app.bot_data["api"].fermer()

    app = (ApplicationBuilder().token(config.token)
           .concurrent_updates(True)          # une validation longue ne bloque pas les autres clics
           .post_init(au_demarrage)
           .post_shutdown(a_l_arret)
           .build())
    app.bot_data.update(config=config, api=sb.ApiAgent(config.api_url, jeton=config.jeton_validation), suivi=sb.Suivi())
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("etat", cmd_etat))
    app.add_handler(CommandHandler("panne", cmd_panne))
    app.add_handler(CallbackQueryHandler(bouton_signaler, pattern=r"^signaler:(oui|non)$"))
    app.add_handler(CallbackQueryHandler(bouton_probleme, pattern=r"^probleme:[a-z]+$"))
    app.add_handler(CallbackQueryHandler(bouton_corriger, pattern=r"^corriger:(non|\d{1,9})$"))
    app.add_handler(CallbackQueryHandler(bouton))
    # Texte libre en privé seulement : dans un groupe, les discussions ne sont pas des alertes
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE,
        message_libre))
    return app


def configurer_logs(secret: str) -> None:
    gestionnaire = logging.StreamHandler(sys.stdout)
    gestionnaire.setFormatter(sb.FormatteurMasque(secret, "%(asctime)s %(levelname)s %(name)s : "
                                                          "%(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[gestionnaire], force=True)
    # httpx journalise chaque URL appelée, et l'URL de l'API Telegram contient le jeton.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


def main(env=None) -> int:
    try:
        config = sb.Config.depuis_env(env)
    except sb.ConfigErreur as exc:
        configurer_logs("")
        log.error("%s Le bot Telegram ne démarre pas ; le reste de SHIELD n'est pas touché.", exc)
        return 0
    configurer_logs(config.token)
    if not config.token:
        log.warning("TELEGRAM_BOT_TOKEN est vide : le bot Telegram ne démarre pas. Mets le jeton "
                    "donné par BotFather dans .env puis lance « docker compose up -d telegram ». "
                    "Le labo et la console SHIELD marchent sans lui.")
        return 0
    try:
        app = construire_application(config)
        # bootstrap_retries=-1 : sans Internet au démarrage, le bot réessaie au lieu de planter.
        app.run_polling(allowed_updates=["message", "callback_query"], bootstrap_retries=-1,
                        drop_pending_updates=True)
    except InvalidToken:
        log.error("Telegram refuse le jeton TELEGRAM_BOT_TOKEN. Vérifie la ligne dans .env "
                  "(copie exacte du jeton donné par BotFather, sans espace ni guillemets), puis "
                  "relance « docker compose up -d telegram ».")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
