"""Moteur de Chroniques : resume, stockage, recherche, Discord."""
import datetime
import difflib
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request

import composants
import transcription
from commun import DONNEES, version

EPISODES = DONNEES / "episodes"
REGLAGES = DONNEES / "reglages.json"
PERSOS = DONNEES / "personnages.json"  # corrections faites a la main
ETATS = ("en vie", "mort", "en cavale", "parti de la ville", "inconnu")
SAISIS = ("tel", "entreprise", "grade")  # remplis a la main seulement
ANCIENS_ETATS = {"vivant": "en vie", "en fuite": "en cavale"}  # avant la 2.5.1
DEFAUTS = {"modele_whisper": "turbo", "modele_ia": "qwen3.5:9b",
           "carte": "auto", "ordre": "ancien", "webhook": "", "noms": ""}


# ---------- stockage ----------
_verrou = threading.Lock()


def _patienter(action):
    """Sous Windows, un fichier peut etre occupe un instant (antivirus, lecture en cours)."""
    for essai in range(40):
        try:
            return action()
        except PermissionError:
            if essai == 39:
                raise
            time.sleep(0.05)


def _ecrire(chemin, objet):
    texte = json.dumps(objet, ensure_ascii=False, indent=1)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    tmp = chemin.with_suffix(".tmp")
    with _verrou:
        _patienter(lambda: tmp.write_text(texte, encoding="utf-8"))
        _patienter(lambda: os.replace(tmp, chemin))


def _lire(chemin):
    return json.loads(_patienter(lambda: chemin.read_text(encoding="utf-8")))


def lire_reglages():
    r = dict(DEFAUTS)
    if REGLAGES.exists():
        r.update(_lire(REGLAGES))
    return r


def ecrire_reglages(nouveaux):
    r = lire_reglages()
    r.update({k: str(v).strip() for k, v in nouveaux.items() if k in DEFAUTS})
    _ecrire(REGLAGES, r)
    return r


def chemin_episode(ident):
    if not re.fullmatch(r"[0-9\-]+", ident):
        raise ValueError("Identifiant invalide")
    return EPISODES / f"{ident}.json"


def lire_episode(ident):
    return _lire(chemin_episode(ident))


def enregistrer_episode(ep):
    _ecrire(chemin_episode(ep["id"]), ep)


def tous_les_episodes():
    if not EPISODES.exists():
        return []
    eps = [_lire(p) for p in EPISODES.glob("*.json")]
    return sorted(eps, key=lambda e: (enregistre_le(e), e["id"]))  # du plus ancien au plus recent


DATE_NOM = re.compile(r"(?<!\d)(20\d\d)[-_.]?(\d\d)[-_.]?(\d\d)(?:[ T_.-]+)"
                      r"(\d\d)[-_.h]?(\d\d)(?:[-_.m]?(\d\d))?(?!\d)")


def date_nom(chemin):
    """Date ecrite dans le nom par OBS (2026-09-21 17-05-21.mkv), sinon None."""
    m = DATE_NOM.search(os.path.basename(chemin))
    if not m:
        return None
    try:
        t = datetime.datetime(*(int(x or 0) for x in m.groups())).timestamp()
    except (ValueError, OSError):
        return None
    return t if t < time.time() + 86400 else None


def date_fichier(chemin):
    """Date de debut d'une video : celle de son nom, sinon celle du fichier. None si inconnue."""
    t = date_nom(chemin)
    if t:
        return t
    try:
        st = os.stat(chemin)
    except OSError:
        return None
    # Une copie recoit une nouvelle date de creation mais garde sa date de modification.
    return min(getattr(st, "st_birthtime", st.st_ctime), st.st_mtime)


def enregistre_le(ep):
    if ep.get("cree"):
        return ep["cree"]
    try:  # video disparue avant la version 2.4 : date de l'analyse
        return time.mktime(time.strptime(ep["id"][:15], "%Y%m%d-%H%M%S"))
    except ValueError:
        return 0


def dater_episodes():
    """Date les episodes des versions precedentes. La date du nom passe avant celle du fichier."""
    for ep in tous_les_episodes():
        cree = date_nom(ep["fichier"]) or ep.get("cree") or date_fichier(ep["fichier"])
        if cree and cree != ep.get("cree"):
            ep["cree"] = cree
            enregistrer_episode(ep)


