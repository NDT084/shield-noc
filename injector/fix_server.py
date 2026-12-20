"""Serveur de remise en état du labo SHIELD.

Expose uniquement POST /fix pour les actions du catalogue, protégé par un jeton
partagé (FIX_TOKEN). Il n'existe aucune route d'injection de panne : seul un
humain injecte, avec `docker compose exec injector inject ...`.
L'agent appelle cette route uniquement après validation humaine d'une correction.
"""
import hmac
import json
import os
import re
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("FIX_TOKEN", "").strip()
if TOKEN in ("change-moi", "shield-lab-token"):  # valeurs publiques, écrites dans le dépôt
    TOKEN = ""
CIBLES = {"target-web", "target-dns"}


def commande(action: str, cible: str, port) -> list[str]:
    if cible not in CIBLES:
        raise ValueError(f"cible refusée : {cible}")
    if action == "redemarrer_conteneur":
        return ["restore", "container-down", cible]
    if action == "redemarrer_dnsmasq":
        if cible != "target-dns":
            raise ValueError("dnsmasq ne tourne que sur target-dns")
        return ["restore", "dns-down"]
    if action == "supprimer_regle_filtrage":
        if not (isinstance(port, int) and 1 <= port <= 65535):
            raise ValueError("port invalide")
        return ["restore", "port-drop", cible, str(port)]
    if action == "supprimer_netem":
        return ["restore", "netem", cible]
    raise ValueError(f"action inconnue : {action}")


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            return self._send(200, {"ok": True})
        self._send(404, {"erreur": "introuvable"})

    def do_POST(self):  # noqa: N802
        if self.path != "/fix":
            return self._send(404, {"erreur": "introuvable"})
        recu = self.headers.get("X-Fix-Token") or ""
        if not TOKEN or not hmac.compare_digest(recu.encode(), TOKEN.encode()):
            return self._send(403, {"erreur": "jeton invalide"})
        try:
            longueur = min(int(self.headers.get("Content-Length", "0")), 4096)
            data = json.loads(self.rfile.read(longueur) or b"{}")
            cmd = commande(str(data.get("action")), str(data.get("cible")), data.get("port"))
        except (ValueError, json.JSONDecodeError) as exc:
            return self._send(400, {"erreur": str(exc)})
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            return self._send(504, {"erreur": "délai dépassé"})
        sortie = re.sub(r"[^\x20-\x7e\nÀ-ſ]", "", (res.stdout + res.stderr))[-2000:]
        self._send(200 if res.returncode == 0 else 500,
                   {"ok": res.returncode == 0, "commande": " ".join(cmd), "sortie": sortie})

    def log_message(self, fmt, *args):
        print("fix_server:", fmt % args, flush=True)


if __name__ == "__main__":
    if not TOKEN:
        print("fix_server : FIX_TOKEN manque, toute correction sera refusée "
              "(lancer scripts/creer-secrets.sh)", flush=True)
    print("fix_server : écoute sur :8081", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()
