"""Comprendre un message libre : demande de réparation, panne à signaler ou hors sujet.

Deux étages :
1. des règles locales, immédiates et gratuites, pour les phrases claires ;
2. l'IA de l'agent (POST /comprendre) seulement quand les règles hésitent.
Sans IA (quota, Internet, mode simulation), le tri par mots-clés d'avant décide seul.

Ce module ne fait que classer. Il ne répare rien : une réparation demande toujours le clic
« Valider » du technicien.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

CORRIGER, SIGNALER, HORS_SUJET = "corriger", "signaler", "hors_sujet"
INTENTIONS = (CORRIGER, SIGNALER, HORS_SUJET)
# Mêmes clés que shield_bot.PROBLEMES
PANNES = ("injoignable", "adresse", "charge", "lent")


@dataclass(frozen=True)
class Compris:
    intention: str
    panne: str | None = None   # clé de PANNES, ou None si le message ne dit pas laquelle
    sur: bool = True           # False : les règles hésitent, l'IA peut trancher


def simplifier(texte: str) -> str:
    """Minuscules, sans accents, apostrophes et tirets remplacés par des espaces."""
    t = "".join(c for c in unicodedata.normalize("NFD", texte.lower())
                if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", t).split())


def _mots(motif: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{motif})\b")


# Demande de réparation. « defar » : réparer, en wolof.
_REPARER = _mots(r"corrig\w*|correction|repar(?:e|er|es|ez|ation|ations)|resou\w*|resoudre|fixe[rz]?"
                 r"|regle[rz]|regle (?:le|la|les|ca|moi|tout)|redemarr\w*|relanc\w*|debloqu\w*"
                 r"|retabli\w*|remet\w* en (?:marche|route|service)|depann\w*|defar\w*")
# « ne répare rien », mais pas « le site ne marche pas, répare-le »
_NEGATION = _mots(r"(?:ne|pas besoin de|surtout pas|sans) (?:(?:le|la|les) )?"
                  r"(?:corrig\w*|repar\w*|redemarr\w*|relanc\w*)")

# De quoi parle le message
_SUJET = _mots(r"sites?|web|internet|reseaux?|connexions?|wi ?fi|serveurs?|pages?|sit|dns|dnsmasq"
               r"|nginx|target|conteneurs?|ports?|pare feu|firewall")
_VAGUE = _mots(r"pannes?|problemes?|incidents?|erreurs?|bugs?|tout|toutes?|tous|jafe|corrections?"
               r"|reparations?|ca")

# Ce qui ne va pas
_NIE = r"(?:pas|plus|rien|jamais|aucune?)"
_SYMPTOME = _mots(
    r"pannes?|problemes?|bugs?|erreurs?|lente?s?|lenteurs?|ralenti\w*|rame\w*|latences?|bloque\w*"
    r"|coupe\w*|injoignables?|inaccessibles?|introuvables?|down|hors service|impossible"
    r"|(?:marche|fonctionne|repond|charge|ouvre|connecte|affiche)(?:nt)? (?:\w+ )?" + _NIE +
    r"|(?:arrive|peux|peut|arrivons|pouvons)(?:nt)? (?:\w+ )?(?:pas|plus) (?:\w+ ){0,3}?"
    r"(?:ouvrir|acceder|connecter|charger|afficher|voir le site|aller sur)"
    r"|rien ne (?:marche|fonctionne|repond|charge|ouvre|s affiche|s ouvre)"
    r"|jafe|ubbikuw\w*|yeex\w*|doxul|doxatul|tontuwul|menuma|menul")

# Quelle panne, de la plus précise à la plus vague
_QUELLE = (
    ("adresse", _mots(r"dns|dnsmasq|adresses?|noms? de domaine|resolution|introuvables?")),
    ("lent", _mots(r"lente?s?|lenteurs?|ralenti\w*|rame\w*|latences?|netem|yeex\w*")),
    ("charge", _mots(r"ports?|pare feu|firewall|filtr\w*|filtrage|bloque\w*|debloqu\w*"
                     r"|charge(?:nt|r)?|chargement")),
    ("injoignable", _mots(r"injoignables?|inaccessibles?|repond\w*|tontuwul|nginx|conteneurs?"
                          r"|target web|serveurs? web|eteinte?s?|arrete\w*|down|hors service")),
)

# Mots du tri d'origine : ils décident seuls quand l'IA n'est pas disponible
_MOTS_PANNE = _mots(
    r"pannes?|problemes?|bugs?|erreurs?|sites?|web|internet|reseaux?|connexions?|wi ?fi|dns"
    r"|serveurs?|pages?|lente?s?|lenteurs?|ralenti\w*|bloque\w*|coupe\w*|injoignables?"
    r"|inaccessibles?|introuvables?"
    r"|(?:marche|fonctionne|repond|charge|ouvre|connecte)(?:nt)? (?:pas|plus)"
    r"|sit|jafe|ubb\w*|yeex\w*|doxul|doxatul|menuma|menul")


def parle_d_une_panne(texte: str) -> bool:
    """Tri simple par mots-clés, sans IA."""
    return _MOTS_PANNE.search(simplifier(texte)) is not None


def quelle_panne(texte: str) -> str | None:
    """La panne nommée dans le message ; None s'il n'en nomme aucune, ou plusieurs."""
    t = simplifier(texte)
    trouvees = [cle for cle, motif in _QUELLE if motif.search(t)]
    # « Le serveur DNS ne répond plus » : le nom du service est plus précis que le symptôme
    if "adresse" in trouvees and set(trouvees) <= {"adresse", "injoignable"}:
        return "adresse"
    return trouvees[0] if len(trouvees) == 1 else None


# Redire le message en français simple, quand il ne nomme aucune panne de la liste
_SUJETS_CLAIRS = (
    ("le site", _mots(r"sites?|sit")), ("la page", _mots(r"pages?")),
    ("la connexion", _mots(r"internet|connexions?|wi ?fi")), ("le réseau", _mots(r"reseaux?")),
)
_SYMPTOMES_CLAIRS = (
    ("ne s'ouvre pas", _mots(
        r"ubbikuw\w*|menu(?:ma|l|nu)\w* ubbi\w*|ouvre(?:nt)? (?:pas|plus)"
        r"|(?:arrive|peux|peut|arrivons|pouvons)(?:nt)? (?:\w+ )?(?:pas|plus) (?:\w+ ){0,3}?ouvrir")),
    ("ne marche pas", _mots(r"doxul|doxatul|(?:marche|fonctionne)(?:nt)? (?:pas|plus)"
                            r"|rien ne (?:marche|fonctionne)")),
)
_PROBLEME = _mots(r"jafe|pannes?|problemes?")
_PAS_DE_PROBLEME = _mots(
    r"(?:pas|plus|aucune?|sans|zero) (?:de |d )?(?:pannes?|problemes?|bugs?|erreurs?|jafe(?: jafe)?)"
    r"|amul (?:benn )?jafe(?: jafe)?"
    r"|est (?:pas|plus) (?:en panne|lente?s?|bloque\w*|coupe\w*|injoignables?|inaccessibles?)")
# « C'est quoi une panne ? » : une question, pas un signalement
_QUESTION = re.compile(r"^(?:c est quoi|qu est ce que?|que (?:veut dire|signifie)|comment|combien"
                       r"|quel(?:le)?s?|tu connais|explique\w*|parle moi)\b")


def en_clair(texte: str) -> str | None:
    """« Sit bi ubbikuwul » -> « le site ne s'ouvre pas ». None si rien n'est assez clair :
    le bot ne prétend jamais avoir compris ce qu'il n'a pas reconnu."""
    t = simplifier(texte)
    symptomes = [phrase for phrase, motif in _SYMPTOMES_CLAIRS if motif.search(t)]
    if len(symptomes) == 1:
        sujets = [nom for nom, motif in _SUJETS_CLAIRS if motif.search(t)]
        return f"{sujets[0] if len(sujets) == 1 else 'quelque chose'} {symptomes[0]}"
    if not symptomes and _PROBLEME.search(t) and not _PAS_DE_PROBLEME.search(t):
        return "il y a un problème"
    return None


def comprendre(texte: str) -> Compris:
    """Avis des règles locales, sans IA."""
    t = simplifier(texte)
    mots = t.split()
    if not re.search(r"[a-z]", t):
        return Compris(HORS_SUJET)
    panne = quelle_panne(texte)
    if _NEGATION.search(t) and _REPARER.search(t):
        return Compris(HORS_SUJET)   # « ne répare rien »
    if _REPARER.search(t):
        if panne or _SUJET.search(t) or _VAGUE.search(t) or len(mots) == 1:
            return Compris(CORRIGER, panne)
        return Compris(HORS_SUJET, sur=False)   # « répare ma voiture »
    # L'enquête part sans confirmation : « aucun problème » ne doit pas en lancer une
    reste = _PAS_DE_PROBLEME.sub(" ", t)
    if _SYMPTOME.search(reste):
        return Compris(SIGNALER, panne, sur=_QUESTION.search(t) is None)
    if reste != t:
        return Compris(HORS_SUJET)
    if _SUJET.search(t):
        # « Le site est très beau » : bon sujet, mais aucun symptôme
        return Compris(SIGNALER, panne, sur=False)
    # « merci », « bonjour » : inutile de déranger l'IA pour un ou deux mots
    return Compris(HORS_SUJET, sur=len(mots) <= 2)


def lire_avis(reponse: object) -> Compris | None:
    """Avis de l'IA relu avec méfiance : tout ce qui sort de la liste prévue est ignoré."""
    if not isinstance(reponse, dict) or reponse.get("intention") not in INTENTIONS:
        return None
    panne = reponse.get("panne")
    if reponse["intention"] == HORS_SUJET or panne not in PANNES:
        panne = None
    return Compris(reponse["intention"], panne)


def familles(correction: dict) -> set[str]:
    """Pannes auxquelles répond une correction proposée par l'agent."""
    action, dns = correction.get("action"), correction.get("cible") == "target-dns"
    if action == "redemarrer_dnsmasq":
        return {"adresse"}
    if action == "redemarrer_conteneur":
        return {"adresse"} if dns else {"injoignable"}
    if action == "supprimer_regle_filtrage":
        return {"adresse", "charge"} if dns else {"charge", "injoignable"}
    if action == "supprimer_netem":
        return {"adresse", "lent"} if dns else {"lent"}
    return set()
