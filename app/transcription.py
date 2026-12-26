"""Audio et transcription avec whisper.cpp (Vulkan)."""
import atexit
import collections
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import cartes
import composants
from commun import BIN, DONNEES, SANS_FENETRE, journal

TAUX = 16000
# Phrases que Whisper invente pendant les silences.
INVENTIONS = re.compile(r"sous-titr\w+.*(amara|communaut|radio-canada|soustitreur)|amara\.org|"
                        r"^\W*(merci d'avoir regard|abonnez-vous)", re.IGNORECASE)
LIGNE = re.compile(r"\[(\d+):(\d+):(\d+)\.(\d+) --> (\d+):(\d+):(\d+)\.\d+\]\s*(.*)")
_en_cours = None


def arreter():
    if _en_cours and _en_cours.poll() is None:
        _en_cours.kill()


atexit.register(arreter)


def pistes_audio(fichier):
    import av
    with av.open(str(fichier)) as c:
        return [{"index": i, "nom": s.metadata.get("title") or f"Piste {i + 1}"}
                for i, s in enumerate(c.streams.audio)]


def extraire(fichier, index, cible, progres=lambda pct: None):
    """Ecrit une piste en WAV 16 kHz mono. Rend sa duree en secondes."""
    import av
    ecrits = 0
    with av.open(str(fichier)) as c, wave.open(str(cible), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TAUX)
        total = (c.duration or 0) / 1_000_000
        origine = (c.start_time or 0) / 1_000_000
        conv = av.AudioResampler(format="s16", layout="mono", rate=TAUX)
        dernier = -1

        def ecrire(trames):
            nonlocal ecrits
            for t in trames:
                w.writeframes(bytes(t.planes[0])[:t.samples * 2])
                ecrits += t.samples

        try:
            for t in c.decode(c.streams.audio[index]):
                # Son absent un moment (piste en retard, coupure) : du silence garde les heures
                # du texte alignees sur la video.
                trou = t.time - origine - ecrits / TAUX if t.time is not None else 0
                if trou > 0.2 and (not total or t.time - origine <= total + 1):
                    ecrire(conv.resample(None))
                    conv = av.AudioResampler(format="s16", layout="mono", rate=TAUX)
                    manque = int((t.time - origine) * TAUX) - ecrits
                    ecrits += max(0, manque)
                    while manque > 0:
                        w.writeframes(bytes(2 * min(manque, TAUX * 60)))
                        manque -= TAUX * 60
                ecrire(conv.resample(t))
                pct = min(99, int(100 * ecrits / TAUX / total)) if total else 0
                if pct != dernier:
                    dernier = pct
                    progres(pct)
        except av.FFmpegError as e:
            if not ecrits:
                raise
            # Enregistrement coupe (plantage d'OBS...) : on garde ce qui est lisible.
            journal.warning("Fin de piste illisible : %s", e)
        ecrire(conv.resample(None))
    return ecrits / TAUX


def lire_ligne(ligne):
    """'[00:00:01.500 --> 00:00:04.000]  texte' donne (debut, fin, texte), sinon None."""
    m = LIGNE.match(ligne)
    if not m or not m[8].strip() or INVENTIONS.search(m[8]):
        return None
    h, mn, s, ms, h2, mn2, s2 = (int(x) for x in m.groups()[:7])
    return h * 3600 + mn * 60 + s + ms / 1000, h2 * 3600 + mn2 * 60 + s2, m[8].strip()


