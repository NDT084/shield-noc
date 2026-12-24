#!/bin/sh
# Attend que l'adresse publique fonctionne, puis crée la page du QR code.
# Lancé par scripts/jury-ouvrir.cmd : docker exec shield-vitrine page-qr
hote=""
for _ in $(seq 30); do
  hote=$(wget -qO- -T 3 http://tunnel:2000/quicktunnel 2>/dev/null | sed -n 's/.*"hostname":"\([^"]*\)".*/\1/p')
  [ -n "$hote" ] && break
  sleep 1
done
if [ -z "$hote" ]; then
  echo "ECHEC : pas d'adresse publique. Vérifiez Internet, puis recommencez."
  exit 1
fi

if ! grep -qs "$hote" /tmp/qr/index.html; then
  # Un nom neuf met jusqu'à une minute à être connu. On interroge Google en HTTPS, après
  # une pause : demander trop tôt ferait retenir au PC que l'adresse n'existe pas.
  echo "Adresse créée. Attente de sa mise en service (une minute au plus)..."
  sleep 12
  pret=""
  for _ in $(seq 25); do
    wget -qO- -T 5 "https://dns.google/resolve?name=$hote&type=A" 2>/dev/null | grep -q '"Answer"' && { pret=1; break; }
    sleep 3
  done
  if [ -z "$pret" ]; then
    echo "ECHEC : l'adresse n'est pas encore en service. Recommencez dans une minute."
    exit 1
  fi
fi

mkdir -p /tmp/qr
{
  cat <<HTML
<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>QR code du jury</title>
<style>
body { margin: 0; min-height: 100vh; display: grid; place-content: center; justify-items: center; background: #fff; color: #18181b; font: 22px/1.4 "Segoe UI", system-ui, sans-serif; text-align: center; }
h1 { font-size: 40px; margin: 0; }
svg { width: min(68vh, 90vw); height: auto; }
p { margin: 0; }
</style>
</head>
<body>
<h1>Ouvrez le site sur votre téléphone</h1>
HTML
  qrencode -t SVG -l M -m 4 -o - "https://$hote" | sed -n '/<svg/,$p'
  echo "<p>$hote</p></body></html>"
} > /tmp/qr/index.html
echo "PRET : https://$hote"
