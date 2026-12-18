"""Local test base of other sites' lost and found animals, and the likely pairs between them, to check by eye.

    .venv/bin/python eval/external_pairs.py [fetch] [match] [--out local/extdb] [--min 0.0] [--set 139 found]
        [--species 78 dog]

fetch  downloads every item of pomoc.vmtech.rs (Zajedno za Barič) and Nestale šape with its photos: only new items,
       one request at a time. Both sites' robots.txt allow everything.
match  cuts each animal out of each photo (YOLO), embeds it (EMBEDDER, default dinov3), reads the text on the
       pictures (macOS, eval/ocr.swift), tells the animals of a post apart (a screenshot with two dogs gives two),
       joins the same animal under several posts (SIFT keypoints of the animal: screenshots, crops, captions), takes
       a Nestale "lost" whose text or picture says found as found, and writes pairs.html: each lost animal with its
       candidates, best first; one picture under both lost and found; one animal in several posts.

Everything stays in --out (local/ is not in git) on this Mac: the photos are kept here so that a pair can be
checked by eye (Andrey, 15.12.2026). Never upload this folder to the server or anywhere else: the photos and
descriptions are other people's. Contacts are not saved at all.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
import time

import numpy as np
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
os.environ.setdefault("DATA_DIR", os.path.join(ROOT, "local", "extdb"))  # config needs one; nothing is written there
os.environ.setdefault("DETECTOR_WEIGHTS", os.path.join(ROOT, "yolo11s.pt"))

UA = {"User-Agent": "Pronadji ljubimca test (local, one request at a time)"}
PAUSE = 0.5
VMTECH = "https://pomoc.vmtech.rs"
NESTALE = "https://baric-nestale-sape.anjica-loncar.chatgpt.site"
NESTALE_KIND = {"lost": "lost", "found": "found", "seen": "found", "foster": "found"}  # "home": back home, skipped
SPECIES = {"собака": "dog", "кошка": "cat", "кот": "cat"}
LABEL = {"vmtech": "pomoc.vmtech.rs", "nestale": "Nestale šape"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (source TEXT, ext_id TEXT, kind TEXT, species TEXT, url TEXT, place TEXT,
    date TEXT, name TEXT, facts TEXT, description TEXT, fetched_at REAL, PRIMARY KEY (source, ext_id));
CREATE TABLE IF NOT EXISTS photos (path TEXT PRIMARY KEY, source TEXT, ext_id TEXT, detected TEXT,
    embedder TEXT, embedding BLOB, hash BLOB);
"""


def get(url: str) -> requests.Response:
    time.sleep(PAUSE)
    r = requests.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    return r


CONTACT = re.compile(r"\+?\d[\d\s()./-]{5,}\d|[\w.+-]+@[\w-]+\.[\w.]+|@\w{3,}")


def mask(s: str) -> str:
    """People write their phone, e-mail or Instagram into the description: not kept."""
    return CONTACT.sub("[контакт]", s or "")


def text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


# ---------------------------------------------------------------- fetch

def vmtech_items():
    for kind in ("found", "lost"):
        page = 1
        while True:
            body = get(f"{VMTECH}/ru/zivotinje?kind={kind}&view=list&page={page}").text
            ids = sorted(set(re.findall(r'href="/ru/zivotinje/(\d+)"', body)), key=int)
            if not ids:
                break
            for i in ids:
                yield kind, i
            page += 1


def vmtech_item(kind: str, ext_id: str) -> tuple[dict, list[str]]:
    url = f"{VMTECH}/ru/zivotinje/{ext_id}"
    body = get(url).text
    main = html.unescape(body[body.find("<main"):body.find("</main>")])  # links come as &#x2F;
    pairs = [(text(dt), text(dd)) for dt, dd in re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", main, re.S)]
    facts = "; ".join(f"{k}: {v}" for k, v in pairs)
    species = dict(pairs).get("Вид животного") or text((re.search(r"<h1>(.*?)</h1>", main, re.S) or [None, ""])[1])
    desc = re.search(r"</dl>\s*<p>(.*?)</p>", main, re.S)
    when = re.search(r"Когда и где</h2>.*?</p>\s*<p>(.*?)</p>", main, re.S)
    place, _, date = text(when[1]).partition(" · ") if when else ("", "", "")
    photos = []
    for src in re.findall(r'href="(/ru/zivotinje/foto/\d+/[0-9a-f]+\.\w+)"', main):
        if src not in photos:
            photos.append(src)
    item = dict(kind=kind, species=SPECIES.get(species.lower(), species.lower() or "other"), url=url, place=place,
                date=date, name="", facts=facts, description=text(desc[1]) if desc else "")
    return item, [VMTECH + p for p in photos]


def fetch(db: sqlite3.Connection, out: str):
    have = {(s, i) for s, i in db.execute("SELECT source, ext_id FROM items")}
    todo, now = [], set()
    for kind, i in vmtech_items():
        now.add(("vmtech", i))
        if ("vmtech", i) not in have:
            todo.append(("vmtech", i, kind, None))
    for r in get(f"{NESTALE}/api/reports?view=gallery").json():
        rid, kind = str(r.get("id") or ""), NESTALE_KIND.get(r.get("status"))
        if not (rid and kind):  # back home, or a status added later
            continue
        now.add(("nestale", rid))
        if ("nestale", rid) not in have:
            todo.append(("nestale", rid, kind, r))
        else:  # the number to find it in their search; the status may have changed (lost -> found)
            db.execute("UPDATE items SET number=?, kind=? WHERE source='nestale' AND ext_id=?", (r.get("number"), kind, rid))
    # gone from the site or back home: kept on disk, left out of the pairs (a link to nothing)
    for s, i in have:
        db.execute("UPDATE items SET gone=? WHERE source=? AND ext_id=?", (None if (s, i) in now else time.time(), s, i))
    db.commit()
    print(f"fetch: {len(todo)} new items, {len(have - now)} gone from the sites", flush=True)
    for n, (source, ext_id, kind, r) in enumerate(todo, 1):
        try:
            if source == "vmtech":
                item, urls = vmtech_item(kind, ext_id)
            else:  # contact is not kept
                item = dict(kind=kind, species="", url=f"{NESTALE}/#{ext_id}", place=str(r.get("where") or ""),
                            date=str(r.get("date") or ""), name=str(r.get("name") or ""), facts="",
                            description=str(r.get("description") or ""))
                urls = [f"{NESTALE}/photo/{requests.utils.quote(ext_id, safe='')}"]
            folder = os.path.join(out, "photos", source, re.sub(r"[^\w-]", "_", ext_id))
            os.makedirs(folder, exist_ok=True)
            for k, u in enumerate(urls):
                save_photo(get(u).content, os.path.join(folder, f"{k}.jpg"))
        except Exception as e:  # noqa: BLE001 - one bad item must not stop the rest; it is tried again next time
            print(f"  {source} {ext_id}: {type(e).__name__} {e}"[:200], flush=True)
            continue
        db.execute("INSERT OR REPLACE INTO items (source, ext_id, kind, species, url, place, date, name, facts, "
                   "description, fetched_at, number) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (source, ext_id, item["kind"], item["species"], item["url"], item["place"], item["date"],
                    mask(item["name"]), item["facts"], mask(item["description"]), time.time(),
                    r.get("number") if r else None))
        db.commit()
        if n % 25 == 0:
            print(f"  {n}/{len(todo)}", flush=True)


def save_photo(raw: bytes, path: str):
    import imaging

    im = imaging.sanitize(raw)  # drops EXIF/GPS, as on the site
    im.save(path, "JPEG", quality=88)


# ---------------------------------------------------------------- match

