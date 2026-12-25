"""Client Groq (API compatible OpenAI) présenté avec l'interface attendue par la boucle.

La boucle de `agent.py` appelle `client.beta.messages.create(...)` et lit des blocs
`text` / `tool_use`. Ce module traduit dans les deux sens :
messages et outils au format de la boucle -> format chat.completions de Groq,
réponse Groq -> blocs lus par la boucle, la même que pour le moteur simulé.

Aucune dépendance en plus : l'appel HTTP passe par la bibliothèque standard.
L'offre gratuite de Groq est limitée (requêtes par minute et par jour, jetons par
minute) : une réponse 429 est attendue si le délai est court, sinon elle donne
une erreur claire en français, journalisée dans l'incident.
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import Any, Callable

log = logging.getLogger("shield.groq")

URL_GROQ = "https://api.groq.com/openai/v1"
# Codes renvoyés par Groq quand le modèle a produit une sortie qu'il n'arrive pas à lire
# (appel d'outil mal formé) : la même requête a de bonnes chances de passer au 2e essai.
# Noms d'outils que le modèle invente parfois (Groq refuse alors tout l'appel) :
# on les ramène au vrai nom au lieu de perdre l'enquête.
ALIAS_OUTILS = {
    "read_logs": "lire_logs", "read_log": "lire_logs", "lier_logs": "lire_logs",
    "lire_log": "lire_logs", "get_logs": "lire_logs", "logs": "lire_logs",
    "dns": "dns_lookup", "nslookup": "dns_lookup", "dig": "dns_lookup",
    "port_scan": "scan_ports", "scan_port": "scan_ports", "nmap": "scan_ports",
    "propose_correction": "proposer_correction", "proposer_corrections": "proposer_correction",
}


# stop_reason renvoyé quand le modèle a écrit sa réflexion en texte libre au lieu
# d'appeler un outil (Groq la rejette en "output_parse_failed") : la boucle de
# l'agent garde ce texte et redemande un vrai appel d'outil.
STOP_REFLEXION_EN_TEXTE = "reflexion_en_texte"


def reflexion_en_texte(generation: str) -> bool:
    """Vrai si la sortie refusée est une phrase de réflexion (pas un appel d'outil abîmé)."""
    texte = (generation or "").strip()
    return (len(texte.split()) >= 3 and "<|" not in texte
            and not texte.startswith(("{", "[")) and '"name"' not in texte)


def appel_recupere(generation: str, noms_outils: set[str]) -> dict | None:
    """Relit une sortie refusée par Groq de la forme {"name": ..., "arguments": {...}}.

    Si le nom est un alias connu d'un outil fourni, renvoie une réponse Groq
    équivalente avec un vrai appel d'outil ; sinon None.
    """
    try:
        donnees = json.loads(generation.strip())
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(donnees, dict) or not isinstance(donnees.get("name"), str):
        return None
    nom = donnees["name"].strip()
    nom = nom if nom in noms_outils else ALIAS_OUTILS.get(nom.lower())
    arguments = donnees.get("arguments", donnees.get("parameters", {}))
    if nom not in noms_outils or not isinstance(arguments, dict):
        return None
    return {"choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "recupere", "type": "function", "function": {
            "name": nom, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}}],
        "usage": {}}


CODES_GENERATION_RATEE = {"tool_use_failed", "output_parse_failed", "json_validate_failed"}
MODELE_GROQ_DEFAUT = "openai/gpt-oss-120b"
# Plafond de jetons de sortie : l'offre gratuite compte les jetons par minute.
MAX_TOKENS_GROQ = 2048
EFFORTS_GROQ = {"low", "medium", "high"}
# Avec un modèle de secours, on n'attend pas plus longtemps que ça sur une limite par minute :
# basculer est plus rapide (les limites de Groq sont comptées par modèle).
ATTENTE_AVANT_REPLI_S = 5
# Sans autre modèle vers qui basculer : les limites par minute de Groq se libèrent en 60 s au plus.
ATTENTE_MAX_S = 60

# envoyer(url, entetes, corps, timeout) -> (statut HTTP, entêtes en minuscules, corps)
Envoyer = Callable[[str, dict, bytes, float], "tuple[int, dict[str, str], bytes]"]


