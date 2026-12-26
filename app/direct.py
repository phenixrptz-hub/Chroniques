"""Suivi en direct de l'episode en cours : texte et moments, gardes sur le disque au fur et a mesure."""
import threading
import time

import moteur
from commun import journal


class Direct:
    def __init__(self, ident, segments=()):
        self.id = ident
        self._verrou = threading.Lock()
        self._segments = list(segments)
        self._moments = []
        self._tour = 0  # change quand du texte deja montre est retire
        self._sauve = time.monotonic()

    def segment(self, s):
        with self._verrou:
            self._segments.append(s)
        if time.monotonic() - self._sauve > 15:
            self.sauver()

    def recommencer(self, piste):
        """La piste repart de zero (carte graphique en echec)."""
        with self._verrou:
            self._segments = [s for s in self._segments if s["piste"] != piste]
            self._tour += 1

    def moments(self, liste):
        with self._verrou:
            self._moments = list(liste)

    def sauver(self):
        """Ecrit le texte deja obtenu, si la transcription n'est pas finie."""
        self._sauve = time.monotonic()
        try:
            with self._verrou:
                segments = sorted(self._segments, key=lambda s: s["t"])
            ep = moteur.lire_episode(self.id)
            if ep.get("etat") == "transcription":
                ep["segments"] = segments
                moteur.enregistrer_episode(ep)
        except OSError:
            journal.exception("Sauvegarde en direct")

    def depuis(self, tour, n, m):
        """Ce qui est nouveau depuis n segments et m moments."""
        with self._verrou:
            if tour != self._tour:
                n = 0
            return {"tour": self._tour, "debut": n,
                    "segments": [{**s, "heure": moteur.horodatage(s["t"])}
                                 for s in self._segments[n:]],
                    "moments": self._moments[m:]}
