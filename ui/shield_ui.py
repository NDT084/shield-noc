"""Client HTTP de l'API de l'agent et mise en forme pour la console SHIELD.

Ce module ne dépend pas de Streamlit : il est testé seul (tests/test_shield_ui.py).
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

API_URL = os.environ.get("SHIELD_API_URL", "http://localhost:8000").rstrip("/")

# --------------------------------------------------------------------------
# Libellés
# --------------------------------------------------------------------------
STATUTS_INCIDENT: dict[str, tuple[str, str]] = {
    # statut : (libellé, couleur du badge Streamlit)
    "en_cours": ("Enquête en cours", "blue"),
    "diagnostique": ("Diagnostiqué", "gray"),
    "attente_validation": ("À valider", "orange"),
    "resolu": ("Résolu", "green"),
    "echec": ("Échec", "red"),
    "incomplet": ("Incomplet", "violet"),
}

STATUTS_CORRECTION: dict[str, tuple[str, str]] = {
    "en_attente": ("En attente de validation", "orange"),
    "refusee": ("Refusée", "gray"),
    "executee": ("Exécution en cours", "blue"),
    "resolue": ("Appliquée, panne résolue", "green"),
    "echec": ("Appliquée, panne toujours présente", "red"),
}

ACTIONS: dict[str, str] = {
    "redemarrer_conteneur": "Redémarrer le conteneur",
    "redemarrer_dnsmasq": "Redémarrer le service DNS (dnsmasq)",
    "supprimer_regle_filtrage": "Supprimer la règle de filtrage",
    "supprimer_netem": "Supprimer la latence et les pertes injectées (netem)",
}

# Message d'alerte prêt à l'emploi pour chaque panne de démo (mêmes textes que scripts/e2e.sh).
# Le message ne dit pas la cause : c'est l'agent qui la trouve.
ALERTES_DEMO: dict[str, str] = {
    "Site injoignable": "Le site web.lab.local ne répond plus",
    "Problème DNS": "Les utilisateurs n'arrivent plus à ouvrir web.lab.local",
    "Site qui ne charge plus": "Le site web.lab.local ne charge plus",
    "Site très lent": "Le site web.lab.local est très lent",
}

# Pannes du labo : (nom affiché, commande d'injection, commande de remise en état)
PANNES_LABO: list[tuple[str, str, str]] = [
    ("Hôte injoignable", "inject container-down", "restore container-down"),
    ("DNS défaillant", "inject dns-down", "restore dns-down"),
    ("Port 80 filtré", "inject port-drop", "restore port-drop"),
    ("Latence et perte", "inject netem", "restore netem"),
]

STATUTS_ACTIFS = {"en_cours", "executee"}


def libelle_incident(statut: str | None) -> tuple[str, str]:
    return STATUTS_INCIDENT.get(statut or "", (statut or "inconnu", "gray"))


def libelle_correction(statut: str | None) -> tuple[str, str]:
    return STATUTS_CORRECTION.get(statut or "", (statut or "inconnu", "gray"))


def libelle_action(action: str) -> str:
    return ACTIONS.get(action, action)


# --------------------------------------------------------------------------
# Client HTTP
# --------------------------------------------------------------------------
class ApiErreur(Exception):
    """Erreur lisible par un humain, affichée telle quelle dans la console."""


class Api:
    def __init__(self, base_url: str = API_URL, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def _requete(self, methode: str, chemin: str, *, timeout: float | None = None,
                 **kwargs: Any) -> requests.Response:
        url = f"{self.base_url}{chemin}"
        try:
            r = self.session.request(methode, url, timeout=timeout or self.timeout, **kwargs)
        except requests.Timeout:
            raise ApiErreur(f"L'API de l'agent n'a pas répondu à temps ({chemin}).") from None
        except requests.RequestException:
            raise ApiErreur(f"L'API de l'agent ne répond pas sur {self.base_url}.") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            if isinstance(detail, list):  # erreurs de validation FastAPI
                detail = "; ".join(str(d.get("msg", d)) for d in detail)
            raise ApiErreur(detail or f"Erreur {r.status_code} sur {chemin}.")
        return r

    def sante(self) -> dict:
        return self._requete("GET", "/sante", timeout=3).json()

    def incidents(self, limite: int = 50) -> list[dict]:
        return self._requete("GET", "/incidents", params={"limite": limite}).json()

    def incident(self, incident_id: int) -> dict:
        return self._requete("GET", f"/incidents/{incident_id}").json()

    def rapport(self, incident_id: int) -> str:
        return self._requete("GET", f"/incidents/{incident_id}/rapport").text

    def alerte(self, message: str, source: str = "utilisateur") -> int:
        """Crée un incident ; l'enquête se poursuit en tâche de fond côté agent."""
        r = self._requete("POST", "/alertes", json={"message": message, "source": source})
        return int(r.json()["incident_id"])

    def valider(self, correction_id: int, decide_par: str) -> dict:
        # Exécution par l'injecteur puis re-test : peut prendre plusieurs dizaines de secondes
        return self._requete("POST", f"/corrections/{correction_id}/valider", timeout=120,
                             json={"decide_par": decide_par}).json()

    def refuser(self, correction_id: int, decide_par: str, motif: str = "") -> dict:
        return self._requete("POST", f"/corrections/{correction_id}/refuser",
                             json={"decide_par": decide_par, "motif": motif}).json()