class ErreurGroq(RuntimeError):
    """Erreur de l'API Groq, avec un message lisible en français.

    `repli` : raison courte quand un autre modèle de Groq a des chances de réussir
    (limite atteinte, sortie illisible, panne du modèle) ; None quand changer de modèle
    ne servirait à rien (clé refusée, pas d'Internet).
    """

    def __init__(self, message: str, repli: str | None = None):
        super().__init__(message)
        self.repli = repli


def envoyer_urllib(url: str, entetes: dict, corps: bytes, timeout: float
                   ) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=corps, headers=entetes, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as rep:
            return rep.status, {k.lower(): v for k, v in rep.headers.items()}, rep.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raison = getattr(exc, "reason", exc)
        raise ErreurGroq(f"Groq injoignable ({raison}). Vérifier la connexion Internet, "
                         "ou passer SHIELD_LLM=simulation dans .env.") from None


# --------------------------------------------------------------------------
# Traduction boucle -> Groq
# --------------------------------------------------------------------------
def _sans_titres(schema: Any) -> Any:
    """Retire les champs "title" ajoutés par Pydantic : des jetons en moins à chaque appel."""
    if isinstance(schema, dict):
        return {k: _sans_titres(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_sans_titres(v) for v in schema]
    return schema


def outils_groq(outils: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {
        "name": o["name"], "description": o["description"],
        "parameters": _sans_titres(o["input_schema"]),
    }} for o in outils]


def _attr(bloc: Any, nom: str, defaut: Any = None) -> Any:
    if isinstance(bloc, dict):
        return bloc.get(nom, defaut)
    return getattr(bloc, nom, defaut)


def messages_groq(system: str, messages: list[dict]) -> list[dict]:
    sortie: list[dict] = [{"role": "system", "content": system}]
    noms: dict[str, str] = {}  # id d'appel -> nom d'outil
    for m in messages:
        contenu = m["content"]
        if isinstance(contenu, str):
            sortie.append({"role": m["role"], "content": contenu})
            continue
        if m["role"] == "assistant":
            textes, appels = [], []
            for b in contenu:
                if _attr(b, "type") == "text":
                    textes.append(_attr(b, "text", ""))
                elif _attr(b, "type") == "tool_use":
                    noms[_attr(b, "id")] = _attr(b, "name")
                    appels.append({"id": _attr(b, "id"), "type": "function", "function": {
                        "name": _attr(b, "name"),
                        "arguments": json.dumps(_attr(b, "input") or {}, ensure_ascii=False)}})
            msg: dict[str, Any] = {"role": "assistant",
                                   "content": "\n".join(t for t in textes if t) or None}
            if appels:
                msg["tool_calls"] = appels
            sortie.append(msg)
            continue
        for b in contenu:  # message "user" : résultats d'outils ou texte
            if _attr(b, "type") == "tool_result":
                ident = _attr(b, "tool_use_id")
                sortie.append({"role": "tool", "tool_call_id": ident,
                               "name": noms.get(ident, "outil"),
                               "content": str(_attr(b, "content", ""))})
            elif _attr(b, "type") == "text":
                sortie.append({"role": "user", "content": _attr(b, "text", "")})
    return sortie


# --------------------------------------------------------------------------
# Traduction Groq -> boucle
# --------------------------------------------------------------------------
def reponse_traduite(donnees: dict) -> SimpleNamespace:
    choix = (donnees.get("choices") or [{}])[0]
    message = choix.get("message") or {}
    blocs: list[SimpleNamespace] = []
    if (message.get("content") or "").strip():
        blocs.append(SimpleNamespace(type="text", text=message["content"]))
    for appel in message.get("tool_calls") or []:
        fn = appel.get("function") or {}
        try:
            entree = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            entree = {}  # l'outil refusera les arguments et le modèle pourra corriger
        if not isinstance(entree, dict):
            entree = {}
        blocs.append(SimpleNamespace(type="tool_use", id=appel.get("id") or "appel",
                                     name=fn.get("name") or "", input=entree))
    fin = choix.get("finish_reason")
    if fin == STOP_REFLEXION_EN_TEXTE:
        stop = STOP_REFLEXION_EN_TEXTE
    elif any(b.type == "tool_use" for b in blocs):
        stop = "tool_use"
    elif fin == "length":
        stop = "max_tokens"
    else:
        stop = "end_turn"
    usage = donnees.get("usage") or {}
    return SimpleNamespace(
        content=blocs, stop_reason=stop, model=donnees.get("model"),
        usage=SimpleNamespace(input_tokens=usage.get("prompt_tokens", 0) or 0,
                              output_tokens=usage.get("completion_tokens", 0) or 0))


