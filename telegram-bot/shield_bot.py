"""Bot Telegram de SHIELD : logique testable sans réseau.

Le bot ne parle qu'à l'API de l'agent, comme la console : il lit les incidents
(GET /incidents, GET /incidents/{id}) et relaie la décision humaine
(POST /corrections/{id}/valider ou /refuser). Il n'a ni le socket Docker ni le
jeton de correction.

Les libellés et le découpage du diagnostic reprennent ceux de ui/shield_ui.py :
les deux images sont construites séparément, d'où la copie.
"""
from __future__ import annotations

import html
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest

log = logging.getLogger("shield.telegram")

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


class ConfigErreur(Exception):
    """Configuration inutilisable, avec un message lisible."""


@dataclass
class Config:
    token: str
    chat_id: int | None
    api_url: str = "http://localhost:8000"
    intervalle_s: float = 5.0

    @classmethod
    def depuis_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
        brut = (env.get("TELEGRAM_CHAT_ID") or "").strip()
        chat_id = None
        if brut:
            try:
                chat_id = int(brut)
            except ValueError:
                raise ConfigErreur(
                    "TELEGRAM_CHAT_ID doit être un nombre (par exemple 123456789, ou -100... "
                    "pour un groupe). Envoie /start au bot pour le connaître.") from None
        try:
            intervalle = float(env.get("TELEGRAM_INTERVALLE_S") or 5)
        except ValueError:
            raise ConfigErreur("TELEGRAM_INTERVALLE_S doit être un nombre de secondes.") from None
        return cls(token=token, chat_id=chat_id,
                   api_url=(env.get("SHIELD_API_URL") or "http://localhost:8000").rstrip("/"),
                   intervalle_s=max(intervalle, 1.0))


class FormatteurMasque(logging.Formatter):
    """Remplace le jeton par *** dans tout ce qui est journalisé, traces d'erreur comprises.

    python-telegram-bot met le jeton dans certains messages d'erreur (jeton refusé) et
    httpx dans les URL qu'il journalise : il ne doit jamais apparaître dans les logs.
    """

    def __init__(self, secret: str, fmt: str | None = None):
        super().__init__(fmt)
        self.secret = secret

    def format(self, record: logging.LogRecord) -> str:
        texte = super().format(record)
        return texte.replace(self.secret, "***") if self.secret else texte


# --------------------------------------------------------------------------
# Client de l'API de l'agent
# --------------------------------------------------------------------------


