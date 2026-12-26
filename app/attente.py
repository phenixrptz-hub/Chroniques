"""Dossiers surveilles et file d'attente. Rien n'est analyse sans validation."""
import copy
import json
import os
import sys
import threading
from pathlib import Path

import moteur
import transcription
from commun import DONNEES, journal

EXTENSIONS = {".mkv", ".mp4", ".mov", ".flv", ".ts", ".mp3", ".wav", ".m4a"}
VALIDER, FILE, COURS, ERREUR = "a_valider", "en_file", "en_cours", "erreur"


def libre(chemin):
    """Vrai si aucun programme (OBS...) n'a le fichier ouvert."""
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    # lecture seule, sans partage : refuse si le fichier est deja ouvert ailleurs
    h = k.CreateFileW(str(chemin), 0x80000000, 0, None, 3, 0, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        return False
    k.CloseHandle(h)
    return True


def _cle(chemin, st):
    return f"{str(chemin).lower()}|{st.st_size}|{int(st.st_mtime)}"


def _enregistrements(dossier):
    """Rend {chemin: stat}. Leve OSError si le dossier est inaccessible."""
    res = {}
    with os.scandir(dossier) as entrees:
        for e in entrees:
            if Path(e.name).suffix.lower() in EXTENSIONS and e.is_file():
                try:
                    res[e.path] = os.stat(e.path)
                except OSError:
                    pass
    # du plus ancien au plus recent, pour les proposer dans l'ordre
    return dict(sorted(res.items(), key=lambda x: min(
        getattr(x[1], "st_birthtime", x[1].st_ctime), x[1].st_mtime)))


class Attente:
    def __init__(self, chemin=None):
        self._chemin = Path(chemin or DONNEES / "attente.json")
        self._verrou = threading.RLock()
        self._vus = {}  # taille et date au passage precedent
        self.revision = 0
        self._d = {"dossiers": [], "connus": [], "elements": [], "pistes": {},
                   "pause": False, "numero": 0}
        if self._chemin.exists():
            try:
                self._d.update(json.loads(self._chemin.read_text(encoding="utf-8")))
            except ValueError:
                journal.exception("attente.json illisible")
        for e in self._d["elements"]:
            if e["etat"] == COURS:
                e.update(etat=ERREUR, erreur="Interrompu par la fermeture de Chroniques.")

    def _sauver(self):
        self.revision += 1
        moteur._ecrire(self._chemin, self._d)

    def _trouver(self, ident, *etats):
        return next((e for e in self._d["elements"] if e["id"] == ident and e["etat"] in etats), None)

    def _nouveau(self, chemin, pistes, etat, **plus):
        self._d["numero"] += 1
        e = {"id": str(self._d["numero"]), "chemin": str(chemin), "nom": Path(chemin).name,
             "titre": Path(chemin).stem, "pistes": pistes, "etat": etat, "erreur": "",
             "episode": "", **plus}
        self._d["elements"].append(e)
        return e

    def _habitudes(self, pistes):
        """Reprend les noms et les cases du dernier enregistrement qui a autant de pistes."""
        memo = self._d["pistes"].get(str(len(pistes)))
        return [{**p, "coche": True, **(memo[i] if memo else {})} for i, p in enumerate(pistes)]

    # ---------- dossiers ----------
    def ajouter_dossier(self, dossier):
        """Les fichiers deja presents ne sont pas proposes. Rend leur nombre."""
        dossier = os.path.normpath(dossier)
        presents = _enregistrements(dossier)
        with self._verrou:
            if dossier.lower() in (d.lower() for d in self._d["dossiers"]):
                raise RuntimeError("Ce dossier est déjà surveillé.")
            self._d["dossiers"].append(dossier)
            connus = set(self._d["connus"])
            self._d["connus"] += [c for p, s in presents.items() if (c := _cle(p, s)) not in connus]
            self._sauver()
        return len(presents)

    def retirer_dossier(self, dossier):
        with self._verrou:
            self._d["dossiers"] = [d for d in self._d["dossiers"] if d != dossier]
            self._d["elements"] = [e for e in self._d["elements"] if not (
                e["etat"] == VALIDER and os.path.dirname(e["chemin"]) == dossier)]
            self._sauver()

    def proposer_anciens(self, dossier):
        """Propose aussi ce qui etait deja dans le dossier."""
        with self._verrou:
            debut = os.path.join(dossier, "").lower()
            en_liste = {e["chemin"].lower() for e in self._d["elements"]}
            self._d["connus"] = [c for c in self._d["connus"] if not (
                c.startswith(debut) and c.rsplit("|", 2)[0] not in en_liste)]
            self._sauver()

    def scruter(self):
        """Un passage. Un fichier est propose s'il n'a pas bouge depuis le passage precedent."""
        with self._verrou:
            dossiers = list(self._d["dossiers"])
            connus = set(self._d["connus"])
        vus = {}
        for dossier in dossiers:
            try:
                presents = _enregistrements(dossier)
            except OSError:
                continue  # disque debranche : on reessaiera
            for chemin, st in presents.items():
                cle = _cle(chemin, st)
                if cle in connus or not st.st_size:
                    continue
                vus[chemin] = cle
                if self._vus.get(chemin) != cle or not libre(chemin):
                    continue
                erreur, pistes = "", []
                try:
                    pistes = transcription.pistes_audio(chemin)
                    if not pistes:
                        erreur = "Ce fichier n'a aucune piste audio."
                except Exception as e:
                    erreur = f"Fichier illisible : {e}"
                with self._verrou:
                    if cle in self._d["connus"] or dossier not in self._d["dossiers"]:
                        continue
                    self._d["connus"].append(cle)
                    self._nouveau(chemin, self._habitudes(pistes),
                                  ERREUR if erreur else VALIDER, erreur=erreur)
                    self._sauver()
                    journal.info("Nouveau fichier : %s %s", chemin, erreur)
            with self._verrou:  # fichier supprime avant validation
                partis = [e for e in self._d["elements"] if e["etat"] == VALIDER
                          and os.path.dirname(e["chemin"]) == dossier
                          and not os.path.exists(e["chemin"])]
                if partis:
                    self._d["elements"] = [e for e in self._d["elements"] if e not in partis]
                    self._sauver()
        self._vus = vus

    # ---------- file ----------
    def ajouter(self, chemin, titre, pistes):
        """Fichier choisi a la main : il est valide d'office."""
        with self._verrou:
            memes = [e for e in self._d["elements"] if e["chemin"].lower() == str(chemin).lower()]
            if any(e["etat"] in (FILE, COURS) for e in memes):
                return False
            self._d["elements"] = [e for e in self._d["elements"] if e not in memes]
            e = self._nouveau(chemin, [{**p, "coche": True} for p in pistes], FILE)
            e["titre"] = titre.strip() or e["titre"]
            try:
                cle = _cle(chemin, os.stat(chemin))
                if cle not in self._d["connus"]:
                    self._d["connus"].append(cle)
            except OSError:
                pass
            self._sauver()
            return True

    def valider(self, ident, titre, pistes):
        """pistes : toutes les pistes, avec coche et nom."""
        with self._verrou:
            e = self._trouver(ident, VALIDER)
            if not e or not any(p["coche"] for p in pistes):
                return False
            e.update(titre=titre.strip() or e["titre"], etat=FILE,
                     pistes=[{"index": p["index"], "nom": p["nom"], "coche": bool(p["coche"])}
                             for p in pistes])
            self._d["pistes"][str(len(pistes))] = [
                {"nom": p["nom"], "coche": p["coche"]} for p in e["pistes"]]
            self._d["elements"].remove(e)  # en dernier dans la file
            self._d["elements"].append(e)
            self._sauver()
            return True

    def retirer(self, ident):
        with self._verrou:
            e = self._trouver(ident, VALIDER, FILE, ERREUR)
            if e:
                self._d["elements"].remove(e)
                self._sauver()
            return bool(e)

    def reessayer(self, ident):
        with self._verrou:
            e = self._trouver(ident, ERREUR)
            if not e:
                return False
            if not e["pistes"]:  # le fichier etait illisible
                try:
                    pistes = transcription.pistes_audio(e["chemin"])
                except Exception:
                    return False
                if not pistes:
                    return False
                e.update(pistes=self._habitudes(pistes), etat=VALIDER, erreur="")
            else:
                e.update(etat=FILE, erreur="")
            self._sauver()
            return True

    def pause(self, oui):
        with self._verrou:
            self._d["pause"] = bool(oui)
            self._sauver()

    def prochain(self):
        """Prend le premier element valide, ou None."""
        with self._verrou:
            if self._d["pause"]:
                return None
            e = next((e for e in self._d["elements"] if e["etat"] == FILE), None)
            if e:
                e["etat"] = COURS
                self._sauver()
            return copy.deepcopy(e)

    def noter_episode(self, ident, episode, transcrit):
        """transcrit : en cas d'erreur, seul le resume sera refait."""
        with self._verrou:
            e = self._trouver(ident, COURS)
            if e:
                e.update(episode=episode, transcrit=transcrit)
                self._sauver()

    def terminer(self, ident, erreur=""):
        with self._verrou:
            e = self._trouver(ident, COURS)
            if e and erreur:
                e.update(etat=ERREUR, erreur=erreur)
            elif e:
                self._d["elements"].remove(e)
            self._sauver()

    def vue(self):
        with self._verrou:
            d = copy.deepcopy({k: self._d[k] for k in ("elements", "pause")})
            dossiers = list(self._d["dossiers"])
        d["dossiers"] = [{"chemin": x, "ok": os.path.isdir(x)} for x in dossiers]
        return d

    def compte(self):
        with self._verrou:
            etats = [e["etat"] for e in self._d["elements"]]
            return {"revision": self.revision, "a_valider": etats.count(VALIDER),
                    "en_file": etats.count(FILE)}
