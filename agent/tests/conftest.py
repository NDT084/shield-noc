"""Fixtures : base temporaire et faux labo (sorties d'outils simulées, sans réseau)."""
import os

import pytest

os.environ["SHIELD_LLM"] = "simulation"

from shield import tools  # noqa: E402
from shield.db import Database  # noqa: E402

SORTIE_PING_OK = """PING 172.20.0.10 (172.20.0.10) 56(84) bytes of data.
64 bytes from 172.20.0.10: icmp_seq=1 ttl=64 time=0.071 ms

--- 172.20.0.10 ping statistics ---
4 packets transmitted, 4 received, 0% packet loss, time 1530ms
rtt min/avg/max/mdev = 0.052/0.068/0.081/0.010 ms
"""
SORTIE_PING_KO = """PING 172.20.0.10 (172.20.0.10) 56(84) bytes of data.
From 172.20.0.100 icmp_seq=1 Destination Host Unreachable

--- 172.20.0.10 ping statistics ---
4 packets transmitted, 0 received, +3 errors, 100% packet loss, time 3060ms
"""
SORTIE_PING_NETEM = """--- 172.20.0.10 ping statistics ---
4 packets transmitted, 3 received, 25% packet loss, time 1508ms
rtt min/avg/max/mdev = 300.112/300.240/300.401/0.120 ms
"""
SORTIE_DIG_OK = """; <<>> DiG 9.18 <<>> +time=2 +tries=1 @172.20.0.53 web.lab.local A
;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 4242
;; ANSWER SECTION:
web.lab.local.		0	IN	A	172.20.0.10
"""
SORTIE_DIG_REFUSE = """;; communications error to 172.20.0.53#53: connection refused
;; no servers could be reached
"""


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / "test.db"))


@pytest.fixture
def faux_labo(monkeypatch):
    """Remplace l'exécution des commandes par des sorties simulées selon la panne choisie."""
    etat = {"panne": None}

    def faux_executer(cmd, timeout_s, limite=2000):
        from shield.runner import Resultat
        panne, binaire, cible = etat["panne"], cmd[0], cmd[-1]
        if binaire == "ping":
            if panne == "dns-container-down" and cible == "172.20.0.53":
                return Resultat(1, SORTIE_PING_KO.replace("172.20.0.10", cible))
            if panne == "container-down" and cible == "172.20.0.10":
                return Resultat(1, SORTIE_PING_KO)
            if panne in ("netem-dns", "netem-dns-perdu") and cible == "172.20.0.53":
                return Resultat(0, SORTIE_PING_NETEM.replace("172.20.0.10", cible))
            if panne == "netem" and cible == "172.20.0.10":
                return Resultat(0, SORTIE_PING_NETEM)
            return Resultat(0, SORTIE_PING_OK.replace("172.20.0.10", cible))
        if binaire == "dig":
            if panne in ("dns-down", "dns-container-down", "netem-dns-perdu"):
                return Resultat(9, SORTIE_DIG_REFUSE)
            return Resultat(0, SORTIE_DIG_OK)
        return Resultat(0, "traceroute to x\n 1  172.20.0.10  0.1 ms\n")

    def faux_port(ip, port, timeout=2.0):
        silence = {"port-drop": ("172.20.0.10", 80), "container-down": ("172.20.0.10", port),
                   "dns-container-down": ("172.20.0.53", port)}.get(etat["panne"])
        etat_port = "filtre" if silence == (ip, port) else "ouvert"
        return {"port": port, "etat": etat_port, "duree_ms": 2000 if etat_port == "filtre" else 1}

    monkeypatch.setattr(tools, "executer", faux_executer)
    monkeypatch.setattr(tools, "_tester_port", faux_port)
    return etat