def _whisper(wav, modele, vad, carte, noms, progres, phrase):
    global _en_cours
    sortie = wav.with_suffix("")
    coeurs = os.cpu_count() or 4
    cmd = [str(BIN / "whisper-cli.exe"), "-m", str(modele), "-f", str(wav), "-l", "fr",
           "-oj", "-of", str(sortie), "-pp", "-bs", "5", "-sns",
           # 0,6 s de marge : sans elle, whisper colle plusieurs phrases en un seul bloc
           "--vad", "-vm", str(vad), "-vp", "600"]
    if carte:
        cmd += ["-dev", str(carte["num"]), "-t", str(max(2, min(8, coeurs // 2)))]
    else:
        cmd += ["-ng", "-t", str(max(2, min(16, coeurs // 2)))]
    if noms:
        cmd += ["--prompt", f"Noms : {noms}.", "--carry-initial-prompt", "-mc", "128"]
    else:
        cmd += ["-mc", "0"]  # evite les phrases qui tournent en boucle
    fin = collections.deque(maxlen=25)
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, creationflags=SANS_FENETRE)
    _en_cours = p

    def ecouter():
        for brut in p.stdout:
            try:
                trouve = lire_ligne(brut.decode("utf-8", "replace").strip())
                if trouve:
                    phrase(*trouve)
            except Exception:
                journal.exception("Texte en direct")

    lecteur = threading.Thread(target=ecouter, daemon=True)
    lecteur.start()
    for brut in p.stderr:
        ligne = brut.decode("utf-8", "replace").rstrip()
        m = re.search(r"progress\s*=\s*(\d+)%", ligne)
        if m:
            progres(int(m[1]))
        elif ligne:
            fin.append(ligne)
            if "using" in ligne and "backend" in ligne:
                journal.info(ligne)
    code = p.wait()
    lecteur.join(10)
    resultat = sortie.with_suffix(".json")
    if code or not resultat.exists():
        journal.error("whisper-cli, code %s :\n%s", code, "\n".join(fin))
        raise RuntimeError(f"La transcription a échoué (code {code & 0xFFFFFFFF:#x}). "
                           "Détails dans donnees\\journal.log.")
    return lire_resultat(resultat.read_text(encoding="utf-8", errors="replace"))


def lire_resultat(texte):
    """Rend [(debut en secondes, texte)]."""
    trouves, precedent, repetitions = [], None, 0
    for s in json.loads(texte).get("transcription", []):
        t = s["text"].strip()
        if not t or INVENTIONS.search(t):
            continue
        repetitions = repetitions + 1 if t == precedent else 0
        precedent = t
        if repetitions < 3:
            trouves.append((s["offsets"]["from"] / 1000, t))
    return trouves


def transcrire(fichier, pistes, reglages, progres, direct=None):
    """pistes : liste de {index, nom}. Rend les segments, avant fusion."""
    modele, vad = composants.modele_whisper(reglages["modele_whisper"], progres)
    carte = cartes.choisir(reglages["carte"], cartes.lister())
    DONNEES.mkdir(parents=True, exist_ok=True)
    dossier = Path(tempfile.mkdtemp(prefix="audio-", dir=DONNEES))
    segments = []
    try:
        for n, p in enumerate(pistes, 1):
            ou = f"piste {n}/{len(pistes)}"
            wav = dossier / f"{n}.wav"
            duree = extraire(fichier, p["index"], wav,
                             lambda pct: progres(f"Lecture de l'audio - {ou} {pct} %"))
            if duree < 0.5:
                continue

            def essayer(c):
                nom = c["nom"] if c else "processeur (lent)"
                journal.info("Transcription : %s, %.0f s, %s", ou, duree, nom)
                progres(f"Transcription sur {nom} - {ou}")
                depart, atteint, note = time.monotonic(), 0, 0

                def avancer(pct):
                    nonlocal atteint, note
                    pct = min(99, int(pct))
                    if pct <= atteint:
                        return
                    atteint = pct
                    reste = ""
                    if pct >= 5:
                        mn = (time.monotonic() - depart) * (100 - pct) / pct / 60
                        reste = f" - reste environ {round(mn)} min" if mn >= 1 else " - bientôt fini"
                    progres(f"Transcription sur {nom} - {ou} {pct} %{reste}")
                    if pct >= note + 10:
                        note = pct - pct % 10
                        journal.info("%s : %s %%", ou, pct)

                def phrase(debut, fin, texte):
                    if direct:
                        direct.segment({"t": debut, "piste": p["index"], "qui": p["nom"],
                                        "texte": texte})
                    avancer(100 * fin / duree)

                res = _whisper(wav, modele, vad, c, reglages["noms"], avancer, phrase)
                journal.info("%s finie en %.0f s", ou, time.monotonic() - depart)
                return res
            try:
                trouves = essayer(carte)
            except RuntimeError:
                if not carte:
                    raise
                journal.warning("Echec sur %s : reprise sur le processeur", carte["nom"])
                carte = None
                if direct:
                    direct.recommencer(p["index"])
                trouves = essayer(None)
            wav.unlink()
            segments += [{"t": t, "piste": p["index"], "qui": p["nom"], "texte": x}
                         for t, x in trouves]
    finally:
        shutil.rmtree(dossier, ignore_errors=True)
    return segments
