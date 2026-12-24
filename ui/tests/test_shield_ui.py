import json

import pytest
import requests

import shield_ui as ui
from tests.conftest import DIAGNOSTIC, incident_dns


def test_analyser_diagnostic():
    d = ui.analyser_diagnostic(DIAGNOSTIC)
    assert d["cause"] == "le service dnsmasq ne répond plus sur target-dns"
    assert d["preuves"].startswith("ping target-dns OK")
    assert "ping target-web" in d["eliminees"]
    assert d["correction"].startswith("redemarrer_dnsmasq")


def test_analyser_diagnostic_hors_format():
    assert ui.analyser_diagnostic("Tout va bien.") == {"cause": "Tout va bien."}
    assert ui.analyser_diagnostic(None) == {}
    # Variante Markdown que peut produire un vrai modèle
    d = ui.analyser_diagnostic("Analyse.\n**CAUSE PROBABLE** : port filtré\n**PREUVES** : scan")
    assert d["cause"] == "port filtré" and d["preuves"] == "scan"


def test_chronologie_associe_les_appels():
    els = ui.chronologie(incident_dns())
    outils = [e for e in els if e["type"] == "appel_outil"]
    assert [e["outil"] for e in outils] == ["ping", "dns_lookup"]
    assert outils[0]["arguments"] == "host=target-web, count=4"
    assert ui.resume_appel(outils[0]["appel"]) == \
        "joignable, 4/4 reçus, perte 0 %, 0,07 ms en moyenne"
    assert ui.resume_appel(outils[1]["appel"]) == "résolution en échec : connection refused"
    assert els[0]["heure"] == "10:04:12"


def test_chronologie_sans_doublon_de_conclusion():
    inc = incident_dns()
    inc["etapes"].insert(-1, {"horodatage": "2026-12-19T10:04:15+00:00", "type": "raisonnement",
                              "contenu": DIAGNOSTIC})
    types = [e["type"] for e in ui.chronologie(inc)]
    assert types.count("raisonnement") == 2 and types[-1] == "conclusion"


def test_resume_autres_outils():
    import json
    scan = {"outil": "scan_ports", "succes": 1,
            "sortie": json.dumps({"ports": [{"port": 80, "etat": "filtre", "duree_ms": 2000}]})}
    assert ui.resume_appel(scan) == "port 80 filtré"
    arretee = {"outil": "scan_ports", "succes": 1,
               "sortie": json.dumps({"ports": [{"port": 53, "etat": "hote_injoignable"}]})}
    assert ui.resume_appel(arretee) == "port 53 : machine injoignable"
    erreur = {"outil": "ping", "succes": 0, "sortie": json.dumps({"erreur": "arguments refusés"})}
    assert ui.resume_appel(erreur) == "erreur : arguments refusés"
    tronquee = {"outil": "lire_logs", "succes": 1, "sortie": '{"lignes": ["a", "b'}
    assert ui.resume_appel(tronquee) == "sortie tronquée"


def test_libelles_et_statistiques():
    assert ui.libelle_incident("attente_validation") == ("À valider", "orange")
    assert ui.libelle_incident("inconnu_x")[0] == "inconnu_x"
    assert ui.libelle_action("supprimer_netem").startswith("Supprimer la latence")
    s = ui.statistiques([{"statut": "resolu", "duree_s": 2.0},
                         {"statut": "attente_validation", "duree_s": 4.0},
                         {"statut": "en_cours", "duree_s": None}])
    assert s == {"total": 3, "a_valider": 1, "resolus": 1, "en_cours": 1, "duree_moyenne": 3.0}
    assert ui.correction_en_attente(incident_dns())["id"] == 3


class _Reponse:
    def __init__(self, code, data):
        self.status_code, self._data = code, data
        self.text = str(data)

    def json(self):
        return self._data


def test_api_erreurs_lisibles(monkeypatch):
    api = ui.Api("http://agent:8000")

    def hors_ligne(*a, **k):
        raise requests.ConnectionError("refus")

    monkeypatch.setattr(api.session, "request", hors_ligne)
    try:
        api.incidents()
        raise AssertionError("ApiErreur attendue")
    except ui.ApiErreur as exc:
        assert "ne répond pas sur http://agent:8000" in str(exc)

    monkeypatch.setattr(api.session, "request", lambda *a, **k: _Reponse(
        409, {"detail": "correction déjà traitée (statut : resolue)"}))
    try:
        api.valider(3, "technicien")
        raise AssertionError("ApiErreur attendue")
    except ui.ApiErreur as exc:
        assert str(exc) == "correction déjà traitée (statut : resolue)"


