"""L'incident raconté sans jargon, pour la première page du rapport PDF.

Tout vient des tests journalisés et des décisions humaines, jamais du texte libre de l'IA
(sauf la cause, quand aucune correction ne permet de la dire simplement).
"""
from __future__ import annotations

import re

import shield_ui as ui

MACHINES = {"target-web": "le serveur du site", "target-dns": "le serveur DNS"}
ENTREES = {("target-web", 80): "L'entrée du site (port 80)",
           ("target-dns", 53): "L'entrée du service DNS (port 53)"}
JOURNAUX = {"dnsmasq": "du service DNS", "nginx_error": "des erreurs du site",
            "nginx_access": "des visites du site"}

LEXIQUE = [
    ("DNS", "L'annuaire du réseau. Il transforme le nom d'un site en adresse de machine."),
    ("Port", "Une porte d'entrée numérotée sur une machine. Un site web utilise la porte 80."),
    ("Pare-feu", "Un gardien qui laisse passer ou bloque ce qui arrive sur une machine."),
    ("Milliseconde (ms)", "Un millième de seconde. Au-dessus de 100 ms, SHIELD considère que c'est lent."),
]


def sans_fleches(texte: str) -> str:
    """« ping → joignable » devient « ping : joignable »."""
    return re.sub(r"[ \t\u00a0]*(?:→|⇒|->|=>)[ \t\u00a0]*", " : ", texte or "")


def _majuscule(texte: str) -> str:
    return texte[:1].upper() + texte[1:]


def machine(nom: str | None) -> str:
    return MACHINES.get(nom or "", nom or "la machine")


def _du(nom: str | None) -> str:
    return re.sub(r"^de le ", "du ", f"de {machine(nom)}")


def _duree(ms) -> str:
    return "moins d'une milliseconde" if ms < 1 else f"{ui._nombre(round(ms))} ms en moyenne"


# --------------------------------------------------------------------------
# Les tests : une question, une réponse, un avis (bon, lent, probleme, info)
# --------------------------------------------------------------------------
def _ping(res: dict, hote: str) -> tuple[str, str, str]:
    question = f"{_majuscule(machine(hote))} répond-il ?"
    emis, recus, rtt = res.get("emis"), res.get("recus"), res.get("rtt_moyen_ms")
    if res.get("verdict") == "injoignable":
        envoyes = f" {emis} messages envoyés, aucune réponse." if emis else " Aucune réponse."
        return question, "Non." + envoyes, "probleme"
    reponse = f" {emis} messages envoyés, {recus} réponses reçues."
    if res.get("verdict") == "joignable":
        if rtt is not None:
            reponse += f" Temps de réponse : {_duree(rtt)}."
        return question, "Oui." + reponse, "bon"
    if rtt is not None and rtt > ui.LENTEUR_MS:
        reponse += f" C'est lent : {_duree(rtt)}."
    if res.get("perte_pct"):
        reponse += f" {ui._nombre(res['perte_pct'])} % des messages se perdent."
    return question, "Oui, mais mal." + reponse, "lent"


def _dns(res: dict) -> tuple[str, str, str]:
    nom = res.get("domaine") or "du site"
    question = f"Le nom {nom} est-il reconnu ?"
    adresses = [str(r.get("valeur")) for r in res.get("reponses") or [] if isinstance(r, dict)]
    if res.get("verdict") == "ok":
        if nom == ui.SITE and ui.IP_SITE not in adresses:
            return question, f"Oui, mais il mène à une mauvaise adresse : {', '.join(adresses)}.", "probleme"
        return question, f"Oui. Il mène à l'adresse {', '.join(adresses)}.", "bon"
    if res.get("statut"):
        return question, "Non. Le serveur DNS répond, mais il ne connaît pas ce nom.", "probleme"
    if "refus" in (res.get("erreur") or ""):
        return question, "Non. La machine est là, mais son service DNS ne fonctionne pas.", "probleme"
    return question, "Non. Le serveur DNS n'a donné aucune réponse.", "probleme"