# --------------------------------------------------------------------------
# Erreurs et limites
# --------------------------------------------------------------------------
def _duree_s(valeur: str | None) -> float | None:
    """Lit "7", "7.5", "7.66s", "2m59.56s" ou "120ms" en secondes."""
    if not valeur:
        return None
    valeur = valeur.strip()
    try:
        return float(valeur)
    except ValueError:
        pass
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?"
                     r"(?:(\d+(?:\.\d+)?)ms)?", valeur)
    if not m or not any(m.groups()):
        return None
    h, mn, s, ms = (float(g) if g else 0.0 for g in m.groups())
    return h * 3600 + mn * 60 + s + ms / 1000


def delai_429(entetes: dict[str, str]) -> float | None:
    return _duree_s(entetes.get("retry-after")) or _duree_s(entetes.get("x-ratelimit-reset-tokens"))


def _message_erreur(corps: bytes) -> tuple[str, str]:
    message, code, _ = _details_erreur(corps)
    return message, code


def _details_erreur(corps: bytes) -> tuple[str, str, str]:
    """(message, code, failed_generation) d'une réponse d'erreur Groq."""
    try:
        err = json.loads(corps.decode("utf-8", errors="replace")).get("error") or {}
    except (json.JSONDecodeError, AttributeError):
        return "", "", ""
    if not isinstance(err, dict):
        return "", "", ""
    return (str(err.get("message") or "")[:200], str(err.get("code") or err.get("type") or ""),
            str(err.get("failed_generation") or ""))


def generation_ratee(statut: int, message: str, code: str) -> bool:
    """Erreur 400 de Groq due à une sortie du modèle illisible : à redemander."""
    return statut == 400 and (code in CODES_GENERATION_RATEE
                              or "parsing failed" in message.lower()
                              or "failed to call a function" in message.lower())


def _attente_lisible(secondes: float) -> str:
    if secondes < 90:
        return f"{round(secondes)} s"
    if secondes < 5400:
        return f"{round(secondes / 60)} min"
    return f"{round(secondes / 3600, 1)} h"


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------
class _Messages:
    def __init__(self, client: "ClientGroq") -> None:
        self._client = client

    def create(self, **kwargs: Any) -> SimpleNamespace:
        return self._client.creer(**kwargs)


