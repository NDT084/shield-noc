"""Incident 58 : conteneur target-dns arrêté, pris à tort pour un port 53 filtré."""
import json

import pytest

from shield import tools
from shield.agent import diagnostiquer
from shield.config import Settings
from shield.tools import ContexteOutil, appeler_outil
from tests.test_groq import FauxGroq, _appel, _client, _ok


def scan(ports, cible="target-dns"):
    return appeler_outil("scan_ports", {"host": cible, "ports": ports}, ContexteOutil())[1]


def test_machine_arretee_n_est_pas_un_port_filtre(faux_labo):
    faux_labo["panne"] = "dns-container-down"
    res = scan([53])
    assert [p["etat"] for p in res["ports"]] == ["hote_injoignable"]
    assert "arrêtée" in res["remarque"]


def test_vrai_filtrage_reste_filtre(faux_labo):
    faux_labo["panne"] = "port-drop"
    for ports in ([80], [80, 443]):
        res = scan(ports, "target-web")
        assert res["ports"][0]["etat"] == "filtre" and "remarque" not in res


PROPOSE = {"cause": "port 53 filtré", "cible": "target-dns", "justification": "scan 53"}


def incident(db, *tests):
    """Incident où ces tests ont déjà été faits, journalisés comme le fait l'agent."""
    ctx = ContexteOutil(incident_id=db.creer_incident("x", "api"), db=db)
    for outil, args in tests:
        ok, res = appeler_outil(outil, args, ctx)
        db.ajouter_appel(ctx.incident_id, outil, args, ok, res, 1)
    return ctx


@pytest.mark.parametrize("test", [("ping", {"host": "dns.lab.local"}),
                                  ("scan_ports", {"host": "172.20.0.53", "ports": [53]})])
@pytest.mark.parametrize("action", [{"action": "supprimer_regle_filtrage", "port": 53},
                                    {"action": "redemarrer_dnsmasq"}, {"action": "supprimer_netem"}])
def test_machine_arretee_seul_le_redemarrage_est_accepte(db, faux_labo, test, action):
    faux_labo["panne"] = "dns-container-down"
    ctx = incident(db, test)
    ok, res = appeler_outil("proposer_correction", {**PROPOSE, **action}, ctx)
    assert not ok and "redemarrer_conteneur" in res["erreur"]
    assert db.corrections(ctx.incident_id) == []
    assert appeler_outil("proposer_correction",
                         {**PROPOSE, "action": "redemarrer_conteneur"}, ctx)[0]


def test_le_garde_fou_ne_gene_pas_les_autres_cas(db, faux_labo, monkeypatch):
    # Le port 53 est vraiment filtré : sans panne, la correction serait refusée faute de preuve
    monkeypatch.setattr(tools, "_tester_port",
                        lambda ip, port, timeout=2.0: {"port": port, "etat": "filtre", "duree_ms": 2000})
    filtre = {**PROPOSE, "action": "supprimer_regle_filtrage", "port": 53}
    assert appeler_outil("proposer_correction", filtre, incident(db))[0]     # rien de testé
    # L'autre machine est arrêtée : cela ne dit rien sur target-dns
    faux_labo["panne"] = "container-down"
    ctx = incident(db, ("ping", {"host": "target-dns"}), ("ping", {"host": "target-web"}))
    assert appeler_outil("proposer_correction", filtre, ctx)[0]
    # La machine est revenue entre-temps : le dernier test compte
    faux_labo["panne"] = "dns-container-down"
    ctx = incident(db, ("ping", {"host": "target-dns"}))
    faux_labo["panne"] = None
    args = {"host": "target-dns"}
    db.ajouter_appel(ctx.incident_id, "ping", args, True, appeler_outil("ping", args, ctx)[1], 1)
    assert appeler_outil("proposer_correction", filtre, ctx)[0]


def outil(i, nom, args):
    return _ok(None, [_appel(f"a{i}", nom, args)], "tool_calls")


def test_incident_58_rejoue(db, faux_labo):
    faux_labo["panne"] = "dns-container-down"
    faux = FauxGroq([
        outil(1, "ping", {"host": "target-web", "count": 4}),
        outil(2, "dns_lookup", {"domaine": "web.lab.local"}),
        outil(3, "ping", {"host": "target-dns", "count": 4}),
        outil(4, "scan_ports", {"host": "target-dns", "ports": [53]}),
        outil(5, "proposer_correction", {**PROPOSE, "action": "supprimer_regle_filtrage", "port": 53}),
        outil(6, "proposer_correction", {**PROPOSE, "action": "redemarrer_conteneur",
                                         "cause": "target-dns est arrêté"}),
        _ok("CAUSE PROBABLE : target-dns est arrêté\nPREUVES : ping 100 % de perte\n"
            "CORRECTION PROPOSÉE : redemarrer_conteneur sur target-dns"),
    ])
    client, _ = _client(faux)
    inc = diagnostiquer(db.creer_incident("Sit bi ubbikuwul", "telegram"), db,
                        Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "attente_validation"
    assert [(c["action"], c["cible"]) for c in inc["corrections"]] == [
        ("redemarrer_conteneur", "target-dns")]
    # L'IA a bien reçu les deux messages qui la remettent sur la bonne piste
    assert "hote_injoignable" in json.dumps(faux.requetes[4][2], ensure_ascii=False)
    assert "Rappelle proposer_correction" in json.dumps(faux.requetes[5][2], ensure_ascii=False)


def test_simulation_conteneur_dns_arrete(db, faux_labo):
    faux_labo["panne"] = "dns-container-down"
    inc = diagnostiquer(db.creer_incident("Le site ne s'ouvre plus", "api"), db,
                        Settings(llm_mode="simulation"))
    assert [(c["action"], c["cible"]) for c in inc["corrections"]] == [
        ("redemarrer_conteneur", "target-dns")]


@pytest.mark.parametrize("panne", ["netem-dns", "netem-dns-perdu"])  # perdu : la résolution échoue
def test_simulation_serveur_dns_lent(db, faux_labo, panne):
    faux_labo["panne"] = panne
    inc = diagnostiquer(db.creer_incident("Le site est très lent", "api"), db,
                        Settings(llm_mode="simulation"))
    assert [(c["action"], c["cible"]) for c in inc["corrections"]] == [
        ("supprimer_netem", "target-dns")]