def _port(port: dict, hote: str) -> tuple[str, str, str]:
    numero, etat = port.get("port"), port.get("etat")
    connue = (hote, numero) in ENTREES
    entree = ENTREES.get((hote, numero), f"La porte {numero} {_du(hote)}")
    question = f"{entree} est-elle ouverte ?"
    if etat == "ouvert":
        return question, "Oui.", "bon"
    reponse = {"filtre": "Non. Elle est bloquée, sans doute par un pare-feu.",
               "hote_injoignable": "Non. La machine entière ne répond pas."
               }.get(etat, "Non. Aucun service ne répond derrière.")
    # Une porte que le site n'utilise pas peut être fermée sans aucune panne
    return question, reponse, "probleme" if connue or etat != "ferme" else "info"


def verifications(appels: list[dict]) -> list[tuple[str, str, str]]:
    """(question, réponse, avis) pour chaque test de l'enquête, sans répétition à l'identique."""
    lignes: list[tuple[str, str, str]] = []
    for a in appels:
        outil, res = a.get("outil"), ui.lire_json(a.get("sortie"))
        hote = ui.HOTES.get(res.get("ip") or "", res.get("cible") or "")
        if outil == "proposer_correction":
            continue
        if not a.get("succes") or not res:
            nom = {"ping": "réponse d'une machine", "dns_lookup": "nom du site",
                   "scan_ports": "portes ouvertes", "lire_logs": "lecture d'un journal",
                   "traceroute": "chemin sur le réseau"}.get(outil or "", outil or "?")
            nouvelles = [(f"Test « {nom} »", "Ce test n'a pas donné de résultat lisible.", "info")]
        elif outil == "ping":
            nouvelles = [_ping(res, hote)]
        elif outil == "dns_lookup":
            nouvelles = [_dns(res)]
        elif outil == "scan_ports":
            nouvelles = [_port(p, hote) for p in res.get("ports") or []]
        elif outil == "traceroute":
            atteint = res.get("destination_atteinte")
            nouvelles = [(f"Le chemin jusqu'à {machine(hote)} est-il complet ?".replace("à le ", "au "),
                          "Oui." if atteint else "Non. Il s'arrête avant l'arrivée.",
                          "bon" if atteint else "probleme")]
        elif outil == "lire_logs":
            n = len(res.get("lignes") or [])
            nouvelles = [(f"Que dit le journal {JOURNAUX.get(res.get('source') or '', 'de la machine')} ?",
                          f"{n} ligne{'s' if n > 1 else ''} relue{'s' if n > 1 else ''} par l'IA."
                          if n else "Il est vide.", "info")]
        else:
            continue
        lignes += [x for x in nouvelles if x not in lignes]
    return lignes


# --------------------------------------------------------------------------
# L'histoire de l'incident en quelques phrases
# --------------------------------------------------------------------------
def _cause(c: dict) -> str:
    cible, port = c.get("cible"), c.get("port")
    if c.get("action") == "redemarrer_conteneur":
        suite = ("Sans cet annuaire, le site ne s'ouvre plus par son nom." if cible == "target-dns"
                 else "Le site ne pouvait donc pas s'ouvrir.")
        return f"{_majuscule(machine(cible))} était éteint. {suite}"
    if c.get("action") == "redemarrer_dnsmasq":
        return ("Le service DNS était arrêté, alors que sa machine fonctionnait. "
                "Sans cet annuaire, le site ne s'ouvre plus par son nom.")
    if c.get("action") == "supprimer_regle_filtrage":
        entree = ENTREES.get((cible, port), f"La porte {port} {_du(cible)}")
        return f"{entree} était bloquée par un pare-feu."
    if c.get("action") == "supprimer_netem":
        return f"La liaison avec {machine(cible)} était ralentie ou perdait des messages."
    return sans_fleches(c.get("cause") or "")


def _reparation(c: dict) -> str:
    cible = c.get("cible")
    entree = ENTREES.get((cible, c.get("port")), f"La porte {c.get('port')} {_du(cible)}")
    return {"redemarrer_conteneur": f"rallumer {machine(cible)}",
            "redemarrer_dnsmasq": "relancer le service DNS",
            "supprimer_regle_filtrage": f"débloquer {entree[:1].lower() + entree[1:]}",
            "supprimer_netem": f"supprimer le ralentissement vers {machine(cible)}",
            }.get(c.get("action") or "", ui.libelle_action(c.get("action") or "").lower())


