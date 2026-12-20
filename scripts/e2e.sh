#!/usr/bin/env bash
# Test de bout en bout du labo : pour chaque panne, injection, alerte, diagnostic,
# validation humaine simulée, re-test, puis vérification que le labo est revenu à l'état sain.
# Usage : bash scripts/e2e.sh   (labo démarré avec docker compose up -d --build)
# Sous Windows : à lancer dans Git Bash ou WSL.
set -uo pipefail
API=${API:-http://localhost:8000}
OK=0; KO=0

# Lecture JSON avec le Python du conteneur agent (pas besoin de Python sur la machine hôte)
json() { docker compose exec -T agent-api python -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

attendre_api() {
  for _ in $(seq 1 30); do curl -sf "$API/sante" >/dev/null && return 0; sleep 1; done
  echo "API injoignable sur $API"; exit 1
}

scenario() {
  local nom="$1" injection="$2" action_attendue="$3" alerte="$4"
  echo "=== $nom ==="
  docker compose exec -T injector restore all >/dev/null
  docker compose exec -T injector inject $injection
  sleep 1
  local inc
  inc=$(printf "{\"message\": \"%s\", \"source\": \"api\"}" "$alerte" | curl -s -X POST "$API/alertes?attendre=true" -H "Content-Type: application/json" --data-binary @-)
  local action cid duree appels
  action=$(echo "$inc" | json "d['corrections'][0]['action'] if d.get('corrections') else 'aucune'")
  cid=$(echo "$inc" | json "d['corrections'][0]['id'] if d.get('corrections') else ''")
  duree=$(echo "$inc" | json "d.get('duree_s')")
  appels=$(echo "$inc" | json "d.get('nb_appels')")
  echo "diagnostic en ${duree}s, ${appels} appel(s) d'outils, correction proposée : $action"
  if [[ "$action" != "$action_attendue" ]]; then
    echo "KO : attendu $action_attendue"; KO=$((KO+1)); return
  fi
  local res
  res=$(curl -s -X POST "$API/corrections/$cid/valider" -H 'Content-Type: application/json' \
        -H "X-Validation-Token: $JETON" \
        -d '{"decide_par": "e2e"}' | json "d['statut']")
  echo "après validation et re-test : $res"
  if [[ "$res" == "resolue" ]]; then OK=$((OK+1)); else KO=$((KO+1)); fi
}

attendre_api
JETON=$(docker compose exec -T ui printenv SHIELD_VALIDATION_TOKEN | tr -d '\r')
scenario "Hôte injoignable" "container-down target-web" redemarrer_conteneur "Le site web.lab.local ne répond plus"
scenario "DNS défaillant"   "dns-down"                  redemarrer_dnsmasq   "Les utilisateurs n'arrivent plus à ouvrir web.lab.local"
scenario "Port 80 filtré"   "port-drop target-web 80"   supprimer_regle_filtrage "Le site web.lab.local ne charge plus"
scenario "Latence et perte" "netem target-web 300ms 20%" supprimer_netem      "Le site web.lab.local est très lent"
docker compose exec -T injector restore all >/dev/null
echo
docker compose exec -T injector lab-status
echo "Résultat : $OK réussite(s), $KO échec(s) sur 4"
[[ $KO -eq 0 ]]