class ApiErreur(Exception):
    """Erreur lisible par un humain, affichée telle quelle dans Telegram."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class ApiAgent:
    def __init__(self, base_url: str, timeout: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout,
                                        transport=transport)

    async def fermer(self) -> None:
        await self.client.aclose()

    async def _requete(self, methode: str, chemin: str, *, timeout: float | None = None,
                       **kwargs: Any) -> Any:
        try:
            r = await self.client.request(methode, chemin, timeout=timeout or self.timeout,
                                          **kwargs)
        except httpx.TimeoutException:
            raise ApiErreur(f"L'API de l'agent n'a pas répondu à temps ({chemin}).") from None
        except httpx.HTTPError:
            raise ApiErreur(f"L'API de l'agent ne répond pas sur {self.base_url}.") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except (ValueError, AttributeError):
                detail = None
            if isinstance(detail, list):  # erreurs de validation FastAPI
                detail = "; ".join(str(d.get("msg", d)) for d in detail)
            raise ApiErreur(detail or f"Erreur {r.status_code} sur {chemin}.", r.status_code)
        return r.json()

    async def sante(self) -> dict:
        return await self._requete("GET", "/sante", timeout=3)

    async def incidents(self, limite: int = 20) -> list[dict]:
        return await self._requete("GET", "/incidents", params={"limite": limite})

    async def incident(self, incident_id: int) -> dict:
        return await self._requete("GET", f"/incidents/{incident_id}")

    async def valider(self, correction_id: int, decide_par: str) -> dict:
        # Exécution par l'injecteur puis re-test : peut prendre plusieurs dizaines de secondes
        return await self._requete("POST", f"/corrections/{correction_id}/valider", timeout=120,
                                   json={"decide_par": decide_par})

    async def refuser(self, correction_id: int, decide_par: str, motif: str = "") -> dict:
        return await self._requete("POST", f"/corrections/{correction_id}/refuser",
                                   json={"decide_par": decide_par, "motif": motif})


# --------------------------------------------------------------------------
# Mise en forme (HTML Telegram)
# --------------------------------------------------------------------------
STATUTS_INCIDENT = {
    "en_cours": "Enquête en cours",
    "diagnostique": "Diagnostiqué",
    "attente_validation": "À valider",
    "resolu": "Résolu",
    "echec": "Échec",
    "incomplet": "Incomplet",
}

STATUTS_CORRECTION = {
    "en_attente": "En attente de validation",
    "refusee": "Refusée",
    "executee": "Exécution en cours",
    "resolue": "Appliquée, panne résolue",
    "echec": "Appliquée, panne toujours présente",
}

ACTIONS = {
    "redemarrer_conteneur": "Redémarrer le conteneur",
    "redemarrer_dnsmasq": "Redémarrer le service DNS (dnsmasq)",
    "supprimer_regle_filtrage": "Supprimer la règle de filtrage",
    "supprimer_netem": "Supprimer la latence et les pertes injectées (netem)",
}

# Statuts d'une correction qui ne bougeront plus
CORRECTION_FINALE = {"refusee", "resolue", "echec"}

_RUBRIQUES = {
    "cause": r"CAUSE PROBABLE",
    "preuves": r"PREUVES",
    "eliminees": r"HYPOTH[ÈE]SES [ÉE]LIMIN[ÉE]ES",
    "correction": r"CORRECTION PROPOS[ÉE]E",
}

LONGUEUR_RUBRIQUE = 500  # un message Telegram fait 4096 caractères au plus


def analyser_diagnostic(texte: str | None) -> dict[str, str]:
    """Découpe le rapport final de l'agent (même règle que la console)."""
    if not texte or not texte.strip():
        return {}
    motif = "|".join(f"(?P<{k}>{v})" for k, v in _RUBRIQUES.items())
    reperes = list(re.finditer(rf"^\s*\**\s*(?:{motif})\s*\**\s*:\s*", texte, re.M | re.I))
    if not reperes:
        return {"cause": texte.strip()}
    res: dict[str, str] = {}
    for i, m in enumerate(reperes):
        fin = reperes[i + 1].start() if i + 1 < len(reperes) else len(texte)
        res[m.lastgroup] = texte[m.end():fin].strip()
    return res


def _court(texte: str | None, n: int = LONGUEUR_RUBRIQUE) -> str:
    texte = " ".join((texte or "").split())
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def _e(texte: Any) -> str:
    return html.escape(str(texte), quote=False)


def _nombre(v: Any) -> str:
    return f"{v:g}".replace(".", ",") if isinstance(v, float) else str(v)


def libelle_action(action: str) -> str:
    return ACTIONS.get(action, action)


def correction_en_attente(inc: dict) -> dict | None:
    return next((c for c in inc.get("corrections") or [] if c.get("statut") == "en_attente"), None)


def derniere_correction(inc: dict) -> dict | None:
    corrections = inc.get("corrections") or []
    return corrections[-1] if corrections else None


def texte_incident(inc: dict) -> str:
    """Message envoyé pour un incident dont l'enquête est terminée."""
    statut = STATUTS_INCIDENT.get(inc.get("statut") or "", inc.get("statut") or "inconnu")
    d = analyser_diagnostic(inc.get("diagnostic"))
    lignes = [f"🚨 <b>Incident n° {_e(inc.get('id'))}</b> · {_e(statut)}",
              "",
              f"<b>Alerte :</b> {_e(_court(inc.get('alerte')))}"]
    if d.get("cause"):
        lignes.append(f"<b>Cause probable :</b> {_e(_court(d['cause']))}")
    if d.get("preuves"):
        lignes.append(f"<b>Preuves :</b> {_e(_court(d['preuves']))}")
    if not d:
        lignes.append("<i>L'agent n'a pas rendu de conclusion.</i>")
    c = derniere_correction(inc)
    if c:
        port = f", port {c['port']}" if c.get("port") else ""
        lignes.append(f"<b>Correction proposée :</b> {_e(libelle_action(c.get('action', '?')))} "
                      f"sur {_e(c.get('cible', '?'))}{_e(port)}")
        if c.get("justification"):
            lignes.append(f"<b>Justification :</b> {_e(_court(c['justification'], 300))}")
    mesure = []
    if inc.get("duree_s") is not None:
        mesure.append(f"diagnostic en {_nombre(inc['duree_s'])} s")
    if inc.get("nb_appels"):
        mesure.append(f"{inc['nb_appels']} appel(s) d'outils")
    if mesure:
        lignes += ["", f"<i>{_e(', '.join(mesure).capitalize())}.</i>"]
    return "\n".join(lignes)


