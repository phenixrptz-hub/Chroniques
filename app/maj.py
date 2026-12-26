"""Mise a jour en ligne (GitHub) ou a partir d'un zip. Les dossiers donnees/, modeles/ et .venv/ sont conserves."""
import json
import os
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import composants
from commun import DONNEES, RACINE, journal, version

DEPOT = "phenixrptz-hub/Chroniques"
API = f"https://api.github.com/repos/{DEPOT}/releases/latest"
FICHIERS = f"https://github.com/{DEPOT}/releases/download/"
GARDER = {"donnees", "modeles", ".venv", "_maj"}
OBLIGATOIRES = ("version.txt", "Chroniques.bat", "requirements.txt", "app/main.py",
                "app/ui/index.html", "app/bin/whisper-cli.exe", "app/bin/gpus.exe")


def _nombre(v):
    n = [int(x) for x in re.findall(r"\d+", v)]
    while n and n[-1] == 0:
        n.pop()
    return n


def _ouvrir(z):
    """Rend (prefixe, version) apres controle du contenu."""
    noms = z.namelist()
    trouves = [n for n in noms if n.count("/") <= 1 and n.split("/")[-1] == "version.txt"]
    if len(trouves) != 1:
        raise RuntimeError("Ce zip n'est pas une mise à jour de Chroniques.")
    prefixe = trouves[0][:-len("version.txt")]
    if [f for f in OBLIGATOIRES if prefixe + f not in noms]:
        raise RuntimeError("Ce zip est incomplet : télécharge-le à nouveau.")
    for n in noms:
        if "\\" in n or ":" in n or n.startswith("/") or ".." in n.split("/"):
            raise RuntimeError("Ce zip contient un chemin interdit.")
    return prefixe, z.read(trouves[0]).decode("utf-8", "replace").strip()


def installer(zip_chemin, racine=RACINE, actuelle=None):
    """Remplace le programme. En cas d'echec, l'ancienne version est remise. Rend la version."""
    racine = Path(racine)
    actuelle = actuelle or version()
    travail = racine / "_maj"
    shutil.rmtree(travail, ignore_errors=True)
    neuf, ancien = travail / "neuf", travail / "ancien"
    try:
        try:
            with zipfile.ZipFile(zip_chemin) as z:
                prefixe, v = _ouvrir(z)
                if _nombre(v) == _nombre(actuelle):
                    raise RuntimeError(f"Tu as déjà la version {actuelle}.")
                if _nombre(v) < _nombre(actuelle):
                    raise RuntimeError(f"Ce zip est plus ancien ({v}) que ta version ({actuelle}).")
                z.extractall(neuf)
        except zipfile.BadZipFile:
            raise RuntimeError("Ce fichier n'est pas un zip valide.")
        source = neuf / prefixe if prefixe else neuf
        ancien.mkdir(parents=True)
        faits = []
        try:
            for element in sorted(source.iterdir()):
                if element.name.lower() in GARDER:
                    continue
                cible = racine / element.name
                sauve = ancien / element.name
                existait = cible.exists()
                if existait:
                    os.rename(cible, sauve)
                faits.append((cible, sauve, existait))
                os.rename(element, cible)
        except OSError as e:
            journal.exception("Mise a jour")
            for cible, sauve, existait in reversed(faits):
                if cible.is_dir():
                    shutil.rmtree(cible)
                elif cible.exists():
                    cible.unlink()
                if existait:
                    os.rename(sauve, cible)
            raise RuntimeError(f"Mise à jour impossible, rien n'a changé : {e}")
        journal.info("Mise a jour %s -> %s", actuelle, v)
        return v
    finally:
        shutil.rmtree(travail, ignore_errors=True)


def chercher():
    """Rend {version, url, empreinte, notes} si une version plus recente est en ligne, sinon None."""
    req = urllib.request.Request(API, headers={"User-Agent": "Chroniques",
                                               "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # rien de publie
            return None
        raise RuntimeError(f"GitHub ne répond pas correctement ({e.code}). Réessaie plus tard.")
    except (OSError, ValueError):
        raise RuntimeError("Impossible de joindre GitHub. Vérifie ta connexion.")
    v = d.get("tag_name", "").lstrip("v")
    if _nombre(v) <= _nombre(version()):
        return None
    for a in d.get("assets", []):
        empreinte = (a.get("digest") or "").removeprefix("sha256:")
        url = a.get("browser_download_url", "")
        if a.get("name", "").endswith(".zip") and re.fullmatch(r"[0-9a-f]{64}", empreinte) \
                and url.startswith(FICHIERS):
            return {"version": v, "url": url, "empreinte": empreinte,
                    "notes": (d.get("body") or "")[:2000]}
    raise RuntimeError(f"La version {v} existe, mais son fichier n'est pas encore prêt.")


def installer_en_ligne(progres):
    """Telecharge, verifie l'empreinte, puis installe. Rend la version."""
    neuve = chercher()
    if not neuve:
        raise RuntimeError("Tu as déjà la dernière version.")
    dossier = DONNEES / "maj"
    cible = dossier / f"Chroniques-{'.'.join(map(str, _nombre(neuve['version'])))}.zip"
    try:
        composants._telecharger(neuve["url"], cible, neuve["empreinte"], progres)
        progres("Installation...")
        v = installer(cible)
    except RuntimeError:
        cible.unlink(missing_ok=True)  # le telechargement partiel, lui, est garde
        raise
    shutil.rmtree(dossier, ignore_errors=True)
    return v
