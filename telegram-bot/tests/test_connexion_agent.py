"""Connexion avec l'agent : pas de coupure quand elle reste inactive, et jamais deux validations."""
import asyncio

import pytest

import shield_bot as sb

INACTIVITE_S = 2.5   # plus que la garde du bot, moins que les 5 s de l'agent (uvicorn)


class FauxAgent:
    """Petit serveur HTTP local. Il coupe sans répondre toute connexion réutilisée après une pause,
    comme l'agent quand la requête arrive juste au moment où il ferme la connexion."""

    def __init__(self, muet=False):
        self.recues = []
        self.muet = muet   # reçoit la requête, puis coupe sans répondre

    async def repondre(self, lecture, ecriture):
        horloge, derniere = asyncio.get_running_loop().time, None
        try:
            while True:
                entete = (await lecture.readuntil(b"\r\n\r\n")).decode().lower()
                longueur = next((int(ligne.split(":")[1]) for ligne in entete.splitlines()
                                 if ligne.startswith("content-length:")), 0)
                await lecture.readexactly(longueur)
                self.recues.append(entete.split()[1])
                if self.muet or (derniere and horloge() - derniere > INACTIVITE_S - 0.3):
                    return
                ecriture.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                               b"Content-Length: 2\r\n\r\n{}")
                await ecriture.drain()
                derniere = horloge()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass   # le bot a fermé la connexion
        finally:
            ecriture.close()


def avec_agent(agent, scenario):
    async def lancer():
        serveur = await asyncio.start_server(agent.repondre, "127.0.0.1", 0)
        api = sb.ApiAgent(f"http://127.0.0.1:{serveur.sockets[0].getsockname()[1]}")
        try:
            await scenario(api)
        finally:
            await api.fermer()
            serveur.close()
    asyncio.run(lancer())


def test_pas_de_coupure_apres_une_pause():
    agent = FauxAgent()

    async def scenario(api):
        await api.sante()
        await asyncio.sleep(INACTIVITE_S)
        await api.valider(3, "moi")

    avec_agent(agent, scenario)
    assert agent.recues == ["/sante", "/corrections/3/valider"]


def test_une_validation_coupee_n_est_jamais_renvoyee():
    """Sans réponse, on ne sait pas si elle est passée : le bot le dit, il ne recommence pas."""
    agent = FauxAgent(muet=True)

    async def scenario(api):
        with pytest.raises(sb.ApiErreur, match="ne répond pas"):
            await api.valider(3, "moi")

    avec_agent(agent, scenario)
    assert agent.recues == ["/corrections/3/valider"]
