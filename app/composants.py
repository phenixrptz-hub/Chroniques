"""Modeles de transcription et Ollama : verification, telechargement, demarrage."""
import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from commun import MODELES, SANS_FENETRE, journal

OLLAMA = "http://127.0.0.1:11434"
HF = "https://huggingface.co/"
WHISPER = {
    "turbo": ("ggml-large-v3-turbo-q5_0.bin", HF + "ggerganov/whisper.cpp/resolve/main/",
              "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2"),
    "large-v3": ("ggml-large-v3-q5_0.bin", HF + "ggerganov/whisper.cpp/resolve/main/",
                 "d75795ecff3f83b5faa89d1900604ad8c780abd5739fae406de19f23ecd98ad1"),
}
VAD = ("ggml-silero-v6.2.0.bin", HF + "ggml-org/whisper-vad/resolve/main/",
       "2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987")


def _telecharger(url, cible, empreinte, progres, essais=5):
    """Telecharge en reprenant la ou ca s'est arrete, puis verifie l'empreinte."""
    cible.parent.mkdir(parents=True, exist_ok=True)
    partiel = cible.with_name(cible.name + ".partiel")
    for essai in range(1, essais + 1):
        deja = partiel.stat().st_size if partiel.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": "Chroniques"})
        if deja:
            req.add_header("Range", f"bytes={deja}-")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if deja and r.status != 206:
                    deja = 0
                total = deja + int(r.headers.get("Content-Length") or 0)
                with open(partiel, "ab" if deja else "wb") as f:
                    while bloc := r.read(1 << 20):
                        f.write(bloc)
                        deja += len(bloc)
                        if total:
                            progres(f"Téléchargement de {cible.name} : {100 * deja // total} %")
            if total and deja < total:
                raise OSError("connexion coupée")
            break
        except urllib.error.HTTPError as e:
            if e.code != 416:  # 416 : le fichier partiel est deja complet
                if essai == essais:
                    raise RuntimeError(f"Téléchargement de {cible.name} refusé ({e.code}).")
                time.sleep(3)
                continue
            break
        except OSError as e:
            journal.warning("Telechargement %s, essai %s : %s", cible.name, essai, e)
            if essai == essais:
                raise RuntimeError(f"Téléchargement de {cible.name} impossible. Vérifie ta "
                                   "connexion et réessaie : il reprendra où il s'est arrêté.")
            time.sleep(3)
    h = hashlib.sha256()
    with open(partiel, "rb") as f:
        while bloc := f.read(1 << 20):
            h.update(bloc)
    if h.hexdigest() != empreinte:
        partiel.unlink()
        raise RuntimeError(f"{cible.name} est abîmé. Réessaie pour le télécharger à nouveau.")
    os.replace(partiel, cible)


def modele_whisper(nom, progres):
    """Rend (modele, vad), en telechargeant ce qui manque."""
    chemins = []
    for fichier, base, empreinte in (WHISPER.get(nom) or WHISPER["turbo"], VAD):
        cible = MODELES / fichier
        if not cible.exists():
            _telecharger(base + fichier, cible, empreinte, progres)
        chemins.append(cible)
    return chemins


# ---------- Ollama ----------
def _ollama_exe():
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return shutil.which("ollama") or (str(local) if local.is_file() else None)


def _ollama_modeles():
    with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5) as r:
        return {m["name"] for m in json.load(r).get("models", [])}


def ollama_pret(modele, progres):
    """Demarre Ollama si besoin et installe le modele s'il manque."""
    try:
        presents = _ollama_modeles()
    except OSError:
        exe = _ollama_exe()
        if not exe:
            raise RuntimeError("Ollama n'est pas installé. Ferme Chroniques et relance "
                               "Chroniques.bat pour l'installer.")
        progres("Démarrage d'Ollama...")
        subprocess.Popen([exe, "serve"], creationflags=SANS_FENETRE, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            time.sleep(1)
            try:
                presents = _ollama_modeles()
                break
            except OSError:
                pass
        else:
            raise RuntimeError("Ollama ne répond pas. Redémarre le PC puis réessaie.")
    if modele in presents or modele + ":latest" in presents:
        return
    req = urllib.request.Request(OLLAMA + "/api/pull", json.dumps({"model": modele}).encode(),
                                 {"Content-Type": "application/json"})
    fini = False
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            for ligne in r:
                e = json.loads(ligne)
                if e.get("error"):
                    raise RuntimeError(f"Modèle {modele} : {e['error']}")
                fini = fini or e.get("status") == "success"
                if e.get("total"):
                    progres(f"Téléchargement de {modele} : "
                            f"{100 * e.get('completed', 0) // e['total']} %")
    except OSError as e:
        raise RuntimeError(f"Téléchargement de {modele} interrompu ({e}). "
                           "Réessaie : il reprendra où il s'est arrêté.")
    if not fini:
        raise RuntimeError(f"Téléchargement de {modele} interrompu. Réessaie.")
