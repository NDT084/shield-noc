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
from datetime import datetime, timezone
from typing import Any, Mapping

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError

import comprendre as cp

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
    # Chats des employés autorisés à signaler une panne, en plus du chat du technicien
    chats_employes: frozenset[int] = frozenset()
    jeton_validation: str = ""   # exigé par l'API pour décider

    def peut_signaler(self, chat_id: int) -> bool:
        """Le bot est public : sans cette liste, un inconnu pourrait épuiser le quota gratuit."""
        return chat_id == self.chat_id or chat_id in self.chats_employes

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
        try:
            employes = frozenset(int(x) for x in
                                 re.split(r"[,;\s]+", env.get("TELEGRAM_CHATS_EMPLOYES") or "") if x)
        except ValueError:
            raise ConfigErreur("TELEGRAM_CHATS_EMPLOYES doit être une liste de nombres séparés "
                               "par des virgules.") from None
        return cls(token=token, chat_id=chat_id, chats_employes=employes,
                   jeton_validation=(env.get("SHIELD_VALIDATION_TOKEN") or "").strip(),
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


# L'agent (uvicorn) ferme une connexion inactive après 5 s, soit le rythme du bot : il la réutilisait
# parfois à l'instant de sa fermeture. Le bot la ferme donc le premier. Aucune requête n'est
# renvoyée toute seule : une validation ne doit jamais partir deux fois.
GARDE_CONNEXION_S = 2.0


class ApiAgent:
    def __init__(self, base_url: str, timeout: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None, jeton: str = ""):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.jeton = jeton
        self.client = httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout, transport=transport,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20,
                                keepalive_expiry=GARDE_CONNEXION_S))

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

    async def alerter(self, message: str) -> int:
        r = await self._requete("POST", "/alertes", json={"message": message, "source": "telegram"})
        return r["incident_id"]

    async def comprendre(self, message: str) -> dict:
        return await self._requete("POST", "/comprendre", timeout=12, json={"message": message})

    async def valider(self, correction_id: int, decide_par: str) -> dict:
        # Exécution par l'injecteur puis re-test : peut prendre plusieurs dizaines de secondes
        return await self._requete("POST", f"/corrections/{correction_id}/valider", timeout=120,
                                   headers={"X-Validation-Token": self.jeton},
                                   json={"decide_par": decide_par})

    async def refuser(self, correction_id: int, decide_par: str, motif: str = "") -> dict:
        return await self._requete("POST", f"/corrections/{correction_id}/refuser", timeout=60,
                                   headers={"X-Validation-Token": self.jeton},
                                   json={"decide_par": decide_par, "motif": motif})


