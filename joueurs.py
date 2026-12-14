#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HISTORIQUE PAR JOUEUR
=====================
Exploite les releves quotidiens ecrits par simulateur.py dans
journal_joueurs/ : un fichier par journee de guerre, contenant pour chaque
membre ses combats du jour et son cumul de la semaine.

Ce que l'API ne sait pas dire, et que ces releves permettent :
  - quel JOUR un joueur a laisse filer des combats
  - qui decroche systematiquement tel jour de la semaine
  - combien de journees a 900 points chacun a realisees

Les points du jour se deduisent en soustrayant le cumul de la veille : c'est
pour cela qu'un releve manquant est signale plutot que devine.

    python joueurs.py                      derniere semaine, qui a rate quoi
    python joueurs.py --joueur Raptor      le detail d'un joueur
    python joueurs.py --parfaites          classement des journees a 900 pts
    python joueurs.py --semaine 2          cibler une semaine precise
    python joueurs.py --discord            publier au lieu d'afficher
"""

import argparse
import glob
import json
import os
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.request

DOSSIER   = os.path.dirname(os.path.abspath(__file__))
D_JOUEURS = os.path.join(DOSSIER, "journal_joueurs")
F_WEBHOOK = os.path.join(DOSSIER, "discord_webhook.txt")
NOM_BOT   = "Historique GDC"

DECKS_PAR_JOUEUR = 4
PTS_JOURNEE_PARFAITE = 900
PREMIERE_PERIODE_GUERRE = 3
PERIODES_PAR_SEMAINE = 7


def lire_fichier(chemin):
    if os.path.exists(chemin):
        with open(chemin, "r", encoding="utf-8-sig") as f:
            return f.read().strip() or None
    return None


def largeur(texte):
    n = 0
    for c in texte:
        if unicodedata.combining(c):
            continue
        n += 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
    return n


def cadrer(texte, colonnes):
    if largeur(texte) > colonnes:
        court = ""
        for c in texte:
            if largeur(court + c) > colonnes - 1:
                break
            court += c
        texte = court + "."
    return texte + " " * (colonnes - largeur(texte))


def sans_accent(texte):
    return "".join(c for c in unicodedata.normalize("NFD", texte)
                   if not unicodedata.combining(c)).lower()


# --------------------------------------------------------------------------

def charger(dossier):
    """Les journees relevees, regroupees par semaine et triees."""
    semaines = {}
    for chemin in glob.glob(os.path.join(dossier, "*.json")):
        try:
            with open(chemin, "r", encoding="utf-8") as f:
                j = json.load(f)
        except Exception:
            continue
        if not j.get("joueurs"):
            continue
        semaines.setdefault(j.get("semaine"), []).append(j)
    for jours in semaines.values():
        jours.sort(key=lambda x: x.get("periode") or 0)
    return semaines


def numero_jour(periode):
    """Journee de guerre 1 a 4 a partir de l'index de periode de l'API."""
    if periode is None:
        return 0
    return max(1, (periode % PERIODES_PAR_SEMAINE) - PREMIERE_PERIODE_GUERRE + 1)


def detailler(jours):
    """Par joueur : ce qu'il a fait chaque journee relevee.

    points_jour est la difference de cumul avec la journee relevee
    precedente ; 'trou' signale que des journees manquent entre les deux,
    auquel cas les points couvrent plusieurs jours et ne prouvent rien."""
    joueurs = {}
    precedent = None
    for jour in jours:
        libelle = "J{}".format(numero_jour(jour.get("periode")))
        ecart = 1
        if precedent is not None:
            ecart = max(1, (jour.get("periode") or 0) - (precedent.get("periode") or 0))
        avant = {j["tag"]: j for j in (precedent or {}).get("joueurs", [])}
        for j in jour["joueurs"]:
            e = joueurs.setdefault(j["tag"], {"nom": j["nom"],
                                              "membre": j.get("membre", True),
                                              "jours": []})
            e["nom"] = j["nom"]
            base = avant.get(j["tag"], {})
            points = j.get("fame_semaine", 0) - base.get("fame_semaine", 0)
            e["jours"].append({
                "jour": libelle,
                "periode": jour.get("periode"),
                "joues": j.get("joues", 0),
                "rates": max(0, DECKS_PAR_JOUEUR - j.get("joues", 0)),
                "points": points if precedent is None or ecart == 1 else None,
                "trou": precedent is not None and ecart > 1,
                "partiel": jour.get("reste_min", 0) > 15,
            })
        precedent = jour
    return joueurs


# --------------------------------------------------------------------------

def vue_manques(joueurs, jours, semaine):
    libelles = [ "J{}".format(numero_jour(j.get("periode"))) for j in jours ]
    lignes = ["Semaine {} - {} journee(s) relevee(s) : {}".format(
        semaine, len(jours), ", ".join(libelles)), ""]

    concernes = [e for e in joueurs.values()
                 if any(d["rates"] > 0 for d in e["jours"])]
    if not concernes:
        lignes.append("Aucun combat manque sur les journees relevees.")
        return lignes

    concernes.sort(key=lambda e: (-sum(d["rates"] for d in e["jours"]),
                                  e["nom"].lower()))
    lp = min(16, max([largeur(e["nom"]) for e in concernes] + [8]))
    entete = cadrer("JOUEUR", lp) + "".join(" {:>4}".format(l) for l in libelles)
    entete += " {:>6}".format("TOTAL")
    lignes.append(entete)
    lignes.append("-" * largeur(entete))
    for e in concernes:
        par_jour = {d["jour"]: d for d in e["jours"]}
        ligne = cadrer(e["nom"], lp)
        for l in libelles:
            d = par_jour.get(l)
            ligne += " {:>4}".format("-" if d is None else
                                     ("ok" if d["rates"] == 0 else str(d["rates"])))
        ligne += " {:>6}".format(sum(d["rates"] for d in e["jours"]))
        lignes.append(ligne)
    lignes.append("-" * largeur(entete))
    lignes.append("Chiffre = combats non joues ce jour-la (sur {}).".format(
        DECKS_PAR_JOUEUR))
    return lignes


def vue_joueur(joueurs, nom_cherche, semaine):
    cible = sans_accent(nom_cherche)
    trouves = [e for e in joueurs.values() if cible in sans_accent(e["nom"])]
    if not trouves:
        return ["Aucun joueur dont le nom contient {!r} dans les releves de "
                "la semaine {}.".format(nom_cherche, semaine)]
    lignes = []
    for e in trouves:
        lignes.append("{} - semaine {}".format(e["nom"], semaine))
        lignes.append("")
        entete = "{:<5} {:>8} {:>7} {:>8}  {}".format(
            "JOUR", "COMBATS", "RATES", "POINTS", "REMARQUE")
        lignes.append(entete)
        lignes.append("-" * len(entete))
        for d in e["jours"]:
            remarque = ""
            if d["trou"]:
                remarque = "releve precedent manquant, points sur 2 jours"
            elif d["points"] == PTS_JOURNEE_PARFAITE:
                remarque = "journee parfaite"
            if d["partiel"]:
                remarque = (remarque + " / " if remarque else "") + \
                           "journee non terminee au dernier releve"
            lignes.append("{:<5} {:>8} {:>7} {:>8}  {}".format(
                d["jour"], "{}/{}".format(d["joues"], DECKS_PAR_JOUEUR),
                d["rates"] or "", "-" if d["points"] is None else d["points"],
                remarque))
        total_rates = sum(d["rates"] for d in e["jours"])
        lignes.append("-" * len(entete))
        lignes.append("{} combat(s) manque(s) sur la semaine.".format(total_rates)
                      if total_rates else "Semaine complete.")
        lignes.append("")
    return lignes


def compter_parfaites(semaines, cles=None, limite=20):
    compte = {}
    for semaine, jours in semaines.items():
        if cles is not None and semaine not in cles:
            continue
        for tag, e in detailler(jours).items():
            c = compte.setdefault(tag, {"nom": e["nom"], "n": 0, "jours": 0})
            c["nom"] = e["nom"]
            for d in e["jours"]:
                if d["trou"] or d["points"] is None:
                    continue
                c["jours"] += 1
                if d["points"] == PTS_JOURNEE_PARFAITE:
                    c["n"] += 1
    return sorted([c for c in compte.values() if c["jours"]],
                  key=lambda c: (-c["n"], c["nom"].lower()))[:limite]


def vue_parfaites(semaines, limite=20):
    classement = compter_parfaites(semaines, None, limite)
    if not classement:
        return ["Pas encore assez de releves pour compter les journees a {} pts."
                .format(PTS_JOURNEE_PARFAITE)]
    lp = min(16, max([largeur(c["nom"]) for c in classement] + [8]))
    entete = cadrer("JOUEUR", lp) + " {:>10} {:>10}".format("PARFAITES", "JOURNEES")
    lignes = ["Journees a {} points, sur l'ensemble des releves".format(
        PTS_JOURNEE_PARFAITE), "", entete, "-" * largeur(entete)]
    for c in classement:
        lignes.append(cadrer(c["nom"], lp) + " {:>10} {:>10}".format(
            c["n"], c["jours"]))
    return lignes


def tendances(semaines, mini_semaines=3):
    """Regularites par joueur, une fois assez de semaines accumulees.

    C'est la seule chose que les releves quotidiens apportent et qu'aucune
    donnee de l'API ne contient : non pas combien un joueur a rate, mais
    QUAND il rate."""
    if len(semaines) < mini_semaines:
        return ["Tendances : il faut au moins {} semaines de releves "
                "(actuellement {}).".format(mini_semaines, len(semaines))]
    profils = {}
    for jours in semaines.values():
        for tag, e in detailler(jours).items():
            p = profils.setdefault(tag, {"nom": e["nom"], "rates": 0,
                                         "jours": 0, "par_jour": {}})
            p["nom"] = e["nom"]
            for d in e["jours"]:
                p["jours"] += 1
                p["rates"] += d["rates"]
                if d["rates"]:
                    p["par_jour"][d["jour"]] = p["par_jour"].get(d["jour"], 0) \
                        + d["rates"]

    lignes = []
    irreguliers = sorted([p for p in profils.values() if p["rates"]],
                         key=lambda p: -p["rates"])[:10]
    if irreguliers:
        lp = min(16, max([largeur(p["nom"]) for p in irreguliers] + [8]))
        entete = cadrer("JOUEUR", lp) + " {:>7} {:>8}  {}".format(
            "RATES", "JOURNEES", "SURTOUT")
        lignes += [entete, "-" * largeur(entete)]
        for p in irreguliers:
            pire = max(p["par_jour"].items(), key=lambda kv: kv[1]) \
                if p["par_jour"] else None
            # un jour ne ressort que s'il concentre la moitie des oublis
            surtout = ""
            if pire and pire[1] >= p["rates"] / 2.0 and pire[1] > 1:
                surtout = "{} ({} sur {})".format(pire[0], pire[1], p["rates"])
            lignes.append(cadrer(p["nom"], lp) + " {:>7} {:>8}  {}".format(
                p["rates"], p["jours"], surtout))

    sans_faute = sorted([p["nom"] for p in profils.values()
                         if not p["rates"] and p["jours"] >= mini_semaines * 2],
                        key=lambda n: n.lower())
    if sans_faute:
        lignes.append("")
        lignes.append("Jamais un combat manque sur la periode : "
                      + ", ".join(sans_faute))
    return lignes or ["Aucun combat manque sur toute la periode relevee."]


def vue_hebdo(semaines):
    """Recapitulatif publie chaque lundi : la semaine ecoulee, puis les
    regularites observees sur l'ensemble des semaines archivees."""
    cle = max(semaines)
    jours = semaines[cle]
    joueurs = detailler(jours)

    blocs = ["**RECAPITULATIF DE LA SEMAINE {}**".format(cle)]
    blocs.append("**Combats manques**\n```\n"
                 + "\n".join(vue_manques(joueurs, jours, cle)) + "\n```")

    parf = compter_parfaites(semaines, {cle}, 10)
    if parf:
        lp = min(16, max([largeur(c["nom"]) for c in parf] + [8]))
        lignes = [cadrer("JOUEUR", lp) + " {:>10} {:>10}".format(
            "PARFAITES", "JOURNEES")]
        lignes.append("-" * largeur(lignes[0]))
        for c in parf:
            lignes.append(cadrer(c["nom"], lp)
                          + " {:>10} {:>10}".format(c["n"], c["jours"]))
        blocs.append("**Journees a {} points**\n```\n".format(
            PTS_JOURNEE_PARFAITE) + "\n".join(lignes) + "\n```")

    blocs.append("**Tendances sur {} semaine(s) archivee(s)**\n```\n".format(
        len(semaines)) + "\n".join(tendances(semaines)) + "\n```")
    return blocs


