"""Liste et choix de la carte graphique (AMD, NVIDIA, Intel) pour la transcription."""
import subprocess

from commun import BIN, SANS_FENETRE, journal


def lire_liste(texte):
    cartes = []
    for ligne in texte.splitlines():
        c = ligne.rstrip("\r").split("\t")
        if len(c) >= 4 and c[0] == "GPU" and c[1].isdigit():
            cartes.append({"num": int(c[1]), "integree": c[2] == "1", "nom": c[3].strip()})
    return cartes


def lister():
    try:
        r = subprocess.run([str(BIN / "gpus.exe")], capture_output=True, timeout=30,
                           creationflags=SANS_FENETRE)
    except (OSError, subprocess.TimeoutExpired) as e:
        journal.warning("gpus.exe : %s", e)
        return []
    if r.returncode:
        journal.warning("gpus.exe, code %s : %s", r.returncode,
                        r.stderr.decode("utf-8", "replace")[-500:])
    return lire_liste(r.stdout.decode("utf-8", "replace"))


def cle(carte):
    return f"{carte['num']}|{carte['nom']}"


def choisir(reglage, cartes):
    """Rend la carte a utiliser, ou None pour le processeur."""
    if reglage == "cpu" or not cartes:
        return None
    if "|" in reglage:
        num, nom = reglage.split("|", 1)
        memes = [c for c in cartes if c["nom"] == nom]
        for c in memes:
            if str(c["num"]) == num:
                return c
        if memes:  # l'ordre des cartes a change
            return memes[0]
    return next((c for c in cartes if not c["integree"]), cartes[0])