# --------------------------------------------------------------------------
# Mise en forme (HTML Telegram)
# --------------------------------------------------------------------------
STATUTS_INCIDENT = {
    "en_cours": "Enquête en cours",
    "diagnostique": "Diagnostiqué",
    "attente_validation": "À valider",
    "resolu": "Résolu",
    "partiel": "Réparé en partie",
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
    "alerte_fr": r"ALERTE EN FRAN[ÇC]AIS",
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


def corrections_en_attente(inc: dict) -> list[dict]:
    return [c for c in inc.get("corrections") or [] if c.get("statut") == "en_attente"]


def derniere_correction(inc: dict) -> dict | None:
    corrections = inc.get("corrections") or []
    return corrections[-1] if corrections else None


def aucune_panne(inc: dict) -> bool:
    """Tout va bien : c'est l'API qui le dit, d'après les tests (agent/shield/bilan.py)."""
    return inc.get("aucune_panne") is True


def limite_ia(inc: dict) -> str | None:
    """Délai annoncé par Groq (« 31 s », « plus tard ») si sa limite a arrêté l'enquête."""
    if inc.get("statut") != "echec":
        return None
    for etape in reversed(inc.get("etapes") or []):
        if etape.get("type") == "erreur":
            texte = etape.get("contenu") or ""
            if "limite gratuite de Groq atteinte" not in texte:
                return None
            m = re.search(r"réessayer (dans [\d.]+ (?:s|min|h))", texte)
            return m.group(1) if m else "plus tard"
    return None


def texte_incident(inc: dict, correction: dict | None = None) -> str:
    """Message envoyé pour un incident dont l'enquête est terminée.

    `correction` : celle que le message décrit, la même que celle de ses boutons (par défaut, la
    dernière). Une double panne donne un message par correction.
    """
    if aucune_panne(inc):
        lignes = [f"✅ <b>Incident n° {_e(inc.get('id'))}</b> · Tout est correct",
                  "", f"<b>Alerte :</b> {_e(_court(inc.get('alerte')))}",
                  "Aucune panne trouvée, rien à réparer."]
        preuves = analyser_diagnostic(inc.get("diagnostic")).get("preuves")
        if preuves:
            lignes.append(f"<b>Preuves :</b> {_e(_court(preuves))}")
        return "\n".join(lignes)
    statut = STATUTS_INCIDENT.get(inc.get("statut") or "", inc.get("statut") or "inconnu")
    d = analyser_diagnostic(inc.get("diagnostic"))
    lignes = [f"🚨 <b>Incident n° {_e(inc.get('id'))}</b> · {_e(statut)}",
              "",
              f"<b>Alerte :</b> {_e(_court(inc.get('alerte')))}"]
    if d.get("alerte_fr"):
        lignes.append(f"<b>Compris par l'agent :</b> {_e(_court(d['alerte_fr'], 300))}")
    if d.get("cause"):
        lignes.append(f"<b>Cause probable :</b> {_e(_court(d['cause']))}")
    if d.get("preuves"):
        lignes.append(f"<b>Preuves :</b> {_e(_court(d['preuves']))}")
    if not d:
        delai = limite_ia(inc)
        lignes.append(f"⏳ L'IA a atteint sa limite gratuite avant de conclure : réessayer {_e(delai)}. "
                      "Ce n'est pas la preuve d'une panne." if delai
                      else "<i>L'agent n'a pas rendu de conclusion.</i>")
    c = correction or derniere_correction(inc)
    if c:
        ids = [x.get("id") for x in inc.get("corrections") or []]
        rang = f" ({ids.index(c.get('id')) + 1} sur {len(ids)})" \
            if len(ids) > 1 and c.get("id") in ids else ""
        port = f", port {c['port']}" if c.get("port") else ""
        lignes.append(f"<b>Correction proposée{rang} :</b> {_e(libelle_action(c.get('action', '?')))} "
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


def texte_decision(c: dict, inc: dict | None = None) -> str:
    """Lignes ajoutées sous l'incident une fois la correction décidée."""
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
    if (inc or {}).get("statut") == "partiel":
        restes = ", ".join(inc.get("pannes_restantes") or [])
        txt += ("\n\n⚠️ <b>Première panne réparée, mais il en reste une autre.</b>"
                + (f"\nEncore en panne : {_e(restes)}." if restes else "")
                + "\nRenvoyez une alerte.")
    if any(x.get("id") != c.get("id") for x in corrections_en_attente(inc or {})):
        txt += "\n\n⏳ Une autre correction attend votre décision, dans son propre message."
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
    # incident_id -> chat de l'employé qui l'a signalé, jusqu'à la réponse finale
    signalements: dict[int, int] = field(default_factory=dict)
    # incidents dont l'employé sait déjà qu'ils attendent le technicien
    attente_dite: set[int] = field(default_factory=set)
    # (chat_id, message_id) -> message libre qui attend « Oui, signaler »
    brouillons: dict[tuple[int, int], str] = field(default_factory=dict)
    # chats qui ont choisi « Autre problème » : leur prochain message est la description
    a_decrire: set[int] = field(default_factory=set)
    # chats dont l'alerte est en train de partir (deux clics rapides = une seule enquête)
    envois: set[int] = field(default_factory=set)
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
        attente = corrections_en_attente(inc)
        for c in attente:   # un message par correction : ses boutons n'agissent que sur elle
            if c["id"] in suivi.incidents_des_corrections:
                continue    # déjà envoyée, si Telegram a coupé entre deux messages
            msg = await bot.send_message(chat_id, texte_incident(inc, c), parse_mode="HTML",
                                         reply_markup=clavier(c["id"]))
            suivi.messages[c["id"]] = (inc["id"], msg.message_id)
            suivi.incidents_des_corrections[c["id"]] = inc["id"]
            envoyes += 1
        if not attente:
            texte = texte_incident(inc)
            if derniere_correction(inc):
                texte += "\n\n" + texte_decision(derniere_correction(inc), inc)
            await bot.send_message(chat_id, texte, parse_mode="HTML", reply_markup=None)
            envoyes += 1
        suivi.vus.add(inc["id"])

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
        await editer(bot, chat_id, message_id, texte_incident(inc, c) + "\n\n" + texte_decision(c, inc))
    return envoyes


# --------------------------------------------------------------------------
# Alerte envoyée par un employé depuis Telegram, en français ou en wolof
# --------------------------------------------------------------------------
# Phrases fixes : le modèle comprend le wolof mais l'écrit mal (essai du 18 décembre 2026).
# Le wolof doit être relu par une personne qui le parle bien ; le français suit toujours.
REPONSES_EMPLOYE = {
    "recu": ("Jërëjëf, jot nañu sa bataaxal. Ñu ngi seet jafe-jafe bi.",
             "Merci, message bien reçu. Nous cherchons la panne."),
    "attente": ("Gis nañu jafe-jafe bi. Ñu ngi xaar teknisiyeŋ bi.",
                "La cause est trouvée. Un technicien doit valider la réparation."),
    "repare": ("Jafe-jafe bi jeex na. Mën nga jéemaat.",
               "C'est réparé. Vous pouvez réessayer."),
    "suite": ("Teknisiyeŋ bi dina ko seet.",
              "Ce n'est pas encore réglé. Un technicien va regarder."),
    "correct": ("Lépp baax na, gisuñu benn jafe-jafe. Su jafe-jafe bi desee, waxal teknisiyeŋ bi.",
                "Tout est correct, aucune panne trouvée. Si le problème continue, prévenez le "
                "technicien."),
    "limite": ("Mënuñu woon a jeexal saytu bi. Jéemaatal ci kanam.",
               "La vérification n'a pas pu se terminer : l'IA a atteint sa limite gratuite. "
               "Réessayez plus tard ou prévenez le technicien."),
}
MARQUES = {"recu": "📨", "attente": "🔎", "repare": "✅", "suite": "🛠️", "correct": "✅",
           "limite": "⏳"}
LONGUEUR_ALERTE = 500


def texte_employe(cle: str, incident_id: int) -> str:
    wolof, francais = REPONSES_EMPLOYE[cle]
    return f"{MARQUES[cle]} <b>{_e(wolof)}</b>\n{_e(francais)}\n<i>Signalement n° {incident_id}</i>"


# Liste proposée à l'employé : clé -> (texte du bouton, alerte envoyée à l'agent).
# Les alertes sont celles de la console (ALERTES_DEMO dans ui/shield_ui.py).
PROBLEMES = {
    "injoignable": ("🌐 Le site ne répond plus", "Le site web.lab.local ne répond plus"),
    "adresse": ("🔎 L'adresse du site est introuvable",
                "Les utilisateurs n'arrivent plus à ouvrir web.lab.local"),
    "charge": ("⌛ La page ne finit pas de charger", "Le site web.lab.local ne charge plus"),
    "lent": ("🐢 Le site est très lent", "Le site web.lab.local est très lent"),
}
CHOISIR = "Choisis ton problème dans la liste :"
HORS_SUJET = ("Je suis le bot SHIELD : je m'occupe seulement des pannes du site et du réseau.\n\n"
              "Si tu as un problème, choisis-le dans la liste :")
DECRIRE = ("Bindal sa jafe-jafe fii, ci wolof wala ci français.\n"
           "Écris ton problème ici, en wolof ou en français.")

def clavier_problemes() -> InlineKeyboardMarkup:
    lignes = [[InlineKeyboardButton(libelle, callback_data=f"probleme:{cle}")]
              for cle, (libelle, _) in PROBLEMES.items()]
    lignes.append([InlineKeyboardButton("✍️ Autre problème", callback_data="probleme:autre")])
    lignes.append([InlineKeyboardButton("Aucun problème", callback_data="probleme:aucun")])
    return InlineKeyboardMarkup(lignes)


def clavier_signalement() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🚨 Waaw / Oui, signaler", callback_data="signaler:oui"),
        InlineKeyboardButton("Déedéet / Non", callback_data="signaler:non"),
    ]])