# --------------------------------------------------------------------------

def publier(contenu, blocs=None):
    url = os.environ.get("DISCORD_WEBHOOK") or lire_fichier(F_WEBHOOK)
    if not url or not url.startswith("https://discord.com/api/webhooks/"):
        sys.exit("Webhook Discord introuvable ou invalide.")
    for morceau in (decouper_blocs(blocs) if blocs else decouper(contenu)):
        data = json.dumps({"content": morceau, "username": NOM_BOT,
                           "allowed_mentions": {"parse": []}}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={
            "Content-Type": "application/json", "User-Agent": "gdc-joueurs/1.0"})
        for essai in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30,
                                            context=ssl.create_default_context()) as r:
                    r.read()
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and essai < 2:
                    time.sleep(5)
                    continue
                sys.exit("Discord a refuse l'envoi (HTTP {}).".format(e.code))
        time.sleep(1)


def decouper(texte, limite=1900):
    """Decoupage simple, pour un texte sans bloc de code."""
    messages, courant = [], ""
    for ligne in texte.split("\n"):
        if len(courant) + len(ligne) + 1 > limite:
            messages.append(courant)
            courant = ligne
        else:
            courant = (courant + "\n" + ligne) if courant else ligne
    if courant:
        messages.append(courant)
    return messages