def embed_new(db: sqlite3.Connection, out: str):
    import imaging
    from embedders import get_embedder, load_image

    emb = get_embedder()
    done = {p for (p,) in db.execute("SELECT path FROM photos WHERE embedder=?", (emb.name,))}
    todo = []
    for source, ext_id in db.execute("SELECT source, ext_id FROM items"):
        folder = os.path.join("photos", source, re.sub(r"[^\w-]", "_", ext_id))
        for f in sorted(os.listdir(os.path.join(out, folder))) if os.path.isdir(os.path.join(out, folder)) else []:
            rel = os.path.join(folder, f)
            if rel not in done:
                todo.append((rel, source, ext_id))
    print(f"match: {len(todo)} photos to embed with {emb.name}", flush=True)
    for n, (rel, source, ext_id) in enumerate(todo, 1):
        im = load_image(os.path.join(out, rel))
        detected, box = None, (0, 0, im.width, im.height)
        for species in ("dog", "cat"):
            b, ok = imaging.find_animal(im, species)
            if ok:
                detected, box = species, b
                break
        crop = im.crop(box)
        vec = emb.embed([crop])[0]
        db.execute("INSERT OR REPLACE INTO photos VALUES (?,?,?,?,?,?,?)",
                   (rel, source, ext_id, detected, emb.name, vec.tobytes(), imaging.photo_hash(im, crop)))
        if n % 50 == 0:
            db.commit()
            print(f"  {n}/{len(todo)}", flush=True)
    db.commit()


def more_crops(db: sqlite3.Connection, out: str):
    """Screenshots and collages hold the animal several times (a Facebook post with four photos) and some photos two
    animals: besides the largest one (photos.embedding), every other dog or cat of the same species the detector is
    sure of (MORE_CONF) and not tiny next to the largest (MORE_AREA): lower, it took boots, cushions and hands for
    dogs (15.12.2026). Boxes are kept to outline the animal on the page and to match keypoints."""
    import imaging
    from embedders import get_embedder, load_image

    emb = get_embedder()
    db.executescript("""DROP TABLE IF EXISTS more_crops; DROP TABLE IF EXISTS more_done;  -- without boxes, replaced
        CREATE TABLE IF NOT EXISTS crops (path TEXT, k INTEGER, embedder TEXT, conf REAL, x0 INTEGER, y0 INTEGER,
            x1 INTEGER, y1 INTEGER, embedding BLOB, PRIMARY KEY (path, k, embedder));
        CREATE TABLE IF NOT EXISTS crops_done (path TEXT, embedder TEXT, PRIMARY KEY (path, embedder));""")
    todo = [(p, d) for p, d in db.execute(
        "SELECT path, detected FROM photos WHERE embedder=? AND detected IS NOT NULL AND path NOT IN "
        "(SELECT path FROM crops_done WHERE embedder=?)", (emb.name, emb.name))]
    print(f"match: {len(todo)} photos to look for more animals", flush=True)
    for rel, species in todo:
        im = load_image(os.path.join(out, rel))
        r = imaging.detector().predict(im, classes=[imaging.COCO[species]], conf=0.25, verbose=False)[0]
        if r.boxes is None or len(r.boxes) < 2:
            db.execute("INSERT OR REPLACE INTO crops_done VALUES (?,?)", (rel, emb.name))
            continue
        xyxy, conf = r.boxes.xyxy.cpu().numpy(), r.boxes.conf.cpu().numpy()
        area = (xyxy[:, 2] - xyxy[:, 0]) * (xyxy[:, 3] - xyxy[:, 1])
        order = np.argsort(-area)
        boxes, crops = [], []
        for j in order[1:]:  # order[0] is the largest: photos.embedding
            x0, y0, x1, y1 = xyxy[j]
            if (conf[j] < MORE_CONF or area[j] < MORE_AREA * area[order[0]] or min(x1 - x0, y1 - y0) < MORE_MIN_PX
                    or len(crops) >= MORE_MAX):
                continue
            mx, my = 0.08 * (x1 - x0), 0.08 * (y1 - y0)
            box = (max(0, int(x0 - mx)), max(0, int(y0 - my)), min(im.width, int(x1 + mx)), min(im.height, int(y1 + my)))
            boxes.append((float(conf[j]), box))
            crops.append(im.crop(box))
        for k, ((c, box), vec) in enumerate(zip(boxes, emb.embed(crops) if crops else []), 1):
            db.execute("INSERT OR REPLACE INTO crops VALUES (?,?,?,?,?,?,?,?,?)", (rel, k, emb.name, c, *box, vec.tobytes()))
        db.execute("INSERT OR REPLACE INTO crops_done VALUES (?,?)", (rel, emb.name))
    db.commit()


def retype(db: sqlite3.Connection, out: str):
    """The species of each photo, and its main box: the species the post names (said_species) wins over the detector;
    else the detector's most confident class. embed_new looks for a dog first and takes it, whatever a cat scores:
    #63, #340 and #16 had a cat at 0.53-0.71 and a dog at 0.30-0.45 and were compared with dogs (16.12.2026). When
    the post names a species the detector did not see, its box of the other species is kept (it is the animal: #65 a
    small dog before a ruined house, #71 a bichon on a TV screenshot, both taken for cats). A photo whose species or
    box changes is embedded again. Done once per photo and rule (typed)."""
    import imaging
    from embedders import get_embedder, load_image

    emb = get_embedder()
    db.execute("CREATE TABLE IF NOT EXISTS typed (path TEXT, embedder TEXT, rule TEXT, conf REAL, "
               "PRIMARY KEY (path, embedder))")
    said = {}
    for r in db.execute("SELECT source, ext_id, species, name, facts, description, manual_species FROM items"):
        said[(r[0], r[1])] = said_species(dict(zip(("source", "ext_id", "species", "name", "facts", "description",
                                                    "manual_species"), r)))
    done = {p: rule for p, rule in db.execute("SELECT path, rule FROM typed WHERE embedder=?", (emb.name,))}
    todo = [(p, src, i, d) for p, src, i, d in db.execute(
        "SELECT path, source, ext_id, detected FROM photos WHERE embedder=?", (emb.name,))
        if done.get(p) != f"{RETYPE_RULE}:{said.get((src, i), '')}"]
    print(f"match: {len(todo)} photos to type", flush=True)
    changed = 0
    for rel, src, ext_id, old in todo:
        s = said.get((src, ext_id), "")
        im = load_image(os.path.join(out, rel))
        r = imaging.detector().predict(im, classes=list(imaging.COCO.values()), conf=0.25, verbose=False)[0]
        name = {v: k for k, v in imaging.COCO.items()}
        found = [] if r.boxes is None else [(name[int(c)], float(f), b) for c, f, b in
                                            zip(r.boxes.cls, r.boxes.conf, r.boxes.xyxy.cpu().numpy())]
        sp, conf, box = None, 0.0, (0, 0, im.width, im.height)
        if s != "none" and found:
            mine = [x for x in found if x[0] == s]
            best = max(found, key=lambda x: x[1])[0]
            pick = [x for x in (mine or found) if x[0] == (s if mine else best)]
            x0, y0, x1, y1 = max(pick, key=lambda x: (x[2][2] - x[2][0]) * (x[2][3] - x[2][1]))[2]
            mx, my = 0.08 * (x1 - x0), 0.08 * (y1 - y0)
            box = (max(0, int(x0 - mx)), max(0, int(y0 - my)), min(im.width, int(x1 + mx)), min(im.height, int(y1 + my)))
            sp, conf = (s if s in ("dog", "cat") else best), max(x[1] for x in pick)
        row = db.execute("SELECT x0, y0, x1, y1 FROM boxes WHERE path=?", (rel,)).fetchone()
        old_box = tuple(row) if row else (imaging.find_animal(im, old)[0] if old else (0, 0, im.width, im.height))
        if sp != old or tuple(box) != old_box:
            changed += 1
            crop = im.crop(box)
            db.execute("UPDATE photos SET detected=?, embedding=?, hash=? WHERE path=? AND embedder=?",
                       (sp, emb.embed([crop])[0].tobytes(), imaging.photo_hash(im, crop), rel, emb.name))
            db.execute("INSERT OR REPLACE INTO boxes VALUES (?,?,?,?,?)", (rel, *box))
            db.execute("DELETE FROM crops WHERE path=?", (rel,))  # more_crops looks again, for the new species
            db.execute("DELETE FROM crops_done WHERE path=?", (rel,))
        db.execute("INSERT OR REPLACE INTO typed VALUES (?,?,?,?)", (rel, emb.name, f"{RETYPE_RULE}:{s}", conf))
    db.commit()
    print(f"match: {changed} photos changed species or box", flush=True)


RETYPE_RULE = "1"  # bump to type every photo again