# --------------------------------------------------------------------------
# Comprendre un message libre
# --------------------------------------------------------------------------
async def comprendre(api: ApiAgent, texte: str) -> cp.Compris:
    """Règles locales, puis l'IA si elles hésitent, puis les mots-clés si l'IA est absente."""
    avis = cp.comprendre(texte)
    if avis.sur:
        return avis
    try:
        ia = cp.lire_avis(await api.comprendre(texte[:LONGUEUR_ALERTE]))
    except ApiErreur as exc:
        log.info("Message trié sans l'IA : %s", exc)
        ia = None
    if ia is not None:
        return ia
    return cp.Compris(cp.SIGNALER if cp.parle_d_une_panne(texte) else cp.HORS_SUJET, avis.panne)


def decrire_correction(c: dict) -> str:
    port = f", port {c['port']}" if c.get("port") else ""
    return f"{libelle_action(c.get('action', '?'))} sur {c.get('cible', '?')}{port}"


async def en_attente(api: ApiAgent) -> list[tuple[dict, dict]]:
    """Toutes les corrections qui attendent le technicien : (incident, correction)."""
    trouvees = []
    for resume in sorted(await api.incidents(20), key=lambda i: i["id"]):
        if resume.get("statut") != "attente_validation":
            continue
        inc = await api.incident(resume["id"])
        trouvees += [(inc, c) for c in corrections_en_attente(inc)]
    return trouvees


