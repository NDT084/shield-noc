"""API FastAPI de SHIELD."""
from __future__ import annotations

import hmac
import logging
from functools import lru_cache
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import __version__
from .agent import diagnostiquer
from .comprendre import Indisponible, classer
from .config import get_settings
from .corrections import CorrectionRefusee, refuser, valider
from .db import Database
from .report import rapport_markdown

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="SHIELD agent-api", version=__version__,
              description="Agent de diagnostic réseau : autonome pour comprendre, prudent pour agir.")


@lru_cache
def get_db() -> Database:
    return Database(get_settings().db_path)


class Alerte(BaseModel):
    message: str = Field(min_length=3, max_length=2000,
                         examples=["Le site web.lab.local ne répond plus"])
    source: Literal["utilisateur", "api", "telegram"] = "api"


class MessageLibre(BaseModel):
    message: str = Field(min_length=1, max_length=500, examples=["Corrige la panne du DNS"])


class Decision(BaseModel):
    decide_par: str = Field(min_length=1, max_length=80, examples=["technicien"])
    motif: str = Field("", max_length=400)


def exiger_jeton(x_validation_token: str = Header("")) -> None:
    """Sans le jeton de la console ou du bot, personne ne décide. Pas de jeton réglé : tout est refusé."""
    attendu = get_settings().validation_token
    if not attendu:
        raise HTTPException(503, "validation désactivée : SHIELD_VALIDATION_TOKEN manque "
                                 "(lancer scripts/creer-secrets.sh)")
    if not hmac.compare_digest(x_validation_token.encode(), attendu.encode()):
        raise HTTPException(401, "jeton de validation absent ou incorrect")


@app.get("/", include_in_schema=False)
def racine():
    return RedirectResponse("/docs")


@app.get("/sante")
def sante():
    s = get_settings()
    return {"ok": True, "version": __version__, "mode_llm": s.mode_effectif,
            "modele": s.modele_effectif}


@app.post("/alertes", status_code=202)
def recevoir_alerte(alerte: Alerte, taches: BackgroundTasks, attendre: bool = False):
    """Crée un incident et lance l'enquête (en tâche de fond, ou en attendant si attendre=true)."""
    db = get_db()
    incident_id = db.creer_incident(alerte.message, alerte.source)
    if attendre:
        return diagnostiquer(incident_id, db)
    taches.add_task(diagnostiquer, incident_id, db)
    return {"incident_id": incident_id, "statut": "en_cours"}


@app.post("/comprendre")
def comprendre_message(demande: MessageLibre):
    """Classe un message du bot (corriger, signaler, hors_sujet). Ne lance et ne répare rien."""
    try:
        return classer(demande.message, get_settings())
    except Indisponible as exc:
        raise HTTPException(503, str(exc)) from None


@app.get("/incidents")
def lister_incidents(limite: int = 50):
    return get_db().incidents(min(max(limite, 1), 200))


@app.get("/incidents/{incident_id}")
def detail_incident(incident_id: int):
    inc = get_db().detail_incident(incident_id)
    if inc is None:
        raise HTTPException(404, "incident introuvable")
    return inc


@app.get("/incidents/{incident_id}/rapport", response_class=PlainTextResponse)
def rapport(incident_id: int):
    inc = get_db().detail_incident(incident_id)
    if inc is None:
        raise HTTPException(404, "incident introuvable")
    return PlainTextResponse(rapport_markdown(inc), media_type="text/markdown; charset=utf-8")


@app.post("/corrections/{correction_id}/valider", dependencies=[Depends(exiger_jeton)])
def valider_correction(correction_id: int, decision: Decision):
    """Validation humaine : exécute la correction puis lance le re-test."""
    try:
        return valider(correction_id, decision.decide_par, get_db())
    except KeyError:
        raise HTTPException(404, "correction introuvable") from None
    except CorrectionRefusee as exc:
        raise HTTPException(409, str(exc)) from None


@app.post("/corrections/{correction_id}/refuser", dependencies=[Depends(exiger_jeton)])
def refuser_correction(correction_id: int, decision: Decision):
    try:
        return refuser(correction_id, decision.decide_par, decision.motif, get_db())
    except KeyError:
        raise HTTPException(404, "correction introuvable") from None
    except CorrectionRefusee as exc:
        raise HTTPException(409, str(exc)) from None
