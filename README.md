# SHIELD : Smart Helpdesk for Incidents, Events, Logs & Diagnostics

Agent IA de diagnostic réseau du hackathon ISI 2026 (équipe Agentic Squad).
**Autonome pour comprendre, prudent pour agir** : l'agent enquête seul avec des outils
en lecture seule, propose une correction, et n'agit qu'après la validation d'un humain.

Le dépôt contient le labo Docker, l'injecteur des 4 pannes, l'agent (API FastAPI,
boucle de tool calling, 5 outils + `proposer_correction`, journal SQLite, rapport Markdown),
la console Streamlit (`ui/`) et le bot Telegram (`telegram-bot/`).

## En images

**1. L'agent a trouvé la cause et attend la décision du technicien.** Rien ne s'exécute avant.

![Console SHIELD : serveur DNS en panne, correction à valider](docs/captures/console-1-decision.png)

**2. La correction est validée, et le re-test confirme la réparation.**

![Console SHIELD : panne DNS résolue](docs/captures/console-2-panne-resolue.png)

Incident n° 44, vraie panne DNS du labo, 18 décembre 2026. Ses données sont réaffichées dans la
console actuelle ; la première image les montre telles qu'elles étaient avant la validation.

## Arborescence

```
shield-noc/
├── docker-compose.yml     labo + agent, réseau labnet 172.20.0.0/24
├── .env.example           à copier en .env (jamais commité)
├── agent/                 FastAPI, boucle de tool calling, outils, SQLite, tests pytest
├── injector/              scripts inject / restore / lab-status + serveur de remise en état
├── targets/web            Nginx (target-web, 172.20.0.10)
├── targets/poste          poste de l'employé, http://localhost:8080
├── targets/vitrine        accès du jury par Internet (facultatif), page du QR code
├── targets/dns            dnsmasq (target-dns, 172.20.0.53, zone lab.local)
├── scripts/e2e.sh         test de bout en bout des 4 pannes
├── scripts/jury-*.cmd     ouvrir et couper l'accès du jury (Windows)
├── ui/                  SHIELD Console (Streamlit), http://localhost:8501
├── telegram-bot/        bot Telegram : incidents avec boutons Valider et Refuser
├── docs/captures/         captures de la console
├── tests/                 jeu de 18 cas (cas.yaml) et mesures (mesures.csv)
└── data/                  exports SQLite et rapports
```

| Conteneur | IP | Rôle | Droits |
|---|---|---|---|
| target-web | 172.20.0.10 | Nginx, `web.lab.local`, port 80 | NET_ADMIN (pour les pannes iptables / tc) |
| target-dns | 172.20.0.53 | dnsmasq, zone `lab.local` | NET_ADMIN |
| shield-poste | 172.20.0.170 | ouvre `web.lab.local` sur http://localhost:8080 | aucune capacité Linux, utilisateur non root |
| shield-injector | 172.20.0.200 | injecte et répare les pannes | socket Docker (labo uniquement) |
| shield-agent | 172.20.0.100 | API sur http://localhost:8000 | aucune capacité Linux, utilisateur non root, pas de socket Docker |
| shield-console | 172.20.0.150 | console sur http://localhost:8501 | aucune capacité Linux, utilisateur non root, parle seulement à l'API |
| shield-telegram | 172.20.0.160 | bot Telegram (facultatif) | aucune capacité Linux, utilisateur non root, parle seulement à l'API et à Telegram |
| shield-vitrine | 172.20.0.180 | site pour le jury et page du QR code (facultatif) | aucune capacité Linux, utilisateur non root |
| shield-tunnel | réseau `jury` | adresse publique Cloudflare (facultatif) | aucune capacité Linux, une seule destination : la vitrine |

## Démarrer

Prérequis : Docker et Docker Compose v2.24 ou plus récent. Sous Windows : Docker Desktop
avec WSL 2. Le premier `build` a besoin d'Internet (images et paquets).

