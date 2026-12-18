#!/usr/bin/env bash
# Fonctions partagées par inject / restore / lab-status
set -euo pipefail

CIBLES_AUTORISEES=("target-web" "target-dns")
LOG_FILE=/var/log/injector.log

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG_FILE"; }

verifier_cible() {
  local c="$1"
  for ok in "${CIBLES_AUTORISEES[@]}"; do [[ "$c" == "$ok" ]] && return 0; done
  echo "Cible refusée : $c (autorisées : ${CIBLES_AUTORISEES[*]})" >&2
  exit 2
}

verifier_entier() {
  [[ "$1" =~ ^[0-9]+$ ]] || { echo "Valeur numérique attendue : $1" >&2; exit 2; }
}

verifier_duree() {
  [[ "$1" =~ ^[0-9]+ms$ ]] || { echo "Délai attendu au format 300ms : $1" >&2; exit 2; }
}

verifier_pourcent() {
  [[ "$1" =~ ^[0-9]{1,2}%$ ]] || { echo "Perte attendue au format 20% : $1" >&2; exit 2; }
}

en_cours() { [[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" == "true" ]]; }

# iptables-nft d'abord, iptables-legacy en repli (selon le noyau de l'hôte)
ipt() {
  local cible="$1"; shift
  docker exec "$cible" iptables "$@" 2>/dev/null || docker exec "$cible" iptables-legacy "$@"
}
