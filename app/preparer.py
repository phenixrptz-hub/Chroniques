"""Appele par Chroniques.bat : telecharge les modeles manquants avant d'ouvrir l'application."""
import sys

import composants
import moteur
from commun import journal, ouvrir_journal


def afficher(msg):
    print("\r" + msg.ljust(76), end="", flush=True)


def main():
    sys.stdout.reconfigure(errors="replace")
    ouvrir_journal()
    r = moteur.lire_reglages()
    ok = True
    for nom, action in (
            ("transcription", lambda: composants.modele_whisper(r["modele_whisper"], afficher)),
            ("résumé", lambda: composants.ollama_pret(r["modele_ia"], afficher))):
        try:
            action()
            afficher(f"Modèle de {nom} : prêt.")
            print()
        except Exception as e:
            journal.exception("Preparation : %s", nom)
            print(f"\nModèle de {nom} : {e}")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