def decouper_blocs(blocs, limite=1900):
    """Decoupage qui respecte les blocs de code.

    Un classement de 50 joueurs depasse la limite de Discord : il faut alors
    couper DANS le bloc et refermer les balises de chaque cote, sinon le
    message arrive en vrac."""
    morceaux = []
    for bloc in blocs:
        if len(bloc) <= limite:
            morceaux.append(bloc)
            continue
        tete, _, corps = bloc.partition("\n```\n")
        lignes = corps.rstrip("`\n").split("\n")
        courant, taille, suite = [], 0, False
        for l in lignes:
            if courant and taille + len(l) + 1 > limite - len(tete) - 20:
                morceaux.append("{}{}\n```\n{}\n```".format(
                    tete, " (suite)" if suite else "", "\n".join(courant)))
                courant, taille, suite = [], 0, True
            courant.append(l)
            taille += len(l) + 1
        if courant:
            morceaux.append("{}{}\n```\n{}\n```".format(
                tete, " (suite)" if suite else "", "\n".join(courant)))

    messages, courant = [], ""
    for m in morceaux:
        if courant and len(courant) + len(m) + 2 > limite:
            messages.append(courant)
            courant = m
        else:
            courant = (courant + "\n\n" + m) if courant else m
    if courant:
        messages.append(courant)
    return messages