def test_api_alerte(monkeypatch):
    api = ui.Api("http://agent:8000")
    vus = []

    def requete(methode, url, timeout, **k):
        vus.append((methode, url, k.get("json")))
        return _Reponse(202, {"incident_id": 12, "statut": "en_cours"})

    monkeypatch.setattr(api.session, "request", requete)
    assert api.alerte("Le site ne répond plus", "utilisateur") == 12
    assert vus == [("POST", "http://agent:8000/alertes",
                    {"message": "Le site ne répond plus", "source": "utilisateur"})]


def test_jeton_envoye_seulement_pour_decider(monkeypatch):
    monkeypatch.setattr(ui, "JETON", "secret")
    api = ui.Api("http://agent:8000")
    vus = []

    def requete(methode, url, timeout, headers=None, **k):
        vus.append((url.rsplit("/", 1)[1], (headers or {}).get("X-Validation-Token")))
        return _Reponse(200, {})

    monkeypatch.setattr(api.session, "request", requete)
    api.incidents()
    api.valider(3, "moi")
    api.refuser(3, "moi")
    assert vus == [("incidents", None), ("valider", "secret"), ("refuser", "secret")]


def _statut(statut, correction=None):
    return {"statut": statut, "corrections": [{"statut": correction}] if correction else []}


@pytest.mark.parametrize("inc, etats, mot", [
    (None, ["actif", "attente", "attente", "attente"], "envoyez l'alerte"),
    (_statut("en_cours"), ["fait", "actif", "attente", "attente"], "enquête"),
    # Correction proposée avant la conclusion : on attend encore l'agent
    (_statut("en_cours", "en_attente"), ["fait", "actif", "attente", "attente"], "enquête"),
    (_statut("attente_validation", "en_attente"), ["fait", "fait", "actif", "attente"], "À vous"),
    (_statut("attente_validation", "executee"), ["fait", "fait", "fait", "actif"], "re-test"),
    (_statut("resolu", "resolue"), ["fait"] * 4, "résolue"),
    (_statut("echec", "echec"), ["fait", "fait", "fait", "erreur"], "toujours là"),
    (_statut("echec"), ["fait", "erreur", "attente", "attente"], "Renvoyez"),
    (_statut("diagnostique", "refusee"), ["fait", "fait", "fait", "attente"], "refusée"),
    (_statut("diagnostique"), ["fait", "fait", "attente", "attente"], "aucune correction"),
])
def test_parcours(inc, etats, mot):
    p = ui.parcours(inc)
    assert p["etats"] == etats and mot in p["consigne"]
    assert ui.html_parcours(inc).count("<li") == 4


def _appel(outil, **sortie):
    return {"outil": outil, "succes": 1, "sortie": json.dumps(sortie)}


def test_carte_deduite_des_outils():
    assert ui.etat_carte(None) == {"target-web": "inconnu", "target-dns": "inconnu"}
    assert ui.etat_carte(incident_dns()) == {"target-web": "ok", "target-dns": "panne"}
    assert ui.etat_carte(incident_dns("resolu", "resolue"))["target-dns"] == "repare"
    filtre = {"appels_outils": [
        _appel("ping", ip="172.20.0.10", verdict="joignable"),
        _appel("scan_ports", ip="172.20.0.10", ports=[{"port": 80, "etat": "filtre"}]),
        _appel("ping", ip="172.20.0.10", verdict="joignable")]}
    assert ui.etat_carte(filtre)["target-web"] == "panne"
    # Un port sans intérêt fermé (443) n'est pas une panne
    autre = {"appels_outils": [_appel("ping", ip="172.20.0.10", verdict="degrade"),
                               _appel("scan_ports", ip="172.20.0.10",
                                      ports=[{"port": 443, "etat": "ferme"}])]}
    assert ui.etat_carte(autre)["target-web"] == "lent"
    assert "en panne" in ui.svg_carte(incident_dns())


def test_panne_restante():
    inc = incident_dns("partiel", "resolue")
    inc["pannes_restantes"] = ["target-dns est lent ou perd des paquets"]
    p = ui.parcours(inc)
    assert p["etats"][-1] == "erreur" and "il en reste une autre (target-dns est lent" in p["consigne"]
    assert ui.etat_carte(inc)["target-dns"] == "panne"   # et plus « réparé »
    assert ui.libelle_incident("partiel")[0] == "Réparé en partie"


def _voyants(hote, *appels, **inc):
    v = ui.etat_voyants({"appels_outils": list(appels), **inc})[hote]
    return {nom: v[nom] for nom in ("machine", "service", "liaison")}