def texte_decision(c: dict) -> str:
    """Ligne ajoutée sous l'incident une fois la correction décidée."""
    statut = c.get("statut")
    libelle = STATUTS_CORRECTION.get(statut or "", statut or "inconnu")
    marque = {"resolue": "✅", "echec": "❌", "refusee": "🚫"}.get(statut or "", "⏳")
    txt = f"{marque} <b>{_e(libelle)}</b>"
    if c.get("decide_par"):
        verbe = "refusée" if statut == "refusee" else "validée"
        txt += f"\nCorrection {verbe} par {_e(c['decide_par'])}"
        if c.get("decide_le"):
            txt += f" à {_e(str(c['decide_le'])[11:19])} (UTC)"
        txt += "."
    return txt


def clavier(correction_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Valider", callback_data=f"valider:{correction_id}"),
        InlineKeyboardButton("❌ Refuser", callback_data=f"refuser:{correction_id}"),
    ]])


def lire_bouton(data: str | None) -> tuple[str, int] | None:
    """'valider:3' -> ('valider', 3) ; None si les données ne viennent pas de nos boutons."""
    m = re.fullmatch(r"(valider|refuser):(\d{1,9})", data or "")
    return (m.group(1), int(m.group(2))) if m else None


def nom_validateur(utilisateur: Any) -> str:
    nom = (getattr(utilisateur, "full_name", None) or "").strip() or "inconnu"
    return f"{nom} (Telegram)"[:80]


# --------------------------------------------------------------------------
# Suivi des incidents
# --------------------------------------------------------------------------


@dataclass
class Suivi:
    """Ce que le bot a déjà envoyé (en mémoire : un redémarrage renvoie les corrections en attente)."""
    vus: set[int] = field(default_factory=set)
    # correction_id -> (incident_id, message_id) des messages qui portent encore les boutons
    messages: dict[int, tuple[int, int]] = field(default_factory=dict)
    # correction_id -> incident_id de toutes les corrections envoyées (pour relire après un clic)
    incidents_des_corrections: dict[int, int] = field(default_factory=dict)
    demarre: bool = False
    api_ok: bool = True


async def editer(bot: Any, chat_id: int, message_id: int, texte: str,
                 boutons: InlineKeyboardMarkup | None = None) -> None:
    try:
        await bot.edit_message_text(texte, chat_id=chat_id, message_id=message_id,
                                    parse_mode="HTML", reply_markup=boutons)
    except BadRequest as exc:  # « message is not modified », message supprimé...
        log.info("Message %s non modifié : %s", message_id, exc)


async def verifier(bot: Any, api: ApiAgent, suivi: Suivi, chat_id: int) -> int:
    """Un passage : envoie les incidents terminés pas encore envoyés, et met à jour les
    messages dont la correction a été décidée ailleurs (console, curl).

    Renvoie le nombre de messages envoyés.
    """
    try:
        incidents = await api.incidents(20)
    except ApiErreur as exc:
        if suivi.api_ok:
            log.warning("%s Nouvel essai toutes les quelques secondes.", exc)
        suivi.api_ok = False
        return 0
    if not suivi.api_ok:
        log.info("L'API de l'agent répond de nouveau.")
    suivi.api_ok = True

    if not suivi.demarre:
        # Au démarrage, on n'inonde pas le chat avec l'historique : seuls les incidents qui
        # attendent encore une décision sont envoyés.
        for inc in incidents:
            if inc.get("statut") not in ("en_cours", "attente_validation"):
                suivi.vus.add(inc["id"])
        suivi.demarre = True

    envoyes = 0
    for resume in sorted(incidents, key=lambda i: i["id"]):
        if resume["id"] in suivi.vus or resume.get("statut") == "en_cours":
            continue
        try:
            inc = await api.incident(resume["id"])
        except ApiErreur as exc:
            log.warning("Incident %s illisible : %s", resume["id"], exc)
            continue
        if inc.get("statut") == "en_cours":
            continue
        attente = correction_en_attente(inc)
        texte = texte_incident(inc)
        if not attente and derniere_correction(inc):
            texte += "\n\n" + texte_decision(derniere_correction(inc))
        msg = await bot.send_message(chat_id, texte, parse_mode="HTML",
                                     reply_markup=clavier(attente["id"]) if attente else None)
        if attente:
            suivi.messages[attente["id"]] = (inc["id"], msg.message_id)
            suivi.incidents_des_corrections[attente["id"]] = inc["id"]
        suivi.vus.add(inc["id"])
        envoyes += 1

    # Corrections décidées hors de Telegram : on retire les boutons et on affiche le résultat
    for correction_id, (incident_id, message_id) in list(suivi.messages.items()):
        try:
            inc = await api.incident(incident_id)
        except ApiErreur:
            continue
        c = next((c for c in inc.get("corrections") or [] if c.get("id") == correction_id), None)
        if c is None or c.get("statut") not in CORRECTION_FINALE:
            continue
        suivi.messages.pop(correction_id, None)
        await editer(bot, chat_id, message_id, texte_incident(inc) + "\n\n" + texte_decision(c))
    return envoyes


