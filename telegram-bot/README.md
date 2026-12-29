# Bot Telegram de SHIELD

Envoie les incidents de l'agent au chat `TELEGRAM_CHAT_ID`, avec les boutons **Valider** et
**Refuser**, et relaie le clic à l'API de l'agent. Reçoit aussi les pannes signalées par un employé,
en français ou en wolof (chats de `TELEGRAM_CHATS_EMPLOYES`) : il peut signaler, jamais valider. Mise en route : section « Bot Telegram »
du README principal.

- `shield_bot.py` : client de l'API, mise en forme des messages, suivi des incidents, décisions.
  Testable sans réseau.
- `bot.py` : commandes `/start` (donne l'identifiant du chat), `/etat` et `/panne <message>`, liste de
  problèmes à choisir, message libre (l'enquête part dès que le bot a compris), boutons, interrogation de l'API toutes les `TELEGRAM_INTERVALLE_S` secondes.
- `comprendre.py` : classe un message libre (réparer, signaler, hors sujet) et reconnaît la panne ;
  l'agent (`POST /comprendre`) est interrogé seulement si ces règles hésitent.
- `tests/` : 198 tests avec une fausse API et un faux Telegram (`pytest`).
