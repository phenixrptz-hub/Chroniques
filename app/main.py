import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import webview

import attente
import cartes
import clips
import direct
import maj
import moteur
import transcription
import video
from commun import RACINE, journal, ouvrir_journal, version


class Api:
    def __init__(self):
        self._fenetre = None
        self._etat = {"occupe": False, "message": ""}
        self._fini = {"n": 0}  # derniere analyse terminee
        self._verrou = threading.Lock()
        self._attente = attente.Attente()
        self._maj = ""  # version plus recente trouvee en ligne
        self._direct = None  # episode en cours d'analyse

    def _progres(self, msg):
        self._etat["message"] = msg

    def etat(self):
        d = self._direct
        return {**self._etat, "direct": d.id if d else "", "maj": self._maj, "fini": self._fini, "attente": self._attente.compte()}

    def choisir_fichier(self):
        r = self._fenetre.create_file_dialog(
            webview.FileDialog.OPEN,
            file_types=("Enregistrements (*.mkv;*.mp4;*.mov;*.flv;*.mp3;*.wav;*.m4a)",
                        "Tous les fichiers (*.*)"))
        if not r:
            return None
        chemin = r[0]
        try:
            pistes = transcription.pistes_audio(chemin)
        except Exception as e:
            return {"erreur": f"Fichier illisible : {e}"}
        if not pistes:
            return {"erreur": "Ce fichier n'a aucune piste audio."}
        return {"chemin": chemin, "nom": Path(chemin).name, "pistes": pistes}

    def _reserver(self, message="Démarrage..."):
        with self._verrou:
            if self._etat["occupe"]:
                return False
            self._etat = {"occupe": True, "message": message}
            return True

    def _executer(self, titre, travail):
        """Lance travail() ; l'application doit etre reservee. Rend le message d'erreur."""
        ident = erreur = ""
        try:
            ident = travail()
        except Exception as e:
            journal.exception("Analyse")
            erreur = str(e) or type(e).__name__
        return ident, titre, erreur

    def _liberer(self, ident, titre, erreur):
        self._fini = {"n": self._fini["n"] + 1, "id": ident, "titre": titre, "erreur": erreur}
        self._etat = {"occupe": False, "message": ""}

    # ---------- file d'attente ----------
    def _demarrer(self):
        def verifier():
            try:
                self._maj = (maj.chercher() or {}).get("version", "")
            except Exception as e:
                journal.warning("Recherche de mise a jour : %s", e)

        threading.Thread(target=verifier, daemon=True).start()
        threading.Thread(target=self._surveiller, daemon=True).start()
        threading.Thread(target=self._traiter, daemon=True).start()

    def _surveiller(self):
        while True:
            try:
                self._attente.scruter()
            except Exception:
                journal.exception("Surveillance")
            time.sleep(10)

    def _traiter(self):
        while True:
            time.sleep(1)
            try:
                if not self._attente.compte()["en_file"] or not self._reserver():
                    continue
                e = self._attente.prochain()
                if not e:  # file en pause
                    self._etat = {"occupe": False, "message": ""}
                    continue
                res = self._executer(e["titre"], lambda: self._analyser(e))
                self._direct = None
                self._attente.terminer(e["id"], res[2])
                self._liberer(*res)
            except Exception:
                journal.exception("File d'attente")
                self._etat = {"occupe": False, "message": ""}

    def _analyser(self, e):
        reglages = moteur.lire_reglages()
        ident, ep = e["episode"], None
        if ident and moteur.chemin_episode(ident).exists():
            ep = moteur.lire_episode(ident)
        if not ep or ep.get("etat") == "transcription":
            if not Path(e["chemin"]).is_file():
                raise RuntimeError("Fichier introuvable : il a été déplacé ou supprimé.")
            ident = ep["id"] if ep else moteur.nouvel_id()
            # L'episode existe des le debut ; "etat" est retire quand le texte est complet.
            ep = {"id": ident, "titre": e["titre"], "fichier": e["chemin"],
                  "date": time.strftime("%d/%m/%Y"), "segments": [], "recap": None,
                  "cree": moteur.date_fichier(e["chemin"]),
                  "etat": "transcription"}
            moteur.enregistrer_episode(ep)
            self._attente.noter_episode(e["id"], ident, False)
            self._direct = direct.Direct(ident)
            try:
                segments = moteur.transcrire(
                    e["chemin"], [p for p in e["pistes"] if p["coche"]],
                    reglages, self._progres, self._direct)
            except Exception:
                self._direct.sauver()
                raise
            ep["segments"] = segments
            del ep["etat"]
            moteur.enregistrer_episode(ep)
            self._attente.noter_episode(e["id"], ident, True)
        else:
            self._direct = direct.Direct(ident, ep["segments"])
        self._resumer(ident, reglages, self._direct)
        return ident

    def direct(self, ident, tour, n, m):
        """Nouveautes de l'episode en cours, ou None s'il n'est plus en cours."""
        d = self._direct
        return d.depuis(tour, n, m) if d and d.id == ident else None

    def supprimer_incomplet(self, ident):
        d = self._direct
        if (d and d.id == ident) or moteur.lire_episode(ident).get("etat") != "transcription":
            return False
        moteur.chemin_episode(ident).unlink()
        return True

    def analyser(self, chemin, titre, pistes):
        return self._attente.ajouter(chemin, titre, pistes)

    def attente(self):
        return self._attente.vue()

    def ajouter_dossier(self):
        r = self._fenetre.create_file_dialog(webview.FileDialog.FOLDER)
        if not r:
            return None
        chemin = r if isinstance(r, str) else r[0]
        try:
            return {"chemin": chemin, "presents": self._attente.ajouter_dossier(chemin)}
        except Exception as e:
            return {"erreur": str(e)}

    def retirer_dossier(self, dossier):
        self._attente.retirer_dossier(dossier)

    def proposer_anciens(self, dossier):
        self._attente.proposer_anciens(dossier)

    def valider(self, ident, titre, pistes):
        return self._attente.valider(ident, titre, pistes)

    def retirer(self, ident):
        return self._attente.retirer(ident)

    def reessayer(self, ident):
        return self._attente.reessayer(ident)

    def pause(self, oui):
        self._attente.pause(oui)

    def _resumer(self, ident, reglages, suivi=None):
        ep = moteur.lire_episode(ident)
        recap = moteur.resumer(ep["segments"], reglages, self._progres, suivi)
        ep = moteur.lire_episode(ident)
        ep["recap"] = recap
        moteur.enregistrer_episode(ep)

    # ---------- clips ----------
    def clip_infos(self, ident):
        fichier = moteur.lire_episode(ident)["fichier"]
        try:
            return {"ok": True, "chemin": fichier, "url": video.adresse(ident),
                    "taille": os.path.getsize(fichier), **clips.infos(fichier)}
        except Exception:
            return {"ok": False, "chemin": fichier}

    def clip_creer(self, ident, titre, debut, fin, pistes):
        try:
            return {"nom": clips.creer(ident, titre, debut, fin, pistes)}
        except Exception as e:
            return {"erreur": str(e)}

    def clip_ouvrir(self, ident, nom, dossier):
        chemin = clips.chemin(ident, nom)
        if not chemin.is_file():
            return "Ce clip n'est plus dans le dossier."
        if dossier:
            subprocess.Popen(f'explorer /select,"{chemin}"')
        else:
            os.startfile(str(chemin))
        return ""

    def clip_adresse(self, ident, nom):
        return video.adresse(ident, nom) if clips.chemin(ident, nom).is_file() else ""

    def ouvrir_original(self, ident):
        fichier = Path(moteur.lire_episode(ident)["fichier"])
        if fichier.is_file():
            os.startfile(str(fichier))

    def montrer_original(self, ident):
        fichier = Path(moteur.lire_episode(ident)["fichier"])
        if fichier.is_file():
            subprocess.Popen(f'explorer /select,"{fichier}"')

    def clip_supprimer(self, ident, nom):
        try:
            clips.supprimer(ident, nom)
            return ""
        except Exception as e:
            return f"Échec : {e}"

    def retrouver_video(self, ident):
        r = self._fenetre.create_file_dialog(webview.FileDialog.OPEN)
        if not r:
            return False
        ep = moteur.lire_episode(ident)
        ep["fichier"] = r[0]
        ep["cree"] = moteur.date_nom(r[0]) or ep.get("cree") or moteur.date_fichier(r[0])
        moteur.enregistrer_episode(ep)
        return True

    def refaire_resume(self, ident):
        if not self._reserver():
            return False

        def travail():
            self._resumer(ident, moteur.lire_reglages())
            return ident

        threading.Thread(target=lambda: self._liberer(*self._executer("Résumé", travail)),
                         daemon=True).start()
        return True

    def episodes(self):
        d = self._direct
        en_cours = d.id if d else ""
        liste = [{"id": e["id"], "numero": n, "titre": e["titre"],
                 "date": time.strftime("%d/%m/%Y %H:%M", time.localtime(moteur.enregistre_le(e))),
                 "direct": e["id"] == en_cours, "incomplet": e.get("etat") == "transcription"}
                for n, e in enumerate(moteur.tous_les_episodes(), 1)]
        return liste if moteur.lire_reglages()["ordre"] == "ancien" else liste[::-1]

    def changer_ordre(self):
        ordre = "recent" if moteur.lire_reglages()["ordre"] == "ancien" else "ancien"
        moteur.ecrire_reglages({"ordre": ordre})
        return ordre

    def episode(self, ident):
        ep = moteur.lire_episode(ident)
        for s in ep["segments"]:
            s["heure"] = moteur.horodatage(s["t"])
        ep["texte"] = moteur.texte_recap(ep)
        d = self._direct
        ep["direct"] = bool(d and d.id == ident)
        return ep

    def enregistrer_recap(self, ident, titre, en_bref, a_suivre):
        ep = moteur.lire_episode(ident)
        ep["titre"] = titre
        if ep["recap"]:
            ep["recap"].update(en_bref=en_bref, a_suivre=a_suivre)
        moteur.enregistrer_episode(ep)

    def renommer(self, ancien, nouveau):
        if self._etat["occupe"]:
            return -1
        return moteur.renommer(ancien, nouveau)

    def chercher(self, mot):
        return moteur.chercher(mot)

    def noms_trouves(self):
        return moteur.noms_trouves()

    def personnages(self):
        return {"liste": moteur.personnages(), "retires": moteur.personnages_retires()}

    def etats(self):
        return moteur.ETATS

    def personnage(self, nom):
        return moteur.fiche_personnage(nom)

    def modifier_personnage(self, ancien, nouveau, etat, info, tel=None, alias=None,
                            entreprise=None, grade=None):
        if self._etat["occupe"] and ancien != nouveau.strip():
            return {"erreur": "Attends la fin de l’analyse pour changer un nom."}
        try:
            return {"nom": moteur.modifier_personnage(ancien, nouveau, etat, info, tel, alias,
                                                      entreprise, grade)}
        except RuntimeError as e:
            return {"erreur": str(e)}

    def fusionner(self, principal, autre):
        try:
            return {"nom": moteur.fusionner_personnages(principal, autre)}
        except RuntimeError as e:
            return {"erreur": str(e)}

    def retirer_personnage(self, nom):
        moteur.retirer_personnage(nom)

    def remettre_personnage(self, nom):
        moteur.remettre_personnage(nom)

    def annuler_corrections(self, nom):
        moteur.annuler_corrections(nom)

    def reglages(self):
        return moteur.lire_reglages()

    def enregistrer_reglages(self, r):
        moteur.ecrire_reglages(r)

    def cartes(self):
        liste = cartes.lister()
        auto = cartes.choisir("auto", liste)
        return {"auto": auto["nom"] if auto else "processeur",
                "liste": [{"cle": cartes.cle(c),
                           "nom": c["nom"] + (" (intégrée)" if c["integree"] else "")}
                          for c in liste]}

    def version(self):
        return version()

    def chercher_maj(self):
        try:
            neuve = maj.chercher()
        except Exception as e:
            return {"erreur": str(e)}
        self._maj = neuve["version"] if neuve else ""
        return {"version": self._maj, "notes": neuve["notes"] if neuve else ""}

    def _installer_maj(self, installer):
        if not self._reserver("Mise à jour..."):
            return {"erreur": "Attends la fin de l'analyse."}
        try:
            # reste occupe jusqu'au redemarrage : la file ne doit pas repartir entre-temps
            return {"version": installer()}
        except Exception as e:
            journal.exception("Mise a jour")
            self._etat = {"occupe": False, "message": ""}
            return {"erreur": str(e)}

    def mettre_a_jour_en_ligne(self):
        return self._installer_maj(lambda: maj.installer_en_ligne(self._progres))

    def mettre_a_jour(self):
        if self._etat["occupe"]:
            return {"erreur": "Attends la fin de l'analyse."}
        r = self._fenetre.create_file_dialog(webview.FileDialog.OPEN,
                                             file_types=("Mise à jour (*.zip)",))
        if not r:
            return None
        return self._installer_maj(lambda: maj.installer(r[0]))

    def redemarrer(self):
        os.startfile(str(RACINE / "Chroniques.bat"))
        self._fenetre.destroy()

    def discord(self, ident):
        try:
            ep = moteur.lire_episode(ident)
            moteur.envoyer_discord(moteur.texte_recap(ep), moteur.lire_reglages()["webhook"])
            return "Envoyé sur Discord."
        except Exception as e:
            return f"Échec : {e}"


if __name__ == "__main__":
    ouvrir_journal()
    if sys.stderr is None:  # pythonw n'a pas de console
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    journal.info("Chroniques %s", version())
    api = Api()
    api._fenetre = webview.create_window(
        "Chroniques", str(Path(__file__).parent / "ui" / "index.html"),
        js_api=api, width=1100, height=760, min_size=(800, 560))
    try:
        moteur.dater_episodes()
    except Exception:
        journal.exception("Dates des episodes")
    video.demarrer()
    api._demarrer()
    webview.start()
    transcription.arreter()
