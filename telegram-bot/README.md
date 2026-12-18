# Bot Telegram de SHIELD

Envoie les incidents de l'agent au chat `TELEGRAM_CHAT_ID`, avec les boutons **Valider** et
**Refuser**, et relaie le clic à l'API de l'agent. Mise en route : section « Bot Telegram »
du README principal.

- `shield_bot.py` : client de l'API, mise en forme des messages, suivi des incidents, décisions.
  Testable sans réseau.
- `bot.py` : commandes `/start` (donne l'identifiant du chat) et `/etat`, boutons, interrogation
  de l'API toutes les `TELEGRAM_INTERVALLE_S` secondes.
- `tests/` : 26 tests avec une fausse API et un faux Telegram (`pytest`).
