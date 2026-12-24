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
SITE, IP_SITE = "web.lab.local", "172.20.0.10"
LENTEUR_MS = 100   # même seuil que l'agent
ETATS_CARTE = {"inconnu": "pas encore testé", "ok": "répond", "lent": "dégradé",
               "panne": "en panne", "repare": "réparé"}
_GRAVITE = {"inconnu": 0, "ok": 1, "repare": 2, "lent": 3, "panne": 4}

# Un voyant par type de panne. En ajouter un ici suffit pour qu'il apparaisse sur la carte.
VOYANTS: dict[str, dict[str, str]] = {
    "target-dns": {"machine": "Machine", "service": "Service DNS", "liaison": "Liaison"},
    "target-web": {"machine": "Machine", "service": "Port 80", "liaison": "Liaison"},
}
VOYANT_REPARE = {"redemarrer_conteneur": "machine", "redemarrer_dnsmasq": "service",
                 "supprimer_regle_filtrage": "service", "supprimer_netem": "liaison"}
_PORT_UTILE = {"target-web": 80, "target-dns": 53}
_DUREE_DIG = re.compile(r"Query time: (\d+) msec")


def verification_complete(inc: dict | None) -> bool:
    """Après une réparation, l'agent re-teste les deux machines, le DNS et le port 80."""
    return any(e.get("type") == "verification" for e in (inc or {}).get("etapes") or [])


def etat_voyants(inc: dict | None) -> dict[str, dict[str, tuple[str, str]]]:
    """(état, texte) de chaque voyant, déduit des seuls résultats d'outils de l'incident."""
    # Enquête finie : ce qui n'a pas été testé ne le sera plus
    vide = "à tester" if not inc or inc.get("statut", "en_cours") == "en_cours" else "non testé"
    v = {h: {nom: ("inconnu", vide) for nom in noms} for h, noms in VOYANTS.items()}

    def noter(hote: str | None, nom: str, etat: str, texte: str) -> None:
        if hote in v and _GRAVITE[etat] > _GRAVITE[v[hote][nom][0]]:
            v[hote][nom] = (etat, texte)

    for a in (inc or {}).get("appels_outils") or []:
        res = lire_json(a.get("sortie"))
        if not a.get("succes") or not res:
            continue
        hote = HOTES.get(res.get("ip") or "", res.get("cible"))
        if a.get("outil") == "ping":
            verdict = res.get("verdict")
            if verdict == "injoignable":
                noter(hote, "machine", "panne", "ne répond pas")
            elif verdict in ("joignable", "degrade"):
                noter(hote, "machine", "ok", "répond")
                if verdict == "joignable":
                    noter(hote, "liaison", "ok", "normale")
                else:
                    rtt, perte = res.get("rtt_moyen_ms") or 0, res.get("perte_pct") or 0
                    mesures = [f"{round(rtt)} ms"] if rtt > LENTEUR_MS else []
                    mesures += [f"perte {round(perte)} %"] if perte else []
                    noter(hote, "liaison", "lent", ", ".join(mesures) or "ralentie")
        elif a.get("outil") == "scan_ports":
            for p in res.get("ports") or []:
                etat = p.get("etat")
                if etat == "hote_injoignable":
                    noter(hote, "machine", "panne", "ne répond pas")
                    continue
                if etat in ("ouvert", "ferme"):   # elle a répondu, même pour dire non
                    noter(hote, "machine", "ok", "répond")
                if p.get("port") != _PORT_UTILE.get(hote or ""):
                    continue   # un port sans intérêt fermé n'est pas une panne
                elif etat == "ouvert":
                    noter(hote, "service", "ok", "ouvert" if hote == "target-web" else "répond")
                    if (p.get("duree_ms") or 0) > LENTEUR_MS:
                        noter(hote, "liaison", "lent", "ralentie")
                else:
                    noter(hote, "service", "panne", "bloqué" if etat == "filtre" else
                          "fermé" if hote == "target-web" else "arrêté")
        elif a.get("outil") == "dns_lookup":
            adresses = [r.get("valeur") for r in res.get("reponses") or [] if isinstance(r, dict)]
            duree = _DUREE_DIG.search(res.get("sortie_brute") or "")
            # Une réponse, même un refus, prouve que la machine est allumée ; sa durée juge la liaison
            if res.get("statut") or "refus" in (res.get("erreur") or ""):
                noter("target-dns", "machine", "ok", "répond")
            if duree and int(duree[1]) > LENTEUR_MS:
                noter("target-dns", "liaison", "lent", "ralentie")
            elif duree:
                noter("target-dns", "liaison", "ok", "normale")
            if res.get("verdict") == "ok":
                if res.get("domaine") == SITE and adresses and IP_SITE not in adresses:
                    noter("target-dns", "service", "panne", "mauvaise adresse")
                else:
                    noter("target-dns", "service", "ok", "répond")
            elif not res.get("statut"):
                noter("target-dns", "service", "panne",
                      "arrêté" if "refus" in (res.get("erreur") or "") else "ne répond pas")
            elif res.get("domaine") != SITE or \
                    '"type": "' in (a.get("arguments") or "").replace('"type": "A"', ""):
                noter("target-dns", "service", "ok", "répond")   # il répond, le nom n'existe pas
            else:
                noter("target-dns", "service", "panne", "nom inconnu")

    for voyants in v.values():
        if voyants["machine"][0] == "panne":   # la machine est la cause, le reste n'est pas mesurable
            voyants["service"] = voyants["liaison"] = ("inconnu", "non testable")

    if verification_complete(inc):   # tout a été re-testé : ce qui n'est pas cité plus bas est bon
        bons = {"machine": "répond", "service": "répond", "liaison": "normale"}
        for hote, voyants in v.items():
            for nom in voyants:
                voyants[nom] = ("ok", "ouvert" if (hote, nom) == ("target-web", "service") else bons[nom])
    for c in (inc or {}).get("corrections") or []:
        nom = VOYANT_REPARE.get(c.get("action") or "")
        if c.get("statut") == "resolue" and c.get("cible") in v and nom:
            v[c["cible"]][nom] = ("repare", "réparée" if nom != "service" else "réparé")
    for reste in (inc or {}).get("pannes_restantes") or []:
        for hote in v:
            if hote not in reste:
                continue
            if "lent" in reste:
                v[hote]["liaison"] = ("panne", "ralentie")
            elif "service DNS" in reste:
                v[hote]["service"] = ("panne", "ne répond pas")
            elif "adresse" in reste:
                v[hote]["service"] = ("panne", "mauvaise adresse")
            elif "port" in reste:
                v[hote]["service"] = ("panne", "bloqué" if "filtré" in reste else "fermé")
            else:
                v[hote] = {"machine": ("panne", "ne répond pas"), "service": ("inconnu", "non testable"),
                           "liaison": ("inconnu", "non testable")}
    return v


