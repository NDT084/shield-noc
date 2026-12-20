"""Client LLM simulé, déterministe et hors ligne.

Il expose la même interface que le client Groq utilisé par la boucle
(`client.beta.messages.create(...)`) et suit la méthode de bas en haut avec de
vraies exécutions d'outils. Usages : tests sans clé API, démo de secours sans
Internet, base de comparaison pour les mesures.
"""
from __future__ import annotations

import itertools
import json
import re
from types import SimpleNamespace
from typing import Any

_ids = itertools.count(1)


def _texte(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=t)


def _outil(nom: str, entree: dict) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=f"sim_{next(_ids)}", name=nom, input=entree)


def _reponse(blocs: list, stop: str) -> SimpleNamespace:
    return SimpleNamespace(content=blocs, stop_reason=stop, model="simulation",
                           usage=SimpleNamespace(input_tokens=0, output_tokens=0))


def _historique(messages: list[dict]) -> list[tuple[str, dict, dict]]:
    """Reconstitue la liste (outil, arguments, résultat) à partir des messages."""
    appels: dict[str, tuple[str, dict]] = {}
    historique = []
    for m in messages:
        contenu = m.get("content")
        if not isinstance(contenu, list):
            continue
        for b in contenu:
            if getattr(b, "type", None) == "tool_use":
                appels[b.id] = (b.name, b.input)
            elif isinstance(b, dict) and b.get("type") == "tool_result":
                nom, args = appels.get(b["tool_use_id"], ("?", {}))
                brut = b.get("content", "")
                m_json = re.search(r"\{.*\}", brut, re.S)
                try:
                    res = json.loads(m_json.group(0)) if m_json else {}
                except json.JSONDecodeError:
                    res = {}
                historique.append((nom, args, res))
    return historique


def _cible_alerte(alerte: str) -> str:
    return "target-dns" if re.search(r"target-dns|serveur dns|172\.20\.0\.53", alerte, re.I) \
        else "target-web"


class _Messages:
    def create(self, **kwargs: Any) -> SimpleNamespace:
        messages = kwargs["messages"]
        alerte = messages[0]["content"] if isinstance(messages[0]["content"], str) else ""
        return prochaine_etape(_historique(messages), _cible_alerte(alerte))


class ClientSimule:
    def __init__(self) -> None:
        self.messages = _Messages()
        self.beta = SimpleNamespace(messages=self.messages)


def _final(cause: str, preuves: str, eliminees: str, correction: str) -> SimpleNamespace:
    return _reponse([_texte(
        f"CAUSE PROBABLE : {cause}\nPREUVES : {preuves}\n"
        f"HYPOTHÈSES ÉLIMINÉES : {eliminees}\nCORRECTION PROPOSÉE : {correction}")], "end_turn")