def _decision(c: dict) -> str:
    qui = c.get("decide_par") or "Un technicien"
    texte = f"SHIELD a proposé de {_reparation(c)}. "
    return texte + {
        "en_attente": "Un technicien doit encore donner son accord.",
        "refusee": f"{qui} a refusé" + (f" : {c['motif']}." if c.get("motif") else "."),
        "executee": f"{qui} a donné son accord. La réparation est en cours.",
        "resolue": f"{qui} a donné son accord, et la réparation a été faite.",
        "echec": f"{qui} a donné son accord, mais la réparation n'a pas suffi.",
    }.get(c.get("statut") or "", "")


def _aucune_panne(inc: dict) -> bool:
    cause = ui.analyser_diagnostic(inc.get("diagnostic")).get("cause", "")
    return not inc.get("corrections") and bool(
        re.match(r"\W*(?:aucune?|pas de)\s+(?:panne|anomalie|problème)", cause, re.I))


def _reste(texte: str) -> str:
    """« le port 80 de target-web est filtré » devient « l'entrée du site (port 80) est bloquée »."""
    texte = (texte.replace("le port 80 de target-web est filtré", "l'entrée du site (port 80) est bloquée")
             .replace("le port 80 de target-web est", "l'entrée du site (port 80) est")
             .replace("est fermé", "est fermée")
             .replace("le service DNS de target-dns", "le service DNS"))
    for nom, simple in MACHINES.items():
        texte = texte.replace(nom, simple)
    return texte


def _resultat(inc: dict) -> str:
    statut, corrections = inc.get("statut"), inc.get("corrections") or []
    if statut == "resolu":
        return ("Panne réparée. SHIELD a ensuite tout revérifié : les deux machines, le DNS et le site."
                if ui.verification_complete(inc)
                else "Panne réparée. SHIELD a refait le test après la réparation.")
    if statut == "partiel":
        restes = " ; ".join(_reste(r) for r in inc.get("pannes_restantes") or [])
        return ("La première panne est réparée, mais il en reste une autre"
                + (f" : {restes}" if restes else "") + ". Il faut renvoyer une alerte.")
    if statut == "attente_validation":
        return "Rien n'a été modifié : SHIELD attend la décision d'un technicien."
    if statut == "en_cours":
        return "L'enquête est encore en cours."
    if any(c.get("statut") == "echec" for c in corrections):
        return "La panne est toujours là. Un technicien doit reprendre l'enquête."
    if statut in ("echec", "incomplet"):
        return "L'enquête n'est pas allée au bout. Il faut renvoyer l'alerte."
    if _aucune_panne(inc):
        return "Rien à réparer."
    return "Rien n'a été modifié sur le réseau."


def en_bref(inc: dict) -> list[tuple[str, str]]:
    """Quatre lignes : ce qui était signalé, trouvé, décidé, et le résultat."""
    corrections = inc.get("corrections") or []
    rubriques = ui.analyser_diagnostic(inc.get("diagnostic"))
    signale = inc.get("alerte") or ""
    compris = rubriques.get("alerte_fr", "")
    if compris.lower().rstrip(". ") not in signale.lower():   # utile en wolof, inutile si c'est pareil
        signale += f"\n(compris par SHIELD : {sans_fleches(compris)})"
    if corrections:
        trouve = "\n".join(dict.fromkeys(_cause(c) for c in corrections))
    elif _aucune_panne(inc):
        trouve = "Aucune panne. Tous les tests sont bons."
    else:
        trouve = re.sub(r"[*`]", "", sans_fleches(rubriques.get("cause", ""))) or "Pas de conclusion."
    decide = "\n".join(_decision(c) for c in corrections) or "Aucune réparation proposée."
    return [("Problème signalé", signale), ("Ce que SHIELD a trouvé", trouve),
            ("Ce qui a été décidé", decide), ("Résultat", _resultat(inc))]
