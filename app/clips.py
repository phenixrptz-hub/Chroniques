"""Clips : extrait de la video d'origine, sans perte (la video est copiee telle quelle)."""
import os
import re
import threading
from fractions import Fraction
from pathlib import Path

import moteur
from commun import DONNEES, journal

DOSSIER = DONNEES / "clips"
MAXIMUM = 1800
TAUX = 48000
_verrou = threading.Lock()


def secondes(texte):
    """'1:02:03', '2:03' ou '45' en secondes."""
    m = re.fullmatch(r"\s*(?:(?:(\d+):)?(\d+):)?(\d+(?:[.,]\d+)?)\s*", str(texte))
    if not m:
        raise RuntimeError(f"Heure invalide : « {texte} ». Écris par exemple 0:12:30.")
    return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 + float(m[3].replace(",", "."))


def _video(c):
    return next((s for s in c.streams.video if s.codec_context.name not in ("mjpeg", "png")), None)


def infos(fichier):
    import av
    with av.open(str(fichier)) as c:
        return {"duree": (c.duration or 0) / 1_000_000, "video": _video(c) is not None,
                "pistes": [{"index": i, "nom": s.metadata.get("title") or f"Piste {i + 1}"}
                           for i, s in enumerate(c.streams.audio)]}


class _Mixeur:
    """Assemble les pistes choisies en une seule, lisible partout."""

    def __init__(self, flux):
        import av
        self.graphe = av.filter.Graph()
        self.entrees = {}
        mix = self.graphe.add("amix", f"inputs={len(flux)}:duration=longest:normalize=0")
        for n, s in enumerate(flux):
            cc = s.codec_context
            e = self.graphe.add("abuffer", sample_rate=str(cc.sample_rate), sample_fmt=cc.format.name,
                                channel_layout=cc.layout.name, time_base=f"1/{cc.sample_rate}")
            r = self.graphe.add("aresample", f"{TAUX}:async=1:first_pts=0")
            f = self.graphe.add("aformat", f"sample_fmts=fltp:sample_rates={TAUX}:channel_layouts=stereo")
            e.link_to(r)
            r.link_to(f)
            f.link_to(mix, 0, n)
            self.entrees[s.index] = e
        limite = self.graphe.add("alimiter", "limit=0.95:level=0")
        fmt = self.graphe.add("aformat", f"sample_fmts=fltp:sample_rates={TAUX}:channel_layouts=stereo")
        self.sortie = self.graphe.add("abuffersink")
        mix.link_to(limite)
        limite.link_to(fmt)
        fmt.link_to(self.sortie)
        self.graphe.configure()

    def pousser(self, index, trame):
        self.entrees[index].push(trame)

    def tirer(self):
        import av
        while True:
            try:
                yield self.sortie.pull()
            except (av.BlockingIOError, av.EOFError):
                return


