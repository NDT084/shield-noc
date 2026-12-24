"""SHIELD Console : suivre un incident et valider la correction, en 4 étapes.

Lancement : streamlit run app.py   (SHIELD_API_URL=http://localhost:8000 par défaut)

Disposition, sur toute la largeur de l'écran :
    bandeau      titre et état de l'agent
    parcours     Signaler, Enquêter, Décider, Vérifier : où on en est et quoi faire
    gauche       signaler un problème, puis la liste des incidents
    centre       l'incident affiché : carte du labo
    droite       cause, décision et chiffres clés
    dessous      onglets Raisonnement et Rapport
Chaque section porte une phrase qui dit à quoi elle sert.
"""
from __future__ import annotations

import os

import streamlit as st

import shield_ui as ui
from rapport_pdf import rapport_pdf

DOSSIER = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(DOSSIER, "logo.svg")  # les six initiales de SHIELD dans un bouclier


def lire(chemin: str) -> str:
    with open(chemin, encoding="utf-8") as f:
        return f.read().strip()


st.set_page_config(page_title="SHIELD Console", page_icon=LOGO, layout="wide",
                   initial_sidebar_state="collapsed")
st.markdown(f"<style>{lire(os.path.join(DOSSIER, 'style.css'))}</style>", unsafe_allow_html=True)

api = ui.Api()
etat = st.session_state
etat.setdefault("selection", None)      # None : on suit l'incident le plus récent
etat.setdefault("signature", None)      # état de l'incident affiché lors du dernier rendu complet
etat.setdefault("dernier_id", None)
etat.setdefault("message", None)        # (type, texte) affiché une fois après une action


def titre(icone: str, nom: str, role: str) -> None:
    """Titre de section, suivi d'une phrase qui dit à quoi elle sert."""
    st.markdown(f"#### :material/{icone}: {nom}")
    st.caption(role)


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
# Réglages (barre latérale, repliée par défaut)
# --------------------------------------------------------------------------
with st.sidebar:
    titre("tune", "Réglages", "Facultatif : tout marche sans y toucher.")
    auto = st.toggle("Rafraîchissement automatique", value=True,
                     help="La page se met à jour seule toutes les 2 secondes.")
    valideur = st.text_input("Votre nom", value="technicien", max_chars=80,
                             help="Enregistré avec chaque décision, dans le rapport.").strip() \
        or "technicien"

if etat.message and etat.message[0] == "toast":
    st.toast(etat.message[1], icon=":material/send:")
    etat.message = None

rythme = 2 if auto else None


# --------------------------------------------------------------------------
# Bandeau : titre et état de l'agent
# --------------------------------------------------------------------------
with st.container(key="bandeau"):
    b1, b2 = st.columns([3, 1.3], vertical_alignment="center")
    b1.markdown(f'<div class="marque">{lire(LOGO)}<div><h1>SHIELD</h1>'
                "<p>Un agent IA cherche la panne réseau. Vous décidez de la réparation.</p>"
                "</div></div>", unsafe_allow_html=True)
    try:
        s = api.sante()
        moteur = "Groq" if s.get("mode_llm") == "groq" else "simulation hors ligne"
        b2.success(f"Agent en ligne · {moteur}", icon=":material/check_circle:")
    except ui.ApiErreur as exc:
        b2.error(f"{exc} Lancez le labo avec `docker compose up -d`.", icon=":material/error:")


# --------------------------------------------------------------------------
# Signaler un problème
# --------------------------------------------------------------------------
def signaler() -> None:
    titre("campaign", "Signaler un problème",
          "Décrivez ce que vous voyez. L'agent trouve la cause seul.")
    choix = st.pills("Symptôme", [*ui.ALERTES_DEMO, "Autre"], default=next(iter(ui.ALERTES_DEMO)),
                     label_visibility="collapsed")
    texte = st.text_area("Votre message", value=ui.ALERTES_DEMO.get(choix or "", ""), key=f"msg-{choix}",
                         placeholder="Exemple : la page du site reste blanche", height=80)
    if st.button("Envoyer l'alerte", type="primary", icon=":material/send:", width="stretch"):
        message = (texte or "").strip()
        if len(message) < 3:
            st.warning("Écrivez au moins 3 caractères.")
            return
        try:
            # On suit le plus récent, sans se fixer dessus : une alerte venue ensuite
            # de Telegram s'affichera donc aussi en direct
            etat.dernier_id, etat.selection = api.alerte(message, "utilisateur"), None
            etat.message = ("toast", f"Alerte envoyée : incident n° {etat.dernier_id}")
            st.rerun()
        except ui.ApiErreur as exc:
            st.error(str(exc))


