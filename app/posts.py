"""Posts published elsewhere: Instagram, Facebook groups, Telegram channels, other sites.

Lost and found animals are posted in many places, and the owner's post is often in one place and the finder's in
another. Volunteers send such a post to the bot (a link and a screenshot), and feeds.py reads some sites by itself;
the site shows the source, the date, the place and a link to the post to the people whose animal looks alike: on
their private page and in the search by photo. A post is not a report: nobody on this site wrote it, so there are
no contacts, no answers and no matches table, only a link out.

No picture of a post is kept or shown, not even the cut-out animal (Andrey, 13.12.2026: a part of a photo published
elsewhere is still that photo): it is downloaded, cut and embedded in memory and dropped. The person opens the link
and checks. Lookalike pairs (post - post of the other kind, report - post) go to post_pairs, which the admins go
through in /admin and bring the people together on that platform.
"""
from __future__ import annotations

import os
import re
import threading
import time
import uuid
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import numpy as np

import config
import db
import i18n
import imaging
import notify
import service
from embedders import get_embedder

_index = {"vecs": np.zeros((0, 1), np.float32), "report": np.zeros(0, int), "kind": [], "species": []}
_lock = threading.Lock()


def rebuild_index():
    with db.tx() as c:
        rows = c.execute(
            "SELECT pp.embedding, pp.post_id, p.kind, p.species FROM post_photos pp JOIN posts p ON p.id=pp.post_id "
            "WHERE p.status='open' AND pp.embedding IS NOT NULL AND pp.embedder=?", (get_embedder().name,)).fetchall()
    with _lock:
        _index["vecs"] = (np.stack([np.frombuffer(r["embedding"], np.float32) for r in rows]) if rows
                          else np.zeros((0, 1), np.float32))
        _index["report"] = np.array([r["post_id"] for r in rows], int)
        _index["kind"] = [r["kind"] for r in rows]
        _index["species"] = [r["species"] for r in rows]


def search(vecs: np.ndarray, want_kind: str, species: str, k: int | None = None):
    """[(post_id, score)] best first."""
    if not len(vecs):
        return []
    return service.search_in(_index, _lock, vecs, want_kind, species, k=k or config.POST_TOP_K)


def cards(c, hits):
    """Rows for the pages: (post, score)."""
    out = []
    for pid, score in hits:
        p = c.execute("SELECT * FROM posts WHERE id=? AND status='open'", (pid,)).fetchone()
        if p:
            out.append((p, score))
    return out


def purge_pictures():
    """Screenshots and cut-outs saved before 13.12.2026, when posts still kept them: gone at the next start."""
    if not os.path.isdir(config.POST_DIR):
        return
    n = 0
    for name in os.listdir(config.POST_DIR):
        if name.endswith(".jpg"):
            os.remove(os.path.join(config.POST_DIR, name))
            n += 1
    if n:
        print(f"[posts] removed {n} stored pictures of posts", flush=True)


# ---------------------------------------------------------------- links

# Query parameters that only track who shared the link (igsh identifies the volunteer's Instagram account)
TRACKING = re.compile(r"^(utm_\w+|igsh|igshid|mibextid|fbclid|rdid|share_url|si|ref|__cft__\[0\]|__tn__|_rdr)$")
URL = re.compile(r"https?://[^\s<>\"']+")


