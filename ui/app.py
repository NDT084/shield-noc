"""SHIELD Console : vue SOC (façon SIEM) des incidents et validation humaine des corrections.

Lancement : streamlit run app.py   (SHIELD_API_URL=http://localhost:8000 par défaut)

Disposition :
    bandeau      état de l'agent et du moteur
    indicateurs  5 compteurs
    gauche       file d'incidents (la plus récente en haut)
    droite       détail de l'incident : alerte, cause, correction, puis onglets
                 Raisonnement et Rapport
"""
from __future__ import annotations

import streamlit as st

import shield_ui as ui

st.set_page_config(page_title="SHIELD Console", page_icon=":material/shield:", layout="wide")

st.markdown("""
<style>
.block-container { padding-top: 1.6rem; padding-bottom: 1rem; }
h3 { margin-bottom: .2rem; }
/* File d'incidents : lignes alignées à gauche, police à chasse fixe comme un journal */
.st-key-file button { justify-content: flex-start; text-align: left; padding: .35rem .7rem; min-height: 0; }
.st-key-file button > div, .st-key-file button [data-testid="stMarkdownContainer"] { justify-content: flex-start; width: 100%; text-align: left; }
.st-key-file button p { font-family: ui-monospace, Consolas, monospace; font-size: .86rem; }
.st-key-bandeau { margin-bottom: .4rem; }
</style>
""", unsafe_allow_html=True)

api = ui.Api()
etat = st.session_state
etat.setdefault("selection", None)      # None : on suit l'incident le plus récent
etat.setdefault("signature", None)      # état de l'incident affiché lors du dernier rendu complet
etat.setdefault("dernier_id", None)
etat.setdefault("message", None)        # (type, texte) affiché une fois après une action


def afficher_message() -> None:
    if etat.message:
        genre, texte = etat.message
        getattr(st, genre)(texte)
        etat.message = None


def signature(inc: dict | None) -> tuple:
    """Ce qui, en changeant, impose de redessiner toute la page (boutons de décision, rapport)."""
    if not inc:
        return ()
    return (inc["id"], inc.get("statut"),
            tuple((c["id"], c.get("statut")) for c in inc.get("corrections") or []))


# --------------------------------------------------------------------------
# Barre latérale : réglages et envoi manuel d'une alerte (repliés par défaut)
# --------------------------------------------------------------------------
with st.sidebar:
    st.markdown("### :material/shield: SHIELD")
    auto = st.toggle("Rafraîchissement automatique", value=True)
    valideur = st.text_input("Validateur", value="technicien", max_chars=80).strip() \
        or "technicien"
    with st.expander("Déclencher une alerte", icon=":material/campaign:"):
        modele = st.selectbox("Message type", [*ui.ALERTES_DEMO, "Message libre"])
        texte = st.text_area("Message", value=ui.ALERTES_DEMO.get(modele, ""), key=f"msg-{modele}",
                             help="Le symptôme seulement : l'agent cherche la cause seul.")
        if st.button("Envoyer l'alerte", type="primary", icon=":material/send:", width="stretch"):
            message = (texte or "").strip()
            if len(message) < 3:
                st.warning("Le message doit faire au moins 3 caractères.")
            else:
                try:
                    etat.selection = api.alerte(message, "utilisateur")
                    etat.message = ("toast", f"Alerte envoyée : incident n° {etat.selection}")
                    st.rerun()
                except ui.ApiErreur as exc:
                    st.error(str(exc))

if etat.message and etat.message[0] == "toast":
    st.toast(etat.message[1], icon=":material/send:")
    etat.message = None

rythme = 2 if auto else None


# --------------------------------------------------------------------------
# Bandeau : titre et état de l'agent
# --------------------------------------------------------------------------
with st.container(key="bandeau"):
    b1, b2 = st.columns([3, 2], vertical_alignment="center")
    b1.markdown("## :material/shield: SHIELD")
    try:
        s = api.sante()
        moteur = {"anthropic": "Claude", "groq": "Groq"}.get(s.get("mode_llm"))
        moteur = f"{moteur} · {s.get('modele', '?')}" if moteur else "simulation hors ligne"
        b2.success(f"Agent en ligne · {moteur.split(' · ')[0]}", icon=":material/check_circle:")
    except ui.ApiErreur as exc:
        b2.error(f"{exc} Lancez le labo avec `docker compose up -d`.", icon=":material/error:")


