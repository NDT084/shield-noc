"""Fournisseur Groq : choix du mode, traduction des formats, erreurs, boucle complète.

Aucun appel réseau vers Groq : un faux Groq rejoue des réponses au format
chat.completions, et un petit serveur HTTP local vérifie le vrai chemin urllib.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from shield.agent import _contenu_resultat, diagnostiquer
from shield.config import Settings
from shield.groq_client import (ClientGroq, ErreurGroq, _duree_s, messages_groq, outils_groq,
                                reponse_traduite)
from shield.tools import schemas_outils


# --------------------------------------------------------------------------
# Choix du fournisseur
# --------------------------------------------------------------------------
@pytest.mark.parametrize("groq, attendu", [
    ("gsk_x", "groq"),
    ("", "simulation"),
    ("  ", "simulation"),
])
def test_auto_choisit_selon_la_cle(monkeypatch, groq, attendu):
    monkeypatch.setenv("GROQ_API_KEY", groq)
    assert Settings(llm_mode="auto").mode_effectif == attendu


def test_mode_force_et_modele_effectif(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_x")
    s = Settings(llm_mode="Groq", groq_model="openai/gpt-oss-20b")
    assert s.mode_effectif == "groq" and s.modele_effectif == "openai/gpt-oss-20b"
    assert Settings(llm_mode="simulation").modele_effectif == "simulation"


def test_modele_groq_par_defaut(monkeypatch):
    monkeypatch.delenv("SHIELD_GROQ_MODEL", raising=False)
    assert Settings().groq_model == "openai/gpt-oss-120b"


# --------------------------------------------------------------------------
# Traduction des formats
# --------------------------------------------------------------------------
def test_outils_au_format_groq_sans_titres():
    outils = outils_groq(schemas_outils())
    assert [o["function"]["name"] for o in outils][:2] == ["ping", "traceroute"]
    assert all(o["type"] == "function" for o in outils)
    assert '"title"' not in json.dumps(outils)
    ping = outils[0]["function"]["parameters"]
    assert ping["properties"]["count"]["maximum"] == 4 and ping["required"] == ["host"]


def test_historique_traduit():
    appel = SimpleNamespace(type="tool_use", id="c1", name="ping", input={"host": "target-web"})
    texte = SimpleNamespace(type="text", text="Je teste la couche IP.")
    msgs = messages_groq("SYS", [
        {"role": "user", "content": "Alerte"},
        {"role": "assistant", "content": [texte, appel]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1",
                                      "content": "<resultat_outil>{}</resultat_outil>",
                                      "is_error": False}]},
    ])
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool"]
    assert msgs[2]["content"] == "Je teste la couche IP."
    assert msgs[2]["tool_calls"][0]["function"] == {"name": "ping",
                                                    "arguments": '{"host": "target-web"}'}
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "name": "ping",
                       "content": "<resultat_outil>{}</resultat_outil>"}


def test_traduction_de_la_reponse():
    rep = reponse_traduite({
        "model": "openai/gpt-oss-120b",
        "choices": [{"finish_reason": "tool_calls", "message": {
            "content": None,
            "tool_calls": [{"id": "c9", "type": "function", "function": {
                "name": "scan_ports", "arguments": '{"host": "target-web", "ports": [80]}'}}]}}],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 80}})
    assert rep.stop_reason == "tool_use"
    assert [b.type for b in rep.content] == ["tool_use"]
    assert rep.content[0].input == {"host": "target-web", "ports": [80]}
    assert (rep.usage.input_tokens, rep.usage.output_tokens) == (1200, 80)

    fin = reponse_traduite({"choices": [{"finish_reason": "stop",
                                          "message": {"content": "CAUSE PROBABLE : x"}}]})
    assert fin.stop_reason == "end_turn" and fin.content[0].text == "CAUSE PROBABLE : x"


def test_arguments_illisibles_donnent_un_dict_vide():
    rep = reponse_traduite({"choices": [{"finish_reason": "tool_calls", "message": {
        "tool_calls": [{"id": "c1", "function": {"name": "ping", "arguments": "{pas du json"}}]}}]})
    assert rep.content[0].input == {}


def test_resultat_compacte_pour_groq():
    res = {"cible": "target-web", "verdict": "joignable", "sortie_brute": "x" * 5000}
    assert "sortie_brute" not in _contenu_resultat(res, "groq")
    assert "sortie_brute" in _contenu_resultat(res, "simulation")
    long = {"lignes": ["y" * 300] * 20}
    assert len(_contenu_resultat(long, "groq")) < 1700


@pytest.mark.parametrize("texte, secondes", [
    ("7", 7.0), ("7.66s", 7.66), ("2m59.56s", 179.56), ("120ms", 0.12), ("1h2m", 3720.0),
    (None, None), ("bientôt", None),
])
def test_lecture_des_delais(texte, secondes):
    assert _duree_s(texte) == (pytest.approx(secondes) if secondes is not None else None)


# --------------------------------------------------------------------------
# Faux Groq
# --------------------------------------------------------------------------
def _ok(contenu=None, appels=None, fin="stop"):
    corps = {"model": "openai/gpt-oss-120b",
             "choices": [{"finish_reason": fin,
                          "message": {"role": "assistant", "content": contenu,
                                      "tool_calls": appels}}],
             "usage": {"prompt_tokens": 1000, "completion_tokens": 50}}
    return 200, {}, json.dumps(corps).encode()


def _appel(ident, nom, args):
    return {"id": ident, "type": "function",
            "function": {"name": nom, "arguments": json.dumps(args)}}


class FauxGroq:
    def __init__(self, reponses):
        self.reponses = list(reponses)
        self.requetes = []

    def __call__(self, url, entetes, corps, timeout):
        self.requetes.append((url, entetes, json.loads(corps)))
        return self.reponses.pop(0)


def _client(faux, **kw):
    attentes = []
    client = ClientGroq("gsk_test", envoyer=faux, dormir=attentes.append, **kw)
    return client, attentes


def test_requete_envoyee():
    faux = FauxGroq([_ok("rien à signaler")])
    client, _ = _client(faux)
    client.beta.messages.create(model="openai/gpt-oss-120b", max_tokens=8000, system="SYS",
                                tools=schemas_outils(), reasoning_effort="low",
                                messages=[{"role": "user", "content": "Alerte"}])
    url, entetes, corps = faux.requetes[0]
    assert url == "https://api.groq.com/openai/v1/chat/completions"
    assert entetes["Authorization"] == "Bearer gsk_test"
    assert corps["max_completion_tokens"] == 2048
    assert corps["reasoning_effort"] == "low" and corps["include_reasoning"] is False
    assert len(corps["tools"]) == 6 and corps["messages"][0] == {"role": "system", "content": "SYS"}


def test_effort_inconnu_ramene_a_low():
    faux = FauxGroq([_ok("ok")])
    client, _ = _client(faux)
    client.creer(model="openai/gpt-oss-20b", max_tokens=100, system="S", tools=[],
                 messages=[{"role": "user", "content": "a"}], reasoning_effort="max")
    assert faux.requetes[0][2]["reasoning_effort"] == "low"


def test_429_court_attendu_puis_reessaye():
    faux = FauxGroq([(429, {"retry-after": "3"}, b'{"error":{"message":"rate limit"}}'),
                     _ok("ok")])
    client, attentes = _client(faux)
    rep = client.creer(model="m", max_tokens=100, system="S", tools=[],
                       messages=[{"role": "user", "content": "a"}])
    assert rep.content[0].text == "ok" and attentes == [3.5]


def test_429_long_donne_une_erreur_en_francais():
    faux = FauxGroq([(429, {"retry-after": "3600"}, b'{"error":{"message":"rate limit"}}')])
    client, attentes = _client(faux)
    with pytest.raises(ErreurGroq, match="limite gratuite de Groq atteinte.*60 min"):
        client.creer(model="m", max_tokens=100, system="S", tools=[],
                     messages=[{"role": "user", "content": "a"}])
    assert attentes == []


def test_cle_absente_ou_refusee():
    with pytest.raises(ErreurGroq, match="GROQ_API_KEY est vide"):
        ClientGroq("").creer(model="m", max_tokens=1, system="S", tools=[], messages=[])
    faux = FauxGroq([(401, {}, b'{"error":{"message":"Invalid API Key"}}')])
    client, _ = _client(faux)
    with pytest.raises(ErreurGroq, match="clé Groq refusée"):
        client.creer(model="m", max_tokens=1, system="S", tools=[], messages=[])


def test_appel_outil_mal_forme_redemande():
    faux = FauxGroq([(400, {}, b'{"error":{"message":"Failed to call a function",'
                               b'"code":"tool_use_failed"}}'), _ok("ok")])
    client, _ = _client(faux)
    assert client.creer(model="m", max_tokens=1, system="S", tools=[],
                        messages=[]).content[0].text == "ok"


@pytest.mark.parametrize("corps", [
    b'{"error":{"message":"Parsing failed. The model generated output that could not be parsed.",'
    b'"type":"invalid_request_error","failed_generation":"<|call|>ping"}}',
    b'{"error":{"message":"x","code":"output_parse_failed"}}',
])
def test_sortie_illisible_redemandee(corps):
    faux = FauxGroq([(400, {}, corps), (400, {}, corps), _ok("ok")])
    client, _ = _client(faux)
    assert client.creer(model="m", max_tokens=1, system="S", tools=[],
                        messages=[]).content[0].text == "ok"
    assert len(faux.requetes) == 3


def test_sortie_illisible_trois_fois_donne_une_erreur():
    corps = b'{"error":{"message":"Parsing failed.","code":"output_parse_failed"}}'
    faux = FauxGroq([(400, {}, corps)] * 3)
    client, _ = _client(faux)
    with pytest.raises(ErreurGroq, match="HTTP 400"):
        client.creer(model="m", max_tokens=1, system="S", tools=[], messages=[])


def test_autre_erreur_400_pas_redemandee():
    faux = FauxGroq([(400, {}, b'{"error":{"message":"context too long","code":"bad"}}')])
    client, _ = _client(faux)
    with pytest.raises(ErreurGroq, match="context too long"):
        client.creer(model="m", max_tokens=1, system="S", tools=[], messages=[])


# --------------------------------------------------------------------------
# Boucle complète avec un faux Groq (sorties d'outils simulées)
# --------------------------------------------------------------------------
def test_boucle_complete_port_filtre(db, faux_labo):
    faux_labo["panne"] = "port-drop"
    faux = FauxGroq([
        _ok(None, [_appel("a1", "ping", {"host": "target-web", "count": 4})], "tool_calls"),
        _ok("Le ping passe, je teste le port 80.",
            [_appel("a2", "scan_ports", {"host": "target-web", "ports": [80]})], "tool_calls"),
        _ok(None, [_appel("a3", "proposer_correction", {
            "cause": "le port 80 de target-web est filtré", "action": "supprimer_regle_filtrage",
            "cible": "target-web", "port": 80,
            "justification": "ping OK ; scan_ports 80 : filtre"})], "tool_calls"),
        _ok("CAUSE PROBABLE : le port 80 de target-web est filtré\nPREUVES : ping OK, port 80 "
            "filtré\nHYPOTHÈSES ÉLIMINÉES : connectivité IP\nCORRECTION PROPOSÉE : "
            "supprimer_regle_filtrage sur target-web, en attente de validation humaine"),
    ])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Le site web.lab.local ne répond plus", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq", groq_model="openai/gpt-oss-120b"),
                        client=client)
    assert inc["statut"] == "attente_validation"
    assert inc["mode_llm"] == "groq" and inc["modele"] == "openai/gpt-oss-120b"
    assert [c["action"] for c in inc["corrections"]] == ["supprimer_regle_filtrage"]
    assert [a["outil"] for a in inc["appels_outils"]] == ["ping", "scan_ports",
                                                          "proposer_correction"]
    assert inc["tokens_entree"] == 4000 and "filtré" in inc["diagnostic"]
    # Le 2e appel renvoie bien l'appel d'outil et son résultat, sans la sortie brute du ping
    msgs = faux.requetes[1][2]["messages"]
    assert msgs[-2]["tool_calls"][0]["id"] == "a1"
    assert msgs[-1]["role"] == "tool" and msgs[-1]["tool_call_id"] == "a1"
    assert "joignable" in msgs[-1]["content"] and "sortie_brute" not in msgs[-1]["content"]


def test_reponse_vide_relancee(db, faux_labo):
    faux_labo["panne"] = "dns-down"
    faux = FauxGroq([
        _ok(None, [_appel("a1", "ping", {"host": "target-web", "count": 4})], "tool_calls"),
        _ok(None),  # réponse vide : l'agent doit relancer
        _ok("CAUSE PROBABLE : dnsmasq arrêté\nPREUVES : ping OK"),
    ])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Le site ne s'ouvre plus par son nom", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "diagnostique" and "dnsmasq" in inc["diagnostic"]
    relance = faux.requetes[2][2]["messages"][-1]
    assert relance["role"] == "user" and "réponse précédente était vide" in relance["content"]


def test_reponses_vides_limitees(db):
    faux = FauxGroq([_ok(None), _ok(None), _ok(None)])
    client, _ = _client(faux)
    inc_id = db.creer_incident("test", "api")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "diagnostique" and inc["diagnostic"] is None
    assert len(faux.requetes) == 3
    assert "réponse précédente était vide" in faux.requetes[1][2]["messages"][-1]["content"]


def test_boucle_limite_groq_journalisee(db):
    faux = FauxGroq([(429, {"retry-after": "7200"}, b'{"error":{"message":"rate limit"}}')])
    client, _ = _client(faux)
    inc_id = db.creer_incident("test", "api")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "echec"
    assert any("limite gratuite de Groq atteinte" in e["contenu"] for e in inc["etapes"])


# --------------------------------------------------------------------------
# Vrai chemin HTTP (urllib) contre un serveur local
# --------------------------------------------------------------------------
@pytest.fixture
def serveur_local():
    reponses = []

    class Gestion(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            statut, entetes, corps = reponses.pop(0)
            self.send_response(statut)
            for k, v in entetes.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Gestion)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/openai/v1", reponses
    srv.shutdown()


def test_chemin_http_reel(serveur_local, monkeypatch):
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    url, reponses = serveur_local
    reponses += [(429, {"retry-after": "0.1"}, b'{"error":{"message":"rate limit"}}'), _ok("ok")]
    client = ClientGroq("gsk_test", base_url=url, timeout=5)
    rep = client.creer(model="m", max_tokens=10, system="S", tools=[],
                       messages=[{"role": "user", "content": "a"}])
    assert rep.content[0].text == "ok"


# --------------------------------------------------------------------------
# Correction écrite en texte au lieu d'un appel d'outil
# --------------------------------------------------------------------------
RAPPORT_TEXTE = ("CAUSE PROBABLE : target-web arrêté\nPREUVES : ping 100 % de perte\n"
                 'CORRECTION PROPOSÉE : proposer_correction(action="redemarrer_conteneur", '
                 'cible="target-web")')


@pytest.mark.parametrize("texte, attendu", [
    (RAPPORT_TEXTE, True),
    ("CAUSE PROBABLE : x\nCORRECTION PROPOSÉE : redémarrer target-web", True),
    ("CAUSE PROBABLE : aucune panne\nCORRECTION PROPOSÉE : aucune", False),
    ("CAUSE PROBABLE : aucune panne\nCORRECTION PROPOSÉE : « aucune »", False),
    ("Rapport sans ligne de correction", False),
    (None, False),
])
def test_correction_oubliee(texte, attendu):
    from shield.agent import correction_oubliee
    assert correction_oubliee(texte, []) is attendu
    assert correction_oubliee(texte, [{"id": 1}]) is False


def test_correction_ecrite_en_texte_redemandee(db, faux_labo):
    faux_labo["panne"] = "container-down"
    faux = FauxGroq([
        _ok(None, [_appel("a1", "ping", {"host": "target-web", "count": 4})], "tool_calls"),
        _ok(RAPPORT_TEXTE),  # correction écrite, pas appelée : l'agent doit redemander
        _ok(None, [_appel("a2", "proposer_correction", {
            "cause": "target-web arrêté", "action": "redemarrer_conteneur",
            "cible": "target-web", "justification": "ping 100 % de perte"})], "tool_calls"),
        _ok("CAUSE PROBABLE : target-web arrêté\nCORRECTION PROPOSÉE : redemarrer_conteneur"),
    ])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Le site intranet ne répond plus", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "attente_validation"
    assert [c["action"] for c in inc["corrections"]] == ["redemarrer_conteneur"]
    assert "proposer_correction(" not in inc["diagnostic"]
    relance = faux.requetes[2][2]["messages"][-1]
    assert relance["role"] == "user" and "sans appeler l'outil" in relance["content"]


def test_correction_redemandee_une_seule_fois(db, faux_labo):
    faux_labo["panne"] = "container-down"
    faux = FauxGroq([_ok(RAPPORT_TEXTE), _ok(RAPPORT_TEXTE)])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Le site intranet ne répond plus", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "diagnostique" and inc["corrections"] == []
    assert len(faux.requetes) == 2


def test_aucune_correction_pas_redemandee(db):
    faux = FauxGroq([_ok("CAUSE PROBABLE : aucune panne\nCORRECTION PROPOSÉE : aucune")])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Tout va bien ?", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "diagnostique" and len(faux.requetes) == 1


# --------------------------------------------------------------------------
# Nom d'outil inventé par le modèle (refusé par Groq) ramené au vrai nom
# --------------------------------------------------------------------------
def _refus_outil(nom, args):
    gen = json.dumps({"name": nom, "arguments": args})
    corps = {"error": {"message": f"Tool call validation failed: attempted to call tool '{nom}' "
                                  "which was not in request.tools", "type": "invalid_request_error",
                       "code": "tool_use_failed", "failed_generation": gen}}
    return 400, {}, json.dumps(corps).encode()


@pytest.mark.parametrize("nom", ["lier_logs", "read_logs", "Read_Logs"])
def test_nom_outil_invente_recupere(nom, db):
    faux = FauxGroq([
        _refus_outil(nom, {"source": "nginx_error", "n": 20}),
        _ok("CAUSE PROBABLE : aucune panne\nCORRECTION PROPOSÉE : aucune"),
    ])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Rien ne marche !", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert [a["outil"] for a in inc["appels_outils"]] == ["lire_logs"]
    assert inc["statut"] == "diagnostique" and len(faux.requetes) == 2


def test_nom_outil_inconnu_pas_recupere():
    from shield.groq_client import appel_recupere
    noms = {"ping", "lire_logs"}
    assert appel_recupere('{"name": "rm_rf", "arguments": {}}', noms) is None
    assert appel_recupere("We have ping OK. Next DNS.", noms) is None
    assert appel_recupere('{"name": "read_logs", "arguments": "x"}', noms) is None
    # alias d'un outil qui n'est pas fourni dans la requête : refusé
    assert appel_recupere('{"name": "nmap", "arguments": {}}', noms) is None
    ok = appel_recupere('{"name": "ping", "arguments": {"host": "target-web"}}', noms)
    assert ok["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "ping"


def test_prompt_demande_toutes_les_causes():
    from shield.prompts import SYSTEM_PROMPT
    assert "Plusieurs pannes peuvent exister" in SYSTEM_PROMPT
    assert "port 80 de target-web" in SYSTEM_PROMPT


# --------------------------------------------------------------------------
# Réflexion écrite en texte au lieu d'un appel d'outil (output_parse_failed)
# --------------------------------------------------------------------------
def _reflexion(texte="We have ping success to target-web. Next step: DNS resolution."):
    corps = {"error": {"message": "Parsing failed. The model generated output that could not be "
                                  "parsed.", "type": "invalid_request_error",
                       "code": "output_parse_failed", "failed_generation": texte}}
    return 400, {}, json.dumps(corps).encode()


@pytest.mark.parametrize("texte, attendu", [
    ("We have ping OK. Next DNS.", True),
    ("<|call|>ping", False),
    ('{"name": "ping", "arguments": {}}', False),
    ("ping", False),
    ("", False),
])
def test_reflexion_en_texte(texte, attendu):
    from shield.groq_client import reflexion_en_texte
    assert reflexion_en_texte(texte) is attendu


def test_reflexion_gardee_et_outil_redemande(db, faux_labo):
    faux_labo["panne"] = "dns-down"
    faux = FauxGroq([
        _ok(None, [_appel("a1", "ping", {"host": "target-web", "count": 4})], "tool_calls"),
        _reflexion(),
        _ok(None, [_appel("a2", "dns_lookup", {"domaine": "web.lab.local"})], "tool_calls"),
        _ok("CAUSE PROBABLE : dnsmasq arrêté\nCORRECTION PROPOSÉE : aucune"),
    ])
    client, _ = _client(faux)
    inc_id = db.creer_incident("Le site ne s'ouvre plus par son nom", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert [a["outil"] for a in inc["appels_outils"]] == ["ping", "dns_lookup"]
    assert inc["statut"] == "diagnostique" and len(faux.requetes) == 4
    msgs = faux.requetes[2][2]["messages"]
    assert msgs[-2]["role"] == "assistant" and "Next step: DNS" in msgs[-2]["content"]
    assert msgs[-1]["role"] == "user" and "vrai appel" in msgs[-1]["content"]


def test_reflexions_limitees(db):
    faux = FauxGroq([_reflexion()] * 5)
    client, _ = _client(faux)
    inc_id = db.creer_incident("test", "api")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "echec" and len(faux.requetes) == 4
    assert any("réflexion écrite en texte" in e["contenu"] for e in inc["etapes"])


# --------------------------------------------------------------------------
# Repli automatique vers un second modèle
# --------------------------------------------------------------------------
GROS, PETIT = "openai/gpt-oss-120b", "qwen/qwen3.8-27b"
LIMITE = b'{"error":{"message":"rate limit"}}'
ILLISIBLE = b'{"error":{"message":"Parsing failed.","code":"output_parse_failed"}}'


def _creer(client):
    return client.creer(model=GROS, max_tokens=100, system="S", tools=[],
                        messages=[{"role": "user", "content": "a"}])


def _modeles(faux):
    return [r[2]["model"] for r in faux.requetes]


@pytest.mark.parametrize("echecs", [
    [(429, {"retry-after": "840"}, LIMITE)],        # limite du jour
    [(429, {"retry-after": "12"}, LIMITE)],         # limite par minute : basculer plutôt qu'attendre
    [(429, {}, LIMITE)],                            # délai inconnu
    [(404, {}, b'{"error":{"message":"no model"}}')],
    [(400, {}, ILLISIBLE)] * 3,
    [(503, {}, b"")] * 3,
])
def test_repli_sur_le_modele_de_secours(echecs):
    faux = FauxGroq([*echecs, _ok("ok"), _ok("encore")])
    client, _ = _client(faux, modele_secours=PETIT)
    assert _creer(client).content[0].text == "ok"
    assert _creer(client).content[0].text == "encore"  # on reste sur le secours
    assert _modeles(faux) == [GROS] * len(echecs) + [PETIT, PETIT]


def test_attente_tres_courte_sans_repli():
    faux = FauxGroq([(429, {"retry-after": "2"}, LIMITE), _ok("ok")])
    client, attentes = _client(faux, modele_secours=PETIT)
    _creer(client)
    assert _modeles(faux) == [GROS, GROS] and attentes == [2.5]


def test_secours_limite_par_minute_attendu():
    faux = FauxGroq([(429, {"retry-after": "840"}, LIMITE), (429, {"retry-after": "20"}, LIMITE),
                     _ok("ok")])
    client, attentes = _client(faux, modele_secours=PETIT)
    assert _creer(client).content[0].text == "ok"
    assert _modeles(faux) == [GROS, PETIT, PETIT] and attentes == [20.5]


def test_secours_attendu_une_minute_mais_pas_plus():
    # Incident 53 : Groq demandait 31 s, l'agent abandonnait à 30 s
    faux = FauxGroq([(429, {"retry-after": "840"}, LIMITE), (429, {"retry-after": "31"}, LIMITE),
                     _ok("ok")])
    client, attentes = _client(faux, modele_secours=PETIT)
    assert _creer(client).content[0].text == "ok" and attentes == [31.5]
    faux = FauxGroq([(429, {"retry-after": "840"}, LIMITE), (429, {"retry-after": "61"}, LIMITE)])
    client, attentes = _client(faux, modele_secours=PETIT)
    with pytest.raises(ErreurGroq, match="limite gratuite"):
        _creer(client)
    assert attentes == []


@pytest.mark.parametrize("statut, corps", [
    (401, b'{"error":{"message":"Invalid API Key"}}'),
    (400, b'{"error":{"message":"context too long","code":"bad"}}'),
])
def test_pas_de_repli_si_inutile(statut, corps):
    faux = FauxGroq([(statut, {}, corps)])
    client, _ = _client(faux, modele_secours=PETIT)
    with pytest.raises(ErreurGroq):
        _creer(client)
    assert _modeles(faux) == [GROS]


@pytest.mark.parametrize("secours", [None, "", GROS])
def test_repli_desactive(secours):
    faux = FauxGroq([(429, {"retry-after": "840"}, LIMITE)])
    client, _ = _client(faux, modele_secours=secours)
    with pytest.raises(ErreurGroq, match="limite gratuite"):
        _creer(client)
    assert _modeles(faux) == [GROS]


def test_repli_en_pleine_enquete_note_dans_l_incident(db, faux_labo):
    faux_labo["panne"] = "dns-down"
    faux = FauxGroq([
        _ok(None, [_appel("a1", "ping", {"host": "target-web", "count": 4})], "tool_calls"),
        (429, {"retry-after": "840"}, LIMITE),
        _ok("CAUSE PROBABLE : dnsmasq arrêté\nPREUVES : ping OK"),
    ])
    client, _ = _client(faux, modele_secours=PETIT)
    inc_id = db.creer_incident("Le site ne s'ouvre plus par son nom", "utilisateur")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq", groq_model=GROS), client=client)
    assert inc["statut"] == "diagnostique"
    assert inc["modele"] == f"{GROS} puis {PETIT}"
    repli = [e["contenu"] for e in inc["etapes"] if e["type"] == "repli"]
    assert len(repli) == 1 and "limite gratuite atteinte" in repli[0]
    # Le secours reprend l'enquête avec le résultat du ping déjà obtenu
    assert faux.requetes[2][2]["messages"][-1]["role"] == "tool"


def test_les_deux_modeles_en_limite(db):
    faux = FauxGroq([(429, {"retry-after": "840"}, LIMITE), (429, {"retry-after": "900"}, LIMITE)])
    client, _ = _client(faux, modele_secours=PETIT)
    inc_id = db.creer_incident("test", "api")
    inc = diagnostiquer(inc_id, db, Settings(llm_mode="groq"), client=client)
    assert inc["statut"] == "echec"
    assert [e["type"] for e in inc["etapes"]] == ["repli", "erreur"]


def test_modele_de_secours_par_defaut(monkeypatch):
    monkeypatch.delenv("SHIELD_GROQ_MODEL_SECOURS", raising=False)
    assert Settings().groq_model_secours == PETIT
    monkeypatch.setenv("SHIELD_GROQ_MODEL_SECOURS", "")
    assert Settings().groq_model_secours == ""
