"""Sites read automatically: their lost and found animals become posts from elsewhere (posts.py).

Volunteers send single posts to the bot; a site that publishes its animals in a machine-readable list is read here
every FEED_POLL_MIN minutes instead (config.FEEDS turns each on). Only sites whose robots.txt allows it, or whose
people agreed.

What is kept of an item: a link to it, lost/found, species, the settlement (one of config.PLACES, never a street:
empty houses are looted), the animal's name to find it in the site's own search, and the embedding of the animal.
Not the picture, not even the cut-out animal (a part of a photo published elsewhere is still that photo): it is
downloaded, cut and embedded in memory and dropped. The site shows the link only. No description, no contacts.

An item is looked at once, whatever came of it (feed_items): a post an admin deleted is not brought back. An item
gone from the site, or marked "back home", takes its post with it.
"""
from __future__ import annotations

import sqlite3
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass

import requests

import config
import db
import imaging
import notify
import posts
import service
import translit
from embedders import get_embedder

MAX_BYTES = 15 * 1024 * 1024
TIMEOUT = 30


@dataclass
class Item:
    ext_id: str
    kind: str | None       # lost | found; None: the animal is back home
    created: float         # when it was posted there (unix time)
    place: str = ""        # free text from the site: only a known settlement is kept
    name: str = ""         # the animal's name, if any


def _get(url: str) -> requests.Response:
    r = requests.get(url, timeout=TIMEOUT, stream=True,
                     headers={"User-Agent": f"{_fold(config.SITE_NAME).title()} (+{config.BASE_URL}/o-sajtu)"})
    try:
        r.raise_for_status()
        body = r.raw.read(MAX_BYTES + 1, decode_content=True)
    finally:
        r.close()
    if len(body) > MAX_BYTES:
        raise ValueError("too large")
    r._content = body
    return r


class Nestale:
    """Nestale šape (Barič): a gallery of lost, seen and found dogs (some cats), filled in by owners and finders.
    Its robots.txt allows everything. The list is /api/reports?view=gallery, the picture /photo/<id>. Items have no
    page of their own, so the link is the gallery with the item's id after #, and the name goes into the hint."""
    label = "Nestale šape"
    KIND = {"lost": "lost", "found": "found", "seen": "found", "home": None}  # "seen": someone saw it, the owner wants it

    def items(self) -> list[Item]:
        rows = _get(f"{config.FEED_NESTALE_URL}/api/reports?view=gallery").json()
        if not isinstance(rows, list):
            raise ValueError("not a list")
        out = []
        for r in rows:
            status, rid = r.get("status"), str(r.get("id") or "")
            if status not in self.KIND or not rid or len(rid) > 80:
                continue  # a status the site added later: not guessed
            created = r.get("created")
            created = created / 1000 if isinstance(created, (int, float)) else time.time()
            out.append(Item(rid, self.KIND[status], created, str(r.get("where") or ""), str(r.get("name") or "")))
        return out

    def url(self, ext_id: str) -> str:
        return f"{config.FEED_NESTALE_URL}/#{ext_id}"

    def photo(self, ext_id: str) -> bytes:
        return _get(f"{config.FEED_NESTALE_URL}/photo/{requests.utils.quote(ext_id, safe='')}").content


FEEDS = {"nestale": Nestale()}


# ---------------------------------------------------------------- the item's few facts

def _fold(s: str) -> str:
    s = translit.to_latin(s).lower().replace("đ", "dj")
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def place_of(text: str) -> str | None:
    """The first settlement of config.PLACES named in the text ("Mislođin/Barič" -> Mislođin); streets are dropped."""
    t = _fold(text or "")
    found = [(t.find(_fold(p)), p) for p in config.PLACES]
    found = [x for x in found if x[0] >= 0]
    return min(found)[1] if found else None


def name_of(text: str) -> str | None:
    name = " ".join((text or "").split())[:40]
    return name if name and any(ch.isalpha() for ch in name) else None


def _detect(im):
    """(species, box) of the largest dog, else cat; (None, None) if there is neither."""
    for species in ("dog", "cat"):
        box, ok = imaging.find_animal(im, species)
        if ok:
            return species, box
    return None, None


# ---------------------------------------------------------------- one item (runs in service.worker)

def _record(source: str, it: Item, state: str, post_id: int | None = None):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO feed_items (source, ext_id, state, kind, post_id, seen_at) VALUES (?,?,?,?,?,?)",
                  (source, it.ext_id, state, it.kind, post_id, db.now()))


def _insert(feed, it: Item, species: str, pid: str, vecs, h) -> int:
    with db.tx() as c:
        cur = c.execute("INSERT INTO posts (kind, species, status, url, source, area, hint, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (it.kind, species, "open", feed.url(it.ext_id), feed.label, place_of(it.place),
                         name_of(it.name), it.created))
        c.execute("INSERT INTO post_photos (id, post_id, detected, embedder, embedding, hash) VALUES (?,?,1,?,?,?)",
                  (pid, cur.lastrowid, get_embedder().name, vecs[0].tobytes(), h))
        return cur.lastrowid