class ClientGroq:
    """Interface attendue par la boucle : client.beta.messages.create."""

    def __init__(self, api_key: str, base_url: str = URL_GROQ, timeout: float = 45,
                 attente_max_s: float = ATTENTE_MAX_S, essais: int = 3,
                 envoyer: Envoyer | None = None, dormir: Callable[[float], None] = time.sleep,
                 modele_secours: str | None = None):
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.attente_max_s = attente_max_s
        self.essais = max(1, essais)
        self._envoyer = envoyer or envoyer_urllib
        self._dormir = dormir
        self.modele_secours = (modele_secours or "").strip() or None
        self.modele_repli: str | None = None  # modèle de secours une fois la bascule faite
        # Appelé à la bascule avec (modèle remplacé, modèle de secours, raison)
        self.sur_repli: Callable[[str, str, str], None] | None = None
        self.messages = _Messages(self)
        self.beta = SimpleNamespace(messages=self.messages)

    def creer(self, *, model: str, max_tokens: int, system: str, tools: list[dict],
              messages: list[dict], reasoning_effort: str | None = None,
              **_ignores: Any) -> SimpleNamespace:
        if not self.api_key:
            raise ErreurGroq("GROQ_API_KEY est vide : mettre la clé dans .env, "
                             "puis relancer avec docker compose up -d agent-api.")
        args = (max_tokens, system, tools, messages, reasoning_effort)
        if self.modele_repli:  # bascule déjà faite : on y reste jusqu'à la fin de l'enquête
            return self._appeler(self.modele_repli, *args)
        secours = self.modele_secours if self.modele_secours != model else None
        try:
            return self._appeler(model, *args, secours_dispo=secours is not None)
        except ErreurGroq as exc:
            if secours is None or exc.repli is None:
                raise
            log.warning("Groq : %s remplacé par %s (%s)", model, secours, exc.repli)
            self.modele_repli = secours
            if self.sur_repli:
                self.sur_repli(model, secours, exc.repli)
            return self._appeler(secours, *args)

    def completer(self, corps: dict) -> dict:
        """Appel simple, sans outils ni modèle de secours."""
        if not self.api_key:
            raise ErreurGroq("GROQ_API_KEY est vide : mettre la clé dans .env.")
        return self._poster("/chat/completions", corps)

    def _appeler(self, model: str, max_tokens: int, system: str, tools: list[dict],
                 messages: list[dict], reasoning_effort: str | None,
                 secours_dispo: bool = False) -> SimpleNamespace:
        corps: dict[str, Any] = {
            "model": model,
            "messages": messages_groq(system, messages),
            "tools": outils_groq(tools),
            "tool_choice": "auto",
            "max_completion_tokens": min(max_tokens, MAX_TOKENS_GROQ),
            "temperature": 0.2,
        }
        if model.startswith("openai/gpt-oss"):
            corps["reasoning_effort"] = reasoning_effort if reasoning_effort in EFFORTS_GROQ else "low"
            corps["include_reasoning"] = False  # raisonnement interne inutile ici
        return reponse_traduite(self._poster("/chat/completions", corps, secours_dispo))

    def _poster(self, chemin: str, corps: dict, secours_dispo: bool = False) -> dict:
        attente_max = min(self.attente_max_s, ATTENTE_AVANT_REPLI_S) if secours_dispo \
            else self.attente_max_s
        entetes = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "shield-agent"}
        donnees = json.dumps(corps, ensure_ascii=False).encode("utf-8")
        for essai in range(1, self.essais + 1):
            statut, rep_entetes, rep = self._envoyer(self.base_url + chemin, entetes, donnees,
                                                     self.timeout)
            if 200 <= statut < 300:
                try:
                    return json.loads(rep.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise ErreurGroq("réponse de Groq illisible") from None
            message, code, ratee = _details_erreur(rep)
            dernier = essai == self.essais
            if statut == 429:
                attente = delai_429(rep_entetes)
                if attente is not None and attente <= attente_max and not dernier:
                    self._dormir(attente + 0.5)
                    continue
                quand = f"réessayer dans {_attente_lisible(attente)}" if attente else "réessayer plus tard"
                raise ErreurGroq(f"limite gratuite de Groq atteinte (requêtes ou jetons) : {quand}, "
                                 "ou passer SHIELD_LLM=simulation dans .env.",
                                 repli="limite gratuite atteinte")
            if statut in (401, 403):
                raise ErreurGroq("clé Groq refusée : vérifier GROQ_API_KEY dans .env.")
            if statut == 404:
                raise ErreurGroq(f"modèle Groq introuvable : vérifier SHIELD_GROQ_MODEL ({corps['model']}).",
                                 repli="modèle introuvable")
            if generation_ratee(statut, message, code):
                noms = {o.get("function", {}).get("name") for o in corps.get("tools") or []}
                recupere = appel_recupere(ratee, noms)
                if recupere is not None:
                    nom = recupere["choices"][0]["message"]["tool_calls"][0]["function"]["name"]
                    log.warning("Groq : nom d'outil inventé ramené à %s", nom)
                    return recupere
                if reflexion_en_texte(ratee):
                    log.warning("Groq : réflexion écrite au lieu d'un appel d'outil, renvoyée à l'agent")
                    return {"choices": [{"finish_reason": STOP_REFLEXION_EN_TEXTE, "message": {
                        "role": "assistant", "content": ratee.strip()[:1500]}}], "usage": {}}
                log.warning("Groq : sortie du modèle illisible (essai %s/%s, code %s) : %s",
                            essai, self.essais, code or "?", ratee[:300].replace("\n", " "))
                if not dernier:
                    continue  # le modèle a produit une sortie mal formée : on redemande
            if statut in (498, 500, 502, 503) and not dernier:
                self._dormir(2 * essai)
                continue
            detail = f" ({message})" if message else ""
            repli = ("réponse illisible" if generation_ratee(statut, message, code)
                     else "modèle indisponible" if statut >= 498 else None)
            raise ErreurGroq(f"erreur Groq HTTP {statut}{detail}", repli=repli)
        raise ErreurGroq("Groq n'a pas répondu après plusieurs essais")  # pragma: no cover