def nouvel_id():
    base = time.strftime("%Y%m%d-%H%M%S")
    ident, n = base, 1
    while chemin_episode(ident).exists():
        n += 1
        ident = f"{base}-{n}"
    return ident


def horodatage(s):
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


# ---------- transcription ----------
def fusionner(segments):
    """Trie par heure et retire les doublons (piste mixee + pistes separees)."""
    segments = sorted(segments, key=lambda s: (s["t"], s["piste"]))
    gardes = []
    for s in segments:
        double = None
        for i in range(len(gardes) - 1, max(-1, len(gardes) - 15), -1):
            g = gardes[i]
            if g["piste"] != s["piste"] and abs(g["t"] - s["t"]) < 4 and difflib.SequenceMatcher(
                    None, g["texte"].lower(), s["texte"].lower()).ratio() > 0.75:
                double = i
                break
        if double is None:
            gardes.append(s)
        elif s["piste"] > gardes[double]["piste"]:
            gardes[double] = s  # la piste separee dit mieux qui parle
    return gardes


def transcrire(fichier, pistes, reglages, progres, direct=None):
    return fusionner(transcription.transcrire(fichier, pistes, reglages, progres, direct))


# ---------- resume ----------
def _appel_ollama(modele, consigne, texte, schema, dernier=False):
    corps = {"model": modele, "stream": False, "think": False, "format": schema,
             # apres le dernier appel, la carte graphique est liberee
             "keep_alive": 0 if dernier else "10m",
             "options": {"num_ctx": 8192, "temperature": 0.2},
             "messages": [{"role": "system", "content": consigne},
                          {"role": "user", "content": texte}]}
    req = urllib.request.Request(composants.OLLAMA + "/api/chat", json.dumps(corps).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1800) as r:
            return json.loads(json.load(r)["message"]["content"])
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"Ollama a refusé ({e.code}) : {detail}")
    except json.JSONDecodeError:
        raise RuntimeError("L'IA a rendu un résumé illisible. Clique sur « Faire le résumé ».")
    except OSError:
        raise RuntimeError("Ollama ne répond plus. Clique sur « Faire le résumé » pour réessayer.")


def _liste(props):
    return {"type": "array", "items": {"type": "object", "properties": props,
                                       "required": list(props)}}


TXT = {"type": "string"}
SCHEMA_NOTES = {"type": "object", "required": ["moments", "personnages"], "properties": {
    "moments": _liste({"heure": TXT, "fait": TXT}),
    "personnages": _liste({"nom": TXT, "info": TXT,
                           "etat": {"type": "string", "enum": list(ETATS)}})}}
SCHEMA_RECAP = {"type": "object", "required": ["titre", "en_bref", "intrigues", "a_suivre"],
                "properties": {"titre": TXT, "en_bref": TXT, "a_suivre": TXT,
                               "intrigues": {"type": "array", "items": TXT}}}
REGLE = ("Tu travailles sur la transcription automatique d'une session de jeu de role (GTA RP). "
         "Reponds en francais. N'invente rien : uniquement ce qui est dit. "
         "La transcription contient des erreurs et des blagues hors jeu a ignorer. ")


def decouper(segments, maximum=9000):
    bloc, n = [], 0
    for s in segments:
        ligne = f"[{horodatage(s['t'])}] {s['qui']} : {s['texte']}"
        if bloc and n + len(ligne) > maximum:
            yield "\n".join(bloc)
            bloc, n = [], 0
        bloc.append(ligne)
        n += len(ligne) + 1
    if bloc:
        yield "\n".join(bloc)