# --------------------------------------------------------------------------
# Mise en forme
# --------------------------------------------------------------------------
_RUBRIQUES = {
    "cause": r"CAUSE PROBABLE",
    "preuves": r"PREUVES",
    "eliminees": r"HYPOTH[ÈE]SES [ÉE]LIMIN[ÉE]ES",
    "correction": r"CORRECTION PROPOS[ÉE]E",
}


def analyser_diagnostic(texte: str | None) -> dict[str, str]:
    """Découpe le rapport final de l'agent (format imposé par le prompt système).

    Renvoie les rubriques trouvées ; si le format n'est pas respecté, tout le texte va dans
    « cause » pour que la console affiche quand même la conclusion.
    """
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


def _nombre(v: Any) -> str:
    if v is None:
        return "?"
    if isinstance(v, float):
        return f"{v:g}".replace(".", ",")
    return str(v)


def lire_json(texte: str | None) -> dict:
    try:
        v = json.loads(texte or "")
    except (json.JSONDecodeError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


def resume_appel(appel: dict) -> str:
    """Une ligne lisible pour le résultat d'un appel d'outil."""
    res = lire_json(appel.get("sortie"))
    outil = appel.get("outil")
    if not appel.get("succes"):
        return f"erreur : {res.get('erreur') or 'sortie illisible'}"
    if not res:
        return "sortie tronquée"
    if outil == "ping":
        txt = f"{res.get('verdict', '?')}, {_nombre(res.get('recus'))}/{_nombre(res.get('emis'))} reçus"
        if res.get("perte_pct") is not None:
            txt += f", perte {_nombre(res.get('perte_pct'))} %"
        if res.get("rtt_moyen_ms") is not None:
            txt += f", {_nombre(res.get('rtt_moyen_ms'))} ms en moyenne"
        return txt
    if outil == "dns_lookup":
        if res.get("verdict") == "ok":
            return "résolution OK : " + ", ".join(map(str, res.get("reponses") or []))
        return f"résolution en échec : {res.get('erreur') or res.get('statut') or '?'}"
    if outil == "scan_ports":
        return ", ".join(f"port {p.get('port')} {p.get('etat')}" for p in res.get("ports", [])) \
            or "aucun port"
    if outil == "traceroute":
        sauts = res.get("sauts") or []
        etat = "destination atteinte" if res.get("destination_atteinte") else "destination non atteinte"
        return f"{etat}, {len(sauts)} saut(s)"
    if outil == "lire_logs":
        n = len(res.get("lignes") or [])
        return res.get("remarque") or f"{n} ligne(s) lue(s)"
    if outil == "proposer_correction":
        return "correction enregistrée, rien n'a été exécuté"
    return res.get("verdict") or res.get("statut") or "terminé"


def arguments_lisibles(arguments: Any) -> str:
    """{"host": "target-web", "count": 4} -> host=target-web, count=4"""
    if isinstance(arguments, str):
        arguments = lire_json(arguments) or arguments
    if not isinstance(arguments, dict):
        return str(arguments)
    parties = []
    for k, v in arguments.items():
        if isinstance(v, list):
            v = ",".join(map(str, v))
        elif isinstance(v, str) and len(v) > 60:
            v = v[:57] + "..."
        parties.append(f"{k}={v}")
    return ", ".join(parties)


def chronologie(inc: dict) -> list[dict]:
    """Associe chaque étape « appel_outil » à son appel journalisé (même ordre en base).

    Renvoie une liste d'éléments {type, heure, texte, appel?} prête à afficher.
    """
    appels = list(inc.get("appels_outils") or [])
    # Le texte final de l'agent est journalisé deux fois (raisonnement puis conclusion)
    conclusions = {(e.get("contenu") or "").strip() for e in inc.get("etapes") or []
                   if e.get("type") == "conclusion"}
    elements = []
    for e in inc.get("etapes") or []:
        if e.get("type") == "raisonnement" and (e.get("contenu") or "").strip() in conclusions:
            continue
        el = {"type": e.get("type"), "heure": (e.get("horodatage") or "")[11:19],
              "texte": e.get("contenu") or ""}
        if el["type"] == "appel_outil":
            info = lire_json(el["texte"])
            el["outil"] = info.get("outil", "?")
            el["arguments"] = arguments_lisibles(info.get("arguments", {}))
            if appels and appels[0].get("outil") == el["outil"]:
                el["appel"] = appels.pop(0)
        elements.append(el)
    return elements


def heure(iso: str | None) -> str:
    """'2026-12-19T10:04:12+00:00' -> '10:04:12' (heure UTC, celle de Dakar)."""
    return (iso or "")[11:19] or "?"


def apercu(texte: str, n: int = 60) -> str:
    texte = " ".join((texte or "").split())
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def correction_en_attente(inc: dict) -> dict | None:
    return next((c for c in inc.get("corrections") or [] if c.get("statut") == "en_attente"), None)


def statistiques(incidents: list[dict]) -> dict[str, Any]:
    durees = [i["duree_s"] for i in incidents if i.get("duree_s") is not None]
    return {
        "total": len(incidents),
        "a_valider": sum(1 for i in incidents if i.get("statut") == "attente_validation"),
        "resolus": sum(1 for i in incidents if i.get("statut") == "resolu"),
        "en_cours": sum(1 for i in incidents if i.get("statut") == "en_cours"),
        "duree_moyenne": round(sum(durees) / len(durees), 1) if durees else None,
    }