async def decider(bot: Any, api: ApiAgent, suivi: Suivi, chat_id: int, message_id: int,
                  action: str, correction_id: int, decide_par: str,
                  texte_actuel: str = "") -> str:
    """Relaie un clic sur Valider ou Refuser à l'API et réécrit le message.

    Renvoie le court texte à afficher en notification dans Telegram.
    """
    incident_id = suivi.messages.pop(correction_id, (None, None))[0]
    if incident_id is None:
        incident_id = suivi.incidents_des_corrections.get(correction_id)
    if action == "valider":
        attente = (f"⏳ Correction validée par {_e(decide_par)} : exécution puis re-test "
                   "en cours…")
        await editer(bot, chat_id, message_id,
                     f"{texte_actuel}\n\n{attente}" if texte_actuel else attente)
    try:
        if action == "valider":
            c = await api.valider(correction_id, decide_par)
        else:
            c = await api.refuser(correction_id, decide_par, "Refusée depuis Telegram")
        incident_id = c.get("incident_id", incident_id)
        notification = "Correction appliquée." if action == "valider" else "Correction refusée."
        erreur = None
    except ApiErreur as exc:
        c, erreur, notification = None, str(exc), _court(str(exc), 190)

    inc = None
    if incident_id is not None:
        try:
            inc = await api.incident(incident_id)
        except ApiErreur:
            inc = None
    if inc is not None:
        c = next((x for x in inc.get("corrections") or [] if x.get("id") == correction_id), c)
    texte = texte_incident(inc) if inc else (texte_actuel or f"<b>Correction {correction_id}</b>")
    if erreur:
        texte += f"\n\n⚠️ {_e(erreur)}"
    if c:
        texte += "\n\n" + texte_decision(c)
    # Si la correction attend toujours (API injoignable), on remet les boutons
    encore = c is not None and c.get("statut") == "en_attente"
    if encore and incident_id is not None:
        suivi.messages[correction_id] = (incident_id, message_id)
    await editer(bot, chat_id, message_id, texte, clavier(correction_id) if encore else None)
    return notification


def texte_start(chat_id: int, chat_configure: int | None) -> str:
    if chat_configure == chat_id:
        return ("Bonjour, je suis le bot SHIELD. Ce chat reçoit déjà les incidents, avec les "
                "boutons Valider et Refuser.")
    return ("Bonjour, je suis le bot SHIELD.\n\n"
            f"L'identifiant de ce chat est : <code>{chat_id}</code>\n\n"
            "Pour recevoir les incidents ici, mets cette ligne dans le fichier .env de SHIELD :\n"
            f"<code>TELEGRAM_CHAT_ID={chat_id}</code>\n"
            "puis relance le bot : <code>docker compose up -d telegram</code>")


async def texte_etat(api: ApiAgent) -> str:
    try:
        sante = await api.sante()
        incidents = await api.incidents(5)
    except ApiErreur as exc:
        return f"⚠️ {_e(exc)}"
    lignes = [f"API de l'agent : OK (moteur {_e(sante.get('mode_llm', '?'))})"]
    if not incidents:
        lignes.append("Aucun incident pour l'instant.")
    for inc in incidents:
        statut = STATUTS_INCIDENT.get(inc.get("statut") or "", inc.get("statut") or "?")
        lignes.append(f"• n° {_e(inc['id'])} · {_e(statut)} · {_e(_court(inc.get('alerte'), 60))}")
    return "\n".join(lignes)