def resumer(segments, reglages, progres, direct=None):
    if not segments:
        raise RuntimeError("Aucune parole détectée dans les pistes choisies.")
    modele = reglages["modele_ia"]
    composants.ollama_pret(modele, progres)
    noms = f"Noms connus : {reglages['noms']}. " if reglages.get("noms") else ""
    moments, persos = [], {}
    blocs = list(decouper(segments))
    for i, bloc in enumerate(blocs, 1):
        progres(f"Résumé : partie {i}/{len(blocs)}")
        r = _appel_ollama(modele, REGLE + noms +
                          "Releve au maximum 4 moments importants (heure copiee telle quelle) "
                          "et les personnages cites. Pour 'etat', mets 'inconnu' sauf si la "
                          "transcription le dit clairement : 'mort' si on dit qu'il est mort, "
                          "'en cavale' s'il est recherche et se cache, 'parti de la ville' s'il a "
                          "quitte la ville, 'en vie' s'il parle ou agit dans la scene. "
                          "Etre seulement cite ne suffit pas : c'est 'inconnu'.", bloc, SCHEMA_NOTES)
        moments += r.get("moments", [])
        if direct:
            direct.moments(moments)
        for p in r.get("personnages", []):
            if p.get("nom"):
                ancien = persos.get(p["nom"].lower())
                if ancien and p["etat"] == "inconnu":
                    p["etat"] = ancien["etat"]
                persos[p["nom"].lower()] = p
    progres("Résumé : rédaction finale")
    notes = [f"{m['heure']} {m['fait']}" for m in moments]
    while len("\n".join(notes)) > 12000:  # reste dans la memoire du modele
        notes = notes[::2]
    final = _appel_ollama(modele, REGLE + noms +
                          "A partir de ces notes, ecris : un titre court, un resume 'en_bref' "
                          "de 3 a 5 phrases, les intrigues en cours et ce qui est 'a_suivre'.",
                          "\n".join(notes), SCHEMA_RECAP, dernier=True)
    final["moments"] = moments
    final["personnages"] = list(persos.values())
    return final


# ---------- corrections, recherche, partage ----------
def renommer(ancien, nouveau):
    """Corrige un nom dans tous les episodes. Retourne le nombre de remplacements."""
    ancien, nouveau = ancien.strip(), nouveau.strip()
    if not ancien or not nouveau:
        return 0
    cherche = re.escape(ancien)
    if ancien.lower() in nouveau.lower():  # Alan -> Alan Smith : ne pas ecrire « Alan Smith Smith »
        cherche = f"{re.escape(nouveau)}|{cherche}"
    motif = re.compile(rf"(?<!\w)(?:{cherche})(?!\w)", re.IGNORECASE)
    total = 0

    def mettre(m):
        nonlocal total
        total += m[0] != nouveau
        return nouveau

    def passer(v):
        if isinstance(v, str):
            return motif.sub(mettre, v)
        if isinstance(v, list):
            return [passer(x) for x in v]
        if isinstance(v, dict):
            return {k: (x if k in ("id", "fichier", "date", "heure", "etat") else passer(x)) for k, x in v.items()}
        return v

    for ep in tous_les_episodes():
        enregistrer_episode(passer(ep))
    # les corrections faites a la main suivent le nouveau nom
    avant, apres = _corrections(), {}
    liens = _liens(avant)
    for cle, c in avant.items():
        nom = motif.sub(lambda _: nouveau, c["nom"])
        if nom == c["nom"]:
            apres[cle] = c
    for c in avant.values():
        nom = motif.sub(lambda _: nouveau, c["nom"])
        cle = nom.lower()
        if liens.get(cle) in apres:
            cle = liens[cle]
        reste = apres.setdefault(cle, {**c, "nom": nom})
        if reste.get("alias") or c.get("alias"):
            reste["alias"] = _sans_double(reste.get("alias", []) + c.get("alias", []), cle)
        # deux fiches reunies : le numero et le poste (entreprise + grade) completent les vides
        poste = any(reste.get(k) for k in ("entreprise", "grade"))
        for k in SAISIS:
            if c.get(k) and (k == "tel" or not poste):
                reste.setdefault(k, c[k])
    if apres != avant:
        _ecrire(PERSOS, apres)
    return total


def chercher(mot):
    mot = mot.strip().lower()
    res = []
    for ep in reversed(tous_les_episodes()):
        for s in ep.get("segments", []):
            if mot and mot in s["texte"].lower():
                res.append({"id": ep["id"], "t": s["t"], "titre": ep["titre"], "heure": horodatage(s["t"]),
                            "qui": s["qui"], "texte": s["texte"]})
                if len(res) >= 100:
                    return res
    return res


