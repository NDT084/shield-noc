"""Validation humaine, exécution d'une correction et re-test.

L'agent n'a aucun droit sur le labo : une correction validée est transmise au
service injecteur (catalogue fermé d'actions, jeton partagé), puis un re-test en
lecture seule vérifie que la panne a disparu. Avant de clore l'incident, une
vérification complète cherche une autre panne : réparer l'une ne répare pas l'autre.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from .bilan import IP_SITE, SITE
from .config import Settings, get_settings
from .db import PREFIXE_RESTES, Database
from .tools import ContexteOutil, appeler_outil


class CorrectionRefusee(Exception):
    pass


def _retest(correction: dict, ctx: ContexteOutil) -> tuple[bool, dict]:
    """Re-test adapté à l'action. Renvoie (panne résolue, preuve)."""
    action, cible = correction["action"], correction["cible"]
    if action == "redemarrer_dnsmasq":
        ok, res = appeler_outil("dns_lookup", {"domaine": "web.lab.local"}, ctx)
        return ok and res.get("verdict") == "ok", res
    if action == "supprimer_regle_filtrage":
        ok, res = appeler_outil("scan_ports", {"host": cible, "ports": [correction["port"]]}, ctx)
        return ok and all(p["etat"] == "ouvert" for p in res.get("ports", [])), res
    ok, res = appeler_outil("ping", {"host": cible, "count": 4}, ctx)
    return ok and res.get("verdict") == "joignable", res


def _ce_qui_reste(ctx: ContexteOutil) -> list[str]:
    """Un passage sur tout le chemin du site. Chaque phrase nomme la machine en cause."""
    tests = [("ping", {"host": "target-web", "count": 4}),
             ("ping", {"host": "target-dns", "count": 4}),
             ("dns_lookup", {"domaine": SITE}),
             ("scan_ports", {"host": "target-web", "ports": [80]})]
    with ThreadPoolExecutor(max_workers=len(tests)) as pool:
        resultats = list(pool.map(lambda t: appeler_outil(*t, ctx), tests))
    if not all(ok for ok, _ in resultats):
        return ["la vérification complète n'a pas pu se terminer"]
    web, dns, nom, scan = (res for _, res in resultats)

    restes = []
    for cible, ping in (("target-web", web), ("target-dns", dns)):
        if ping["verdict"] == "injoignable":
            restes.append(f"{cible} ne répond pas")
        elif ping["verdict"] != "joignable":
            restes.append(f"{cible} est lent ou perd des paquets")
    if dns["verdict"] == "joignable":   # sinon, la cause est déjà dite
        if nom["verdict"] != "ok":
            restes.append("le service DNS de target-dns ne répond pas")
        elif IP_SITE not in [r["valeur"] for r in nom["reponses"]]:
            restes.append(f"target-dns donne une mauvaise adresse pour {SITE}")
    if web["verdict"] != "injoignable":
        etat = scan["ports"][0]["etat"]
        if etat != "ouvert":
            mot = {"filtre": "filtré", "ferme": "fermé"}.get(etat, "injoignable")
            restes.append(f"le port 80 de target-web est {mot}")
    return restes


def pannes_restantes(ctx: ContexteOutil) -> list[str]:
    """Deux passages au plus : un service qui vient de redémarrer peut tarder une seconde."""
    restes = _ce_qui_reste(ctx)
    if restes:
        time.sleep(1.5)
        restes = _ce_qui_reste(ctx)
    return restes


def statut_incident(db: Database, incident_id: int) -> str:
    """Statut d'un incident d'après toutes ses corrections, pas seulement la dernière décidée."""
    statuts = [c["statut"] for c in db.corrections(incident_id)]
    if any(s in ("en_attente", "executee") for s in statuts):
        return "attente_validation"  # une autre correction attend ou s'exécute encore
    if "echec" in statuts:
        return "echec"
    if "resolue" in statuts:
        return "resolu"
    return "diagnostique"  # toutes refusées