# --------------------------------------------------------------------------
# Chiffres clés
# --------------------------------------------------------------------------
@st.fragment(run_every=rythme)
def chiffres() -> None:
    try:
        incidents = api.incidents(200)
    except ui.ApiErreur:
        return
    st.markdown(ui.html_chiffres(incidents), unsafe_allow_html=True)


# --------------------------------------------------------------------------
# Liste des incidents
# --------------------------------------------------------------------------
def ligne(inc: dict) -> str:
    libelle, couleur = ui.libelle_incident(inc["statut"])
    return f":{couleur}[●] **#{inc['id']}** · {ui.heure(inc['cree_le'])[:5]} · {libelle}"


@st.fragment(run_every=rythme)
def liste_incidents() -> None:
    titre("list_alt", "Incidents", "Cliquez sur une ligne pour revoir une enquête.")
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
    if etat.selection not in (None, plus_recent) and st.button(
            "Revenir au plus récent", icon=":material/vertical_align_top:", width="stretch"):
        etat.selection = None
        st.rerun()
    with st.container(height=330, border=False, key="file"):
        for inc in incidents:
            if st.button(ligne(inc), key=f"inc-{inc['id']}", width="stretch",
                         type="secondary" if inc["id"] == affiche else "tertiary"):
                etat.selection = None if inc["id"] == plus_recent else inc["id"]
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
def entete(incident_id: int) -> None:
    inc = charger(incident_id)
    if inc is None:
        return
    if signature(inc) != etat.signature:
        st.rerun()  # le statut a changé : on redessine la décision et le rapport

    libelle, couleur = ui.libelle_incident(inc["statut"])
    duree = f"{ui._nombre(inc['duree_s'])} s" if inc.get("duree_s") is not None else "…"

    with st.container(horizontal=True, vertical_alignment="center",
                      horizontal_alignment="distribute"):
        st.markdown(f"### Incident n° {inc['id']}", width="content")
        st.badge(libelle, color=couleur)
    st.caption(f"« {inc['alerte']} » · {ui.heure(inc['cree_le'])[:5]} UTC · diagnostic en {duree}")


@st.fragment(run_every=rythme)
def carte(incident_id: int) -> None:
    inc = charger(incident_id)
    if inc is None:
        return
    with st.container(border=True, key="carte"):
        titre("hub", "Carte du labo", "Ce que les tests ont prouvé sur chaque machine.")
        st.markdown(ui.svg_carte(inc), unsafe_allow_html=True)


@st.fragment(run_every=rythme)
def cause(incident_id: int) -> None:
    inc = charger(incident_id)
    if inc is None:
        return
    diag = ui.analyser_diagnostic(inc.get("diagnostic"))
    with st.container(border=True, key="cause"):
        titre("search", "Cause", "La conclusion de l'agent, avec ses preuves.")
        if diag.get("cause"):
            st.markdown(f"##### {diag['cause']}")
            if diag.get("preuves") or diag.get("eliminees"):
                with st.expander("Voir les preuves"):
                    if diag.get("preuves"):
                        st.markdown(diag["preuves"])
                    if diag.get("eliminees"):
                        st.caption(f"Hypothèses écartées : {diag['eliminees']}")
        elif inc["statut"] == "en_cours":
            st.markdown("##### L'agent cherche encore…")
            st.caption("Suivez ses tests en direct dans l'onglet Raisonnement.")
        else:
            st.markdown("##### Aucune conclusion")
            st.caption("Le motif est dans l'onglet Raisonnement.")


ICONES = {
    "raisonnement": ":material/psychology:",
    "appel_outil": ":material/build:",
    "conclusion": ":material/flag:",
    "validation": ":material/how_to_reg:",
    "retest": ":material/fact_check:",
    "verification": ":material/checklist:",
    "erreur": ":material/error:",
    "repli": ":material/swap_horiz:",
}


