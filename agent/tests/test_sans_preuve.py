"""Une correction sans preuve n'arrive jamais au technicien (incident 77, 23 décembre)."""
import json

import pytest

from shield.agent import diagnostiquer
from shield.bilan import aucune_panne
from shield.config import Settings
from shield.tools import ContexteOutil, appeler_outil

from .test_groq import FauxGroq, _appel, _client, _ok

LENT = "Le site web.lab.local est très lent"
BASE = {"cause": "supposée", "justification": "l'alerte le dit"}
NETEM = {**BASE, "action": "supprimer_netem", "cible": "target-web"}
CORRECTIONS = [
    (NETEM, "netem"),
    ({**NETEM, "cible": "target-dns"}, "netem-dns"),
    ({**BASE, "action": "redemarrer_dnsmasq", "cible": "target-dns"}, "dns-down"),
    ({**BASE, "action": "supprimer_regle_filtrage", "cible": "target-web", "port": 80}, "port-drop"),
    ({**BASE, "action": "redemarrer_conteneur", "cible": "target-web"}, "container-down"),
    ({**BASE, "action": "redemarrer_conteneur", "cible": "target-dns"}, "dns-container-down"),
]


def outil(i, nom, args):
    return _ok(None, [_appel(f"a{i}", nom, args)], "tool_calls")


TESTS_BONS = [outil(1, "ping", {"host": "target-web", "count": 4}),
              outil(2, "dns_lookup", {"domaine": "web.lab.local"}),
              outil(3, "scan_ports", {"host": "target-web", "ports": [80]})]


def enqueter(db, reponses, alerte=LENT):
    faux = FauxGroq(reponses)
    client, _ = _client(faux)
    return faux, diagnostiquer(db.creer_incident(alerte, "telegram"), db,
                               Settings(llm_mode="groq"), client=client)


@pytest.mark.parametrize("args,panne", CORRECTIONS)
def test_refusee_sans_panne_acceptee_avec(db, faux_labo, args, panne):
    ctx = ContexteOutil(incident_id=db.creer_incident(LENT, "telegram"), db=db)
    ok, res = appeler_outil("proposer_correction", args, ctx)
    assert not ok and "aucun test ne montre" in res["erreur"]
    assert db.corrections(ctx.incident_id) == []
    faux_labo["panne"] = panne
    assert appeler_outil("proposer_correction", args, ctx)[0]
    assert len(db.corrections(ctx.incident_id)) == 1


@pytest.mark.parametrize("args", [{"domaine": "web.lab.locla"},
                                  {"domaine": "web.lab.local", "type": "AAAA"}])
def test_un_autre_nom_dns_ne_prouve_rien(db, faux_labo, args):
    ctx = ContexteOutil(incident_id=db.creer_incident("x", "api"), db=db)
    db.ajouter_appel(ctx.incident_id, "dns_lookup", args, True,
                     {"domaine": args["domaine"], "statut": "NXDOMAIN", "reponses": [],
                      "verdict": "echec"}, 1)
    assert not appeler_outil("proposer_correction", {
        **BASE, "action": "redemarrer_dnsmasq", "cible": "target-dns"}, ctx)[0]


def test_lenteur_signalee_sans_panne_conclut_tout_de_suite(db, faux_labo):
    """Le second ping est fait par SHIELD : trois appels d'outils, puis le rapport."""
    faux, inc = enqueter(db, [*TESTS_BONS, _ok(
        "CAUSE PROBABLE : aucune panne détectée\nPREUVES : tests bons\n"
        "CORRECTION PROPOSÉE : aucune")])
    assert len(faux.requetes) == 4
    assert inc["corrections"] == [] and aucune_panne(inc)
    assert [a["outil"] for a in inc["appels_outils"]].count("ping") == 2


def test_incident_77_rejoue(db, faux_labo):
    """L'IA propose quand même supprimer_netem : refusé, et les tests concluent."""
    _, inc = enqueter(db, [*TESTS_BONS, outil(4, "proposer_correction", NETEM)])
    assert inc["corrections"] == [] and inc["statut"] == "diagnostique"
    assert aucune_panne(inc)


def test_correction_annoncee_seulement_dans_le_texte(db, faux_labo):
    _, inc = enqueter(db, [*TESTS_BONS, _ok(
        "CAUSE PROBABLE : latence injectée\nPREUVES : l'alerte\n"
        "CORRECTION PROPOSÉE : supprimer_netem sur target-web")])
    assert inc["corrections"] == [] and aucune_panne(inc)
    assert "sans preuve" in inc["diagnostic"]


def test_vraie_lenteur_toujours_proposee(db, faux_labo):
    faux_labo["panne"] = "netem"
    faux, inc = enqueter(db, [
        TESTS_BONS[0], outil(2, "proposer_correction", NETEM),
        _ok("CAUSE PROBABLE : latence\nPREUVES : ping 300 ms, 25 % de perte\n"
            "CORRECTION PROPOSÉE : supprimer_netem sur target-web")])
    assert inc["statut"] == "attente_validation"
    assert [c["action"] for c in inc["corrections"]] == ["supprimer_netem"]
    assert len(inc["appels_outils"]) == 2   # la preuve est déjà là : aucun test en plus
    assert "300" in json.dumps(inc["appels_outils"][0])