```bash
cp .env.example .env          # PowerShell : Copy-Item .env.example .env
bash scripts/creer-secrets.sh  # crée les deux jetons secrets dans .env (Git Bash sous Windows)
# Facultatif : mettre GROQ_API_KEY (gratuit) dans .env.
# Sans clé, l'agent tourne en mode simulation.
docker compose up -d --build
docker compose ps
```

Puis ouvrir la console : **http://localhost:8501**. La documentation interactive de l'API
reste sur http://localhost:8000/docs.

## Voir la panne dans un navigateur

**http://localhost:8080** joue le rôle du PC d'un employé. La visite passe par le DNS du labo,
puis par le site (le portail d'un campus fictif). Quand une panne est injectée, recharger la
page avec F5 : elle ne s'ouvre plus, ou très lentement. Une fois la correction validée, la page
d'erreur réessaie toute seule et le site revient.

## Faire voir la panne sur le téléphone du jury

Facultatif. SHIELD doit déjà tourner. Double-cliquer sur `scripts\jury-ouvrir.cmd`, ou :

```powershell
.\scripts\jury-ouvrir.cmd     # met le site en ligne, puis affiche le QR code (une minute environ)
.\scripts\jury-couper.cmd     # retire le site d'Internet
```

Le QR code s'affiche sur http://localhost:8088, à projeter. Chaque visite passe par le DNS du
labo puis par le site : une panne se voit sur les téléphones en 10 secondes environ, et le site
revient seul après la réparation, sans toucher à la page.

- Le tunnel Cloudflare est gratuit et sans compte. L'adresse change à chaque ouverture.
- Seules les pages du site sont publiques, en lecture seule. Les paramètres et les en-têtes des
  visiteurs sont retirés : ils ne peuvent rien écrire dans les journaux que lit l'agent.
- Il faut Internet. Sans lui, http://localhost:8080 continue de marcher sur ce PC.
- Couper après la démonstration, et avant un `docker compose down`. En cas d'oubli, la vitrine
  s'arrête seule au bout de 4 heures.

## SHIELD Console

La console sert à suivre les incidents en direct et à valider les corrections. Elle se
rafraîchit toutes les 2 secondes.

- **En haut :** les 4 étapes d'un incident (Signaler, Enquêter, Décider, Vérifier). L'étape en
  cours est allumée, et une phrase dit quoi faire.
- **À gauche :** « Signaler un problème » (4 symptômes prêts ou un message libre), puis la
  liste des incidents. La console suit le plus récent tant qu'on n'en choisit pas un autre.
- **Au centre :** la carte du labo, avec trois voyants par machine (machine, service, liaison).
  Elle montre seulement ce que les tests ont prouvé.
- **À droite :** la cause et ses preuves, la correction proposée avec **Valider et exécuter** et
  **Refuser**, puis les chiffres clés.
- **En dessous :** les onglets Raisonnement et Rapport. Le rapport se télécharge en PDF ou en
  Markdown. La première page du PDF raconte l'incident sans jargon ; les détails techniques
  suivent.

La page occupe toute la largeur de l'écran ; F11 la met en plein écran. Les réglages (nom du
validateur, rafraîchissement) sont dans le menu repliable à gauche.

La console ne peut pas créer de panne : elle n'a ni le socket Docker ni le jeton de
correction. Une démo se déroule donc ainsi :

1. Dans un terminal : `docker compose exec injector inject dns-down`.
2. Dans la console : choisir « Problème DNS » et cliquer sur **Envoyer l'alerte**.
3. Suivre l'enquête en direct, puis cliquer sur **Valider et exécuter** : la correction
   passe par l'injecteur et un re-test confirme que la panne a disparu. SHIELD vérifie
   ensuite tout le chemin (les deux machines, le DNS, le port 80) : s'il reste une autre
   panne, l'incident passe en « Réparé en partie » et il faut renvoyer une alerte.