def clavier_recherche() -> InlineKeyboardMarkup:
    """Mêmes actions que `clavier_signalement`, avec des mots courts : Telegram coupe les longs."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔎 Oui, cherche", callback_data="signaler:oui"),
        InlineKeyboardButton("Non", callback_data="signaler:non"),
    ]])


REPARATION_RECENTE_S = 600
ENQUETE_RECENTE_S = 180   # au-delà, une enquête « en cours » a été coupée : elle ne bloque rien


def _recent(date: str | None, secondes: int) -> bool:
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(date or "")
    except (TypeError, ValueError):
        return False
    return age.total_seconds() < secondes


async def vient_d_etre_reparee(api: ApiAgent, incidents: list[dict],
                               panne: str | None) -> tuple[dict, dict] | None:
    """Dernière réparation réussie, si elle date de quelques minutes et concerne cette panne."""
    for resume in incidents:
        if resume.get("statut") != "resolu":
            continue
        inc = await api.incident(resume["id"])
        for c in reversed(inc.get("corrections") or []):
            if (c.get("statut") == "resolue" and _recent(c.get("decide_le"), REPARATION_RECENTE_S)
                    and (panne is None or panne in cp.familles(c))):
                return inc, c
    return None


def clavier_choix(attente: list[tuple[dict, dict]]) -> InlineKeyboardMarkup:
    lignes = [[InlineKeyboardButton(f"n° {inc['id']} · {_court(decrire_correction(c), 45)}",
                                    callback_data=f"corriger:{c['id']}")] for inc, c in attente[-8:]]
    return InlineKeyboardMarkup(lignes + [[InlineKeyboardButton("Aucune",
                                                                callback_data="corriger:non")]])


@dataclass
class Reponse:
    texte: str
    boutons: InlineKeyboardMarkup | None = None
    brouillon: str | None = None   # alerte envoyée si la personne répond « Oui »


def montrer_correction(inc: dict, c: dict) -> Reponse:
    return Reponse(f"🔧 <b>Réparation demandée :</b> {_e(decrire_correction(c))}.\n"
                   "Rien n'est exécuté sans ton clic sur Valider.\n\n" + texte_incident(inc, c),
                   clavier(c["id"]))


def _chercher(panne: str | None, debut: str) -> Reponse:
    """Rien à valider : on propose de chercher la panne d'abord."""
    if panne is None:
        return Reponse(f"{debut}\n\nQuelle panne dois-je chercher ?", clavier_problemes())
    libelle, alerte = PROBLEMES[panne]
    return Reponse(f"{debut}\n\nJ'ai compris : <b>{_e(libelle)}</b>.\nJe lance la recherche ?",
                   clavier_recherche(), alerte)