def _corrections():
    tout = _lire(PERSOS) if PERSOS.exists() else {}
    for c in tout.values():
        if c.get("etat") in ANCIENS_ETATS:
            c["etat"] = ANCIENS_ETATS[c["etat"]]
    return tout


def _liens(corrections):
    """{autre nom en minuscules: cle de la fiche principale}."""
    return {a.lower(): cle for cle, c in corrections.items() for a in c.get("alias", [])}


def _sans_double(noms, cle):
    """Retire les doublons, les vides et le nom de la fiche elle-meme."""
    vus = {}
    for n in noms:
        n = " ".join(n.split())
        if n and n.lower() != cle:
            vus.setdefault(n.lower(), n)
    return list(vus.values())


def _personnages_auto():
    """{nom en minuscules: fiche} d'apres les resumes, du plus ancien au plus recent."""
    cartes, liens = {}, _liens(_corrections())
    for ep in tous_les_episodes():
        # dans un meme episode, le nom principal passe apres ses autres noms : il l'emporte
        for p in sorted((ep.get("recap") or {}).get("personnages", []),
                        key=lambda p: p["nom"].lower() not in liens):
            cle = liens.get(p["nom"].lower(), p["nom"].lower())
            c = cartes.setdefault(cle, {"nom": p["nom"], "etat": "inconnu", "info": ""})
            c["nom"], c["info"] = p["nom"], p["info"]
            if p["etat"] != "inconnu":
                c["etat"] = ANCIENS_ETATS.get(p["etat"], p["etat"])
    return cartes


def personnages():
    """Fiches des resumes ; ce qui a ete corrige a la main passe avant."""
    cartes = _personnages_auto()
    for cle, c in _corrections().items():
        if c.get("cache"):
            cartes.pop(cle, None)
        else:
            cartes[cle] = {"etat": "inconnu", "info": "", **cartes.get(cle, {}), **c}
    for c in cartes.values():
        for k in SAISIS:
            c.setdefault(k, "")
        c.setdefault("alias", [])
    return sorted(cartes.values(), key=lambda c: c["nom"].lower())


def _garder_correction(nom, champs):
    tout = _corrections()
    if champs:
        tout[nom.lower()] = {"nom": nom, **champs}
    else:
        tout.pop(nom.lower(), None)
    _ecrire(PERSOS, tout)


def _chiffres(tel):
    return re.sub(r"\W", "", tel).lower()