# the species a post names: its words ("Nestala maca", "sa još dva crna psa") or a breed ("Havanski bišoni",
# "Dugodlaki šarplaninac", "Rot crni"); not "kuca", "kuce": mostly a house written without "ć"; a post naming both ("Maza (pas) Kirko (maca)", "ne podnosi mačke") names none
DOG_WORDS = re.compile(r"\b(?:pas|psa|psi|psu|psom|pse|psi[ćc]\w*|[šs]ten\w*|kuče\w*|ker|keru[šs]\w*|"
                       r"пас|пса|пси|штен\w*|куч\w*|собак\w*|пёс|пес|щен\w*|"
                       r"labrador\w*|haski|husky|bi[šs]on\w*|bichon\w*|pudl\w*|[šs]tafi\w*|pit\s*bul\w*|terijer\w*|"
                       r"ov[čc]ar\w*|[šs]arplanin\w*|jazavi[čc]ar\w*|maltez\w*|retriver\w*|lagot\w*|bigl\w*|buldog\w*|"
                       r"rot|rotvajler\w*|puli\w*|lova[čc]k\w*|bokser\w*|бишон\w*|пудл\w*|шарпланин\w*|овчар\w*)\b", re.I)
CAT_WORDS = re.compile(r"\b(?:ma[čc]k\w*|ma[čc]or\w*|ma[čc]ak|mac[aeiu]|ma[čc]i[ćc]\w*|ma[čc]e|ma[čc]en\w*|"
                       r"мачк\w*|мачак|мачор\w*|мац[аеиу]|мачић\w*|мачe|кошк\w*|кот|кота|котён\w*|котен\w*|котик\w*)\b", re.I)


def said_species(it: dict) -> str:
    """dog | cat | other | none (no animal on its photos) | "" (not said): what a look at the photos says first
    (items.manual_species, --species), then vmtech's field, then the post's words."""
    if it.get("manual_species"):
        return it["manual_species"]
    if it["source"] == "vmtech" and it["species"]:
        return it["species"] if it["species"] in ("dog", "cat") else "other"
    t = " ".join(x or "" for x in (it["name"], it["facts"], it["description"]))
    d, c = bool(DOG_WORDS.search(t)), bool(CAT_WORDS.search(t))
    return "dog" if d and not c else "cat" if c and not d else ""


MORE_MAX = 3
MORE_MIN_PX = 48   # smaller than this the model sees a blur
MORE_CONF = 0.5
MORE_AREA = 0.15


# ---------------------------------------------------------------- text: on the post and on its pictures

# A Nestale post filed as "lost" whose text or picture says the animal was found (its form's default title is
# "Nestao pas", so the title says nothing). vmtech is written by coordinators: its status is trusted.
FOUND_TEXT = re.compile(r"prona[đd]j?en|pronasl|prona[šs]l|prona[šs]ao|\bna[đd]j?en|\bnadeno|\bna[šs]l[iae]\b|na[šs]ao|"
                        r"kod nas\b|kod mene|sakri|zadr[žz]an|"
                        # someone looks for the owner: "traži se vlasnik", "hitno traži vlasnike", "tražimo vlasnika",
                        # "traže se vlasnici", "vlasnik se traži" (Andrey, 16.12.2026)
                        r"tra[žz]\w*\s+(?:se\s+)?vlasni[kc]|vlasni[kc]\w*\s+se\s+tra[žz]|(?:je|su|nalazi se)\s+(?:trenutno\s+)?u\s+privremen\w*\s+sme[šs]taj|"
                        # a finder tells what happened (Andrey, 16.12.2026): "ušla je kuca", "ušla u dvorište", "nepoznat
                        # pas", "da li je neko prepoznaje", "viđen pas u Mostanici", "lelujaju po ulici"
                        r"u[šs]l[aoi]\s+je\s+(?:kuc|pas|ker|ma[čc]|mac)|u[šs]l[aoi]\s+(?:je\s+)?(?:u\s+(?:na[šs]e\s+|moje\s+)?dvori[šs]t|kod\s+nas)|"
                        r"nepoznat\w*\s+(?:pas|kuc|ker|ma[čc]|mac)|da li (?:ga|je|ih) (?:neko |ko )?prepozna|"
                        r"\bvi[dđ]j?en[aio]?\s+(?:je\s+)?(?:pas|kuc|ker|ma[čc]|mac)|(?:luta|leluja|[šs]eta)\w*\s+po\s+ulic", re.I)
# not "found": "nije/nismo ih pronašli", "našli smo ogrlicu", "ako ga neko nađe", "možda ih je neko pronašao", a group
# called "Izgubljene i nađene životinje" or "Vidjeni, izgubljeni, pronađeni psi"; "ako prepoznate" is said by owners and
# finders alike; "privremeni smeštaj" alone is a form's field (16.12.2026)
NOT_FOUND = re.compile(r"ni(?:je|su|smo|sam|ste)\s+(?:ih\s+|ga\s+|je\s+)?(?:jo[sš]\s+)?(?:prona|na[đd]|na[sš]l)\w*|"
                       r"na[sš]li smo ogrlic\w*|ako (?:ga|je|ih) (?:neko |ko )?(?:prona|na[đd])\w*|"
                       r"izgub\w*[\s,]+(?:i\s+)?(?:prona|na[đd])\w*|mo[žz]da\s+(?:ih|ga|je)\s+(?:je\s+)?neko\s+prona\w*",
                       re.I)
# back home: not to pair at all, like Nestale's "home" (#228 "Leposava i Vuk su pronađeni!!! Vraćaju se kući!!!",
# Andrey, 16.12.2026); "vratio se kući" in the past only: "da joj pomognemo da se vrati kući" is a finder's wish (#357)
HOME_TEXT = re.compile(r"vra[ćc]a(?:ju)?\s+se\s+ku[ćc]i|vrati(?:o|l[aei])\s+se\s+ku[ćc]i|vra[ćc]en\w*\s+(?:ku[ćc]i|vlasni)|"
                       r"(?:je|su)\s+(?:sada\s+|ve[ćc]\s+|opet\s+)?kod\s+ku[ćc]e|vlasni\w*\s+(?:je\s+|su\s+)?(?:prona|na[đd])\w*|"
                       r"na[šs]a?o\s+se\s+vlasni", re.I)
# not lost: it stays where it is and needs someone to feed it or take it (#256 "Pas je u boksu, nije nestali… da ga
# negde zbrine"); listed apart, not paired (Andrey, 16.12.2026)
STAYS_TEXT = re.compile(r"ni(?:je|su)\s+nestal\w*|\bu\s+boksu\b|(?:da|treba)\s+(?:ga|je|ih)\s+(?:neko\s+)?(?:negde\s+)?zbrin\w*", re.I)
# sex, when a post says it: a found tomcat is no candidate for a lost female cat (Andrey, 16.12.2026)
FEMALE = re.compile(r"\b(?:[žz]enk\w*|kuj\w*|devoj[čc]ic\w*|[žz]ensk\w*|девочка|сука)", re.I)
MALE = re.compile(r"\b(?:mu[žz]i?jak\w*|ma[čc]or\w*|ma[čc]ak\b|de[čc]ak\w*|de[čc]ko\b|mu[šs]k\w*|мальчик|кобель)", re.I)


def sex_of(it: dict) -> str:
    """"f", "m" or "" (unknown, or a post about several animals)."""
    t = " ".join(x or "" for x in (it["facts"], it["name"], it["description"]))
    f, m = bool(FEMALE.search(t)), bool(MALE.search(t))
    return "f" if f and not m else "m" if m and not f else ""


# several animals in one post: then its animals are told apart more strictly (SAME_ANIMAL_COS_MULTI)
MULTI_TEXT = re.compile(r"\b(?:dva|tri|[čc]etiri) (?:psa|ma[čc]|kuc|ker)|\b(?:dve|tri) (?:ma[čc]|mac|kuc|ker)|\boboje\b|"
                        r"\b(?:oba|obe) (?:su|psa|ma[čc])|\bdvoje\b|два пса|две кошки|\bобе\b|\bоба\b", re.I)


# at a vet's ("Veterina Beograd Punkt") or in a shelter ("Mislođin azil", "Prihvatilište Resnik"): someone brought it
# there (Andrey, 16.12.2026)
FOUND_PLACE = re.compile(r"veterin|ветерин|\bazil|prihvatili[šs]t|приют|прихватилишт", re.I)


def says_found(text: str) -> bool:
    return bool(FOUND_TEXT.search(NOT_FOUND.sub(" ", text or "")))


