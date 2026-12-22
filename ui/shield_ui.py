"""Client HTTP de l'API de l'agent et mise en forme pour la console SHIELD.

Ce module ne dépend pas de Streamlit : il est testé seul (tests/test_shield_ui.py).
"""
from __future__ import annotations

import html
import json
import os
import re
from typing import Any, Literal

import requests

JETON = os.environ.get("SHIELD_VALIDATION_TOKEN", "").strip()  # exigé pour décider
API_URL = os.environ.get("SHIELD_API_URL", "http://localhost:8000").rstrip("/")

# --------------------------------------------------------------------------
# Libellés
# --------------------------------------------------------------------------
CouleurBadge = Literal["blue", "gray", "green", "orange", "red", "violet"]

STATUTS_INCIDENT: dict[str, tuple[str, CouleurBadge]] = {
    # statut : (libellé, couleur du badge Streamlit)
    "en_cours": ("Enquête en cours", "blue"),
    "diagnostique": ("Diagnostiqué", "gray"),
    "attente_validation": ("À valider", "orange"),
    "resolu": ("Résolu", "green"),
    "partiel": ("Réparé en partie", "orange"),
    "echec": ("Échec", "red"),
    "incomplet": ("Incomplet", "violet"),
}

STATUTS_CORRECTION: dict[str, tuple[str, CouleurBadge]] = {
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


def libelle_incident(statut: str | None) -> tuple[str, CouleurBadge]:
    return STATUTS_INCIDENT.get(statut or "", (statut or "inconnu", "gray"))


def libelle_correction(statut: str | None) -> tuple[str, CouleurBadge]:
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
        self.jeton = JETON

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
                             headers={"X-Validation-Token": self.jeton},
                             json={"decide_par": decide_par}).json()

    def refuser(self, correction_id: int, decide_par: str, motif: str = "") -> dict:
        return self._requete("POST", f"/corrections/{correction_id}/refuser", timeout=60,
                             headers={"X-Validation-Token": self.jeton},
                             json={"decide_par": decide_par, "motif": motif}).json()


