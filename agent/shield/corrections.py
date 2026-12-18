"""Validation humaine, exécution d'une correction et re-test.

L'agent n'a aucun droit sur le labo : une correction validée est transmise au
service injecteur (catalogue fermé d'actions, jeton partagé), puis un re-test en
lecture seule vérifie que la panne a disparu.
"""
from __future__ import annotations

import json
import time

import httpx

from .config import Settings, get_settings
from .db import Database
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
    if execution.get("ok"):
        ctx = ContexteOutil(incident_id=c["incident_id"], db=db, settings=settings)
        for _ in range(3):  # le service peut mettre une seconde à revenir
            resolu, preuve = _retest(c, ctx)
            if resolu:
                break
            time.sleep(1.5)

    statut = "resolue" if resolu else "echec"
    db.maj_correction(correction_id, statut=statut,
                      resultat_execution=json.dumps(execution, ensure_ascii=False)[:2000],
                      resultat_retest=json.dumps(preuve, ensure_ascii=False)[:2000])
    db.ajouter_etape(c["incident_id"], "retest",
                     "Re-test : panne résolue." if resolu else "Re-test : panne toujours présente.")
    db.maj_incident(c["incident_id"], statut=statut_incident(db, c["incident_id"]))
    return db.correction(correction_id)


def refuser(correction_id: int, decide_par: str, motif: str, db: Database) -> dict:
    c = db.correction(correction_id)
    if c is None:
        raise KeyError(correction_id)
    if not db.decider_correction(correction_id, "refusee", decide_par, motif):
        raise _deja_traitee(db, correction_id)
    db.ajouter_etape(c["incident_id"], "validation",
                     f"Correction {correction_id} refusée par {decide_par} : {motif}")
    db.maj_incident(c["incident_id"], statut=statut_incident(db, c["incident_id"]))
    return db.correction(correction_id)