def says_several(name: str, text: str) -> bool:
    return bool(MULTI_TEXT.search(text or "") or re.search(r",| i ", name or ""))  # "Ćićo, Maci i Anđa"


def read_pictures(db: sqlite3.Connection, out: str):
    """macOS text recognition (eval/ocr.swift, built on first use) on every photo: a screenshot of a post often says
    "Nadjen je…" or "dva psa" only in the picture. Only the answers are kept (found, several, back home), not the text (Andrey, 15.12.2026)."""
    import json
    import subprocess

    import hashlib

    rules = hashlib.sha1((FOUND_TEXT.pattern + NOT_FOUND.pattern + MULTI_TEXT.pattern + HOME_TEXT.pattern).encode()
                         ).hexdigest()[:12]
    db.execute("CREATE TABLE IF NOT EXISTS ocr_flags (path TEXT PRIMARY KEY, found INTEGER, several INTEGER)")
    cols = {r[1] for r in db.execute("PRAGMA table_info(ocr_flags)")}
    for col in ("rules", "home"):  # added later
        if col not in cols:
            db.execute(f"ALTER TABLE ocr_flags ADD COLUMN {col} {'TEXT' if col == 'rules' else 'INTEGER'}")
    todo = [p for (p,) in db.execute("SELECT path FROM photos WHERE path NOT IN "
                                     "(SELECT path FROM ocr_flags WHERE rules=?)", (rules,))]
    if not todo:
        return
    tool, src = os.path.join(out, "ocr"), os.path.join(ROOT, "eval", "ocr.swift")
    if not os.path.exists(tool) or os.path.getmtime(tool) < os.path.getmtime(src):
        subprocess.run(["swiftc", "-O", src, "-o", tool], check=True)
    print(f"match: reading text on {len(todo)} photos", flush=True)
    for i in range(0, len(todo), 40):
        batch = todo[i:i + 40]
        res = subprocess.run([tool] + [os.path.join(out, p) for p in batch], capture_output=True, text=True, check=True)
        for line in res.stdout.splitlines():
            d = json.loads(line)
            rel = os.path.relpath(d["path"], out)
            db.execute("INSERT OR REPLACE INTO ocr_flags (path, found, several, home, rules) VALUES (?,?,?,?,?)",
                       (rel, says_found(d["text"]), says_several("", d["text"]), bool(HOME_TEXT.search(d["text"])),
                        rules))
        db.commit()


def kind_of(it: dict) -> tuple[str, str]:
    """(kind to pair by: lost | found | home (back home, not paired) | stays (not lost, needs help where it is), why it
    differs from the site's: "" | "вручную" | "по месту" | "по тексту" | "по картинке")."""
    if it.get("manual_kind") and it["manual_kind"] != it["kind"]:
        return it["manual_kind"], "вручную"
    if it["source"] == "nestale":  # vmtech is written by coordinators: its status is trusted
        if HOME_TEXT.search(it["description"] or ""):
            return "home", "по тексту"
        if it["ocr_home"]:
            return "home", "по картинке"
    if it["source"] == "nestale" and it["kind"] == "lost":
        if STAYS_TEXT.search(it["description"] or ""):
            return "stays", "по тексту"
        if FOUND_PLACE.search(it["place"] or ""):
            return "found", "по месту"
        if says_found(it["description"]):
            return "found", "по тексту"
        # a picture's "Pronađen" in a post with the animal's name is an owner's screenshot of someone's card (#281
        # Gara: "this picture is from this site but the number is wrong"); finders give no name (Andrey, 16.12.2026)
        if it["ocr_found"] and not has_name(it["name"]):
            return "found", "по картинке"
    return it["kind"], ""


def has_name(name: str) -> bool:
    return bool(re.sub(r"(?i)\b(?:ime\s+)?(?:je\s+)?(?:nije\s+|ne\s*)poznat\w*|\bnema\s+ime|[\W_]", "", name or ""))


# ---------------------------------------------------------------- the same picture

SAME_INLIERS = 25     # SIFT matches that agree on one homography: the same picture, however cut, scaled or written over
CANDIDATE_COS = 0.55  # only crops at least this similar are checked for being the same picture
# animals of one post: the same animal if this similar (one dog on a collage: 0.40-0.63; two dogs of a screenshot:
# 0.11-0.38, on 8 photos of this base, 15.12.2026); stricter when the post says there are several
SAME_ANIMAL_COS = 0.40
SAME_ANIMAL_COS_MULTI = 0.55


class Keypoints:
    """Is it the same picture? A screenshot of a post, a copy with a caption written over it, a crop: SIFT keypoints
    of one animal (its box) are looked for around the other animal (its box, enlarged) and checked against one
    homography (RANSAC), and the other way round; the weaker of the two counts.
    Only the animal: two screenshots of one app share its buttons and text, and matching whole photos joined
    different dogs. Both ways: one way, collages and a poster of lost cats joined 20 posts of different cats. Around
    the other animal, not the whole photo: two screenshots that both show a boxer and a golden dog would join the
    boxer of one with the golden dog of the other (15.12.2026). Results are cached in ext.db."""

    def __init__(self, db: sqlite3.Connection, out: str):
        import cv2

        self.cv2, self.db, self.out, self.f, self.im = cv2, db, out, {}, {}
        self.sift, self.bf = cv2.SIFT_create(nfeatures=3000), cv2.BFMatcher()
        db.executescript("""DROP TABLE IF EXISTS same_cache; DROP TABLE IF EXISTS same_crop_cache;
            DROP TABLE IF EXISTS same_crop_cache2;  -- earlier ways, replaced
            CREATE TABLE IF NOT EXISTS same_cache3 (a TEXT, b TEXT, ab INTEGER, ba INTEGER, PRIMARY KEY (a, b));
            CREATE TABLE IF NOT EXISTS boxes (path TEXT PRIMARY KEY, x0 INTEGER, y0 INTEGER, x1 INTEGER, y1 INTEGER);""")

    def main_box(self, path: str, species: str):
        row = self.db.execute("SELECT x0, y0, x1, y1 FROM boxes WHERE path=?", (path,)).fetchone()
        if row:
            return tuple(row)
        import imaging

        box, _ = imaging.find_animal(self.image(path), species)
        self.db.execute("INSERT OR REPLACE INTO boxes VALUES (?,?,?,?,?)", (path, *box))
        return tuple(box)

    def image(self, path: str):
        if path not in self.im:
            from embedders import load_image

            if len(self.im) > 50:
                self.im.clear()
            self.im[path] = load_image(os.path.join(self.out, path))
        return self.im[path]

    def feats(self, c: dict, grow: float):
        """Keypoints of the crop c, its box enlarged by grow of its size on each side."""
        key = (c["key"], grow)
        if key not in self.f:
            from PIL import ImageOps

            im = self.image(c["path"])
            x0, y0, x1, y1 = c["box"]
            gx, gy = grow * (x1 - x0), grow * (y1 - y0)
            im = im.crop((max(0, int(x0 - gx)), max(0, int(y0 - gy)), min(im.width, int(x1 + gx)), min(im.height, int(y1 + gy))))
            k = 900 / max(im.size)  # a small animal is enlarged: more keypoints
            im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))))
            self.f[key] = self.sift.detectAndCompute(np.asarray(ImageOps.grayscale(im)), None)
        return self.f[key]

    def _match(self, fa, fb) -> int:
        (ka, da), (kb, db_) = fa, fb
        if da is None or db_ is None or len(ka) < 8 or len(kb) < 8:
            return 0
        m = [x for x, y in (p for p in self.bf.knnMatch(da, db_, k=2) if len(p) == 2) if x.distance < 0.75 * y.distance]
        if len(m) < 8:
            return len(m)
        src = np.float32([ka[x.queryIdx].pt for x in m])
        dst = np.float32([kb[x.trainIdx].pt for x in m])
        _, mask = self.cv2.findHomography(src, dst, self.cv2.RANSAC, 5.0)
        return int(mask.sum()) if mask is not None else 0

    def inliers(self, a: dict, b: dict) -> int:
        a, b = sorted((a, b), key=lambda c: c["key"])
        row = self.db.execute("SELECT ab, ba FROM same_cache3 WHERE a=? AND b=?", (a["key"], b["key"])).fetchone()
        if not row:
            row = (self._match(self.feats(a, 0), self.feats(b, 0.5)), self._match(self.feats(b, 0), self.feats(a, 0.5)))
            self.db.execute("INSERT OR REPLACE INTO same_cache3 VALUES (?,?,?,?)", (a["key"], b["key"], *row))
        return min(row)


