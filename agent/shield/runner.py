"""Exécution sûre des commandes réseau : liste blanche, pas de shell, timeout, troncature."""
import shutil
import subprocess
from dataclasses import dataclass

# Seuls ces binaires peuvent être lancés par les outils de l'agent
BINAIRES_AUTORISES = {"ping", "traceroute", "dig"}


@dataclass
class Resultat:
    code: int | None
    sortie: str
    timeout: bool = False


def tronquer(texte: str, limite: int) -> str:
    if len(texte) <= limite:
        return texte
    return texte[:limite] + f"\n[... sortie tronquée, {len(texte) - limite} caractères omis]"


def executer(cmd: list[str], timeout_s: float, limite: int = 2000) -> Resultat:
    if not cmd or cmd[0] not in BINAIRES_AUTORISES:
        raise PermissionError(f"commande hors liste blanche : {cmd[:1]}")
    if any(not isinstance(a, str) for a in cmd):
        raise TypeError("arguments invalides")
    chemin = shutil.which(cmd[0])
    if chemin is None:
        raise FileNotFoundError(f"{cmd[0]} n'est pas installé dans le conteneur de l'agent")
    try:
        p = subprocess.run(
            [chemin, *cmd[1:]],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
            env={"LANG": "C", "PATH": "/usr/bin:/bin"},
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"")
        out = out.decode(errors="replace") if isinstance(out, bytes) else out
        return Resultat(code=None, sortie=tronquer(out, limite), timeout=True)
    return Resultat(code=p.returncode, sortie=tronquer(p.stdout + p.stderr, limite))