# --------------------------------------------------------------------------
# Mise en forme
# --------------------------------------------------------------------------
_RUBRIQUES = {
    "alerte_fr": r"ALERTE EN FRAN[ÇC]AIS",  # seulement pour une alerte venue de Telegram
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
        if m.lastgroup is not None:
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
            return "résolution OK : " + ", ".join(
                str(r.get("valeur") if isinstance(r, dict) else r) for r in res.get("reponses") or [])
        return f"résolution en échec : {res.get('erreur') or res.get('statut') or '?'}"
    if outil == "scan_ports":
        mots = {"ferme": "fermé", "filtre": "filtré", "hote_injoignable": ": machine injoignable"}
        return ", ".join(f"port {p.get('port')} {mots.get(p.get('etat'), p.get('etat'))}"
                         for p in res.get("ports", [])) \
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


# --------------------------------------------------------------------------
# Parcours en 4 étapes : où en est l'incident, et qui doit agir
# --------------------------------------------------------------------------
PARCOURS: list[tuple[str, str]] = [
    ("Signaler", "Vous décrivez le symptôme"),
    ("Enquêter", "L'agent teste le réseau, sans rien modifier"),
    ("Décider", "Vous validez ou refusez la correction"),
    ("Vérifier", "SHIELD re-teste et confirme"),
]


def texte_restes(inc: dict) -> str:
    restes = ", ".join(inc.get("pannes_restantes") or [])
    return ("Première panne réparée, mais il en reste une autre"
            + (f" ({restes})" if restes else "") + ". Renvoyez une alerte.")


def parcours(inc: dict | None) -> dict[str, Any]:
    """{"etats": état de chaque étape (fait, actif, erreur, attente), "consigne": quoi faire}."""
    def etats(courant: int, etat: str) -> list[str]:
        return ["fait"] * courant + [etat] + ["attente"] * (len(PARCOURS) - courant - 1)

    if not inc:
        return {"etats": etats(0, "actif"),
                "consigne": "Choisissez un symptôme, puis envoyez l'alerte."}
    statut = inc.get("statut")
    corrections = {c.get("statut") for c in inc.get("corrections") or []}
    if "executee" in corrections:
        return {"etats": etats(3, "actif"),
                "consigne": "Correction en cours, puis re-test. Rien à faire."}
    if statut == "en_cours":
        return {"etats": etats(1, "actif"),
                "consigne": "L'agent enquête. Rien à faire pour l'instant."}
    if statut == "attente_validation":
        return {"etats": etats(2, "actif"),
                "consigne": "À vous : lisez la cause, puis validez ou refusez la correction."}
    if statut == "resolu":
        return {"etats": ["fait"] * 4, "consigne": "Panne résolue, confirmée par le re-test."}
    if statut == "partiel":
        return {"etats": etats(3, "erreur"), "consigne": texte_restes(inc)}
    if statut == "echec" and "echec" in corrections:
        return {"etats": etats(3, "erreur"),
                "consigne": "La correction est passée, mais la panne est toujours là. "
                            "Relancez une alerte."}
    if statut in ("echec", "incomplet"):
        return {"etats": etats(1, "erreur"),
                "consigne": "L'enquête s'est arrêtée avant la fin. Renvoyez l'alerte."}
    if "refusee" in corrections:
        return {"etats": ["fait"] * 3 + ["attente"],
                "consigne": "Correction refusée : rien n'a été exécuté."}
    return {"etats": ["fait", "fait", "attente", "attente"],
            "consigne": "Enquête terminée : aucune correction à valider."}


def html_parcours(inc: dict | None) -> str:
    p = parcours(inc)
    marques = {"fait": "✓", "erreur": "!"}
    blocs = "".join(
        f'<li class="{etat}"><b>{marques.get(etat, i)}</b><div><strong>{nom}</strong>'
        f'<span>{role}</span></div></li>'
        for i, ((nom, role), etat) in enumerate(zip(PARCOURS, p["etats"]), 1))
    return (f'<ol class="parcours">{blocs}</ol>'
            f'<p class="consigne" role="status">{html.escape(p["consigne"])}</p>')


# --------------------------------------------------------------------------
# Carte du labo : ce que l'enquête a prouvé sur chaque machine
# --------------------------------------------------------------------------
HOTES = {"172.20.0.10": "target-web", "172.20.0.53": "target-dns"}
ETATS_CARTE = {"inconnu": "pas encore testé", "ok": "répond", "lent": "dégradé",
               "panne": "en panne", "repare": "réparé"}
_GRAVITE = {"inconnu": 0, "ok": 1, "lent": 2, "panne": 3}


def etat_carte(inc: dict | None) -> dict[str, str]:
    """État de target-web et target-dns, déduit des seuls résultats d'outils de l'incident."""
    etats = {"target-web": "inconnu", "target-dns": "inconnu"}

    def noter(hote: str | None, etat: str) -> None:
        if hote in etats and _GRAVITE[etat] > _GRAVITE[etats[hote]]:
            etats[hote] = etat

    for a in (inc or {}).get("appels_outils") or []:
        res = lire_json(a.get("sortie"))
        if not a.get("succes") or not res:
            continue
        hote = HOTES.get(res.get("ip") or "", res.get("cible"))
        if a.get("outil") == "ping":
            noter(hote, {"joignable": "ok", "degrade": "lent",
                         "injoignable": "panne"}.get(res.get("verdict") or "", "inconnu"))
        elif a.get("outil") == "scan_ports":
            utiles = [p.get("etat") for p in res.get("ports") or []
                      if (hote, p.get("port")) in {("target-web", 80), ("target-dns", 53)}]
            for etat in utiles:
                noter(hote, "ok" if etat == "ouvert" else "panne")
        elif a.get("outil") == "dns_lookup":
            noter("target-dns", "ok" if res.get("verdict") == "ok" else "panne")
    for c in (inc or {}).get("corrections") or []:
        if c.get("statut") == "resolue" and c.get("cible") in etats:
            etats[c["cible"]] = "repare"
    for reste in (inc or {}).get("pannes_restantes") or []:
        for hote in etats:
            if hote in reste:
                etats[hote] = "panne"
    return etats


def svg_carte(inc: dict | None) -> str:
    e = etat_carte(inc)
    web, dns = e["target-web"], e["target-dns"]
    actif = " actif" if (inc or {}).get("statut") == "en_cours" else ""
    titre = f"Agent relié au serveur DNS ({ETATS_CARTE[dns]}) et au site web ({ETATS_CARTE[web]})"

    def noeud(y: int, nom: str, detail: str, etat: str) -> str:
        return (f'<g class="noeud {etat}"><rect x="190" y="{y}" width="326" height="80" rx="6"/>'
                f'<circle cx="216" cy="{y + 40}" r="9"/>'
                f'<text class="nom" x="240" y="{y + 34}">{nom}</text>'
                f'<text class="detail" x="240" y="{y + 60}">{detail} · {ETATS_CARTE[etat]}</text></g>')

    return (f'<svg class="carte{actif}" viewBox="0 0 520 200" role="img" aria-label="{titre}">'
            f'<path class="lien {dns}" d="M122 100 H140 L160 50 H190"/>'
            f'<path class="lien {web}" d="M122 100 H140 L160 150 H190"/>'
            '<g class="agent"><path d="M64 36 L122 58 V104 C122 136 96 156 64 168 '
            'C32 156 6 136 6 104 V58 Z"/><text x="64" y="97">Agent</text>'
            '<text class="detail" x="64" y="120">SHIELD</text></g>'
            f'{noeud(10, "Serveur DNS", "port 53", dns)}{noeud(110, "Site web", "port 80", web)}</svg>')


def html_chiffres(incidents: list[dict]) -> str:
    s = statistiques(incidents)
    duree = f"{_nombre(s['duree_moyenne'])} s" if s["duree_moyenne"] is not None else "–"
    cases = [(s["total"], "incidents reçus", ""),
             (s["a_valider"], "à valider par vous", "urgent" if s["a_valider"] else ""),
             (s["resolus"], "pannes résolues", "bon"),
             (duree, "pour un diagnostic, en moyenne", "")]
    return '<div class="chiffres">' + "".join(
        f'<div class="{c}"><strong>{v}</strong><span>{t}</span></div>' for v, t, c in cases) + "</div>"
