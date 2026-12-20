"""Alerte venue de Telegram : consigne wolof ajoutée, et seulement dans ce cas."""
import pytest

from shield import agent
from shield.config import Settings
from shield.simulation import ClientSimule


@pytest.mark.parametrize("source,attendu", [("telegram", True), ("utilisateur", False), ("api", False)])
def test_consigne_wolof(db, faux_labo, monkeypatch, source, attendu):
    premiers = []
    original = agent._appel_llm

    def espion(client, settings, messages):
        premiers.append(str(messages[0]["content"]))
        return original(client, settings, messages)
    monkeypatch.setattr(agent, "_appel_llm", espion)
    i = db.creer_incident("Sit bi ubbikuwul", source)
    agent.diagnostiquer(i, db, Settings(), ClientSimule())
    assert "Sit bi ubbikuwul" in premiers[0]
    assert ("ALERTE EN FRANÇAIS" in premiers[0]) is attendu
