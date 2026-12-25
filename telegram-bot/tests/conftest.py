"""Fausse API de l'agent et faux bot Telegram : aucun appel réseau dans les tests."""
import os
import sys
from types import SimpleNamespace

import pytest

DOSSIER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, DOSSIER)

import shield_bot as sb  # noqa: E402

DIAGNOSTIC = (
    "CAUSE PROBABLE : le service dnsmasq ne répond plus sur target-dns\n"
    "PREUVES : ping target-dns OK ; dns_lookup web.lab.local : connection refused\n"
    "HYPOTHÈSES ÉLIMINÉES : vérifié : ping target-web, ping target-dns\n"
    "CORRECTION PROPOSÉE : redemarrer_dnsmasq sur target-dns, en attente de validation humaine"
)


def incident_dns(id_=7, statut="attente_validation", statut_correction="en_attente",
                 correction_id=3):
    return {
        "id": id_, "cree_le": "2026-12-19T10:04:12+00:00", "source": "utilisateur",
        "alerte": "Les utilisateurs n'arrivent plus à ouvrir web.lab.local <urgent>",
        "statut": statut, "mode_llm": "simulation", "modele": "simulation",
        "diagnostic": DIAGNOSTIC, "duree_s": 3.42, "nb_appels": 3,
        "etapes": [], "appels_outils": [],
        "corrections": [{
            "id": correction_id, "incident_id": id_, "action": "redemarrer_dnsmasq",
            "cible": "target-dns", "port": None, "cause": "dnsmasq arrêté",
            "justification": "ping OK, DNS KO", "statut": statut_correction,
            "decide_par": None, "decide_le": None, "motif": None,
        }],
    }


class FausseApi:
    """Mêmes méthodes que shield_bot.ApiAgent, données en mémoire."""

    def __init__(self, *incidents):
        self.donnees = {i["id"]: i for i in incidents}
        self.appels = []
        self.panne = False
        self.conflit = False
        self.ia = None        # avis de l'IA ; None = IA indisponible
        self.demandes_ia = []

    def _verifier(self):
        if self.panne:
            raise sb.ApiErreur("L'API de l'agent ne répond pas sur http://agent-api:8000.")

    async def sante(self):
        self._verifier()
        return {"ok": True, "mode_llm": "simulation"}

    async def incidents(self, limite=20):
        self._verifier()
        resumes = [{k: v for k, v in i.items() if k not in ("etapes", "appels_outils",
                                                            "corrections")}
                   for i in self.donnees.values()]
        return sorted(resumes, key=lambda i: -i["id"])[:limite]

    async def incident(self, incident_id):
        self._verifier()
        if incident_id not in self.donnees:
            raise sb.ApiErreur("incident introuvable", 404)
        return self.donnees[incident_id]

    def _correction(self, correction_id):
        for inc in self.donnees.values():
            for c in inc["corrections"]:
                if c["id"] == correction_id:
                    return inc, c
        raise sb.ApiErreur("correction introuvable", 404)

    @staticmethod
    def _statut(inc, final):
        """Comme la vraie API : l'incident attend tant qu'une correction attend."""
        attend = any(c["statut"] == "en_attente" for c in inc["corrections"])
        return "attente_validation" if attend else final

    async def comprendre(self, message):
        self.demandes_ia.append(message)
        if self.ia is None:
            raise sb.ApiErreur("mode simulation : pas d'IA pour comprendre les messages", 503)
        return self.ia

    async def alerter(self, message):
        self.appels.append(("alerter", message))
        self._verifier()
        id_ = max(self.donnees, default=0) + 1
        self.donnees[id_] = {"id": id_, "source": "telegram", "alerte": message,
                             "statut": "en_cours", "diagnostic": None, "corrections": []}
        return id_

    async def valider(self, correction_id, decide_par):
        self.appels.append(("valider", correction_id, decide_par))
        self._verifier()
        inc, c = self._correction(correction_id)
        if self.conflit or c["statut"] != "en_attente":
            raise sb.ApiErreur(f"correction déjà traitée (statut : {c['statut']})", 409)
        c.update(statut="resolue", decide_par=decide_par, decide_le="2026-12-19T10:05:01+00:00")
        inc["statut"] = self._statut(inc, "resolu")
        return dict(c)

    async def refuser(self, correction_id, decide_par, motif=""):
        self.appels.append(("refuser", correction_id, decide_par, motif))
        self._verifier()
        inc, c = self._correction(correction_id)
        if c["statut"] != "en_attente":
            raise sb.ApiErreur(f"correction déjà traitée (statut : {c['statut']})", 409)
        c.update(statut="refusee", decide_par=decide_par, decide_le="2026-12-19T10:05:01+00:00",
                 motif=motif)
        inc["statut"] = self._statut(inc, "diagnostique")
        return dict(c)


class FauxBot:
    """Enregistre ce que le bot enverrait à Telegram."""

    def __init__(self):
        self.envois = []
        self.editions = []

    async def send_message(self, chat_id, texte, parse_mode=None, reply_markup=None):
        self.envois.append(SimpleNamespace(chat_id=chat_id, texte=texte, boutons=reply_markup))
        return SimpleNamespace(message_id=100 + len(self.envois))

    async def edit_message_text(self, texte, chat_id=None, message_id=None, parse_mode=None,
                                reply_markup=None):
        self.editions.append(SimpleNamespace(chat_id=chat_id, message_id=message_id, texte=texte,
                                             boutons=reply_markup))


@pytest.fixture
def api():
    return FausseApi(incident_dns())


@pytest.fixture
def bot():
    return FauxBot()
