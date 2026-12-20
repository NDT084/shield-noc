"""Rapport d'incident en Markdown (la version PDF est faite par la console : ui/rapport_pdf.py)."""
from __future__ import annotations

import json


def rapport_markdown(inc: dict) -> str:
    l = [
        f"# Rapport d'incident SHIELD n° {inc['id']}",
        "",
        f"- **Reçu le :** {inc['cree_le']} (source : {inc['source']})",
        f"- **Statut :** {inc['statut']}",
        f"- **Durée du diagnostic :** {inc.get('duree_s') or '?'} s, "
        f"{inc.get('nb_appels') or 0} appel(s) d'outils",
        f"- **Moteur :** {inc.get('mode_llm') or '?'} ({inc.get('modele') or '?'}), "
        f"tokens {inc.get('tokens_entree') or 0} en entrée / {inc.get('tokens_sortie') or 0} en sortie",
        "",
        "## Alerte",
        "",
        "```text",
        inc["alerte"],
        "```",
        "",
        "## Enquête",
        "",
        "| Heure (UTC) | Outil | Arguments | Résultat |",
        "|---|---|---|---|",
    ]
    for a in inc.get("appels_outils", []):
        try:
            res = json.loads(a["sortie"])
        except json.JSONDecodeError:
            res = {}
        resume = res.get("verdict") or res.get("erreur") or res.get("statut") or ""
        if "ports" in res:
            resume = ", ".join(f"{p['port']} {p['etat']}" for p in res["ports"])
        if a["outil"] == "lire_logs":
            resume = f"{len(res.get('lignes', []))} ligne(s)"
        l.append(f"| {a['horodatage'][11:19]} | {a['outil']} | `{a['arguments']}` | {resume} |")
    l += ["", "## Diagnostic", "", inc.get("diagnostic") or "_Pas de conclusion._", ""]
    l += ["## Corrections", ""]
    if not inc.get("corrections"):
        l.append("_Aucune correction proposée._")
    for c in inc.get("corrections", []):
        port = f" port {c['port']}" if c.get("port") else ""
        l += [
            f"- **{c['action']}** sur {c['cible']}{port} : statut **{c['statut']}**",
            f"  - Cause : {c.get('cause') or ''}",
            f"  - Justification : {c.get('justification') or ''}",
        ]
        if c.get("decide_par"):
            l.append(f"  - Décision : {c['decide_par']} le {c['decide_le']}"
                     + (f" (motif : {c['motif']})" if c.get("motif") else ""))
        if c.get("resultat_retest"):
            l.append(f"  - Re-test : `{c['resultat_retest'][:300]}`")
    if inc.get("pannes_restantes"):
        l += ["", f"**Il reste une panne :** {', '.join(inc['pannes_restantes'])}. "
                  "Renvoyer une alerte."]
    l.append("")
    return "\n".join(l)