Pour lancer la console hors Docker, contre une API déjà démarrée :

```bash
cd ui
pip install -r requirements.txt
streamlit run app.py          # SHIELD_API_URL=http://localhost:8000 par défaut
```

Hors Docker, le rapport PDF et ses tests ont besoin de la police DejaVu : indiquer son dossier dans
`SHIELD_POLICES`. Dans le conteneur, elle est déjà installée.

## Bot Telegram

Le bot **@shield_noc_isi2026_bot** envoie chaque incident terminé dans un chat Telegram :
l'alerte, la cause probable, les preuves et la correction proposée, avec deux boutons
**Valider** et **Refuser**. Un clic appelle l'API de l'agent (`/corrections/{id}/valider`
ou `/refuser`), comme la console, puis le message se met à jour avec le résultat du re-test.
Une correction décidée dans la console met aussi le message à jour, et les boutons
disparaissent.

Le jeton du bot ne va jamais dans le dépôt : il reste dans `.env` sur ta machine, et le bot
le masque dans ses logs.

1. Ouvrir `.env` (copié depuis `.env.example`) et coller le jeton donné par BotFather, sans
   espace ni guillemets :

   ```
   TELEGRAM_BOT_TOKEN=le-jeton-donné-par-BotFather
   ```

2. Lancer le bot : `docker compose up -d --build telegram`.
3. Dans Telegram, ouvrir **@shield_noc_isi2026_bot** et envoyer `/start`. Le bot répond avec
   l'identifiant du chat, par exemple `TELEGRAM_CHAT_ID=123456789`. Pour un groupe, ajouter
   le bot au groupe et envoyer `/start` dans le groupe (l'identifiant commence alors par `-`).
4. Mettre cette ligne dans `.env`, puis relancer : `docker compose up -d telegram`.
5. Vérifier : `docker compose logs -f telegram` doit afficher « Incidents envoyés au chat … ».
   Dans Telegram, `/etat` montre l'état de l'API et les 5 derniers incidents.

Ensuite, à chaque incident (`inject dns-down` puis une alerte dans la console), le message
arrive dans Telegram quelques secondes après la fin de l'enquête. L'API est interrogée toutes
les 5 secondes (`TELEGRAM_INTERVALLE_S` dans `.env` pour changer).

### Signaler une panne depuis Telegram, en français ou en wolof

Un employé choisit son problème dans une liste (`/start` ou `/panne`), ou l'écrit, par exemple
« Sit bi ubbikuwul » ou « le site ne s'ouvre plus ». Le bot redit ce qu'il a compris et l'enquête part
tout de suite. S'il n'est pas sûr, il montre la liste. Si le message ne parle pas d'une panne, il dit
qu'il ne traite que les pannes. « Autre
problème » accepte n'importe quelle description. L'agent enquête, le technicien reçoit la cause en français
avec les boutons, et l'employé reçoit une réponse simple en wolof et en français.
`/panne <message>` envoie l'alerte sans trier le message.

Le technicien peut aussi demander une réparation, par exemple « corrige la panne du DNS » :

- la réparation correspondante attend : le bot la montre avec les boutons Valider et Refuser ;
- plusieurs attendent et le message ne dit pas laquelle : il demande « Laquelle ? » ;
- aucune n'attend : il propose de chercher la panne d'abord.

Le bot comprend les phrases claires avec ses propres règles (`telegram-bot/comprendre.py`). Pour les
autres (« le site est très beau »), il demande à un petit modèle gratuit, `openai/gpt-oss-20b`,
séparé de celui des enquêtes et limité à 60 messages par jour. Ce modèle classe la phrase, il ne
peut rien exécuter. S'il est indisponible, un tri par mots-clés prend le relais. Réglages facultatifs
dans `.env` : `SHIELD_GROQ_MODEL_BOT` et `SHIELD_COMPRENDRE_PAR_JOUR`.

- Peuvent signaler : le chat du technicien et ceux de `TELEGRAM_CHATS_EMPLOYES` dans `.env`.
  Un employé peut signaler, jamais valider.
- Un seul signalement à la fois par chat, pour garder le quota gratuit.
- Le modèle comprend le wolof, mais pas parfaitement : le message d'origine est toujours affiché
  au technicien à côté de ce que l'agent a compris. Les réponses en wolof sont des phrases fixes.
- Après un redémarrage du bot, l'employé d'un signalement en cours n'est plus prévenu ; le
  technicien, si.

À savoir :

- Seul le chat de `TELEGRAM_CHAT_ID` peut valider ou refuser. Le bot est public, n'importe
  qui peut lui écrire, mais un clic venu d'un autre chat est refusé.
- Le nom de la personne qui clique est enregistré comme décideur, par exemple
  « Daniel (Telegram) ».
- Au démarrage, le bot n'envoie pas l'historique : seulement les corrections encore en attente.
- Sans jeton, ou avec un `TELEGRAM_CHAT_ID` qui n'est pas un nombre, le bot écrit pourquoi dans
  ses logs et s'arrête sans redémarrer en boucle. Le labo et la console marchent sans lui.
- Le bot a besoin d'Internet pour joindre Telegram. Sans connexion, il réessaie tout seul ;
  la console reste le moyen de valider hors ligne.

Pour lancer le bot hors Docker, contre une API déjà démarrée :

```bash
cd telegram-bot
pip install -r requirements.txt
TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python bot.py   # SHIELD_API_URL=http://localhost:8000 par défaut
```

## Les 4 pannes

Toutes les commandes passent par le conteneur injecteur, donc elles marchent pareil sous
Windows, macOS et Linux.

| Panne | Injecter | Remettre en état | Ce que l'agent doit conclure |
|---|---|---|---|
| Hôte injoignable | `docker compose exec injector inject container-down` | `docker compose exec injector restore container-down` | ping KO : conteneur arrêté |
| DNS défaillant | `docker compose exec injector inject dns-down` | `docker compose exec injector restore dns-down` | IP joignable, résolution KO |
| Port 80 filtré | `docker compose exec injector inject port-drop` | `docker compose exec injector restore port-drop` | ping OK, port 80 filtré |
| Latence et perte | `docker compose exec injector inject netem` | `docker compose exec injector restore netem` | ping lent avec pertes |

Variantes pour le jeu de test (cible, port, délai et perte) :

```bash
docker compose exec injector inject container-down target-dns
docker compose exec injector inject port-drop target-web 8080
docker compose exec injector inject netem target-web 500ms 10%
docker compose exec injector lab-status      # état actuel du labo
docker compose exec injector restore all     # tout remettre en état
```

Les cibles autorisées sont uniquement `target-web` et `target-dns`.

## Lancer un diagnostic

```bash
curl -X POST "http://localhost:8000/alertes?attendre=true" \
     -H "Content-Type: application/json" \
     -d '{"message": "Le site web.lab.local ne repond plus", "source": "utilisateur"}'
```

PowerShell :

```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/alertes?attendre=true" `
  -ContentType "application/json" `
  -Body '{"message": "Le site web.lab.local ne repond plus", "source": "utilisateur"}'
```

Sans `attendre=true`, la réponse arrive tout de suite avec `incident_id` et l'enquête se
poursuit en tâche de fond : c'est ce que la console utilise pour l'affichage en direct.

| Route | Rôle |
|---|---|
| `POST /alertes` | reçoit une alerte (`utilisateur` ou `api`) et lance l'enquête |
| `GET /incidents`, `GET /incidents/{id}` | incident, étapes de raisonnement, appels d'outils, corrections |
| `POST /corrections/{id}/valider` | validation humaine : exécute la correction puis lance un re-test |
| `POST /corrections/{id}/refuser` | refus humain, rien n'est exécuté |
| `GET /incidents/{id}/rapport` | rapport d'incident en Markdown |
| `GET /sante` | état de l'API et moteur utilisé |

Valider une correction :

```bash
JETON=$(docker compose exec -T ui printenv SHIELD_VALIDATION_TOKEN)
curl -X POST http://localhost:8000/corrections/1/valider \
     -H "X-Validation-Token: $JETON" \
     -H "Content-Type: application/json" -d '{"decide_par": "technicien"}'
```

## Test de bout en bout

```bash
bash scripts/e2e.sh        # Windows : dans Git Bash ou WSL
```

Pour chaque panne : remise à zéro, injection, alerte, diagnostic, validation, re-test.
Le script affiche la durée du diagnostic et le nombre d'appels d'outils de chaque cas.

## Moteur : Groq ou simulation

SHIELD n'utilise que des services gratuits et n'entraîne aucun modèle : un modèle ouvert,
hébergé par Groq, reçoit de bons outils réseau. Le PC n'a pas besoin de carte graphique.

- `SHIELD_LLM=auto` (défaut) : Groq si `GROQ_API_KEY` est remplie, sinon simulation.
- `SHIELD_LLM=groq` : modèle ouvert hébergé par Groq, offre gratuite. Modèle par défaut
  `openai/gpt-oss-120b`, réglable avec `SHIELD_GROQ_MODEL` (`openai/gpt-oss-20b` est plus
  léger). L'API de Groq est compatible OpenAI ; l'agent l'appelle sans bibliothèque en plus.
- **Repli automatique** : si ce modèle atteint sa limite, donne des réponses illisibles ou
  est indisponible, l'agent continue la même enquête avec `SHIELD_GROQ_MODEL_SECOURS`
  (défaut `qwen/qwen3.8-27b`, vide pour désactiver). La bascule est notée dans les étapes
  de l'incident et le rapport cite les deux modèles. Pas de repli si la clé est refusée ou
  sans Internet : un autre modèle de Groq n'y changerait rien.
- `SHIELD_LLM=simulation` : moteur déterministe hors ligne qui suit la même méthode de bas en
  haut avec les vrais outils. Il sert aux tests sans clé, à la démo de secours si Internet
  lâche, et de point de comparaison pour les mesures.
- `SHIELD_TIME_BUDGET_S` (60 s) et `SHIELD_MAX_TOOL_CALLS` (15) plafonnent l'enquête.
  `SHIELD_EFFORT` règle l'effort de raisonnement (`low`, `medium` ou `high`) : avec Docker, il
  est fixé à `medium` dans `docker-compose.yml`, et la valeur de `.env` est ignorée.

### Limites de l'offre gratuite de Groq

La documentation de Groq (page Rate Limits, consultée le 16/12/2026) indique pour
`openai/gpt-oss-120b` environ 10 requêtes par minute, 100 requêtes par jour et 8 000 jetons
par minute. Les limites exactes du compte sont sur https://console.groq.com/settings/limits.

- Un diagnostic fait un appel au modèle par étape, soit 4 à 7 requêtes : compter une
  quinzaine de diagnostics par jour.
- Pour rester sous la limite de jetons par minute, l'agent envoie à Groq les résultats
  d'outils sans la sortie brute des commandes (l'analyse suffit), tronqués à 1 500 caractères,
  et plafonne la réponse à 2 048 jetons.