def modifier_personnage(ancien, nouveau, etat, info, tel=None, alias=None, entreprise=None, grade=None):
    """Corrige une fiche. Un nouveau nom est remplace dans tous les episodes. Rend le nom final.

    Une valeur a None garde ce qui est deja sur la fiche. Un numero n'appartient qu'a un personnage.
    alias : autres noms de la personne. Si l'un d'eux a deja sa fiche, elle est reunie a celle-ci ;
    ses corrections sont mises de cote pour pouvoir les separer."""
    nouveau, info = " ".join(nouveau.split()), info.strip()
    if not nouveau:
        raise RuntimeError("Le nom ne peut pas être vide.")
    if etat not in ETATS:
        raise RuntimeError("État inconnu.")
    fiches = {c["nom"].lower(): c for c in personnages()}
    liens = _liens(_corrections())
    vieille, cle = ancien.lower(), nouveau.lower()
    fiche, cible = fiches.get(vieille, {}), fiches.get(cle, {}) if cle != vieille else {}

    avant = fiche.get("alias", [])
    voulu = _sans_double(avant if alias is None else alias, vieille)
    if cle != vieille:
        voulu = _sans_double(voulu + cible.get("alias", []) + [ancien], cle)
    miens = {vieille, cle}
    for nom in [nouveau] + voulu:
        if liens.get(nom.lower(), cle) not in miens:
            raise RuntimeError(f"« {nom} » est déjà un autre nom de {fiches_nom(liens[nom.lower()])}.")
    reunis = {a.lower() for a in voulu}

    tel = fiche.get("tel", "") if tel is None else " ".join(tel.split())
    poste = {k: fiche.get(k, "") if v is None else " ".join(v.split())
             for k, v in (("entreprise", entreprise), ("grade", grade))}
    if tel and not re.search(r"\d", tel):
        raise RuntimeError("Ce numéro de téléphone ne contient aucun chiffre.")
    for autre in [cible] + [fiches.get(a.lower(), {}) for a in voulu if a.lower() != vieille]:
        tel = tel or autre.get("tel", "")  # reunion avec une fiche qui a un numero
        if not any(poste.values()):  # le grade va avec son entreprise
            poste = {k: autre.get(k, "") for k in poste}
    for autre, c in fiches.items():
        if tel and autre not in miens | reunis and _chiffres(c["tel"]) == _chiffres(tel):
            raise RuntimeError(f"Ce numéro est déjà celui de {c['nom']}.")

    if nouveau != ancien:
        renommer(ancien, nouveau)
    tout = _corrections()
    moi = tout.pop(cle, {})
    cote = moi.get("avant", {})
    # noms retires : leur fiche revient comme avant la reunion
    for nom in avant:
        rendu = cote.pop(nom.lower(), None) if nom.lower() not in reunis else None
        if rendu:
            tout[nom.lower()] = rendu
            partis = {a.lower() for a in rendu.get("alias", [])}
            voulu = [a for a in voulu if a.lower() not in partis]
            for k in ("etat", "info", "tel"):
                if rendu.get(k) and moi.get(k) == rendu[k]:
                    moi.pop(k)
                    if k == "tel" and _chiffres(tel) == _chiffres(rendu[k]):
                        tel = ""
            for k in poste:
                if rendu.get(k) and moi.get(k) == rendu[k] == poste[k]:
                    poste[k] = ""
    # noms ajoutes : leurs corrections completent celles de cette fiche
    for nom in list(voulu):
        autre = tout.pop(nom.lower(), None)
        if autre:
            cote[nom.lower()] = autre
            voulu += autre.get("alias", [])
            for k in ("etat", "info"):
                if autre.get(k):
                    moi.setdefault(k, autre[k])
    voulu = _sans_double(voulu, cle)
    neuf = {k: v for k, v in (("tel", tel), *poste.items(), ("alias", voulu), ("avant", cote)) if v}
    tout[cle] = {"nom": nouveau, **neuf}
    _ecrire(PERSOS, tout)

    # seul ce qui a ete change a la main est garde : le reste suit les nouveaux episodes
    auto = _personnages_auto().get(cle)
    for k, v in (("etat", etat), ("info", info)):
        v = v if cible or v != fiche.get(k) else moi.get(k)
        if v is not None and (not auto or auto[k] != v):
            neuf[k] = v
    _garder_correction(nouveau, neuf)
    return nouveau


def fiches_nom(cle):
    return _corrections().get(cle, {}).get("nom", cle)


def fusionner_personnages(principal, autre):
    """Range la fiche « autre » dans « principal ». Rien n'est change dans les episodes."""
    fiches = {c["nom"].lower(): c for c in personnages()}
    a, b = fiches.get(principal.lower()), fiches.get(autre.strip().lower())
    if not a or not b:
        raise RuntimeError("Choisis une fiche de la liste.")
    if a is b:
        raise RuntimeError("Choisis une autre fiche que celle-ci.")
    return modifier_personnage(a["nom"], a["nom"], a["etat"], a["info"], None, a["alias"] + [b["nom"]])


def retirer_personnage(nom):
    _garder_correction(nom, {**_corrections().get(nom.lower(), {}), "nom": nom, "cache": True})


def personnages_retires():
    return sorted(c["nom"] for c in _corrections().values() if c.get("cache"))


def remettre_personnage(nom):
    c = _corrections().get(nom.lower(), {})
    _garder_correction(nom, {k: v for k, v in c.items() if k not in ("nom", "cache")})


def annuler_corrections(nom):
    """Reprend l'etat et la description de l'IA. Le reste de la fiche est garde."""
    c = _corrections().get(nom.lower(), {})
    _garder_correction(nom, {k: v for k, v in c.items() if k in SAISIS + ("alias", "avant")})


def _plat(texte):
    """Sans accents ni majuscules, pour comparer (Espéranza = Esperanza)."""
    return "".join(c for c in unicodedata.normalize("NFD", texte) if not unicodedata.combining(c)).lower()


