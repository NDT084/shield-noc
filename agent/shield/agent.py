"""Boucle de tool calling de SHIELD.

alerte -> LLM -> outil (validé, liste blanche, timeout, sortie tronquée) -> LLM ...
jusqu'à une conclusion, avec un budget de temps et un nombre d'appels plafonné.
Chaque étape et chaque appel d'outil est journalisé dans SQLite.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

from .bilan import conclusion_par_les_tests, tests_bons
from .config import Settings, get_settings
from .db import Database, maintenant
from .prompts import CONSIGNE_TELEGRAM, SYSTEM_PROMPT
from .tools import ContexteOutil, appeler_outil, resultat_pour_llm, schemas_outils

log = logging.getLogger("shield.agent")
_horloge = time.monotonic  # durée de l'enquête (remplacée dans les tests)

# Avec Groq (offre gratuite limitée en jetons par minute), les résultats d'outils sont
# envoyés sans la sortie brute des commandes quand l'analyse est déjà faite, et plus courts.
LIMITE_RESULTAT_GROQ = 1500

# Réponse vide du modèle (ni texte ni appel d'outil) : on lui demande de continuer,
# au plus RELANCES_MAX fois, au lieu de clore l'incident sans conclusion.
RELANCES_MAX = 2
RELANCE_REPONSE_VIDE = ("Ta réponse précédente était vide. Continue l'enquête avec les outils si "
                        "nécessaire, puis donne ta conclusion au format demandé.")


# Le modèle écrit parfois « proposer_correction(...) » dans son rapport au lieu
# d'appeler l'outil : rien n'arrive alors au technicien. On le lui redemande une fois.
RELANCE_CORRECTION = ("Tu as conclu sans appeler l'outil proposer_correction. Appelle maintenant "
                      "l'outil proposer_correction (un vrai appel d'outil, pas du texte), "
                      "puis redonne ton rapport au format demandé.")


# Le modèle (Groq) écrit parfois sa réflexion au lieu d'appeler l'outil suivant :
# on garde ce texte dans la conversation et on lui redemande l'appel.
STOP_REFLEXION_EN_TEXTE = "reflexion_en_texte"
REFLEXIONS_MAX = 3
RELANCE_REFLEXION = ("Tu as écrit ta réflexion au lieu d'appeler un outil. Fais maintenant un vrai "
                     "appel de l'outil suivant (ou, si la cause est prouvée, appelle "
                     "proposer_correction puis donne ton rapport au format demandé).")


# Tous les tests sont bons : inutile de chercher plus loin, chaque appel consomme le quota de Groq.
DEMANDE_CONCLUSION = ("Les tests sont bons : ping, DNS et port 80. N'appelle plus aucun outil. "
                      "Donne maintenant ton rapport au format demandé, avec exactement "
                      "« CAUSE PROBABLE : aucune panne détectée » et « CORRECTION PROPOSÉE : aucune ».")


def correction_oubliee(diagnostic: str | None, corrections: list) -> bool:
    """Vrai si le rapport annonce une correction alors qu'aucune n'a été enregistrée."""
    if not diagnostic or corrections:
        return False
    if "proposer_correction" in diagnostic:
        return True
    m = re.search(r"CORRECTION PROPOS[ÉE]E\s*:\s*(.*)", diagnostic, re.IGNORECASE)
    return bool(m) and not re.match(r"\W*aucune", m.group(1).strip(), re.IGNORECASE)


def _relancer(messages: list[dict], texte: str = RELANCE_REPONSE_VIDE) -> None:
    """Ajoute la relance au dernier message utilisateur (résultats d'outils ou alerte)."""
    dernier = messages[-1]
    if isinstance(dernier["content"], str):
        dernier["content"] += "\n\n" + texte
    else:
        dernier["content"] = [*dernier["content"], {"type": "text", "text": texte}]


def _tout_est_bon(db: Database, incident_id: int) -> bool:
    inc = db.detail_incident(incident_id)
    return not inc["corrections"] and tests_bons(inc["appels_outils"], inc["alerte"])


def _completer_par_un_ping(ctx: ContexteOutil) -> None:
    """Alerte de lenteur, tests bons, un seul ping : SHIELD fait le second sans appeler l'IA."""
    inc = ctx.db.detail_incident(ctx.incident_id)
    appels = inc["appels_outils"]
    if inc["corrections"] or tests_bons(appels, inc["alerte"]) or not tests_bons(appels):
        return
    arguments = {"host": "target-web", "count": 4}
    t0 = time.monotonic()
    ok, res = appeler_outil("ping", arguments, ctx)
    ctx.db.ajouter_appel(ctx.incident_id, "ping", arguments, ok, res,
                         round((time.monotonic() - t0) * 1000))
    ctx.db.ajouter_etape(ctx.incident_id, "appel_outil", json.dumps(
        {"outil": "ping", "arguments": arguments, "succes": ok}, ensure_ascii=False))


def creer_client(settings: Settings) -> Any:
    if settings.mode_effectif == "groq":
        from .groq_client import ClientGroq
        return ClientGroq(os.environ.get("GROQ_API_KEY", ""),
                          modele_secours=settings.groq_model_secours)
    from .simulation import ClientSimule
    return ClientSimule()


def _appel_llm(client: Any, settings: Settings, messages: list) -> Any:
    return client.beta.messages.create(
        model=settings.modele_effectif,
        max_tokens=settings.max_tokens,
        system=SYSTEM_PROMPT,
        tools=schemas_outils(),
        messages=messages,
        reasoning_effort=settings.effort,
    )


def _contenu_resultat(res: dict, mode: str) -> str:
    if mode != "groq":
        return resultat_pour_llm(res)
    if "sortie_brute" in res and ("verdict" in res or "sauts" in res):
        res = {k: v for k, v in res.items() if k != "sortie_brute"}
    return resultat_pour_llm(res, LIMITE_RESULTAT_GROQ)


def diagnostiquer(incident_id: int, db: Database, settings: Settings | None = None,
                  client: Any = None) -> dict:
    """Mène l'enquête pour un incident déjà créé. Renvoie l'incident mis à jour."""
    settings = settings or get_settings()
    inc = db.incident(incident_id)
    if inc is None:
        raise ValueError(f"incident {incident_id} introuvable")
    client = client or creer_client(settings)
    mode = settings.mode_effectif
    db.maj_incident(incident_id, mode_llm=mode, modele=settings.modele_effectif)

    def noter_repli(ancien: str, nouveau: str, raison: str) -> None:
        """La bascule de modèle est visible dans l'incident, la console et le rapport."""
        db.ajouter_etape(incident_id, "repli", f"{raison} avec {ancien} : "
                                               f"l'enquête continue avec {nouveau}.")
        db.maj_incident(incident_id, modele=f"{ancien} puis {nouveau}")

    if hasattr(client, "sur_repli"):
        client.sur_repli = noter_repli

    ctx = ContexteOutil(incident_id=incident_id, db=db, settings=settings)
    messages: list[dict] = [{
        "role": "user",
        "content": f"Alerte reçue (source : {inc['source']}) :\n{inc['alerte']}"
                   + ("\n" + CONSIGNE_TELEGRAM if inc["source"] == "telegram" else ""),
    }]
    debut = _horloge()
    nb_appels = tokens_in = tokens_out = relances = 0
    correction_redemandee = False
    reflexions = 0
    conclusion_demandee = False
    statut, diagnostic = "incomplet", None

    try:
        while True:
            if _horloge() - debut > settings.time_budget_s:
                db.ajouter_etape(incident_id, "erreur", "Budget de temps dépassé.")
                break
            reponse = _appel_llm(client, settings, messages)
            usage = getattr(reponse, "usage", None)
            tokens_in += getattr(usage, "input_tokens", 0) or 0
            tokens_out += getattr(usage, "output_tokens", 0) or 0

            for bloc in reponse.content:
                if getattr(bloc, "type", None) == "text" and bloc.text.strip():
                    db.ajouter_etape(incident_id, "raisonnement", bloc.text.strip())

            if reponse.stop_reason == "refusal":
                statut = "echec"
                db.ajouter_etape(incident_id, "erreur", "Le modèle a décliné la demande.")
                break
            if reponse.stop_reason == STOP_REFLEXION_EN_TEXTE:
                reflexions += 1
                if reflexions > REFLEXIONS_MAX:
                    statut = "echec"
                    db.ajouter_etape(incident_id, "erreur",
                                     "Le modèle n'arrive pas à appeler les outils (réflexion "
                                     "écrite en texte à répétition).")
                    break
                log.warning("incident %s : réflexion écrite en texte, outil redemandé (%s/%s)",
                            incident_id, reflexions, REFLEXIONS_MAX)
                messages.append({"role": "assistant", "content": reponse.content})
                messages.append({"role": "user", "content": RELANCE_REFLEXION})
                continue
            if reponse.stop_reason != "tool_use":
                textes = [b.text for b in reponse.content if getattr(b, "type", None) == "text"]
                diagnostic = "\n".join(textes).strip() or None
                if diagnostic is None and relances < RELANCES_MAX:
                    relances += 1
                    log.warning("incident %s : réponse vide du modèle, relance %s/%s",
                                incident_id, relances, RELANCES_MAX)
                    _relancer(messages)
                    continue
                sans_preuve = (_tout_est_bon(db, incident_id)
                               and correction_oubliee(diagnostic, []))
                if sans_preuve:   # l'IA annonce une réparation que tous les tests contredisent
                    diagnostic = conclusion_par_les_tests(
                        db.detail_incident(incident_id)["appels_outils"],
                        "l'IA annonçait une correction sans preuve")
                elif not correction_redemandee and correction_oubliee(
                        diagnostic, db.corrections(incident_id)):
                    correction_redemandee = True
                    log.warning("incident %s : correction écrite sans appel d'outil, relance",
                                incident_id)
                    messages.append({"role": "assistant", "content": reponse.content})
                    messages.append({"role": "user", "content": RELANCE_CORRECTION})
                    continue
                statut = "diagnostique"
                break

            if conclusion_demandee and not any(getattr(b, "name", None) == "proposer_correction"
                                               for b in reponse.content):
                break  # l'IA veut encore chercher : les tests concluent (voir plus bas)

            messages.append({"role": "assistant", "content": reponse.content})
            resultats = []
            for bloc in reponse.content:
                if getattr(bloc, "type", None) != "tool_use":
                    continue
                nb_appels += 1
                if nb_appels > settings.max_tool_calls:
                    ok, res = False, {"erreur": "nombre maximal d'appels d'outils atteint : conclus"}
                else:
                    t0 = time.monotonic()
                    ok, res = appeler_outil(bloc.name, dict(bloc.input), ctx)
                    duree = round((time.monotonic() - t0) * 1000)
                    db.ajouter_appel(incident_id, bloc.name, dict(bloc.input), ok, res, duree)
                    db.ajouter_etape(incident_id, "appel_outil", json.dumps(
                        {"outil": bloc.name, "arguments": bloc.input, "succes": ok},
                        ensure_ascii=False))
                resultats.append({
                    "type": "tool_result",
                    "tool_use_id": bloc.id,
                    "content": _contenu_resultat(res, mode),
                    "is_error": not ok,
                })
            messages.append({"role": "user", "content": resultats})
            if mode == "groq" and not conclusion_demandee:
                _completer_par_un_ping(ctx)
                if _tout_est_bon(db, incident_id):
                    conclusion_demandee = True
                    _relancer(messages, DEMANDE_CONCLUSION)
            elif conclusion_demandee and _tout_est_bon(db, incident_id):
                break  # correction refusée faute de preuve : les tests concluent (voir plus bas)
            if nb_appels > settings.max_tool_calls + 2:
                db.ajouter_etape(incident_id, "erreur", "Trop d'appels d'outils.")
                break
    except Exception as exc:  # erreur réseau, clé invalide, etc.
        log.exception("diagnostic %s en erreur", incident_id)
        db.ajouter_etape(incident_id, "erreur", f"{type(exc).__name__} : {exc}"[:500])
        statut = "echec"

    if diagnostic is None and _tout_est_bon(db, incident_id):
        # Filet de sécurité : l'IA a été coupée, mais les tests déjà faits suffisent
        statut = "diagnostique"
        diagnostic = conclusion_par_les_tests(db.detail_incident(incident_id)["appels_outils"])

    if statut == "diagnostique" and any(c["statut"] == "en_attente"
                                        for c in db.corrections(incident_id)):
        statut = "attente_validation"
    if diagnostic:
        db.ajouter_etape(incident_id, "conclusion", diagnostic)
    db.maj_incident(incident_id, statut=statut, diagnostic=diagnostic,
                    duree_s=round(_horloge() - debut, 2), nb_appels=nb_appels,
                    tokens_entree=tokens_in, tokens_sortie=tokens_out, termine_le=maintenant())
    return db.detail_incident(incident_id)