async def repondre_reparation(api: ApiAgent, panne: str | None, technicien: bool) -> Reponse:
    """« Corrige la panne du DNS » : dire laquelle, sans jamais réparer sans le clic Valider."""
    if not technicien:
        return _chercher(panne, "Seul le technicien peut lancer une réparation. "
                                "Je peux chercher la panne et le prévenir.")
    try:
        attente = await en_attente(api)
        derniers = await api.incidents(5)
        en_cours = [i for i in derniers
                    if i.get("statut") == "en_cours" and _recent(i.get("cree_le"), ENQUETE_RECENTE_S)]
        reparee = None if attente or en_cours else await vient_d_etre_reparee(api, derniers, panne)
    except ApiErreur as exc:
        return Reponse(f"⚠️ {_e(exc)}")
    choix = [(i, c) for i, c in attente if panne is None or panne in cp.familles(c)]
    if len(choix) == 1:
        return montrer_correction(*choix[0])
    if choix:
        return Reponse(f"🔧 {len(choix)} réparations attendent. <b>Laquelle ?</b>",
                       clavier_choix(choix))
    if attente:   # une autre panne que celle demandée
        return Reponse(f"Aucune réparation prête pour « {_e(PROBLEMES[panne][0])} ».\n"
                       "En attente en ce moment, <b>laquelle veux-tu voir ?</b>",
                       clavier_choix(attente))
    if en_cours:
        return Reponse(f"🔎 L'enquête n° {_e(en_cours[0]['id'])} est en cours. "
                       "Je t'enverrai la réparation à valider dès qu'elle est prête.")
    if reparee:
        inc, c = reparee
        return _chercher(panne, f"✅ C'est déjà réparé (incident n° {_e(inc['id'])}) : "
                                f"{_e(decrire_correction(c))}.\nSi le problème continue, "
                                "je peux chercher à nouveau.")
    return _chercher(panne, "Aucune réparation n'attend : je dois d'abord trouver la panne.")


async def signaler(api: ApiAgent, suivi: Suivi, chat_id: int, message: str) -> str:
    """Crée l'incident et renvoie le texte à afficher à l'employé."""
    message = " ".join(message.split())
    if len(message) < 3:
        return "Décris le problème, par exemple : <code>/panne le site ne s'ouvre plus</code>"
    if len(message) > LONGUEUR_ALERTE:
        return f"Message trop long : {LONGUEUR_ALERTE} caractères au plus."
    # Une alerte à la fois : le quota est limité
    if chat_id in suivi.envois or chat_id in suivi.signalements.values():
        return "Ton signalement précédent est encore en cours. Tu auras la réponse ici."
    suivi.envois.add(chat_id)
    try:
        incident_id = await api.alerter(message)
        suivi.signalements[incident_id] = chat_id
    except ApiErreur as exc:
        log.warning("Signalement non transmis : %s", exc)
        return "⚠️ SHIELD est injoignable pour le moment. Préviens directement le technicien."
    finally:
        suivi.envois.discard(chat_id)
    return texte_employe("recu", incident_id)