def clean_url(url: str) -> str | None:
    """The link without tracking parameters and #fragment; None if it is no http(s) link."""
    url = (url or "").strip().rstrip(".,;:!?)»”")
    try:
        u = urlparse(url)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname or len(url) > 500:
        return None
    query = urlencode([(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not TRACKING.match(k)])
    return urlunparse(("https" if u.scheme == "https" else "http", u.netloc.lower(), u.path, "", query, ""))


def source_of(url: str) -> str:
    host = (urlparse(url).hostname or "").removeprefix("www.").removeprefix("m.")
    if host in ("instagram.com", "instagr.am"):
        return "Instagram"
    if host in ("facebook.com", "fb.com", "fb.watch", "web.facebook.com"):
        return "Facebook"
    if host in ("t.me", "telegram.me"):
        name = urlparse(url).path.strip("/").split("/")[0]
        return f"Telegram @{name}" if name and name != "c" else "Telegram"
    if host in ("x.com", "twitter.com"):
        return "X"
    if host == "tiktok.com":
        return "TikTok"
    return host


def existing(url: str):
    with db.tx() as c:
        return c.execute("SELECT id FROM posts WHERE url=?", (url,)).fetchone()


def create(kind: str, species: str, url: str, added_by: int) -> int:
    with db.tx() as c:
        cur = c.execute("INSERT INTO posts (kind, species, url, source, created_at, added_by) VALUES (?,?,?,?,?,?)",
                        (kind, species, url, source_of(url), db.now(), added_by))
        return cur.lastrowid


def set_area(post_id: int, area: str):
    import translit
    with db.tx() as c:
        c.execute("UPDATE posts SET area=? WHERE id=?", (translit.to_latin(area.strip())[:120], post_id))


# ---------------------------------------------------------------- processing (in service.worker)

def _what(lang, p) -> str:
    return f"{i18n.t(lang, 'kind_' + p['kind'])} · {i18n.t(lang, 'sp_' + p['species'])} · {p['source']}"


def _drop(post_id: int):
    with db.tx() as c:
        c.execute("DELETE FROM posts WHERE id=?", (post_id,))  # its photos' embeddings and its pairs go with it


def _same_as(c, hashes, vecs):
    """(post id, report row) that already hold one of these pictures, each None if there is none.
    Perceptual hashes as for reports (imaging.same_picture), plus near-identical cut-outs (config.SAME_PHOTO_COS)."""
    post = None
    for r in c.execute("SELECT pp.post_id, pp.hash FROM post_photos pp JOIN posts p ON p.id=pp.post_id "
                       "WHERE p.status='open' AND pp.hash IS NOT NULL"):
        if any(imaging.same_picture(h, r["hash"]) for h in hashes):
            post = r["post_id"]
            break
    rid = None
    for r in c.execute("SELECT ph.report_id, ph.hash FROM photos ph JOIN reports r ON r.id=ph.report_id "
                       "WHERE r.status='open' AND ph.hash IS NOT NULL"):
        if any(imaging.same_picture(h, r["hash"]) for h in hashes):
            rid = r["report_id"]
            break
    if rid is None and config.SAME_PHOTO_COS:
        for kind in ("lost", "found"):
            for r_id, s in service.search(vecs, kind, "other", k=1):
                if s >= config.SAME_PHOTO_COS:
                    rid = r_id
    report = c.execute("SELECT id, kind FROM reports WHERE id=?", (rid,)).fetchone() if rid else None
    return post, report


def process(post_id: int, images, lang: str):
    with db.tx() as c:
        p = c.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if not p:  # removed while it waited
        return
    chat = p["added_by"]
    vecs, crops, detected = service.embed_raw_images(images, p["species"])
    hashes = [imaging.photo_hash(im, crop) for im, crop in zip(images, crops)]
    if p["species"] in ("dog", "cat") and not any(detected):
        # the "cut-out" would be the whole screenshot, text and all: its embedding would match nothing useful
        _drop(post_id)
        notify.send_telegram(chat, i18n.t(lang, "tg_post_no_animal", sp=i18n.t(lang, "sp_" + p["species"]).lower()))
        return
    with db.tx() as c:
        dup, report = _same_as(c, hashes, vecs)
    if dup:
        _drop(post_id)
        notify.send_telegram(chat, i18n.t(lang, "tg_post_dup", id=dup))
        return
    if report and report["kind"] == p["kind"]:  # someone reposted a report from this site
        _drop(post_id)
        notify.send_telegram(chat, i18n.t(lang, "tg_post_repost", url=f"{config.BASE_URL}/a/{report['id']}"))
        return
    if report:  # the same picture as "lost" on one side and "found" on the other: a copied photo, maybe a scam
        notify.admin("adm_post_copy", post=post_id, report=report["id"])
    name = get_embedder().name
    with db.tx() as c:
        for v, ok, h in zip(vecs, detected, hashes):  # the pictures themselves are not kept
            pid = uuid.uuid4().hex
            c.execute("INSERT INTO post_photos (id, post_id, detected, embedder, embedding, hash) VALUES (?,?,?,?,?,?)",
                      (pid, post_id, int(ok), name, v.tobytes(), h))
        c.execute("UPDATE posts SET status='open' WHERE id=?", (post_id,))
    rebuild_index()
    hits = tell_similar(p, vecs)
    text = i18n.t(lang, "tg_post_added", id=post_id, what=_what(lang, p))
    if hits:
        text += "\n\n" + i18n.t(lang, "tg_post_similar") + "\n" + "\n".join(
            f"- {config.BASE_URL}/a/{rid}" for rid in hits)
    else:
        text += "\n\n" + i18n.t(lang, "tg_post_none_similar")
    notify.send_telegram(chat, text)


def tell_similar(p, vecs) -> list[int]:
    """Reports on the site that look like the animal of a new post: their authors learn it (Telegram only: the mail
    budget is for the site's own matches), and the pairs go to /admin. Returns the reports' ids, best first."""
    other = "found" if p["kind"] == "lost" else "lost"
    mid = config.thresholds(p["species"])[1]
    scored = [(rid, s) for rid, s in service.search(vecs, other, p["species"]) if s >= mid][:5]
    hits = [rid for rid, _ in scored]
    pair_post(p, vecs, scored)
    with db.tx() as c:
        rows = [c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone() for rid in hits]
    for r in rows:
        if r and r["tg_chat_id"]:
            rl = r["lang"] or i18n.DEFAULT
            notify.tell(r, i18n.t(rl, "post_match_subj", site=config.SITE_NAME),
                        i18n.t(rl, "post_match_body", source=p["source"], url=f"{config.BASE_URL}/r/{r['token']}"),
                        email=False)
    return hits


def failed(post_id: int):
    with db.tx() as c:
        p = c.execute("SELECT added_by FROM posts WHERE id=?", (post_id,)).fetchone()
    _drop(post_id)
    if p:
        notify.send_telegram(p["added_by"], i18n.t(config.ADMIN_LANG, "tg_post_failed"))
    notify.admin("adm_post_error", id=post_id)


def check_report_copy(report_id: int):
    """A new report whose photo is the picture of a post of the other kind (an owner's photo from Instagram posted
    here as "found", say): the admins should look. Same kind is fine: the author posted in both places."""
    with db.tx() as c:
        r = c.execute("SELECT kind FROM reports WHERE id=?", (report_id,)).fetchone()
        mine = service.hashes_of(c, report_id)
        if not (r and mine):
            return
        for row in c.execute("SELECT pp.post_id, pp.hash FROM post_photos pp JOIN posts p ON p.id=pp.post_id "
                             "WHERE p.status='open' AND p.kind!=? AND pp.hash IS NOT NULL", (r["kind"],)):
            if any(imaging.same_picture(h, row["hash"]) for h in mine):
                notify.admin("adm_post_copy", post=row["post_id"], report=report_id)
                return


# ---------------------------------------------------------------- pairs for the admins

def _save_pairs(c, pairs) -> int:
    """pairs: [(lost side, found side, species, score)], a side being ("p", post id) or ("r", report id).
    A pair is kept once, whatever the admins said of it. Returns how many are new."""
    new = 0
    for lost, found, species, score in pairs:
        cols = {"lost_post": None, "lost_report": None, "found_post": None, "found_report": None}
        cols["lost_" + ("post" if lost[0] == "p" else "report")] = lost[1]
        cols["found_" + ("post" if found[0] == "p" else "report")] = found[1]
        cur = c.execute("INSERT OR IGNORE INTO post_pairs (key, lost_post, lost_report, found_post, found_report, "
                        "species, score, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        (f"{lost[0]}{lost[1]}-{found[0]}{found[1]}", cols["lost_post"], cols["lost_report"],
                         cols["found_post"], cols["found_report"], species, round(float(score), 4), db.now()))
        new += cur.rowcount
    return new


