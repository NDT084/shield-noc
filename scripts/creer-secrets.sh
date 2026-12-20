#!/usr/bin/env bash
# Crée dans .env les deux jetons secrets de SHIELD, au hasard et sans les afficher.
# Un jeton déjà personnalisé n'est jamais remplacé.
# Usage : bash scripts/creer-secrets.sh   puis   docker compose up -d
set -euo pipefail
cd "$(dirname "$0")/.."
ENV=${ENV_FILE:-.env}
[[ -f "$ENV" ]] || cp .env.example "$ENV"
[[ -z "$(tail -c1 "$ENV")" ]] || echo >> "$ENV"   # dernière ligne sans retour à la ligne
for nom in FIX_TOKEN SHIELD_VALIDATION_TOKEN; do
  actuel=$(sed -n "s/^$nom=//p" "$ENV" | tail -1 | tr -d '\r')
  case "$actuel" in
    ""|change-moi|shield-lab-token)
      jeton=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
      sed -i "/^$nom=/d" "$ENV"
      echo "$nom=$jeton" >> "$ENV"
      echo "$nom : créé" ;;
    *) echo "$nom : déjà personnalisé, gardé" ;;
  esac
done