async def prevenir_employes(bot: Any, api: ApiAgent, suivi: Suivi, chat_technicien: int) -> None:
    """Tient l'employé au courant : technicien attendu, puis réparé ou pas encore réglé."""
    for incident_id, chat_id in list(suivi.signalements.items()):
        try:
            inc = await api.incident(incident_id)
        except ApiErreur as exc:
            if exc.code == 404:
                suivi.signalements.pop(incident_id, None)
            continue
        statut = inc.get("statut")
        corrections = [c.get("statut") for c in inc.get("corrections") or []]
        if statut == "en_cours" or "executee" in corrections:
            continue
        if "en_attente" in corrections:
            # Le technicien qui signale lui-même a déjà le message complet avec les boutons
            if incident_id in suivi.attente_dite or chat_id == chat_technicien:
                continue
            suivi.attente_dite.add(incident_id)
            cle = "attente"
        else:
            suivi.signalements.pop(incident_id, None)
            suivi.attente_dite.discard(incident_id)
            if statut == "resolu":
                cle = "repare"
            elif aucune_panne(inc):
                cle = "correct"
            else:
                cle = "limite" if limite_ia(inc) else "suite"
        try:
            await bot.send_message(chat_id, texte_employe(cle, incident_id), parse_mode="HTML")
        except TelegramError as exc:   # bot bloqué par l'employé : le technicien n'est pas gêné
            log.warning("Employé du signalement %s non prévenu : %s", incident_id, exc)


async def decider(bot: Any, api: ApiAgent, suivi: Suivi, chat_id: int, message_id: int,
                  action: str, correction_id: int, decide_par: str,
                  texte_actuel: str = "") -> str:
    """Relaie un clic sur Valider ou Refuser à l'API et réécrit le message.

    Renvoie le court texte à afficher en notification dans Telegram.
    """
    ancien = suivi.messages.pop(correction_id, None)
    incident_id = ancien[0] if ancien else None
    if ancien and ancien[1] != message_id:
        # Clic dans un message affiché à la demande (« corrige le DNS ») : le message d'origine
        # garde encore ses boutons, `verifier` y écrira le résultat.
        suivi.messages[correction_id] = ancien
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
        if c.get("pannes_restantes"):
            notification = "Panne réparée, mais il en reste une autre."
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
    texte = texte_incident(inc, c) if inc else (texte_actuel or f"<b>Correction {correction_id}</b>")
    if erreur:
        texte += f"\n\n⚠️ {_e(erreur)}"
    if c:
        texte += "\n\n" + texte_decision(c, inc)
    # Si la correction attend toujours (API injoignable), on remet les boutons
    encore = c is not None and c.get("statut") == "en_attente"
    if encore and incident_id is not None and correction_id not in suivi.messages:
        suivi.messages[correction_id] = (incident_id, message_id)
    await editer(bot, chat_id, message_id, texte, clavier(correction_id) if encore else None)
    return notification


def texte_start(chat_id: int, chat_configure: int | None, employe: bool = False) -> str:
    if employe:
        return ("Nuyu naa la. Bindal sa jafe-jafe fii, ci wolof wala ci français.\n\n"
                "Bonjour, je suis le bot SHIELD. Choisis ton problème dans la liste, ou "
                "écris-le ici en wolof ou en français (par exemple « le site ne s'ouvre plus »).")
    if chat_configure == chat_id:
        return ("Bonjour, je suis le bot SHIELD. Ce chat reçoit déjà les incidents, avec les "
                "boutons Valider et Refuser.\n\nPour signaler une panne, choisis-la dans la "
                "liste ou écris-la ici, en français ou en wolof.")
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