- Les limites sont comptées par modèle : le modèle de secours a les siennes.
- Si Groq répond « trop de requêtes » (429), l'agent attend si c'est 5 s au plus, sinon il passe
  au modèle de secours. Sur ce dernier (ou sans secours), il attend jusqu'à 60 s
  puis réessaie. Au-delà, l'incident passe en échec avec un message clair : « limite gratuite
  de Groq atteinte… ». `.env.example` met `SHIELD_TIME_BUDGET_S=120` pour laisser le temps de ces attentes.
- Dès que le ping du site, le DNS et le port 80 sont bons, l'agent demande au modèle de conclure.
  S'il ne le fait pas (limite de Groq, temps dépassé), SHIELD conclut « aucune panne » d'après
  ces tests et le dit dans les preuves. Un test mauvais, lent ou manquant l'en empêche
  (`agent/shield/bilan.py`).
- Les attentes comptent dans la durée du diagnostic : pour les mesures, espacer les cas
  d'une minute environ, et noter le moteur utilisé (il apparaît dans chaque incident).

Après un changement de `.env` : `docker compose up -d agent-api`.

## Garde-fous

- Outils en liste blanche (`ping`, `traceroute`, `dig` ; `scan_ports` est écrit en Python),
  jamais de shell, `subprocess` sans `shell=True`, timeout et sortie tronquée.