def etat_carte(inc: dict | None) -> dict[str, str]:
    """État de target-web et target-dns : celui de leur voyant le plus grave."""
    return {hote: max((etat for etat, _ in voyants.values()), key=_GRAVITE.__getitem__)
            for hote, voyants in etat_voyants(inc).items()}


# Signe dessiné dans le voyant : l'état se lit aussi sans les couleurs
_SIGNES = {"ok": "m-4 0 3 3 5-6", "repare": "m-4 0 3 3 5-6", "panne": "m-3-3 6 6m0-6-6 6",
           "lent": "m0-5v6m0 3v1", "inconnu": "m-3 0h6"}


def svg_carte(inc: dict | None) -> str:
    e, v = etat_carte(inc), etat_voyants(inc)
    web, dns = e["target-web"], e["target-dns"]
    actif = " actif" if (inc or {}).get("statut") == "en_cours" else ""

    def decrire(hote: str) -> str:
        return ETATS_CARTE[e[hote]] + " : " + ", ".join(
            f"{VOYANTS[hote][nom]} {texte}" for nom, (_, texte) in v[hote].items())

    titre = html.escape(f"Agent relié au serveur DNS ({decrire('target-dns')}) "
                        f"et au site web ({decrire('target-web')})")

    def noeud(y: int, nom: str, hote: str) -> str:
        lignes = "".join(
            f'<g class="voyant {etat}"><circle cx="212" cy="{y + 58 + 28 * i}" r="9"/>'
            f'<path transform="translate(212 {y + 58 + 28 * i})" d="{_SIGNES[etat]}"/>'
            f'<text class="detail" x="230" y="{y + 64 + 28 * i}">{VOYANTS[hote][cle]}</text>'
            f'<text class="mesure" x="344" y="{y + 64 + 28 * i}">{html.escape(texte)}</text></g>'
            for i, (cle, (etat, texte)) in enumerate(v[hote].items()))
        return (f'<g class="noeud {e[hote]}"><rect x="190" y="{y}" width="326" height="132" rx="10"/>'
                f'<text class="nom" x="204" y="{y + 32}">{nom}</text></g>{lignes}')

    return (f'<svg class="carte{actif}" viewBox="0 0 520 292" role="img" aria-label="{titre}">'
            '<path class="circuit" d="M64 88V52M46 98V66l-12-12M82 98V66l12-12M64 204v36M46 194v32l-12 12'
            'M82 194v32l12 12"/>'
            f'<path class="lien {dns}" d="M116 132H140Q150 132 150 122V80Q150 70 160 70H190"/>'
            f'<path class="lien {web}" d="M116 160H140Q150 160 150 170V212Q150 222 160 222H190"/>'
            '<g class="agent"><path class="halo" d="M64 80 123 114V178L64 212 5 178V114Z"/>'
            '<path d="M64 90 114 119V173L64 202 14 173V119Z"/><text x="64" y="144">Agent</text>'
            '<text class="detail" x="64" y="166">SHIELD</text></g>'
            f'{noeud(4, "Serveur DNS", "target-dns")}{noeud(156, "Site web", "target-web")}'
            f'<g class="borne {dns}"><circle cx="116" cy="132" r="5"/><circle cx="190" cy="70" r="5"/></g>'
            f'<g class="borne {web}"><circle cx="116" cy="160" r="5"/><circle cx="190" cy="222" r="5"/></g></svg>')


def html_chiffres(incidents: list[dict]) -> str:
    s = statistiques(incidents)
    duree = f"{_nombre(s['duree_moyenne'])} s" if s["duree_moyenne"] is not None else "–"
    cases = [(s["total"], "incidents reçus", ""),
             (s["a_valider"], "à valider par vous", "urgent" if s["a_valider"] else ""),
             (s["resolus"], "pannes résolues", "bon"),
             (duree, "par diagnostic, en moyenne", "")]
    return '<div class="chiffres">' + "".join(
        f'<div class="{c}"><strong>{v}</strong><span>{t}</span></div>' for v, t, c in cases) + "</div>"