def test_un_voyant_par_type_de_panne():
    web, dns = {"ip": "172.20.0.10"}, {"ip": "172.20.0.53"}
    bon = _appel("ping", **web, verdict="joignable")
    assert ui.etat_voyants(None)["target-web"]["machine"] == ("inconnu", "à tester")
    # Machine arrêtée : le reste n'est pas mesurable, donc pas affiché en panne
    v = _voyants("target-dns", _appel("ping", **dns, verdict="injoignable"),
                 _appel("dns_lookup", domaine="web.lab.local", statut=None, verdict="echec",
                        erreur="aucune réponse du serveur DNS (délai dépassé)"))
    assert v == {"machine": ("panne", "ne répond pas"), "service": ("inconnu", "non testable"),
                 "liaison": ("inconnu", "non testable")}
    # Service DNS arrêté, machine vivante
    v = _voyants("target-dns", _appel("ping", **dns, verdict="joignable"),
                 _appel("dns_lookup", domaine="web.lab.local", statut=None, verdict="echec",
                        erreur="serveur DNS joint mais port 53 refusé (service DNS arrêté ?)"))
    assert v["machine"] == ("ok", "répond") and v["service"] == ("panne", "arrêté")
    # Port bloqué, puis lenteur : les deux voyants s'allument (panne double)
    v = _voyants("target-web", bon, _appel("scan_ports", **web, ports=[{"port": 80, "etat": "filtre"}]),
                 _appel("ping", **web, verdict="degrade", rtt_moyen_ms=301.4, perte_pct=20.0))
    assert v == {"machine": ("ok", "répond"), "service": ("panne", "bloqué"),
                 "liaison": ("lent", "301 ms, perte 20 %")}


def test_une_reponse_dns_prouve_la_machine_et_la_liaison():
    def dns(ms, **k):
        return _appel("dns_lookup", domaine="web.lab.local", sortie_brute=f";; Query time: {ms} msec",
                      **{"statut": "NOERROR", "verdict": "ok", "reponses": [{"valeur": "172.20.0.10"}], **k})
    assert _voyants("target-dns", dns(4)) == {
        "machine": ("ok", "répond"), "service": ("ok", "répond"), "liaison": ("ok", "normale")}
    assert _voyants("target-dns", dns(301))["liaison"] == ("lent", "ralentie")
    # Un ping qui voit des pertes l'emporte sur une réponse DNS rapide
    assert _voyants("target-dns", dns(4), _appel("ping", ip="172.20.0.53", verdict="degrade",
                                                 perte_pct=25))["liaison"][0] == "lent"
    # Aucune réponse : rien n'est prouvé sur la machine
    muet = _appel("dns_lookup", domaine="web.lab.local", statut=None, verdict="echec",
                  erreur="aucune réponse du serveur DNS (délai dépassé)")
    assert _voyants("target-dns", muet)["machine"] == ("inconnu", "à tester")
    # Port fermé : la machine a répondu. Port filtré : on ne sait pas.
    for etat, attendu in (("ferme", "ok"), ("filtre", "inconnu")):
        scan = _appel("scan_ports", ip="172.20.0.53", ports=[{"port": 53, "etat": etat}])
        assert _voyants("target-dns", scan)["machine"][0] == attendu


def test_un_nom_inconnu_ailleurs_nest_pas_une_panne_dns():
    v = _voyants("target-dns", _appel("dns_lookup", domaine="autre.lab.local", statut="NXDOMAIN",
                                      verdict="echec"))
    assert v["service"] == ("ok", "répond")
    v = _voyants("target-dns", _appel("dns_lookup", domaine="web.lab.local", statut="NXDOMAIN",
                                      verdict="echec"))
    assert v["service"] == ("panne", "nom inconnu")


def test_voyants_apres_reparation():
    inc = incident_dns("resolu", "resolue")
    v = ui.etat_voyants(inc)
    assert v["target-dns"]["service"] == ("repare", "réparé")
    assert v["target-dns"]["liaison"] == ("inconnu", "non testé")   # jamais mesurée : la carte le dit
    inc["etapes"].append({"type": "verification", "contenu": "Vérification complète : ..."})
    v = ui.etat_voyants(inc)
    assert v["target-dns"] == {"machine": ("ok", "répond"), "service": ("repare", "réparé"),
                               "liaison": ("ok", "normale")}
    # Vérification complète, mais il reste une panne ailleurs
    inc["pannes_restantes"] = ["le port 80 de target-web est filtré"]
    assert ui.etat_voyants(inc)["target-web"]["service"] == ("panne", "bloqué")
    assert ui.svg_carte(inc).count('class="voyant') == 6