def fiche_personnage(nom):
    """La fiche et tous les passages ou l'on parle du personnage, episode par episode."""
    cle = nom.lower()
    carte = next((c for c in personnages() if c["nom"].lower() == cle), None)
    if not carte:
        return None
    liens = _liens(_corrections())
    noms = sorted({_plat(n) for n in [nom] + carte["alias"]}, key=len, reverse=True)
    motif = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, noms))})(?!\w)")
    eps = []
    for numero, ep in enumerate(tous_les_episodes(), 1):
        recap = ep.get("recap") or {}
        forts = [{"heure": m["heure"], "texte": m["fait"]} for m in recap.get("moments", [])
                 if motif.search(_plat(m["fait"]))]
        phrases = [{"t": s["t"], "heure": horodatage(s["t"]), "qui": s["qui"], "texte": s["texte"]}
                   for s in ep.get("segments", []) if motif.search(_plat(s["texte"]))]
        infos = [p["info"] for p in recap.get("personnages", [])
                 if liens.get(p["nom"].lower(), p["nom"].lower()) == cle]
        if forts or phrases or infos:
            eps.append({"id": ep["id"], "numero": numero, "titre": ep["titre"], "info": " ".join(infos),
                        "date": time.strftime("%d/%m/%Y", time.localtime(enregistre_le(ep))),
                        "forts": forts, "phrases": phrases})
    c = _corrections().get(cle, {})
    return {**carte, "modifie": cle in _personnages_auto() and ("etat" in c or "info" in c),
            "episodes": eps}


NOM_PROPRE = re.compile(r"(?<=[a-zà-ÿ,] )[A-ZÀ-Þ][\w'’-]+(?: [A-ZÀ-Þ][\w'’-]+)*")


def noms_trouves():
    """Noms a proposer dans « Corriger un nom » : personnages, puis noms propres du texte."""
    persos = [{"nom": p["nom"], "info": "personnage"} for p in personnages() if p["nom"].strip()]
    connus = {p["nom"].lower() for p in persos}
    connus |= {n.strip().lower() for n in lire_reglages()["noms"].split(",")}
    mots = {}
    for ep in tous_les_episodes():
        for s in ep["segments"]:
            for nom in NOM_PROPRE.findall(s["texte"]):
                if nom.lower() not in connus:
                    m = mots.setdefault(nom.lower(), {"nom": nom, "n": 0})
                    m["n"] += 1
    autres = sorted(mots.values(), key=lambda m: (-m["n"], m["nom"].lower()))[:200]
    return persos + [{"nom": m["nom"], "info": f"{m['n']} fois dans le texte"} for m in autres]


def texte_recap(ep):
    r = ep.get("recap")
    if not r:
        return ""
    lignes = [f"**{ep['titre']}**", "", "**En bref** : " + r["en_bref"], ""]
    lignes += [f"`{m['heure']}` {m['fait']}" for m in r["moments"]]
    if r["intrigues"]:
        lignes += ["", "**Intrigues**"] + [f"- {i}" for i in r["intrigues"]]
    lignes += ["", "**À suivre** : " + r["a_suivre"]]
    return "\n".join(lignes)


def morceaux(texte, taille=1900):
    bloc = ""
    for ligne in texte.split("\n"):
        while len(ligne) > taille:
            if bloc:
                yield bloc
                bloc = ""
            yield ligne[:taille]
            ligne = ligne[taille:]
        if len(bloc) + len(ligne) + 1 > taille:
            yield bloc
            bloc = ""
        bloc += ligne + "\n"
    if bloc.strip():
        yield bloc


def envoyer_discord(texte, webhook):
    if not webhook.startswith(("https://discord.com/api/webhooks/",
                               "https://discordapp.com/api/webhooks/")):
        raise RuntimeError("Ajoute l'adresse du webhook Discord dans les Réglages.")
    for m in morceaux(texte):
        corps = json.dumps({"content": m, "allowed_mentions": {"parse": []}}).encode()
        req = urllib.request.Request(webhook, corps, {"Content-Type": "application/json",
                                                      "User-Agent": "Chroniques/" + version()})
        urllib.request.urlopen(req, timeout=30).close()
        time.sleep(0.5)
