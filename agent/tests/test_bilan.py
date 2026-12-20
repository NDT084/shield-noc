"""« Tout est correct » : la règle, la conclusion à temps et le filet de sécurité (incident 55)."""
import json

import pytest

from shield import agent
from shield.agent import DEMANDE_CONCLUSION, diagnostiquer
from shield.bilan import aucune_panne, tests_bons as bons
from shield.config import Settings
from tests.test_groq import LIMITE, FauxGroq, _appel, _client, _ok


def appel(outil, succes=1, **sortie):
    return {"outil": outil, "succes": succes, "sortie": json.dumps(sortie)}


def ping(verdict="joignable", ip="172.20.0.10"):
    return appel("ping", ip=ip, verdict=verdict)


def dns(valeur="172.20.0.10", ms=0, verdict="ok"):
    return appel("dns_lookup", domaine="web.lab.local", verdict=verdict,
                 reponses=[{"valeur": valeur}], sortie_brute=f";; Query time: {ms} msec")


def port(etat="ouvert", numero=80, ms=1, ip="172.20.0.10"):
    return appel("scan_ports", ip=ip, ports=[{"port": numero, "etat": etat, "duree_ms": ms}])


def test_trois_tests_bons():
    assert bons([ping(), dns(), port()], "Le site ne répond pas")
    # Un journal illisible ne prouve pas une panne
    assert bons([ping(), dns(), port(), appel("lire_logs", succes=0, erreur="x")])


@pytest.mark.parametrize("appels", [
    [], [dns(), port()], [ping(), port()], [ping(), dns()],
    [ping(ip="172.20.0.53"), dns(), port()],          # ping d'une autre machine
    [ping("degrade"), dns(), port()],
    [ping(), dns(), port(), ping("injoignable", "172.20.0.53")],
    [ping(), dns(verdict="echec"), port()],
    [ping(), dns("172.20.0.250"), port()],            # le nom mène ailleurs
    [ping(), dns(ms=301), port()],                    # DNS lent
    [ping(), dns(), port("filtre")], [ping(), dns(), port("ferme")],
    [ping(), dns(), port(ms=301)],
    [ping(), dns(), port(numero=53, ip="172.20.0.53")],
    [ping(), dns(), port(), port("filtre", 8080)],
    [ping(), dns(), port(), appel("ping", succes=0, erreur="délai")],
    [ping(), dns(), {"outil": "scan_ports", "succes": 1, "sortie": "{coupé"}],
])
def test_au_moindre_doute_non(appels):
    assert not bons(appels, "Le site ne répond pas")


@pytest.mark.parametrize("alerte", ["Le site est très lent et coupe", "Le site charge par moments",
                                    "La résolution des noms est très lente", "Sit bi dafa yéex"])
def test_panne_qui_va_et_vient_deux_pings(alerte):
    assert not bons([ping(), dns(), port()], alerte)
    assert bons([ping(), dns(), port(), ping()], alerte)


def test_aucune_panne_demande_aussi_un_rapport_clair():
    inc = {"statut": "diagnostique", "alerte": "x", "corrections": [],
           "appels_outils": [ping(), dns(), port()],
           "diagnostic": "CAUSE PROBABLE : Aucune panne\nCORRECTION PROPOSÉE : aucune"}
    assert aucune_panne(inc)
    for change in ({"statut": "incomplet"}, {"corrections": [{"id": 1}]}, {"diagnostic": None},
                   {"diagnostic": "CAUSE PROBABLE : dnsmasq arrêté\nCORRECTION PROPOSÉE : aucune"},
                   {"diagnostic": "CAUSE PROBABLE : aucune panne\nCORRECTION PROPOSÉE : relancer"}):
        assert not aucune_panne({**inc, **change})


# --- boucle complète avec un faux Groq ------------------------------------------
TESTS = [
    _ok(None, [_appel("a", "ping", {"host": "target-web", "count": 4})], "tool_calls"),
    _ok(None, [_appel("b", "dns_lookup", {"domaine": "web.lab.local"})], "tool_calls"),
    _ok(None, [_appel("c", "scan_ports", {"host": "target-web", "ports": [80]})], "tool_calls"),
]
ENCORE = _ok(None, [_appel("d", "lire_logs", {"source": "nginx_error"})], "tool_calls")
RAPPORT = _ok("CAUSE PROBABLE : aucune panne détectée\nPREUVES : tests bons\n"
              "CORRECTION PROPOSÉE : aucune")


def enquete(db, reponses, alerte="Le site ne répond pas"):
    faux = FauxGroq(reponses)
    client, _ = _client(faux)
    inc = diagnostiquer(db.creer_incident(alerte, "telegram"), db, Settings(llm_mode="groq"),
                        client=client)
    return inc, faux


def test_l_ia_conclut_des_que_les_tests_sont_bons(db, faux_labo):
    inc, faux = enquete(db, [*TESTS, RAPPORT])
    assert inc["aucune_panne"] and inc["nb_appels"] == 3
    assert "par SHIELD" not in inc["diagnostic"]
    assert DEMANDE_CONCLUSION in json.dumps(faux.requetes[3][2], ensure_ascii=False)
    assert DEMANDE_CONCLUSION not in json.dumps(faux.requetes[2][2], ensure_ascii=False)


@pytest.mark.parametrize("suite", [
    [ENCORE],                                          # incident 55 : l'IA cherche encore
    [(429, {"retry-after": "840"}, LIMITE)],           # incident 53 : Groq bloque
    [_ok(""), _ok(""), _ok("")],                       # réponses vides
])
def test_filet_de_securite(db, faux_labo, suite):
    inc, _ = enquete(db, [*TESTS, *suite])
    assert inc["statut"] == "diagnostique" and inc["aucune_panne"] and inc["nb_appels"] == 3
    assert "conclusion tirée des tests par SHIELD" in inc["diagnostic"]
    assert "port 80 de target-web ouvert" in inc["diagnostic"]


def test_filet_quand_le_temps_est_depasse(db, faux_labo, monkeypatch):
    temps = iter([0, 1, 2, 3])
    monkeypatch.setattr(agent, "_horloge", lambda: next(temps, 999))
    inc, _ = enquete(db, list(TESTS))
    assert inc["aucune_panne"] and any("Budget" in e["contenu"] for e in inc["etapes"])


@pytest.mark.parametrize("panne", ["container-down", "dns-down", "port-drop", "netem"])
def test_le_filet_ne_cache_jamais_une_panne(db, faux_labo, panne):
    faux_labo["panne"] = panne
    inc, faux = enquete(db, [*TESTS, (429, {"retry-after": "840"}, LIMITE)])
    assert inc["statut"] == "echec" and not inc["aucune_panne"] and inc["diagnostic"] is None
    assert DEMANDE_CONCLUSION not in json.dumps([r[2] for r in faux.requetes], ensure_ascii=False)