@st.fragment(run_every=rythme)
def raisonnement(incident_id: int) -> None:
    inc = charger(incident_id)
    if inc is None:
        return
    st.caption("Chaque test fait par l'agent, dans l'ordre. Il observe seulement, sans rien modifier.")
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
        attend = c["statut"] == "en_attente"
        with st.container(border=True, key=f"decision-{'attente' if attend else 'close'}-{c['id']}"):
            titre("how_to_reg", "Votre décision",
                  "Rien ne s'exécute sans votre accord." if attend
                  else "Ce qui a été décidé pour cette correction.")
            st.badge(libelle, color=couleur)
            port = f", port {c['port']}" if c.get("port") else ""
            st.markdown(f"##### {ui.libelle_action(c['action'])}")
            st.caption(f"Cible : {c['cible']}{port}", help=c.get("justification") or None)

            if c["statut"] == "en_attente":
                b1, b2 = st.columns(2)
                if b1.button("Valider et exécuter", key=f"ok-{c['id']}", type="primary",
                             icon=":material/check:", width="stretch"):
                    with st.spinner("Correction en cours, puis re-test de vérification…"):
                        try:
                            r = api.valider(c["id"], valideur)
                            if r.get("pannes_restantes"):
                                etat.message = ("warning", ui.texte_restes(r))
                            else:
                                etat.message = (
                                    ("success", "Correction appliquée : le re-test confirme que la "
                                                "panne est résolue.") if r["statut"] == "resolue"
                                    else ("error", "Correction exécutée, mais le re-test voit "
                                                   "encore la panne."))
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


@st.cache_data(max_entries=20, show_spinner=False)
def pdf_en_cache(inc: dict) -> bytes:
    """Le PDF n'est refait que si l'incident a changé."""
    return rapport_pdf(inc)


def rapport(inc: dict) -> None:
    incident_id = inc["id"]
    try:
        texte = api.rapport(incident_id)
    except ui.ApiErreur as exc:
        st.caption(str(exc))
        return
    st.caption("Le compte rendu complet, à garder ou à transmettre.")
    with st.container(horizontal=True):
        try:
            st.download_button("Télécharger en PDF", pdf_en_cache(inc),
                               file_name=f"rapport-incident-{incident_id}.pdf",
                               mime="application/pdf", type="primary", on_click="ignore",
                               icon=":material/picture_as_pdf:")
        except Exception as exc:  # un PDF raté ne doit pas cacher le rapport
            st.caption(f"Le PDF n'a pas pu être créé ({type(exc).__name__}).")
        st.download_button("Télécharger en Markdown", texte,
                           file_name=f"rapport-incident-{incident_id}.md",
                           mime="text/markdown", on_click="ignore", icon=":material/download:")
    st.markdown(texte)


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------
@st.fragment(run_every=rythme)
def bloc_parcours(incident_id: int | None) -> None:
    inc = None
    if incident_id is not None:
        try:
            inc = api.incident(incident_id)
        except ui.ApiErreur:
            return
    st.markdown(ui.html_parcours(inc), unsafe_allow_html=True)


cible = etat.selection
if cible is None:
    try:
        recents = api.incidents(1)
        cible = recents[0]["id"] if recents else None
    except ui.ApiErreur:
        cible = None

bloc_parcours(cible)
afficher_message()

gauche, droite = st.columns([1, 2.9], gap="small")
with gauche:
    with st.container(border=True, key="signaler"):
        signaler()
    with st.container(border=True, key="incidents"):
        liste_incidents()

with droite:
    if cible is None:
        st.markdown("### Aucun incident pour l'instant")
        st.caption("Signalez un problème à gauche : l'enquête s'affichera ici, en direct.")
        st.markdown(ui.svg_carte(None), unsafe_allow_html=True)
        chiffres()
    else:
        inc = charger(cible)
        etat.signature = signature(inc)
        if inc is not None:
            entete(cible)
            centre, cote = st.columns([1.2, 1], gap="small")
            with centre:
                carte(cible)
            with cote:
                cause(cible)
                decision(inc)
                chiffres()
            onglet_raisonnement, onglet_rapport = st.tabs(
                [":material/psychology: Raisonnement", ":material/description: Rapport"])
            with onglet_raisonnement:
                raisonnement(cible)
            with onglet_rapport:
                rapport(inc)