def _derniere_a_decider(db: Database, c: dict) -> bool:
    """Vrai si aucune autre correction de l'incident n'attend, ne tourne ou n'a échoué."""
    return not any(x["statut"] in ("en_attente", "executee", "echec")
                   for x in db.corrections(c["incident_id"]) if x["id"] != c["id"])


def _clore(db: Database, incident_id: int, ctx: ContexteOutil, restes: list[str] | None) -> None:
    """Met à jour l'incident. « resolu » n'est écrit qu'après une vérification complète."""
    statut = statut_incident(db, incident_id)
    if statut == "resolu":
        if restes is None:   # deux corrections terminées au même instant
            restes = pannes_restantes(ctx)
        if restes:
            statut = "partiel"
        db.ajouter_etape(incident_id, "verification",
                         PREFIXE_RESTES + " ; ".join(restes) if restes else
                         "Vérification complète : les deux machines, le DNS et le port 80 sont bons.")
    db.maj_incident(incident_id, statut=statut)


def _deja_traitee(db: Database, correction_id: int) -> CorrectionRefusee:
    c = db.correction(correction_id)
    return CorrectionRefusee(f"correction déjà traitée (statut : {c['statut'] if c else '?'})")


def valider(correction_id: int, valide_par: str, db: Database,
            settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    c = db.correction(correction_id)
    if c is None:
        raise KeyError(correction_id)
    if not db.decider_correction(correction_id, "executee", valide_par):
        raise _deja_traitee(db, correction_id)
    db.ajouter_etape(c["incident_id"], "validation",
                     f"Correction {correction_id} ({c['action']} sur {c['cible']}) validée par "
                     f"{valide_par}.")
    try:
        r = httpx.post(f"{settings.injector_url}/fix",
                       json={"action": c["action"], "cible": c["cible"], "port": c["port"]},
                       headers={"X-Fix-Token": settings.fix_token}, timeout=40)
        execution = {"code_http": r.status_code, **r.json()}
    except (httpx.HTTPError, ValueError) as exc:
        execution = {"ok": False, "erreur": f"{type(exc).__name__} : {exc}"}

    resolu, preuve = False, {}
    ctx = ContexteOutil(incident_id=c["incident_id"], db=db, settings=settings)
    if execution.get("ok"):
        for _ in range(3):  # le service peut mettre une seconde à revenir
            resolu, preuve = _retest(c, ctx)
            if resolu:
                break
            time.sleep(1.5)

    # Faite pendant que la correction est encore « executee » : personne ne lit un faux résultat
    restes = pannes_restantes(ctx) if resolu and _derniere_a_decider(db, c) else None
    statut = "resolue" if resolu else "echec"
    db.maj_correction(correction_id, statut=statut,
                      resultat_execution=json.dumps(execution, ensure_ascii=False)[:2000],
                      resultat_retest=json.dumps(preuve, ensure_ascii=False)[:2000])
    db.ajouter_etape(c["incident_id"], "retest",
                     "Re-test : panne résolue." if resolu else "Re-test : panne toujours présente.")
    _clore(db, c["incident_id"], ctx, restes)
    return {**db.correction(correction_id),
            "pannes_restantes": db.detail_incident(c["incident_id"])["pannes_restantes"]}


def refuser(correction_id: int, decide_par: str, motif: str, db: Database,
            settings: Settings | None = None) -> dict:
    c = db.correction(correction_id)
    if c is None:
        raise KeyError(correction_id)
    ctx = ContexteOutil(incident_id=c["incident_id"], db=db, settings=settings or get_settings())
    deja_repare = any(x["statut"] == "resolue" for x in db.corrections(c["incident_id"]))
    restes = None
    if c["statut"] == "en_attente" and deja_repare and _derniere_a_decider(db, c):
        restes = pannes_restantes(ctx)
    if not db.decider_correction(correction_id, "refusee", decide_par, motif):
        raise _deja_traitee(db, correction_id)
    db.ajouter_etape(c["incident_id"], "validation",
                     f"Correction {correction_id} refusée par {decide_par} : {motif}")
    _clore(db, c["incident_id"], ctx, restes)
    return db.correction(correction_id)