# --------------------------------------------------------------------------
# Indicateurs
# --------------------------------------------------------------------------
@st.fragment(run_every=rythme)
def indicateurs() -> None:
    try:
        incidents = api.incidents(200)
    except ui.ApiErreur:
        return
    s = ui.statistiques(incidents)
    duree = f"{s['duree_moyenne']} s".replace(".", ",") if s["duree_moyenne"] is not None else "–"
    c = st.columns(4)
    c[0].metric("Incidents", s["total"], border=True)
    c[1].metric("À valider", s["a_valider"], border=True)
    c[2].metric("Résolus", s["resolus"], border=True)
    c[3].metric("Diagnostic moyen", duree, border=True)


# --------------------------------------------------------------------------
# File d'incidents
# --------------------------------------------------------------------------
def ligne(inc: dict) -> str:
    libelle, couleur = ui.libelle_incident(inc["statut"])
    return f":{couleur}[●] **#{inc['id']}** · {ui.heure(inc['cree_le'])[:5]} · :{couleur}[{libelle}]"


@st.fragment(run_every=rythme)
def liste_incidents() -> None:
    t1, t2 = st.columns([3, 2], vertical_alignment="center")
    t1.markdown("#### Incidents")
    try:
        incidents = api.incidents(30)
    except ui.ApiErreur as exc:
        st.warning(str(exc))
        return
    if not incidents:
        st.info("Aucun incident pour l'instant.")
        return
    plus_recent = incidents[0]["id"]
    if etat.selection is None and etat.dernier_id not in (None, plus_recent):
        etat.dernier_id = plus_recent
        st.rerun()  # nouvel incident : on le suit
    etat.dernier_id = plus_recent
    affiche = etat.selection or plus_recent
    if etat.selection is not None and t2.button("Direct", icon=":material/fiber_new:",
                                               width="stretch"):
        etat.selection = None
        st.rerun()
    with st.container(height=600, border=True, key="file"):
        for inc in incidents:
            if st.button(ligne(inc), key=f"inc-{inc['id']}", width="stretch",
                         type="primary" if inc["id"] == affiche else "tertiary"):
                etat.selection = inc["id"]
                st.rerun()


# --------------------------------------------------------------------------
# Détail d'un incident
# --------------------------------------------------------------------------
def charger(incident_id: int) -> dict | None:
    try:
        return api.incident(incident_id)
    except ui.ApiErreur as exc:
        st.warning(str(exc))
        return None


@st.fragment(run_every=rythme)
def synthese(incident_id: int) -> None:
    inc = charger(incident_id)
    if inc is None:
        return
    if signature(inc) != etat.signature:
        st.rerun()  # le statut a changé : on redessine la décision et le rapport

    libelle, couleur = ui.libelle_incident(inc["statut"])
    duree = f"{ui._nombre(inc['duree_s'])} s" if inc.get("duree_s") is not None else "…"

    h1, h2 = st.columns([4, 1], vertical_alignment="center")
    h1.markdown(f"### Incident n° {inc['id']}")
    h2.badge(libelle, color=couleur)
    st.caption(f"{ui.heure(inc['cree_le'])[:5]} UTC · diagnostic en {duree}")
    st.markdown(f":material/notifications_active: « {inc['alerte']} »")

    if inc["statut"] == "en_cours":
        st.info("Enquête en cours…",
                icon=":material/hourglass_top:")
    diag = ui.analyser_diagnostic(inc.get("diagnostic"))
    if diag.get("cause"):
        with st.container(border=True):
            st.caption(":material/search: CAUSE")
            st.markdown(f"#### {diag['cause']}")
            if diag.get("preuves") or diag.get("eliminees"):
                with st.expander("Preuves"):
                    if diag.get("preuves"):
                        st.markdown(diag["preuves"])
                    if diag.get("eliminees"):
                        st.caption(f"Hypothèses écartées : {diag['eliminees']}")


ICONES = {
    "raisonnement": ":material/psychology:",
    "appel_outil": ":material/build:",
    "conclusion": ":material/flag:",
    "validation": ":material/how_to_reg:",
    "retest": ":material/fact_check:",
    "erreur": ":material/error:",
}