def add(source: str, it: Item):
    feed = FEEDS[source]
    try:
        raw = feed.photo(it.ext_id)
    except requests.RequestException as e:  # the site is down for a moment: try again at the next poll
        print(f"[feeds] {source} {it.ext_id}: photo not read ({type(e).__name__})", flush=True)
        return
    try:
        im = imaging.sanitize(raw)
    except Exception:
        _record(source, it, "error")
        return
    del raw
    species, box = _detect(im)
    if not species:
        _record(source, it, "no_animal")
        return
    crop = im.crop(box)
    vecs = get_embedder().embed([crop])
    h = imaging.photo_hash(im, crop)
    del im
    with db.tx() as c:
        dup, report = posts._same_as(c, [h], vecs)
    if dup:  # a volunteer sent the same picture to the bot already
        _record(source, it, "dup")  # not its post: if the item goes, the volunteer's post stays
        return
    if report and report["kind"] == it.kind:  # the owner or finder posted here too: the report is enough
        _record(source, it, "repost")
        return
    pid = uuid.uuid4().hex
    try:
        post_id = _insert(feed, it, species, pid, vecs, h)
    except sqlite3.IntegrityError:  # a post with this link is there already
        _record(source, it, "dup")
        return
    with db.tx() as c:
        p = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    _record(source, it, "open", post_id)
    if report:  # the same picture as "lost" here and "found" there: a copied photo, maybe a scam
        notify.admin("adm_post_copy", post=post_id, report=report["id"])
    posts.rebuild_index()
    posts.tell_similar(p, vecs)


def _in_worker(fn):
    """Run fn in service.worker, after what is queued, and wait: a site's hundreds of items must not keep a person's
    report waiting, so they go one at a time between the reports."""
    done = threading.Event()
    service.jobs.put(("call", fn, done))
    done.wait(600)


# ---------------------------------------------------------------- polling

def poll(source: str) -> dict:
    """Read the site once: new items are added, changed ones updated, gone ones removed. Returns counts."""
    feed = FEEDS[source]
    items = feed.items()
    with db.tx() as c:
        known = {r["ext_id"]: r for r in c.execute("SELECT * FROM feed_items WHERE source=?", (source,))}
    if not items and len(known) > 10:
        raise ValueError("empty list")  # more likely a broken page than every animal found at once
    now = time.time()
    current = {it.ext_id: it for it in items}
    n = {"new": 0, "removed": 0, "changed": 0}
    gone = []
    for ext_id, row in known.items():
        it = current.get(ext_id)
        if it is None or (it.kind is None and row["state"] != "home"):  # deleted there, or back home
            if row["post_id"]:
                gone.append(row["post_id"])
            with db.tx() as c:
                if it is None:
                    c.execute("DELETE FROM feed_items WHERE source=? AND ext_id=?", (source, ext_id))
                else:
                    c.execute("UPDATE feed_items SET state='home', kind=NULL, post_id=NULL WHERE source=? AND ext_id=?",
                              (source, ext_id))
            n["removed"] += 1
        elif it.kind and row["state"] == "home":  # missing again: looked at anew below
            with db.tx() as c:
                c.execute("DELETE FROM feed_items WHERE source=? AND ext_id=?", (source, ext_id))
            del known[ext_id]
        elif it.kind and row["post_id"] and row["kind"] != it.kind:  # lost -> found on the site
            with db.tx() as c:
                c.execute("UPDATE posts SET kind=? WHERE id=?", (it.kind, row["post_id"]))
                c.execute("UPDATE feed_items SET kind=? WHERE source=? AND ext_id=?", (it.kind, source, ext_id))
            n["changed"] += 1
    if gone:
        posts.delete(gone)
    elif n["changed"]:
        posts.rebuild_index()
    for it in items:
        if it.ext_id in known:
            continue
        if it.kind is None:
            _record(source, it, "home")
        elif it.created < now - config.POST_DAYS * 86400:  # posts.cleanup would delete it within the hour
            _record(source, it, "old")
        else:
            _in_worker(lambda it=it: add(source, it))
            n["new"] += 1
    return n


def _loop():
    time.sleep(30)  # the models load first
    while True:
        for source in [s for s in config.FEEDS if s in FEEDS]:
            try:
                n = poll(source)
                if any(n.values()):
                    print(f"[feeds] {source}: {n}", flush=True)
            except Exception as e:
                print(f"[feeds] {source} failed: {type(e).__name__}: {e}", flush=True)
                notify.admin_once("adm_feed_failed", every=6 * 3600, source=FEEDS[source].label,
                                  error=type(e).__name__, min=config.FEED_POLL_MIN)
        time.sleep(config.FEED_POLL_MIN * 60)


def start():
    unknown = [s for s in config.FEEDS if s not in FEEDS]
    if unknown:
        print(f"[feeds] unknown FEEDS: {unknown}", flush=True)
    if any(s in FEEDS for s in config.FEEDS):
        threading.Thread(target=_loop, daemon=True).start()
