"""Chemins, version et journal, partages par toute l'application."""
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
DONNEES = RACINE / "donnees"
MODELES = RACINE / "modeles"
BIN = Path(__file__).resolve().parent / "bin"
SANS_FENETRE = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW

journal = logging.getLogger("chroniques")


def version():
    try:
        return (RACINE / "version.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return "0"


def ouvrir_journal():
    if journal.handlers:
        return
    DONNEES.mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(DONNEES / "journal.log", maxBytes=1_000_000,
                            backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    journal.addHandler(h)
    journal.setLevel(logging.INFO)