@st.fragment(run_every=rythme)
def raisonnement(incident_id: int) -> None:
    inc = charger(incident_id)
    if inc is None:
        return
    elements = ui.chronologie(inc)
    if not elements:
        st.caption("Pas encore d'étape.")
    for el in elements:
        icone = ICONES.get(el["type"], ":material/chevron_right:")
        if el["type"] == "erreur":
            st.error(f"{el['heure']} : {el['texte']}", icon=":material/error:")
        elif el["type"] == "appel_outil":
            appel = el.get("appel")
            resume = ui.resume_appel(appel) if appel else "pas de résultat journalisé"
            st.markdown(f"{icone} **{el['outil']}** → {resume}", help=el['arguments'] or None)
            if appel:
                with st.expander("Sortie brute"):
                    sortie = ui.lire_json(appel.get("sortie"))
                    if sortie:
                        st.json(sortie, expanded=1)
                    else:
                        st.code(appel.get("sortie") or "", language=None)
        elif el["type"] == "conclusion":
            st.markdown(f"{icone} **Conclusion**")
        else:
            st.caption(f"{icone} {ui.apercu(el['texte'], 140)}", help=el['texte'] or None)


def decision(inc: dict) -> None:
    corrections = inc.get("corrections") or []
    if not corrections:
        if inc["statut"] not in ui.STATUTS_ACTIFS:
            st.caption("Aucune correction proposée.")
        return
    for c in corrections:
        libelle, couleur = ui.libelle_correction(c["statut"])
        with st.container(border=True):
            h1, h2 = st.columns([3, 2], vertical_alignment="center")
            h1.caption(":material/build_circle: CORRECTION PROPOSÉE")
            h2.badge(libelle, color=couleur)
            port = f", port {c['port']}" if c.get("port") else ""
            st.markdown(f"#### {ui.libelle_action(c['action'])}")
            st.caption(f"Cible : {c['cible']}{port}", help=c.get("justification") or None)

            if c["statut"] == "en_attente":
                b1, b2 = st.columns(2)
                if b1.button("Valider et exécuter", key=f"ok-{c['id']}", type="primary",
                             icon=":material/check:", width="stretch"):
                    with st.spinner("Correction en cours, puis re-test de vérification…"):
                        try:
                            r = api.valider(c["id"], valideur)
                            etat.message = ("success", "Correction appliquée : le re-test confirme "
                                            "que la panne est résolue.") if r["statut"] == "resolue" \
                                else ("error", "Correction exécutée, mais le re-test voit encore "
                                      "la panne.")
                        except ui.ApiErreur as exc:
                            etat.message = ("error", str(exc))
                    st.rerun()
                with b2.popover("Refuser", icon=":material/close:", width="stretch"):
                    motif = st.text_input("Motif du refus", key=f"motif-{c['id']}")
                    if st.button("Confirmer le refus", key=f"non-{c['id']}"):
                        try:
                            api.refuser(c["id"], valideur, motif.strip())
                            etat.message = ("info", "Correction refusée : rien n'a été exécuté.")
                        except ui.ApiErreur as exc:
                            etat.message = ("error", str(exc))
                        st.rerun()
            elif c.get("decide_par"):
                quand = ui.heure(c.get("decide_le"))
                verbe = "Refusée" if c["statut"] == "refusee" else "Validée"
                st.caption(f"{verbe} par {c['decide_par']} à {quand[:5]}", help=c.get("motif") or None)
                if c.get("resultat_retest"):
                    with st.expander("Résultat du re-test"):
                        preuve = ui.lire_json(c["resultat_retest"])
                        if preuve:
                            st.json(preuve, expanded=1)
                        else:
                            st.code(c["resultat_retest"], language=None)


def rapport(incident_id: int) -> None:
    try:
        texte = api.rapport(incident_id)
    except ui.ApiErreur as exc:
        st.caption(str(exc))
        return
    st.download_button("Télécharger le rapport (Markdown)", texte,
                       file_name=f"rapport-incident-{incident_id}.md",
                       mime="text/markdown", icon=":material/download:")
    st.markdown(texte)


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------
indicateurs()
gauche, droite = st.columns([1.35, 2.6], gap="large")
with gauche:
    liste_incidents()

with droite:
    afficher_message()
    cible = etat.selection
    if cible is None:
        try:
            recents = api.incidents(1)
            cible = recents[0]["id"] if recents else None
        except ui.ApiErreur:
            cible = None
    if cible is None:
        st.markdown("### Aucun incident sélectionné")
        st.caption("Envoyez une alerte, ou injectez une panne puis envoyez l'alerte qui va avec.")
    else:
        inc = charger(cible)
        etat.signature = signature(inc)
        if inc is not None:
            synthese(cible)
            decision(inc)
            onglet_raisonnement, onglet_rapport = st.tabs(
                [":material/psychology: Raisonnement", ":material/description: Rapport"])
            with onglet_raisonnement:
                raisonnement(cible)
            with onglet_rapport:
                rapport(cible)