def main():
    ap = argparse.ArgumentParser(description="Historique quotidien par joueur")
    ap.add_argument("--joueur", help="nom (ou morceau de nom) a detailler")
    ap.add_argument("--semaine", type=int, help="semaine a examiner")
    ap.add_argument("--hebdo", action="store_true",
                    help="recapitulatif hebdomadaire complet (publie le lundi)")
    ap.add_argument("--parfaites", action="store_true",
                    help="classement des journees a 900 points")
    ap.add_argument("--discord", action="store_true", help="publier le resultat")
    ap.add_argument("--fichiers", default=D_JOUEURS, help="dossier des releves")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    semaines = charger(args.fichiers)
    if not semaines:
        print("Aucun releve dans {}.".format(args.fichiers))
        print("Les releves par joueur commencent a la prochaine journee de "
              "guerre suivie.")
        return

    if args.hebdo:
        blocs = vue_hebdo(semaines)
        texte = "\n\n".join(blocs)
        print(texte.replace("```", "").replace("**", ""))
        if args.discord:
            publier(texte, blocs)
            print("\nPublie sur Discord.")
        return

    if args.parfaites:
        lignes = vue_parfaites(semaines)
    else:
        cle = args.semaine if args.semaine in semaines else max(semaines)
        jours = semaines[cle]
        joueurs = detailler(jours)
        lignes = (vue_joueur(joueurs, args.joueur, cle) if args.joueur
                  else vue_manques(joueurs, jours, cle))

    titre = "**HISTORIQUE GDC**"
    texte = "\n".join(lignes)
    print(texte)
    if args.discord:
        publier(titre + "\n```\n" + texte + "\n```")
        print("\nPublie sur Discord.")


if __name__ == "__main__":
    main()
