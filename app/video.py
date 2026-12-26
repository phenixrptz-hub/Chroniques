"""Petit serveur local qui donne les videos au lecteur de l'application, et a elle seule."""
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

import clips
import moteur
from commun import journal

TYPES = {".mp4": "video/mp4", ".mov": "video/mp4", ".m4a": "audio/mp4", ".mkv": "video/x-matroska",
         ".mp3": "audio/mpeg", ".wav": "audio/wav"}
BLOC = 8 << 20  # une reponse courte ne garde pas le fichier ouvert : il reste supprimable
_cle = secrets.token_urlsafe(24)
_port = 0


def _fichier(chemin):
    m = re.fullmatch(r"/([\w-]+)/(episode|clip)/([0-9-]+)(?:/([^/?]+))?", chemin)
    if not m or not secrets.compare_digest(m[1], _cle):
        return None
    if m[2] == "clip":
        return clips.chemin(m[3], unquote(m[4] or ""))
    return Path(moteur.lire_episode(m[3])["fichier"])


class _Requete(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _vide(self, code, taille=None):
        self.send_response(code)
        if taille is not None:
            self.send_header("Content-Range", f"bytes */{taille}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            f = _fichier(self.path)
            if not f or not f.is_file():
                return self._vide(404)
            taille = f.stat().st_size
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "bytes=0-"))
            if not m or not (m[1] or m[2]):
                return self._vide(416, taille)
            if m[1]:
                debut, fin = int(m[1]), int(m[2] or taille - 1)
            else:
                debut, fin = max(0, taille - int(m[2])), taille - 1
            fin = min(fin, taille - 1, debut + BLOC - 1)
            if debut > fin:
                return self._vide(416, taille)
            with open(f, "rb") as flux:
                flux.seek(debut)
                donnees = flux.read(fin - debut + 1)
            self.send_response(206)
            self.send_header("Content-Type", TYPES.get(f.suffix.lower(), "application/octet-stream"))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {debut}-{debut + len(donnees) - 1}/{taille}")
            self.send_header("Content-Length", str(len(donnees)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(donnees)
        except ConnectionError:
            self.close_connection = True  # le lecteur a saute ailleurs
        except Exception:
            journal.exception("Lecture video")
            self.close_connection = True


def demarrer():
    global _port
    serveur = ThreadingHTTPServer(("127.0.0.1", 0), _Requete)
    serveur.daemon_threads = True
    _port = serveur.server_port
    threading.Thread(target=serveur.serve_forever, daemon=True).start()


def adresse(ident, clip=""):
    base = f"http://127.0.0.1:{_port}/{_cle}/"
    return f"{base}clip/{ident}/{quote(clip, safe='')}" if clip else f"{base}episode/{ident}"
