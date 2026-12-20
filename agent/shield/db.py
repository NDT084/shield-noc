"""Journalisation SQLite : incidents, étapes, appels d'outils, corrections."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .bilan import aucune_panne

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cree_le TEXT NOT NULL,
    source TEXT NOT NULL,
    alerte TEXT NOT NULL,
    statut TEXT NOT NULL,           -- en_cours, diagnostique, attente_validation, resolu, partiel, echec, incomplet
    mode_llm TEXT,
    modele TEXT,
    diagnostic TEXT,
    duree_s REAL,
    nb_appels INTEGER DEFAULT 0,
    tokens_entree INTEGER DEFAULT 0,
    tokens_sortie INTEGER DEFAULT 0,
    termine_le TEXT
);
CREATE TABLE IF NOT EXISTS etapes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    horodatage TEXT NOT NULL,
    type TEXT NOT NULL,             -- raisonnement, appel_outil, conclusion, retest, verification, repli, erreur
    contenu TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS appels_outils (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    horodatage TEXT NOT NULL,
    outil TEXT NOT NULL,
    arguments TEXT NOT NULL,
    succes INTEGER NOT NULL,
    sortie TEXT NOT NULL,           -- résultat JSON tronqué
    duree_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    cree_le TEXT NOT NULL,
    action TEXT NOT NULL,
    cible TEXT NOT NULL,
    port INTEGER,
    cause TEXT,
    justification TEXT,
    statut TEXT NOT NULL,           -- en_attente, refusee, executee, resolue, echec
    decide_par TEXT,
    decide_le TEXT,
    motif TEXT,
    resultat_execution TEXT,
    resultat_retest TEXT
);
"""

LIMITE_SORTIE = 4000
PREFIXE_RESTES = "Vérification complète, il reste une panne : "


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, chemin: str):
        self.chemin = chemin
        dossier = os.path.dirname(chemin)
        if dossier:
            os.makedirs(dossier, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.chemin, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def _exec(self, sql: str, params: tuple = ()) -> int:
        with self._conn() as c:
            cur = c.execute(sql, params)
            return cur.lastrowid

    def _all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    # --- incidents ---------------------------------------------------------
    def creer_incident(self, alerte: str, source: str) -> int:
        return self._exec(
            "INSERT INTO incidents (cree_le, source, alerte, statut) VALUES (?, ?, ?, 'en_cours')",
            (maintenant(), source, alerte))

    def maj_incident(self, incident_id: int, **champs: Any) -> None:
        autorises = {"statut", "mode_llm", "modele", "diagnostic", "duree_s", "nb_appels",
                     "tokens_entree", "tokens_sortie", "termine_le"}
        champs = {k: v for k, v in champs.items() if k in autorises}
        if not champs:
            return
        cols = ", ".join(f"{k} = ?" for k in champs)
        self._exec(f"UPDATE incidents SET {cols} WHERE id = ?", (*champs.values(), incident_id))

    def incident(self, incident_id: int) -> dict | None:
        rows = self._all("SELECT * FROM incidents WHERE id = ?", (incident_id,))
        return rows[0] if rows else None

    def incidents(self, limite: int = 50) -> list[dict]:
        return self._all("SELECT * FROM incidents ORDER BY id DESC LIMIT ?", (limite,))

    def detail_incident(self, incident_id: int) -> dict | None:
        inc = self.incident(incident_id)
        if inc is None:
            return None
        inc["etapes"] = self._all(
            "SELECT * FROM etapes WHERE incident_id = ? ORDER BY id", (incident_id,))
        inc["appels_outils"] = self._all(
            "SELECT * FROM appels_outils WHERE incident_id = ? ORDER BY id", (incident_id,))
        inc["corrections"] = self.corrections(incident_id)
        inc["aucune_panne"] = aucune_panne(inc)
        inc["pannes_restantes"] = self._pannes_restantes(inc)
        return inc

    @staticmethod
    def _pannes_restantes(inc: dict) -> list[str]:
        """Ce que la vérification complète a encore vu en panne (vide si l'incident est résolu)."""
        if inc["statut"] != "partiel":
            return []
        texte = next((e["contenu"] for e in reversed(inc["etapes"])
                      if e["type"] == "verification"), "")
        return texte.removeprefix(PREFIXE_RESTES).split(" ; ") if texte else []

    # --- étapes et appels ----------------------------------------------------
    def ajouter_etape(self, incident_id: int, type_: str, contenu: str) -> None:
        self._exec("INSERT INTO etapes (incident_id, horodatage, type, contenu) VALUES (?, ?, ?, ?)",
                   (incident_id, maintenant(), type_, contenu))

    def ajouter_appel(self, incident_id: int, outil: str, arguments: dict, succes: bool,
                      sortie: dict, duree_ms: int) -> None:
        texte = json.dumps(sortie, ensure_ascii=False)[:LIMITE_SORTIE]
        self._exec(
            "INSERT INTO appels_outils (incident_id, horodatage, outil, arguments, succes, sortie, "
            "duree_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (incident_id, maintenant(), outil, json.dumps(arguments, ensure_ascii=False),
             int(succes), texte, duree_ms))

    # --- corrections ---------------------------------------------------------
    def ajouter_correction(self, incident_id: int, action: str, cible: str, port: int | None,
                           cause: str, justification: str) -> int:
        return self._exec(
            "INSERT INTO corrections (incident_id, cree_le, action, cible, port, cause, "
            "justification, statut) VALUES (?, ?, ?, ?, ?, ?, ?, 'en_attente')",
            (incident_id, maintenant(), action, cible, port, cause, justification))

    def correction(self, correction_id: int) -> dict | None:
        rows = self._all("SELECT * FROM corrections WHERE id = ?", (correction_id,))
        return rows[0] if rows else None

    def corrections(self, incident_id: int) -> list[dict]:
        return self._all("SELECT * FROM corrections WHERE incident_id = ? ORDER BY id",
                         (incident_id,))

    def decider_correction(self, correction_id: int, statut: str, decide_par: str,
                           motif: str | None = None) -> bool:
        """Passe une correction « en_attente » à `statut` en une seule requête.

        Renvoie False si elle avait déjà été traitée : deux clics simultanés
        (console et Telegram) ne peuvent pas l'exécuter deux fois.
        """
        with self._conn() as c:
            cur = c.execute(
                "UPDATE corrections SET statut = ?, decide_par = ?, decide_le = ?, motif = ? "
                "WHERE id = ? AND statut = 'en_attente'",
                (statut, decide_par, maintenant(), motif, correction_id))
            return cur.rowcount == 1

    def maj_correction(self, correction_id: int, **champs: Any) -> None:
        autorises = {"statut", "decide_par", "decide_le", "motif", "resultat_execution",
                     "resultat_retest"}
        champs = {k: v for k, v in champs.items() if k in autorises}
        if not champs:
            return
        cols = ", ".join(f"{k} = ?" for k in champs)
        self._exec(f"UPDATE corrections SET {cols} WHERE id = ?", (*champs.values(), correction_id))