- Arguments validés par Pydantic : cibles limitées à 172.20.0.0/24 et aux noms du labo,
  4 paquets au plus, 10 ports précis au plus, 100 lignes de logs au plus, serveur DNS fixe.
- `proposer_correction` enregistre une proposition et n'exécute rien. Une correction validée
  passe par un catalogue fermé de 4 actions côté injecteur, protégé par un jeton (`FIX_TOKEN`).
- Valider ou refuser demande un second jeton (`SHIELD_VALIDATION_TOKEN`), donné seulement à la
  console et au bot. Sans ces deux jetons, ou avec une valeur d'exemple, rien n'est exécuté.
  L'injecteur n'expose aucune route pour injecter une panne.
- Les sorties d'outils et les logs sont encadrés comme données non fiables dans le prompt.
- Chaque appel d'outil est journalisé dans SQLite (horodatage, arguments, sortie tronquée, durée).
- Aucune clé dans le dépôt : `.env` est ignoré par Git.

Le socket Docker monté dans l'injecteur donne le contrôle de Docker sur la machine hôte :
c'est acceptable pour un labo de démonstration, pas pour un réseau réel.

## Tests unitaires

```bash
docker compose exec agent-api pytest -q
docker compose exec ui pytest
docker compose run --rm telegram pytest
```