class Union:
    def __init__(self, things):
        self.p = {id(t): id(t) for t in things}

    def root(self, x):
        x = id(x) if not isinstance(x, int) else x
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def join(self, a, b):
        self.p[self.root(a)] = self.root(b)


# ---------------------------------------------------------------- match

def match(db: sqlite3.Connection, out: str, min_score: float | None):
    import config

    embed_new(db, out)
    retype(db, out)
    more_crops(db, out)
    read_pictures(db, out)
    for src, i, name, desc in db.execute("SELECT source, ext_id, name, description FROM items").fetchall():
        if (mask(name), mask(desc)) != (name, desc):  # rows saved before mask() existed
            db.execute("UPDATE items SET name=?, description=? WHERE source=? AND ext_id=?", (mask(name), mask(desc), src, i))
    db.commit()
    kp = Keypoints(db, out)
    db.row_factory = sqlite3.Row
    items = {}
    for r in db.execute("SELECT * FROM items WHERE gone IS NULL"):
        items[(r["source"], r["ext_id"])] = dict(r, photos=[], crops=[], ocr_found=False, ocr_several=False, ocr_home=False)
    ocr = {r["path"]: r for r in db.execute("SELECT * FROM ocr_flags")}
    conf = {r["path"]: r["conf"] for r in db.execute("SELECT path, conf FROM typed WHERE embedder=?", (config.EMBEDDER,))}
    for it in items.values():
        it["said"] = said_species(it)
    whole = {}
    for p in db.execute("SELECT * FROM photos WHERE embedder=?", (config.EMBEDDER,)):
        it = items.get((p["source"], p["ext_id"]))
        if it is None:
            continue
        it["photos"].append(p["path"])
        if p["path"] in ocr:
            it["ocr_found"] |= bool(ocr[p["path"]]["found"])
            it["ocr_several"] |= bool(ocr[p["path"]]["several"])
            it["ocr_home"] |= bool(ocr[p["path"]]["home"])
        if not p["detected"]:  # a photo without a dog or cat (a poster, a map) is shown but not compared
            whole.setdefault(id(it), []).append(p)
            continue
        it["crops"].append(dict(key=f'{p["path"]}#0', path=p["path"], sp=p["detected"], item=it, conf=conf.get(p["path"], 0.5),
                                box=kp.main_box(p["path"], p["detected"]), vec=np.frombuffer(p["embedding"], np.float32)))
        for c in db.execute("SELECT * FROM crops WHERE path=? AND embedder=? ORDER BY k", (p["path"], config.EMBEDDER)):
            it["crops"].append(dict(key=f'{p["path"]}#{c["k"]}', path=p["path"], sp=p["detected"], item=it, conf=c["conf"],
                                    box=(c["x0"], c["y0"], c["x1"], c["y1"]), vec=np.frombuffer(c["embedding"], np.float32)))
    # a post where the detector saw no dog or cat on any photo, but whose species is known (its words, vmtech's field,
    # or a look at the photos, --species): its whole photos are compared, as for other species; a post whose photos
    # hold no animal is set "none" (Andrey, 16.12.2026: 25 posts were never compared)
    for it in items.values():
        if not it["crops"] and it["said"] in ("dog", "cat"):
            for p in whole.get(id(it), []):
                w, h = kp.image(p["path"]).size
                it["crops"].append(dict(key=f'{p["path"]}#0', path=p["path"], sp=it["said"], item=it, conf=0.0,
                                        box=(0, 0, w, h), vec=np.frombuffer(p["embedding"], np.float32)))
    db.commit()

    # 1. the animals of each post: its crops that look alike are one animal; a screenshot with two dogs gives two
    units = []
    for it in items.values():
        it["ekind"], it["fixed"] = kind_of(it)
        it["sex"] = sex_of(it)
        it["several"] = says_several(it["name"], it["description"]) or it["ocr_several"]
        if it["ekind"] not in ("lost", "found"):  # back home, or not lost: not paired
            it["units"] = []
            continue
        thr = SAME_ANIMAL_COS_MULTI if it["several"] else SAME_ANIMAL_COS
        u = Union(it["crops"])
        for i, a in enumerate(it["crops"]):
            for b in it["crops"][i + 1:]:
                if float(a["vec"] @ b["vec"]) >= thr:
                    u.join(a, b)
        groups = {}
        for c in it["crops"]:
            groups.setdefault(u.root(c), []).append(c)
        it["units"] = []
        for crops in groups.values():
            sp = it["said"] if it["said"] in ("dog", "cat") else vote(crops)
            unit = dict(item=it, crops=crops, sp=sp, kind=it["ekind"])
            for c in crops:
                c["unit"] = unit
            it["units"].append(unit)
            units.append(unit)

    # 2. one picture under several posts: one animal (a post copied to the other site, a screenshot of a post, a
    # finder's post filed twice), per animal of the picture
    u = Union(units)
    allc = [c for un in units for c in un["crops"]]
    V = np.stack([c["vec"] for c in allc]) if allc else np.zeros((0, 1))
    S = V @ V.T
    checked = 0
    for i, j in zip(*np.nonzero(np.triu(S >= CANDIDATE_COS, 1))):
        a, b = allc[i], allc[j]
        if a["item"] is b["item"] or u.root(a["unit"]) == u.root(b["unit"]):
            continue
        checked += 1
        if (config.SAME_PHOTO_COS and S[i, j] >= config.SAME_PHOTO_COS) or kp.inliers(a, b) >= SAME_INLIERS:
            u.join(a["unit"], b["unit"])
        if checked % 200 == 0:
            db.commit()
    db.commit()
    groups = {}
    for un in units:
        groups.setdefault(u.root(un), []).append(un)
    animals, both = [], []
    for us in groups.values():
        posts = list(dict.fromkeys(id(un["item"]) for un in us))
        members = [next(un["item"] for un in us if id(un["item"]) == x) for x in posts]
        members.sort(key=lambda m: (m["source"] != "vmtech", -len(m["photos"])))  # vmtech first: checked by people
        # a post with several animals says lost or found of one of them, we don't know which: its kind counts only
        # when no post of this animal shows it alone (a found boxer's screenshot also showed a lost golden dog, Milo;
        # it made the golden dog "found" for three owners of golden dogs, 16.12.2026)
        sure = [un for un in us if len(un["item"]["units"]) == 1]
        kinds = {un["kind"] for un in (sure or us)}
        # one picture under lost and under found: the animal is found (a finder used the owner's photo, or someone
        # filed it wrong; #380/#381 "miran, gladan", #266/#263 one author, "ogrlicu nema"); its lost posts are
        # searched as found (Andrey, 16.12.2026)
        if len(kinds) == 2:
            kinds = {"found"}
            for un in us:
                if un["kind"] == "lost":
                    un["kind"] = "found"
                    if len(un["item"]["units"]) == 1 and not un["item"]["fixed"]:
                        un["item"]["fixed"], un["item"]["ekind"] = "по той же картинке", "found"
            both.append(us)
        # the species its posts name; else the detector's, the more confident class over all its photos (#79 a grey
        # cat taken for a dog at 0.43, #301 the same cat at 0.93)
        sps = [un["sp"] for un in us if un["item"]["said"] in ("dog", "cat")]
        sp = max(set(sps), key=sps.count) if sps else vote([c for un in us for c in un["crops"]])
        sexes = {un["item"]["sex"] for un in (sure or us) if un["item"]["sex"] and len(un["item"]["units"]) == 1}
        a = dict(units=us, members=members, kinds=kinds, sp=sp,
                 sex=sexes.pop() if len(sexes) == 1 else "",
                 V={k: np.stack([c["vec"] for un in us if un["kind"] == k or len(kinds) == 1 for c in un["crops"]])
                    for k in kinds})
        for un in us:
            un["animal"] = a
        animals.append(a)

    # 3. lost <-> found: per lost animal, its candidates, best first
    blocks, hidden_sex = [], 0
    for a in animals:
        if "lost" not in a["kinds"] or a["sp"] == "other":
            continue
        hi, mid = config.thresholds(a["sp"])
        cands, other_sex = [], 0
        for b in animals:
            if b is a or "found" not in b["kinds"] or b["sp"] != a["sp"]:
                continue
            s = float((a["V"]["lost"] @ b["V"]["found"].T).max())
            if s >= (mid if min_score is None else min_score):
                if a["sex"] and b["sex"] and a["sex"] != b["sex"]:
                    other_sex += 1
                    continue
                cands.append((s, "high" if s >= hi else "mid", b))
        if cands:
            cands.sort(key=lambda x: -x[0])
            blocks.append((cands[0][0], a, cands[:CANDIDATES], other_sex))
        hidden_sex += other_sex
    blocks.sort(key=lambda x: -x[0])
    stays = [it for it in items.values() if it["ekind"] == "stays"]
    home = sum(it["ekind"] == "home" for it in items.values())
    both = [us[0]["animal"] for us in both]
    review(animals, out)
    eye = eye_pairs(animals, out)
    color_page(animals, out)
    multi = [a for a in animals if len(a["members"]) > 1 and all(a is not b for b in both)]
    path = os.path.join(out, "pairs.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page(items, animals, blocks, both, multi, stays, home, out, eye))
    fixed = sum(bool(it["fixed"]) for it in items.values())
    split = sum(len(it["units"]) > 1 for it in items.values())
    print(f"items {len(items)}, not compared (no animal, species unknown) {sum(not it['crops'] for it in items.values())}, "
          f"whole photos compared {sum(any(c['conf'] == 0.0 for c in it['crops']) for it in items.values())}, "
          f"lost->found by place {sum(it['fixed'] == 'по месту' for it in items.values())} + by text "
          f"{sum(it['fixed'] == 'по тексту' for it in items.values())} + by picture "
          f"{sum(it['fixed'] == 'по картинке' for it in items.values())} + by the same picture found "
          f"{sum(it['fixed'] == 'по той же картинке' for it in items.values())}; posts with several animals {split}; "
          f"animals {len(animals)}; same-picture checks {checked}; lost animals with candidates {len(blocks)}, "
          f"pairs {sum(len(c) for _, _, c, _ in blocks)}; one picture lost+found {len(both)}, "
          f"one animal in several posts {len(multi)}; back home {home}, not lost {len(stays)}, candidates of the other "
          f"sex hidden {hidden_sex} -> {path}  (fixed {fixed})")


def vote(crops: list) -> str:
    w = {}
    for c in crops:
        w[c["sp"]] = w.get(c["sp"], 0.0) + max(c["conf"], 0.01)
    return max(w, key=w.get)


CANDIDATES = 5  # per lost animal
REVIEW_TOP = 20  # candidates per lost animal for the look by eye, whatever their similarity (Andrey, 16.12.2026)


# coat colours for the grid by eye (Andrey, 16.12.2026): from the post's words, base forms only ("bela", "crni"): "sa
# belom flekom", "belim šapama" is a patch, not the coat; "svetlo braon oči" are eyes; else from the crop's own colour
COLORS = [  # (group, words), checked in this order; one animal may fall into two groups
    ("чёрно-белые", r"crn[oa]?[\s-]*bel|bel[oa]?[\s-]*crn|черно-бел|чёрно-бел|бело-черн|бело-чёрн"),
    ("пёстрые, трёхцветные, тигровые", r"\b[šs]aren|trobojn|kornja[čc]|tigrast|трёхцвет|трехцвет|тигр|полосат|пятнист"),
    ("белые и светлые", r"\bbel[aio]\b|\bbel\b|\bkrem|бел[ыа]|светл|кремов"),
    ("чёрные", r"\bcrn[aio]?\b|черн|чёрн"),
    ("рыжие, коричневые, золотистые", r"\bbraon|sme[đd]j?|ri[đd]j?|\bri[dđ][aio]?\b|narand|\b[žz]ut|zlat|\bbe[žz]|рыж|коричн|золот|бежев"),
    ("серые", r"\bsiv[aoi]?\b|\bсер[ыоа]"),
]


def colors_of(a: dict, out: str) -> list[str]:
    t = " ".join(" ".join(x or "" for x in (m["facts"], m["description"])) for m in a["members"]).lower()
    groups = [g for g, w in COLORS if re.search(w, t)]
    if "чёрно-белые" in groups:
        groups = [g for g in groups if g not in ("белые и светлые", "чёрные")]
    if groups:
        return groups
    from PIL import Image

    c = a["units"][0]["crops"][0]
    x0, y0, x1, y1 = c["box"]
    w, h = x1 - x0, y1 - y0
    im = Image.open(os.path.join(out, c["path"])).convert("HSV").crop((x0 + w / 4, y0 + h / 4, x1 - w / 4, y1 - h / 4))
    hsv = np.asarray(im.resize((32, 32)), np.float32).reshape(-1, 3) / 255
    hue, sat, val = np.median(hsv, 0)
    if val > 0.7 and sat < 0.25:
        return ["белые и светлые"]
    if val < 0.25:
        return ["чёрные"]
    if sat > 0.3 and (hue < 0.12 or hue > 0.95):
        return ["рыжие, коричневые, золотистые"]
    return ["серые"] if sat < 0.15 else ["другие"]


def color_page(animals: list, out: str):
    """colors.html: per species and coat colour, every lost animal beside every found one, small, to look through by
    eye (Andrey, 16.12.2026: a white dog he found by eye was not among the pairs). Thumbnails go to thumbs/; a click
    opens the whole photo."""
    from PIL import Image

    e = html.escape
    os.makedirs(os.path.join(out, "thumbs"), exist_ok=True)

    def tile(a, kind):
        un = next((u for u in a["units"] if u["kind"] == kind), a["units"][0])
        c = un["crops"][0]
        name = "thumbs/" + re.sub(r"[^\w.-]", "_", c["key"]) + ".jpg"
        if not os.path.exists(os.path.join(out, name)):
            im = Image.open(os.path.join(out, c["path"])).convert("RGB")
            x0, y0, x1, y1 = c["box"]
            gx, gy = (x1 - x0) * 0.15, (y1 - y0) * 0.15
            im = im.crop((max(0, x0 - gx), max(0, y0 - gy), min(im.width, x1 + gx), min(im.height, y1 + gy)))
            im.thumbnail((360, 240))
            im.save(os.path.join(out, name), quality=85)
        m = un["item"]
        n = f'#{int(m["number"])}' if m.get("number") else ""
        tip = " · ".join(x for x in (m["place"], m["name"], m["facts"], m["description"]) if x)[:400]
        num = (f'<a class="ns" data-n="{n}" href="{e(NESTALE)}/" target="_blank" rel="noopener">{n}</a>' if n else
               f'<a href="{e(m["url"])}" target="_blank" rel="noopener">vmtech</a>')
        more = f" +{len(a['members']) - 1}" if len(a["members"]) > 1 else ""
        return (f'<span class="t"><a href="{e(c["path"])}" target="_blank"><img src="{e(name)}" title="{e(tip)}"></a>'
                f'<br>{num}{more}</span>')

    groups = {}
    for a in animals:
        if a["sp"] not in ("dog", "cat") or not a["units"]:
            continue
        for g in colors_of(a, out):
            groups.setdefault((a["sp"], g), []).append(a)
    order = [g for g, _ in COLORS] + ["другие"]
    body = []
    for sp, title in (("dog", "Собаки"), ("cat", "Кошки")):
        body.append(f"<h2>{title}</h2>")
        for g in order:
            aa = groups.get((sp, g), [])
            lost = [tile(a, "lost") for a in aa if "lost" in a["kinds"]]
            found = [tile(a, "found") for a in aa if "found" in a["kinds"]]
            if not aa:
                continue
            body.append(f'<h3>{g}: потеряно {len(lost)}, найдено {len(found)}</h3><div class="g"><div class="l">'
                        f'{"".join(lost) or "—"}</div><div class="f">{"".join(found) or "—"}</div></div>')
    css = (".g{display:grid;grid-template-columns:1fr 1fr;gap:12px}.l{border-left:4px solid #b00020;padding-left:6px}"
           ".f{border-left:4px solid #0a7d32;padding-left:6px}.t{display:inline-block;text-align:center;margin:3px;"
           "font-size:12px;vertical-align:top}.t img{height:120px;border-radius:4px}")
    with open(os.path.join(out, "colors.html"), "w", encoding="utf-8") as f:
        f.write(f'<!doctype html><meta charset="utf-8"><title>По окрасу: внешние сайты</title><style>{CSS}{css}</style>'
                f'<h1>По окрасу: слева потерянные, справа найденные</h1><p class="small">Окрас — из текста объявления '
                f'(«bela», «crni», «Окрас: …»), а где его нет — по цвету самого животного на фото, поэтому бывают '
                f'промахи; одно животное может быть в двух группах. Наведите на фото — описание, клик — фото целиком, '
                f'клик по номеру Nestale копирует его для их поиска. «+N» — ещё N объявлений этого животного.</p>'
                f'{"".join(body)}{COPY_JS}')


def eye_pairs(animals: list, out: str) -> list:
    """Pairs found by looking at the review sheets by eye (eye_pairs.json: lost and found post keys, level, note;
    Andrey, 16.12.2026): (score, level, note, lost animal, found animal)."""
    import json

    path = os.path.join(out, "eye_pairs.json")
    if not os.path.exists(path):
        return []
    of = {f'{m["source"]}:{m["ext_id"]}': a for a in animals for m in a["members"]}
    res = []
    for p in json.load(open(path, encoding="utf-8")):
        a, b = of.get(p["lost"]), of.get(p["found"])
        if a is None or b is None or "lost" not in a["kinds"] or "found" not in b["kinds"]:
            continue  # gone from the sites, or its status changed
        res.append((float((a["V"]["lost"] @ b["V"]["found"].T).max()), p["level"], p["note"], a, b))
    res.sort(key=lambda x: ({"strong": 0, "maybe": 1}.get(x[1], 2), -x[0]))
    return res


def review(animals: list, out: str):
    """review.json: per lost animal, its REVIEW_TOP most similar found animals of its species, with no threshold and
    no sex filter, to be looked at by eye: a white dog Andrey found by eye was not on the page (16.12.2026)."""
    import json

    def post(m):
        return dict(key=f'{m["source"]}:{m["ext_id"]}', number=m.get("number"), sex=m["sex"], place=m["place"],
                    text=" · ".join(x for x in (m["name"], m["facts"], m["description"]) if x)[:400])

    def crops(a, kind):
        return [dict(path=c["path"], box=c["box"]) for un in a["units"] if un["kind"] == kind or len(a["kinds"]) == 1
                for c in un["crops"]][:4]

    rows = []
    for a in animals:
        if "lost" not in a["kinds"] or a["sp"] == "other":
            continue
        cands = sorted(((float((a["V"]["lost"] @ b["V"]["found"].T).max()), b) for b in animals
                        if b is not a and "found" in b["kinds"] and b["sp"] == a["sp"]), key=lambda x: -x[0])
        rows.append(dict(id=len(rows) + 1, sp=a["sp"], sex=a["sex"], crops=crops(a, "lost"),
                         posts=[post(m) for m in a["members"]],
                         cands=[dict(score=round(sc, 3), sex=b["sex"], crops=crops(b, "found"),
                                     posts=[post(m) for m in b["members"]]) for sc, b in cands[:REVIEW_TOP]]))
    with open(os.path.join(out, "review.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    # the other way round, for found animals compared by whole photos (the detector saw no dog or cat: a fluffy dog is
    # a "bear" or a "teddy bear" to it, 16.12.2026): their REVIEW_TOP most similar lost animals
    rows = []
    for b in animals:
        if "found" not in b["kinds"] or not any(c["conf"] == 0.0 for un in b["units"] for c in un["crops"]):
            continue
        cands = sorted(((float((a["V"]["lost"] @ b["V"]["found"].T).max()), a) for a in animals
                        if a is not b and "lost" in a["kinds"] and a["sp"] == b["sp"]), key=lambda x: -x[0])
        rows.append(dict(id=len(rows) + 1, sp=b["sp"], sex=b["sex"], crops=crops(b, "found"),
                         posts=[post(m) for m in b["members"]],
                         cands=[dict(score=round(sc, 3), sex=a["sex"], crops=crops(a, "lost"),
                                     posts=[post(m) for m in a["members"]]) for sc, a in cands[:REVIEW_TOP]]))
    with open(os.path.join(out, "review_found.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)


# ---------------------------------------------------------------- page

CSS = """body{font:14px system-ui,sans-serif;margin:16px}h2{margin-top:32px}
.block{display:grid;grid-template-columns:minmax(320px,1fr) 2fr;gap:16px;border-top:2px solid #999;padding:12px 0}
.block>div,.cand>div{min-width:0}@media (max-width:900px){.block{grid-template-columns:1fr}}.ph img{max-width:100%;object-fit:contain}
.cand{display:grid;grid-template-columns:60px 1fr;gap:8px;border-bottom:1px solid #ddd;padding:0 0 10px;margin-bottom:10px}
.one{border-top:1px solid #ccc;padding:10px 0}
.score{font:600 18px system-ui}.high{color:#0a7d32}.mid{color:#a86200}
.ph{position:relative;display:inline-block;margin:0 4px 4px 0;vertical-align:top}.ph img{height:260px;display:block;border-radius:4px}
.ph i{position:absolute;border:3px solid #e00000;border-radius:3px;pointer-events:none}
.meta{color:#333;margin-top:2px}.meta b{color:#000}.k-lost{color:#b00020}.k-found{color:#0a7d32}.k-stays{color:#6a3d9a}
.warn{background:#ffe9c7;padding:1px 5px;border-radius:3px}.small{color:#666;font-size:12px}
.num{font:600 15px ui-monospace,monospace;background:#eef;padding:0 4px;border-radius:3px;user-select:all}
#toast{display:none;position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#222;color:#fff;
padding:10px 16px;border-radius:8px;font-size:15px;z-index:9}"""
KIND = {"lost": "потерян", "found": "найден", "home": "дома", "stays": "не пропал"}
# Safari: navigator.clipboard is not offered to a file:// page, execCommand("copy") in the click is
COPY_JS = """<div id="toast"></div><script>
document.addEventListener('click', function (ev) {
  var a = ev.target.closest('a.ns'); if (!a) return;
  var t = document.createElement('textarea'); t.value = a.dataset.n; t.style.position = 'fixed'; t.style.opacity = '0';
  document.body.appendChild(t); t.select(); var ok = false; try { ok = document.execCommand('copy'); } catch (e) {}
  t.remove();
  var b = document.getElementById('toast');
  b.textContent = ok ? 'Скопировано ' + a.dataset.n + ': вставьте в поиск Nestale (Cmd+V)'
                     : 'Введите в поиск Nestale: ' + a.dataset.n;
  b.style.display = 'block'; clearTimeout(b._t); b._t = setTimeout(function () { b.style.display = 'none'; }, 6000);
});
</script>"""
_sizes: dict[str, tuple[int, int]] = {}


def post_line(m: dict) -> str:
    e = html.escape
    kind = f'<b class="k-{m["ekind"]}">{KIND[m["ekind"]]}</b>'
    if m["fixed"]:
        kind += f' <span class="warn">на сайте «{KIND[m["kind"]]}», {m["fixed"]} {KIND[m["ekind"]]}</span>'
    if len(m["units"]) > 1:
        kind += f' <span class="warn">на снимках {len(m["units"])} разных животных</span>'
    bits = [kind, e(LABEL[m["source"]])] + [e(x) for x in (m["place"], m["date"], m["name"]) if x]
    desc = " · ".join(e(x) for x in (m["facts"], m["description"]) if x)
    if m["source"] == "nestale" and m.get("number"):
        # Nestale šape has no page per post and reads nothing from the address: the click copies "#123" and opens the
        # gallery; pasted into its search, the number shows exactly this post (Andrey, 15.12.2026)
        n = f'#{int(m["number"])}'
        link = (f'<a class="ns" data-n="{n}" href="{e(NESTALE)}/" target="_blank" rel="noopener">оригинал</a> '
                f'<b class="num">{n}</b>')
    else:
        link = f'<a href="{e(m["url"])}" target="_blank" rel="noopener">оригинал</a>'
    return f'<div class="meta">{" · ".join(bits)} · {link}</div><div class="small">{desc[:300]}</div>'


def photo(path: str, boxes: list, out: str) -> str:
    """The photo itself, full size from photos/ (open the page in its place); a click opens it in a new tab to zoom in
    (Andrey, 15.12.2026). boxes: this animal, outlined when the photo shows another animal too."""
    e = html.escape
    if path not in _sizes:
        from PIL import Image

        _sizes[path] = Image.open(os.path.join(out, path)).size
    w, h = _sizes[path]
    marks = "".join(f'<i style="left:{100 * x0 / w:.1f}%;top:{100 * y0 / h:.1f}%;width:{100 * (x1 - x0) / w:.1f}%;'
                    f'height:{100 * (y1 - y0) / h:.1f}%"></i>' for x0, y0, x1, y1 in boxes)
    return f'<span class="ph"><a href="{e(path)}" target="_blank"><img src="{e(path)}" loading="lazy"></a>{marks}</span>'


def side(a: dict, out: str, kind: str | None = None) -> str:
    """An animal: its photos (every post's: one is often a screenshot, another the original, sharper to zoom into),
    then every post."""
    order = sorted(a["units"], key=lambda un: un["kind"] != kind)
    mine, shown = {}, []
    for un in order:
        for c in un["crops"]:
            mine.setdefault(c["path"], []).append(c["box"])
        for p in un["item"]["photos"]:
            if p not in shown:
                shown.append(p)
    shown = shown[:6]
    total = {}
    for m in a["members"]:
        for un in m["units"]:
            for c in un["crops"]:
                total[c["path"]] = total.get(c["path"], 0) + 1
    imgs = "".join(photo(p, mine.get(p, []) if total.get(p, 0) > len(mine.get(p, [])) else [], out) for p in shown)
    more = f'<div class="small">одно животное в {len(a["members"])} объявлениях:</div>' if len(a["members"]) > 1 else ""
    return f'<div class="side">{imgs}{more}{"".join(post_line(m) for m in a["members"])}</div>'


def page(items: dict, animals: list, blocks: list, both: list, multi: list, stays: list, home: int, out: str,
         eye: list) -> str:
    rows = []
    rows_eye = [f'<div class="block"><div>{side(a, out, "lost")}</div><div><div class="cand"><div class="score '
                f'{"high" if lev == "strong" else "mid"}">{s:.2f}</div><div><div class="warn">'
                f'{ {"strong": "сильный кандидат", "unsure": "по фото не решить"}.get(lev, "возможный")}: {html.escape(note)}</div>'
                f'{side(b, out, "found")}</div></div></div></div>' for s, lev, note, a, b in eye]
    for _, a, cands, other_sex in blocks:
        cs = "".join(f'<div class="cand"><div class="score {label}">{s:.2f}</div>{side(b, out, "found")}</div>'
                     for s, label, b in cands)
        if other_sex:
            cs += f'<div class="small">скрыто по полу: {other_sex}</div>'
        rows.append(f'<div class="block"><div>{side(a, out, "lost")}</div><div>{cs}</div></div>')
    rows_both = [f'<div class="one">{side(a, out)}</div>' for a in both]
    rows_multi = [f'<div class="one">{side(a, out)}</div>' for a in multi]
    rows_stays = [f'<div class="one"><div class="side">{"".join(photo(p, [], out) for p in it["photos"][:6])}'
                  f'{post_line(it)}</div></div>' for it in stays]
    fixed = sum(bool(it["fixed"]) for it in items.values())
    split = sum(len(it["units"]) > 1 for it in items.values())
    return (f'<!doctype html><meta charset="utf-8"><title>Пары: внешние сайты</title><style>{CSS}</style>'
            f'<h1>Возможные пары: pomoc.vmtech.rs + Nestale šape</h1>'
            f'<p>Локальная тестовая база, {time.strftime("%d.%m.%Y %H:%M")}. Объявлений {len(items)}, животных '
            f'{len(animals)}. Объявления с одной и той же картинкой (даже скриншот, обрезка или фото с надписью) '
            f'склеены в одно животное; если на снимке разные животные ({split} объявлений), каждое считается '
            f'отдельно, и объявление попадает к обоим — нужное животное обведено красной рамкой. У {fixed} объявлений '
            f'Nestale со статусом «потерян» ручная поправка, место (ветеринар, приют), текст объявления или надпись на картинке говорит, что животное найдено: '
            f'они считаются найденными. Слева потерянное животное, справа до {CANDIDATES} кандидатов, лучший сверху; '
            f'сходство — лучшее по всем снимкам, <span class="high">зелёное</span> — высокое, '
            f'<span class="mid">оранжевое</span> — среднее. Модель путает похожих собак одной породы и окраса: '
            f'каждую пару нужно проверить глазами. Клик по фото открывает его целиком.</p>'
            f'<h2>Найдено при ручной проверке ({len(rows_eye)})</h2><p class="small">Для каждого потерянного '
            f'животного 20 ближайших найденных без порога просмотрены глазами (16.12.2026); здесь пары, где совпадают '
            f'приметы. Сходство модели у них обычно ниже порога, и в списке ниже их нет. Число — сходство модели.</p>'
            f'{"".join(rows_eye) or "<p>нет</p>"}'
            f'<h2>Потерянные и их кандидаты ({len(blocks)})</h2>{"".join(rows) or "<p>нет</p>"}'
            f'<h2>Одно фото и в «потерян», и в «найден» ({len(both)})</h2><p class="small">Считаю найденным: либо '
            f'нашедший взял фото хозяина, либо кто-то перепутал статус; «потерянные» объявления этого животного '
            f'ищутся как найденные.</p>{"".join(rows_both) or "<p>нет</p>"}'
            f'<h2>Не пропали, нужна помощь на месте ({len(stays)})</h2><p class="small">Животное сидит на месте (во '
            f'дворе, в вольере), его нужно кормить или забрать; в пары не попадает. Ещё {home} объявлений Nestale '
            f'говорят, что животное уже дома, — их нет на странице.</p>{"".join(rows_stays) or "<p>нет</p>"}'
            f'<details><summary><b>Одно животное в нескольких объявлениях ({len(multi)})</b></summary>'
            f'{"".join(rows_multi) or "<p>нет</p>"}</details>{COPY_JS}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("steps", nargs="*", default=["fetch", "match"], choices=["fetch", "match"])
    ap.add_argument("--out", default=os.path.join(ROOT, "local", "extdb"))
    ap.add_argument("--min", type=float, default=None, help="lowest similarity to list; default: the mid threshold")
    ap.add_argument("--set", nargs=2, action="append", default=[], metavar=("POST", "KIND"),
                    help="a status the sites and the rules get wrong, said by Andrey: POST is a Nestale number (139 "
                         "or #139) or vmtech:<id>, KIND found|lost|site (back to the site's); kept across runs")
    ap.add_argument("--species", nargs=2, action="append", default=[], metavar=("POST", "SPECIES"),
                    help="a species the post does not name and the detector gets wrong, seen on its photos: dog|cat, "
                         "none (no animal on its photos), auto (back to words and detector); kept across runs")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    db = sqlite3.connect(os.path.join(args.out, "ext.db"))
    db.executescript(SCHEMA)
    cols = {r[1] for r in db.execute("PRAGMA table_info(items)")}
    for col, typ in (("number", "INTEGER"), ("gone", "REAL"), ("manual_kind", "TEXT"), ("manual_species", "TEXT")):
        if col not in cols:
            db.execute(f"ALTER TABLE items ADD COLUMN {col} {typ}")
    for post, kind in args.set:
        assert kind in ("found", "lost", "site"), kind
        if post.startswith("vmtech:"):
            where, key = "source='vmtech' AND ext_id=?", post.split(":", 1)[1]
        else:
            where, key = "source='nestale' AND number=?", int(post.lstrip("#"))
        n = db.execute(f"UPDATE items SET manual_kind=? WHERE {where}", (None if kind == "site" else kind, key)).rowcount
        print(f"{post}: {kind} ({n} post)")
    for post, sp in args.species:
        assert sp in ("dog", "cat", "none", "auto"), sp
        if post.startswith("vmtech:"):
            where, key = "source='vmtech' AND ext_id=?", post.split(":", 1)[1]
        else:
            where, key = "source='nestale' AND number=?", int(post.lstrip("#"))
        n = db.execute(f"UPDATE items SET manual_species=? WHERE {where}", (None if sp == "auto" else sp, key)).rowcount
        print(f"{post}: {sp} ({n} post)")
    db.commit()
    if "fetch" in args.steps:
        fetch(db, args.out)
    if "match" in args.steps:
        match(db, args.out, args.min)


if __name__ == "__main__":
    main()