def pair_post(p, vecs, reports=None) -> int:
    """Lookalikes of a post (above the middle threshold): posts and reports of the other kind.
    reports: [(report id, score)] when the caller has searched them already."""
    other = "found" if p["kind"] == "lost" else "lost"
    mid = config.thresholds(p["species"])[1]
    if reports is None:
        reports = [(rid, s) for rid, s in service.search(vecs, other, p["species"]) if s >= mid][:5]
    found = [(("p", pid), s) for pid, s in search(vecs, other, p["species"]) if s >= mid]
    found += [(("r", rid), s) for rid, s in reports]
    me = ("p", p["id"])
    pairs = [(me, o, p["species"], s) if p["kind"] == "lost" else (o, me, p["species"], s) for o, s in found]
    with db.tx() as c:
        return _save_pairs(c, pairs)


def pair_report(report_id: int) -> int:
    """Lookalike posts of a new or changed report, for the admins."""
    with db.tx() as c:
        r = c.execute("SELECT id, kind, species FROM reports WHERE id=? AND status='open'", (report_id,)).fetchone()
        vecs = service.vecs_of(c, report_id) if r else None
    if r is None or not vecs.size:
        return 0
    mid = config.thresholds(r["species"])[1]
    me = ("r", report_id)
    pairs = [(me, ("p", pid), r["species"], s) if r["kind"] == "lost" else (("p", pid), me, r["species"], s)
             for pid, s in search(vecs, "found" if r["kind"] == "lost" else "lost", r["species"]) if s >= mid]
    with db.tx() as c:
        return _save_pairs(c, pairs)