218 tests : validation des arguments, refus d'une correction sans test qui montre la panne, refus des cibles hors labo, analyse des sorties de
ping et dig, lecture des logs, boucle complète sur les 4 pannes avec le moteur simulé,
API (alerte, validation, double validation refusée, refus, rapport), et fournisseur Groq
sans réseau (choix du moteur, traduction des messages et des outils, attente sur 429,
repli sur le modèle de secours,
erreurs en français, boucle complète avec un faux Groq).
Côté console, 65 tests : rapport PDF et son vocabulaire simple, étapes du parcours, carte du labo, lecture du diagnostic, chronologie des outils, messages d'erreur de
l'API, et la page elle-même avec une fausse API (affichage, Valider, Envoyer l'alerte).
Côté bot Telegram, 198 tests sans réseau, avec une fausse API et un faux Telegram : message
d'incident, boutons, pas de doublon, valider, refuser, double clic, clic d'un autre chat
refusé, API injoignable, `/start`, démarrage sans jeton, jeton masqué dans les logs.

## Données et rapports

La base SQLite vit dans le volume `shield-data`. Pour la copier dans `data/` :

```bash
docker compose cp agent-api:/app/data/shield.db ./data/shield.db
curl http://localhost:8000/incidents/1/rapport > data/rapport-1.md
```

## Avant la démonstration

- Faire un `docker compose --profile jury build` avec Internet la veille : les images restent en cache.
- Lancer `bash scripts/e2e.sh` sur la machine de démo, en particulier sous Windows.
- Garder `SHIELD_LLM=simulation` prêt en secours si la connexion tombe ou si la limite
  gratuite de Groq est atteinte.