def decouper(source, cible, debut, fin, pistes):
    """Rend le debut reel : la copie commence a l'image cle precedente."""
    import av
    with av.open(str(source)) as c:
        video = _video(c)
        audio = [c.streams.audio[i] for i in pistes if i < len(c.streams.audio)]
        if not video and not audio:
            raise RuntimeError("Choisis au moins une piste audio.")
        origine = (c.start_time or 0) / 1_000_000  # 0 dans le lecteur = debut du fichier
        debut, fin = debut + origine, fin + origine
        c.seek(int(max(0, debut) * 1_000_000), backward=True)
        with av.open(str(cible), "w", format="mp4", options={"movflags": "+faststart"}) as o:
            sv = o.add_stream_from_template(video) if video else None
            sa = o.add_stream("aac", rate=TAUX, layout="stereo", bit_rate=192_000) if audio else None
            mixeur = _Mixeur(audio) if audio else None
            depart = None if video else debut
            retenus, finis = [], set()

            def son(paquet):
                rate = paquet.stream.codec_context.sample_rate
                for t in paquet.decode():
                    if t.time is None or t.time < depart:
                        continue
                    if t.time >= fin:
                        finis.add(paquet.stream.index)
                        return
                    t.pts, t.time_base = round((t.time - depart) * rate), Fraction(1, rate)
                    mixeur.pousser(paquet.stream.index, t)
                for t in mixeur.tirer():
                    o.mux(sa.encode(t))

            for p in c.demux([s for s in (video, *audio) if s]):
                if p.pts is None:
                    continue
                if video and p.stream.index == video.index:
                    t = float(p.pts * p.time_base)
                    if depart is None:
                        if not p.is_keyframe:
                            continue
                        depart = t
                        for q in retenus:
                            son(q)
                        retenus = []
                    if float((p.dts if p.dts is not None else p.pts) * p.time_base) >= fin:
                        finis.add(video.index)
                    elif depart <= t < fin:
                        decalage = round(depart / p.time_base)
                        p.pts -= decalage
                        if p.dts is not None:
                            p.dts -= decalage
                        p.stream = sv
                        o.mux(p)
                elif p.stream.index not in finis:
                    if depart is None:
                        retenus.append(p)
                    else:
                        son(p)
                if len(finis) == len(audio) + bool(video):
                    break
            if depart is None:
                raise RuntimeError("Il n'y a pas d'image à cet endroit de la vidéo.")
            if mixeur:
                for e in mixeur.entrees.values():
                    e.push(None)
                for t in mixeur.tirer():
                    o.mux(sa.encode(t))
                o.mux(sa.encode(None))
    return depart - origine


def creer(ident, titre, debut, fin, pistes):
    debut, fin = secondes(debut), secondes(fin)
    ep = moteur.lire_episode(ident)
    source = Path(ep["fichier"])
    if not source.is_file():
        raise RuntimeError("La vidéo d'origine est introuvable. Clique sur « Retrouver la vidéo ».")
    i = infos(source)
    if i["duree"]:
        fin = min(fin, i["duree"])
    if fin - debut < 1:
        raise RuntimeError("La fin doit être après le début, et avant la fin de la vidéo.")
    if fin - debut > MAXIMUM:
        raise RuntimeError("Un clip dure 30 minutes au maximum.")
    titre = titre.strip() or ep["titre"]
    propre = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", titre).strip(" .")[:80].strip(" .") or "clip"
    heure = moteur.horodatage(debut).replace(":", "-")
    ext = ".mp4" if i["video"] else ".m4a"
    with _verrou:
        DOSSIER.mkdir(parents=True, exist_ok=True)
        base, n = f"{propre} ({heure})", 1
        cible = DOSSIER / (base + ext)
        while cible.exists():
            n += 1
            cible = DOSSIER / f"{base} {n}{ext}"
        tmp = DOSSIER / "en-cours.tmp"
        try:
            decouper(source, tmp, debut, fin, sorted({int(p) for p in pistes}))
            os.replace(tmp, cible)
        except RuntimeError:
            raise
        except Exception as e:
            journal.exception("Clip")
            raise RuntimeError(f"Clip impossible : {e}")
        finally:
            tmp.unlink(missing_ok=True)
        ep = moteur.lire_episode(ident)
        ep.setdefault("clips", []).append(
            {"fichier": cible.name, "titre": titre, "heure": moteur.horodatage(debut),
             "duree": round(fin - debut)})
        moteur.enregistrer_episode(ep)
    journal.info("Clip : %s", cible.name)
    return cible.name


def chemin(ident, nom):
    """Seulement un clip connu de cet episode."""
    if nom not in [c["fichier"] for c in moteur.lire_episode(ident).get("clips", [])]:
        raise RuntimeError("Clip inconnu.")
    return DOSSIER / Path(nom).name


def supprimer(ident, nom):
    with _verrou:
        chemin(ident, nom).unlink(missing_ok=True)
        ep = moteur.lire_episode(ident)
        ep["clips"] = [c for c in ep["clips"] if c["fichier"] != nom]
        moteur.enregistrer_episode(ep)
