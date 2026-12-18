"""Point d'entrée du bot Telegram de SHIELD.

    python bot.py

Variables d'environnement (lues depuis .env par docker compose) :
    TELEGRAM_BOT_TOKEN    jeton donné par BotFather (obligatoire)
    TELEGRAM_CHAT_ID      chat qui reçoit les incidents (envoyer /start au bot pour le connaître)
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
                          ContextTypes)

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
    await message.reply_text(sb.texte_start(chat_id, config.chat_id), parse_mode="HTML")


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
    app.bot_data.update(config=config, api=sb.ApiAgent(config.api_url), suivi=sb.Suivi())
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("etat", cmd_etat))
    app.add_handler(CallbackQueryHandler(bouton))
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