def prochaine_etape(h: list[tuple[str, dict, dict]], cible: str) -> SimpleNamespace:
    faits = {nom: res for nom, _, res in h}  # dernier résultat par outil

    # Une correction vient d'être proposée : on conclut
    if "proposer_correction" in faits:
        args = next(a for n, a, _ in h if n == "proposer_correction")
        verifie = [f"{n} {a.get('host') or a.get('domaine') or a.get('source', '')}".strip()
                   for n, a, _ in h if n != "proposer_correction"]
        return _final(args["cause"], args["justification"], "vérifié : " + ", ".join(verifie),
                      f"{args['action']} sur {args['cible']}, en attente de validation humaine")

    # Un outil en erreur : on ne conclut pas sur une preuve manquante
    if h and "erreur" in h[-1][2] and "verdict" not in h[-1][2]:
        return _final("diagnostic impossible", f"{h[-1][0]} en erreur : {h[-1][2]['erreur']}",
                      "aucune", "aucune")

    # 1. Connectivité IP
    pings = [r for n, a, r in h if n == "ping" and a.get("host") == cible]
    if not pings:
        return _reponse([_texte(f"Je commence par la couche IP : ping de {cible}."),
                         _outil("ping", {"host": cible, "count": 4})], "tool_use")
    ping = pings[-1]
    if ping.get("verdict") == "injoignable":
        return _reponse([
            _texte(f"{cible} ne répond à aucun ping : l'hôte ou son conteneur est arrêté."),
            _outil("proposer_correction", {
                "cause": f"{cible} est injoignable (conteneur arrêté ou hôte hors ligne)",
                "action": "redemarrer_conteneur", "cible": cible,
                "justification": f"ping {cible} : {ping.get('recus')}/{ping.get('emis')} "
                                 f"paquets reçus, perte {ping.get('perte_pct')} %"})], "tool_use")
    if ping.get("verdict") == "degrade":
        return _reponse([
            _texte("La cible répond mais avec des pertes ou une forte latence."),
            _outil("proposer_correction", {
                "cause": f"lien vers {cible} dégradé (latence ou pertes de paquets)",
                "action": "supprimer_netem", "cible": cible,
                "justification": f"ping {cible} : perte {ping.get('perte_pct')} %, "
                                 f"RTT moyen {ping.get('rtt_moyen_ms')} ms"})], "tool_use")

    # 2. DNS
    if "dns_lookup" not in faits:
        return _reponse([_texte("La couche IP est saine. Je vérifie la résolution DNS."),
                         _outil("dns_lookup", {"domaine": "web.lab.local", "type": "A"})],
                        "tool_use")
    dns = faits["dns_lookup"]
    pings_dns = [r for n, a, r in h if n == "ping" and a.get("host") == "target-dns"]
    if not pings_dns:
        return _reponse([_texte("Le serveur DNS est-il joignable, sans perte ni lenteur ?"),
                         _outil("ping", {"host": "target-dns", "count": 4})], "tool_use")
    if pings_dns[-1].get("verdict") == "degrade":
        # Avant de juger la résolution : un paquet perdu suffit à la faire échouer
        lien = pings_dns[-1]
        return _reponse([
            _texte("Le serveur DNS répond, mais avec des pertes ou une forte latence."),
            _outil("proposer_correction", {
                "cause": "lien vers target-dns dégradé (latence ou pertes de paquets)",
                "action": "supprimer_netem", "cible": "target-dns",
                "justification": f"ping target-dns : perte {lien.get('perte_pct')} %, "
                                 f"RTT moyen {lien.get('rtt_moyen_ms')} ms"})], "tool_use")
    if dns.get("verdict") != "ok":
        if pings_dns[-1].get("verdict") == "injoignable":
            return _reponse([_texte("Le serveur DNS lui-même est injoignable."),
                             _outil("proposer_correction", {
                                 "cause": "target-dns est injoignable",
                                 "action": "redemarrer_conteneur", "cible": "target-dns",
                                 "justification": "dns_lookup en échec et ping target-dns KO"})],
                            "tool_use")
        return _reponse([
            _texte("L'IP du serveur DNS répond mais la résolution échoue : le service DNS est en cause."),
            _outil("proposer_correction", {
                "cause": "le service dnsmasq ne répond plus sur target-dns",
                "action": "redemarrer_dnsmasq", "cible": "target-dns",
                "justification": f"ping target-dns OK ; dns_lookup web.lab.local : "
                                 f"{dns.get('erreur') or dns.get('statut')}"})], "tool_use")

    # 3. Ports et services
    if "scan_ports" not in faits:
        return _reponse([_texte("DNS correct. Je teste le port du service web."),
                         _outil("scan_ports", {"host": "target-web", "ports": [80]})], "tool_use")
    for p in faits["scan_ports"].get("ports", []):
        if p.get("etat") == "filtre":
            return _reponse([
                _texte(f"Le ping passe mais le port {p['port']} ne répond pas : il est filtré."),
                _outil("proposer_correction", {
                    "cause": f"le port {p['port']} de target-web est filtré par une règle de pare-feu",
                    "action": "supprimer_regle_filtrage", "cible": "target-web",
                    "port": p["port"],
                    "justification": f"ping target-web OK ; scan_ports {p['port']} : filtre "
                                     f"(aucune réponse en {p['duree_ms']} ms)"})], "tool_use")
        if p.get("etat") == "ferme":
            return _reponse([
                _texte(f"Le port {p['port']} répond fermé : le service web semble arrêté."),
                _outil("proposer_correction", {
                    "cause": f"aucun service n'écoute sur le port {p['port']} de target-web",
                    "action": "redemarrer_conteneur", "cible": "target-web",
                    "justification": f"ping OK ; scan_ports {p['port']} : ferme"})], "tool_use")

    # 4-5. Logs puis conclusion sans panne
    if "lire_logs" not in faits:
        return _reponse([_texte("IP, DNS et port 80 sont sains. Je lis le journal d'erreurs Nginx."),
                         _outil("lire_logs", {"source": "nginx_error", "n": 20})], "tool_use")
    return _final("aucune panne détectée", "ping OK, DNS OK, port 80 ouvert, logs sans erreur bloquante",
                  "connectivité, DNS, filtrage, latence", "aucune")
