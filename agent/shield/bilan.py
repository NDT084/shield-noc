"""« Tout est correct » : une seule règle, fondée sur les résultats des outils.

L'agent s'en sert pour arrêter l'enquête à temps, et le bot Telegram pour choisir son message.
Au moindre doute (test mauvais, manquant ou illisible), la réponse est non.
"""
from __future__ import annotations

import json
import re

from .config import LAB_HOSTS

SITE = "web.lab.local"
IP_SITE = LAB_HOSTS[SITE]
LENTEUR_MS = 100   # même seuil que le ping (analyser_ping)

# Panne qui va et vient : un seul ping de 4 paquets peut passer entre les pertes, il en faut deux.
RE_INTERMITTENT = re.compile(r"\blent|latence|\bpertes?\b|\bcoup(?:e|ure)|moment|parfois|instable|"
                             r"\brame|y[ée]+x", re.I)
RE_DUREE_DIG = re.compile(r"Query time: (\d+) msec")
RE_AUCUNE_PANNE = re.compile(r"CAUSE PROBABLE\W*:[^\n]*\b(?:aucune?|pas de)\s+(?:panne|anomalie|"
                             r"problème|incident|défaut|dysfonctionnement)", re.I)
RE_SANS_CORRECTION = re.compile(r"CORRECTION PROPOS[ÉE]E\W*:\W*aucune", re.I)


def tests_bons(appels: list[dict], alerte: str = "") -> bool:
    """Vrai si ping du site, DNS et port 80 sont bons, et si aucun autre test n'est mauvais."""
    pings = 0
    dns = port_80 = False
    for appel in appels:
        outil = appel.get("outil")
        if outil not in ("ping", "dns_lookup", "scan_ports"):
            continue
        try:
            res = json.loads(appel.get("sortie") or "")
        except (TypeError, ValueError):
            return False
        if not appel.get("succes") or not isinstance(res, dict):
            return False
        if outil == "ping":
            if res.get("verdict") != "joignable":
                return False
            pings += res.get("ip") == IP_SITE
        elif outil == "dns_lookup":
            duree = RE_DUREE_DIG.search(res.get("sortie_brute") or "")
            if res.get("verdict") != "ok" or (duree and int(duree.group(1)) > LENTEUR_MS):
                return False
            if res.get("domaine") == SITE:
                if IP_SITE not in [r.get("valeur") for r in res.get("reponses") or []]:
                    return False   # le nom mène à une autre machine
                dns = True
        else:
            for p in res.get("ports") or []:
                if p.get("etat") in ("filtre", "hote_injoignable"):
                    return False
                if res.get("ip") == IP_SITE and p.get("port") == 80:
                    if p.get("etat") != "ouvert" or (p.get("duree_ms") or 0) > LENTEUR_MS:
                        return False
                    port_80 = True
    return dns and port_80 and pings >= (2 if RE_INTERMITTENT.search(alerte or "") else 1)


def aucune_panne(inc: dict) -> bool:
    """L'incident est clos, le rapport dit « aucune panne » et les tests le prouvent."""
    texte = inc.get("diagnostic") or ""
    return (inc.get("statut") == "diagnostique" and not inc.get("corrections")
            and bool(RE_AUCUNE_PANNE.search(texte)) and bool(RE_SANS_CORRECTION.search(texte))
            and tests_bons(inc.get("appels_outils") or [], inc.get("alerte") or ""))


def conclusion_par_les_tests(appels: list[dict]) -> str:
    """Rapport écrit par SHIELD quand l'IA n'a pas conclu alors que tous les tests sont bons."""
    faits = []
    for appel in appels:
        if appel.get("outil") not in ("ping", "dns_lookup", "scan_ports"):
            continue
        res = json.loads(appel["sortie"])
        if appel["outil"] == "ping":
            fait = f"ping {res.get('cible')} : {res.get('recus')}/{res.get('emis')} reçus"
        elif appel["outil"] == "dns_lookup":
            fait = f"{res.get('domaine')} → {', '.join(r['valeur'] for r in res['reponses'])}"
        else:
            fait = ", ".join(f"port {p['port']} de {res.get('cible')} {p['etat']}"
                             for p in res.get("ports") or [])
        if fait not in faits:
            faits.append(fait)
    return ("CAUSE PROBABLE : aucune panne détectée\n"
            "PREUVES : conclusion tirée des tests par SHIELD, car l'IA n'a pas conclu ; "
            + " ; ".join(faits) + "\n"
            "HYPOTHÈSES ÉLIMINÉES : serveur web injoignable, DNS en panne, port 80 fermé ou filtré\n"
            "CORRECTION PROPOSÉE : aucune")