def pair_all():
    """At start: every open post against what is there now (posts added before pairs existed, a lost job)."""
    name = get_embedder().name
    with db.tx() as c:
        ps = c.execute("SELECT * FROM posts WHERE status='open'").fetchall()
        vecs = {p["id"]: [np.frombuffer(r["embedding"], np.float32) for r in c.execute(
            "SELECT embedding FROM post_photos WHERE post_id=? AND embedder=? AND embedding IS NOT NULL",
            (p["id"], name))] for p in ps}
    n = sum(pair_post(p, np.stack(vecs[p["id"]])) for p in ps if vecs[p["id"]])
    if n:
        print(f"[posts] {n} new lookalike pairs", flush=True)


def set_verdict(pair_id: int, verdict: str | None) -> bool:
    with db.tx() as c:
        return c.execute("UPDATE post_pairs SET verdict=? WHERE id=?", (verdict, pair_id)).rowcount > 0


def _side(c, pid, rid):
    if pid:
        p = c.execute("SELECT * FROM posts WHERE id=? AND status='open'", (pid,)).fetchone()
        return {"post": p} if p else None
    r = c.execute("SELECT * FROM reports WHERE id=? AND status='open'", (rid,)).fetchone()
    return {"report": r} if r else None


def pairs_for_admin(c, limit=200):
    """[(pair, lost side, found side)]: not looked at yet first, best first; "not the same" ones are left out.
    A side is {"post": row} or {"report": row}; pairs whose post or report is closed or gone are skipped."""
    out = []
    for m in c.execute("SELECT * FROM post_pairs WHERE verdict IS NULL OR verdict='same' "
                       "ORDER BY verdict IS NOT NULL, score DESC LIMIT ?", (limit,)):
        lost = _side(c, m["lost_post"], m["lost_report"])
        found = _side(c, m["found_post"], m["found_report"])
        if lost and found:
            out.append((m, lost, found))
    return out


# ---------------------------------------------------------------- removal

def delete(ids) -> list[int]:
    done = []
    with db.tx() as c:
        have = {r["id"] for r in c.execute(f"SELECT id FROM posts WHERE id IN ({','.join('?' * len(ids))})", list(ids))} if ids else set()
    for pid in ids:
        if pid in have:
            _drop(pid)
            done.append(pid)
    if done:
        rebuild_index()
    return done


def cleanup():
    """Posts go after POST_DAYS; one stuck in processing (its job was lost in a restart) after an hour."""
    t = time.time()
    with db.tx() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM posts WHERE created_at < ? OR (status='processing' AND created_at < ?)",
                                          (t - config.POST_DAYS * 86400, t - 3600))]
    if ids:
        delete(ids)
        print(f"[cleanup] deleted {len(ids)} posts from elsewhere", flush=True)


def counts(since: float = 0) -> dict:
    with db.tx() as c:
        return {"posts": c.execute("SELECT COUNT(*) FROM posts WHERE status='open'").fetchone()[0],
                "new_posts": c.execute("SELECT COUNT(*) FROM posts WHERE created_at>?", (since,)).fetchone()[0],
                "pairs": c.execute("SELECT COUNT(*) FROM post_pairs WHERE verdict IS NULL").fetchone()[0],
                "new_pairs": c.execute("SELECT COUNT(*) FROM post_pairs WHERE created_at>?", (since,)).fetchone()[0]}
