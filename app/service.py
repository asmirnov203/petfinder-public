"""Background processing: embed photos, find matches, retention cleanup."""
from __future__ import annotations

import queue
import re
from collections import defaultdict, deque
import threading
import time
import uuid

import numpy as np
from PIL import Image

import config
import db
import i18n
import imaging
import notify
import telegram_bot
import verify
from embedders import get_embedder

jobs: "queue.Queue[tuple]" = queue.Queue()
_index_lock = threading.Lock()
# In-memory index: one row per photo of an open report. A few thousand rows
# fit easily in RAM and a matrix product over them takes milliseconds.
_index = {"vecs": np.zeros((0, 1), np.float32), "report": np.zeros(0, int), "kind": [], "species": []}


def rebuild_index():
    with db.tx() as c:
        rows = c.execute(
            "SELECT p.embedding, p.report_id, r.kind, r.species FROM photos p JOIN reports r ON r.id=p.report_id "
            "WHERE r.status='open' AND p.embedding IS NOT NULL AND p.embedder=?",
            (get_embedder().name,),
        ).fetchall()
    with _index_lock:
        if rows:
            _index["vecs"] = np.stack([np.frombuffer(r["embedding"], np.float32) for r in rows])
        else:
            _index["vecs"] = np.zeros((0, 1), np.float32)
        _index["report"] = np.array([r["report_id"] for r in rows], int)
        _index["kind"] = [r["kind"] for r in rows]
        _index["species"] = [r["species"] for r in rows]


def search(vecs: np.ndarray, want_kind: str, species: str, exclude: int | None = None, k: int | None = None):
    """Return [(report_id, score)] best first, one entry per report (max over photos)."""
    return search_in(_index, _index_lock, vecs, want_kind, species, exclude, k)


def search_in(index, lock, vecs, want_kind, species, exclude=None, k=None):
    """The search over an index of reports (above) or of posts from elsewhere (posts.py): same shape."""
    k = k or config.TOP_K
    with lock:
        V, R, K, S = index["vecs"], index["report"], index["kind"], index["species"]
        if len(R) == 0:
            return []
        mask = np.array([(kk == want_kind) and (species == "other" or ss in (species, "other"))
                         for kk, ss in zip(K, S)])
        if exclude is not None:
            mask &= R != exclude
        if not mask.any():
            return []
        sims = (vecs @ V[mask].T).max(axis=0)  # best of the query photos for each gallery photo
        best: dict[int, float] = {}
        for rid, s in zip(R[mask], sims):
            if s > best.get(rid, -9):
                best[int(rid)] = float(s)
    ranked = sorted(best.items(), key=lambda x: -x[1])
    return [(r, s) for r, s in ranked if s >= config.MIN_SCORE][:k]


def embed_raw_images(images, species):
    crops, detected = [], []
    for im in images:
        box, ok = imaging.find_animal(im, species)
        crops.append(im.crop(box))
        detected.append(ok)
    return get_embedder().embed(crops), crops, detected


def process_report(report_id: int, images):
    species = species_of(report_id)
    vecs, crops, detected = embed_raw_images(images, species)
    name = get_embedder().name
    with db.tx() as c:
        for im, crop, v, ok in zip(images, crops, vecs, detected):
            pid = uuid.uuid4().hex
            imaging.save_photo(pid, im, crop)
            frac = crop.width * crop.height / (im.width * im.height) if ok else None
            c.execute("INSERT INTO photos (id, report_id, detected, embedder, embedding, hash, box_frac) "
                      "VALUES (?,?,?,?,?,?,?)",
                      (pid, report_id, int(ok), name, v.tobytes(), imaging.photo_hash(im, crop), frac))
        # only dogs and cats can be detected; for other species the whole photo is used without a warning.
        # All photos count, not just the ones added now: a later unclear photo must not bring the warning back.
        seen = c.execute("SELECT MAX(detected) FROM photos WHERE report_id=?", (report_id,)).fetchone()[0]
        note = None if seen or species not in ("dog", "cat") else "no_animal"
        c.execute("UPDATE reports SET status='open', note=? WHERE id=?", (note, report_id))
    rebuild_index()
    refresh_matches(report_id, vecs)
    import posts
    posts.check_report_copy(report_id)
    posts.pair_report(report_id)


def species_of(report_id):
    with db.tx() as c:
        return c.execute("SELECT species FROM reports WHERE id=?", (report_id,)).fetchone()["species"]


def chip_digits(chip: str | None) -> str:
    """Microchip number as digits only ("941 000-012 345 678" -> "941000012345678"); "" if too short to trust."""
    d = "".join(ch for ch in (chip or "") if ch.isdigit())
    return d if len(d) >= config.CHIP_MIN_DIGITS else ""


def chip_matches(c, r) -> list[int]:
    """Open reports of the opposite kind with the same microchip number (any species: people mix them up)."""
    mine = chip_digits(r["chip"])
    if not mine:
        return []
    other = "found" if r["kind"] == "lost" else "lost"
    rows = c.execute("SELECT id, chip FROM reports WHERE kind=? AND status='open' AND id!=? AND chip IS NOT NULL AND chip!=''",
                     (other, r["id"])).fetchall()
    return [x["id"] for x in rows if chip_digits(x["chip"]) == mine]


def refresh_matches(report_id: int, vecs: np.ndarray | None = None):
    with db.tx() as c:
        r = c.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if vecs is None:
            rows = c.execute("SELECT embedding FROM photos WHERE report_id=? AND embedding IS NOT NULL",
                             (report_id,)).fetchall()
            vecs = np.stack([np.frombuffer(x["embedding"], np.float32) for x in rows])
        chip_ids = chip_matches(c, r)
    other = "found" if r["kind"] == "lost" else "lost"
    # the same chip number comes first, then look-alikes by photo
    hits = [(rid, config.CHIP_SCORE) for rid in chip_ids]
    hits += [(rid, s) for rid, s in search(vecs, other, r["species"], exclude=report_id) if rid not in chip_ids]
    new_pairs = []
    with db.tx() as c:
        mine, my_vecs = hashes_of(c, report_id), vecs_of(c, report_id)
        for rid, score in hits:
            lost_id, found_id = (report_id, rid) if r["kind"] == "lost" else (rid, report_id)
            same = int(any(imaging.same_picture(a, b) for a in mine for b in hashes_of(c, rid))
                       or bool(config.SAME_PHOTO_COS and len(my_vecs) and (theirs := vecs_of(c, rid)).size
                               and float((my_vecs @ theirs.T).max()) >= config.SAME_PHOTO_COS))
            cur = c.execute("INSERT OR IGNORE INTO matches (lost_id, found_id, score, created_at, same_photo) VALUES (?,?,?,?,?)",
                            (lost_id, found_id, score, db.now(), same))
            flagged_now = bool(cur.rowcount and same)
            if not cur.rowcount and same:  # a photo added later is a copy
                flagged_now = bool(c.execute("UPDATE matches SET same_photo=1 WHERE lost_id=? AND found_id=? "
                                             "AND same_photo IS NOT 1", (lost_id, found_id)).rowcount)
            if not cur.rowcount and score >= config.CHIP_SCORE:
                # already listed as a look-alike: raise it to a chip match
                cur = c.execute("UPDATE matches SET score=? WHERE lost_id=? AND found_id=? AND score<?",
                                (score, lost_id, found_id, score))
            if cur.rowcount and not same:  # copied photos get a warning on the page, not an alert
                new_pairs.append((lost_id, found_id, score))
            if same:
                print(f"[match] same photo in reports {lost_id} (lost) and {found_id} (found)", flush=True)
                if flagged_now:  # once per pair, not on every refresh
                    notify.admin("adm_same_photo", lost=lost_id, found=found_id)
    if config.VERIFY_PROVIDER != "none":
        for lost_id, found_id, _ in new_pairs[: config.VERIFY_TOP_N]:
            run_verify(lost_id, found_id)
    notify_new_matches(report_id, new_pairs)


def hashes_of(c, report_id):
    return [r["hash"] for r in c.execute("SELECT hash FROM photos WHERE report_id=? AND hash IS NOT NULL", (report_id,))]


def vecs_of(c, report_id) -> np.ndarray:
    rows = c.execute("SELECT embedding FROM photos WHERE report_id=? AND embedder=? AND embedding IS NOT NULL",
                     (report_id, get_embedder().name)).fetchall()
    return np.stack([np.frombuffer(x["embedding"], np.float32) for x in rows]) if rows else np.zeros((0, 1), np.float32)


def backfill_hashes():
    """Photos stored before copy detection existed get their hashes from the saved files."""
    with db.tx() as c:
        pids = [r["id"] for r in c.execute("SELECT id FROM photos WHERE hash IS NULL")]
    for pid in pids:
        try:
            with Image.open(imaging.photo_path(pid)) as im, Image.open(imaging.photo_path(pid, crop=True)) as crop:
                h = imaging.photo_hash(im.convert("RGB"), crop.convert("RGB"))
        except OSError:
            continue
        with db.tx() as c:
            c.execute("UPDATE photos SET hash=? WHERE id=?", (h, pid))
    if pids:
        print(f"[startup] hashed {len(pids)} older photos", flush=True)


def best_crop(report_id):
    with db.tx() as c:
        row = c.execute("SELECT id FROM photos WHERE report_id=? ORDER BY detected DESC LIMIT 1",
                        (report_id,)).fetchone()
    return imaging.photo_path(row["id"], crop=True) if row else None


def run_verify(lost_id, found_id):
    a, b = best_crop(lost_id), best_crop(found_id)
    if not (a and b):
        return
    out = verify.compare(a, b)
    if out:
        with db.tx() as c:
            c.execute("UPDATE matches SET ai_verdict=?, ai_note=? WHERE lost_id=? AND found_id=?",
                      (out[0], out[1], lost_id, found_id))


def notify_new_matches(report_id, pairs):
    """Tell people about new look-alikes: the author of the report that triggered the refresh gets one mail,
    and each report on the other side gets one too (strongest first, at most 3 per refresh)."""
    with db.tx() as c:
        src = c.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    if not src:
        return
    mid = config.thresholds(src["species"])[1]
    others = [f if src["kind"] == "lost" else l for l, f, score in pairs if score >= mid]
    if not others:
        return
    mail_match(src)
    for oid in others[:3]:
        with db.tx() as c:
            mail_match(c.execute("SELECT * FROM reports WHERE id=?", (oid,)).fetchone())


_match_mails: dict[int, deque] = defaultdict(deque)
_match_lock = threading.Lock()


def match_mail_allowed(report_id: int) -> bool:
    """At most MATCH_MAILS_PER_REPORT_PER_DAY match e-mails per report a day (Telegram is not limited)."""
    with _match_lock:
        now = time.time()
        for k in [k for k, q in _match_mails.items() if not q or q[-1] < now - 86400]:
            del _match_mails[k]
        q = _match_mails[report_id]
        while q and q[0] < now - 86400:
            q.popleft()
        if len(q) >= config.MATCH_MAILS_PER_REPORT_PER_DAY:
            return False
        q.append(now)
        return True


def mail_match(r):
    """"A possible match appeared" in the report's language: owners and finders get different wording."""
    if not r:
        return
    lang = r["lang"] or i18n.DEFAULT
    key = "mail_match" if r["kind"] == "lost" else "mail_match_found"
    body = i18n.t(lang, key + "_body", url=f"{config.BASE_URL}/r/{r['token']}")
    if not r["tg_chat_id"] and config.TELEGRAM_BOT_TOKEN:  # e-mail only: say that more matches may come without a mail, and how to see them sooner
        body += i18n.t(lang, "mail_limit_tip")
    notify.tell(r, i18n.t(lang, key + "_subj", site=config.SITE_NAME), body,
                bulk=True, email=bool(r["contact_email"]) and match_mail_allowed(r["id"]))


def delete_report(report_id: int):
    delete_reports([report_id])


def id_list(ids, most=20) -> str:
    """"#3, #5, #8" for admin messages; a long list is cut."""
    s = ", ".join(f"#{i}" for i in sorted(ids)[:most])
    return s + (f" … (+{len(ids) - most})" if len(ids) > most else "")


def delete_reports(ids) -> list[int]:
    """Delete these reports with their photos and matches; the index is rebuilt once. Returns the ids that existed."""
    done, pids = [], []
    with db.tx() as c:
        for rid in ids:
            if c.execute("SELECT 1 FROM reports WHERE id=?", (rid,)).fetchone():
                pids += [r["id"] for r in c.execute("SELECT id FROM photos WHERE report_id=?", (rid,))]
                c.execute("DELETE FROM reports WHERE id=?", (rid,))
                done.append(rid)
    for pid in pids:
        imaging.delete_photo_files(pid)
    if done:
        rebuild_index()
    return done


def cleanup():
    """Delete expired reports: open ones after OPEN_REPORT_DAYS, resolved ones after RESOLVED_REPORT_DAYS."""
    t = time.time()
    with db.tx() as c:
        ids = [r["id"] for r in c.execute(
            "SELECT id FROM reports WHERE (status='open' AND created_at < ?) OR (status='resolved' AND resolved_at < ?)",
            (t - config.OPEN_REPORT_DAYS * 86400, t - config.RESOLVED_REPORT_DAYS * 86400))]
    for rid in ids:
        delete_report(rid)
    if ids:
        print(f"[cleanup] deleted {len(ids)} expired reports", flush=True)
    import posts
    posts.cleanup()
    import group_api
    group_api.cleanup()
    import group_login
    group_login.cleanup()
    with db.tx() as c:
        n = c.execute("DELETE FROM messages WHERE created_at < ?", (t - config.MESSAGE_DAYS * 86400,)).rowcount
    if n:
        print(f"[cleanup] deleted {n} old contact messages", flush=True)
    with db.tx() as c:
        c.execute("DELETE FROM admin_log WHERE at < ?", (t - config.ADMIN_LOG_DAYS * 86400,))


def worker():
    last_cleanup = 0.0
    while True:
        try:
            job = jobs.get(timeout=60)
        except queue.Empty:
            job = None
        if job and job[0] == "post":  # a post from elsewhere, sent to the bot by a volunteer
            import posts
            try:
                posts.process(*job[1:])
            except Exception as e:
                print(f"[worker] post {job[1]} failed: {e}", flush=True)
                posts.failed(job[1])
        elif job and job[0] == "call":  # an item of a site read automatically (feeds.py): the models stay in one thread
            try:
                job[1]()
            except Exception as e:
                print(f"[worker] feed item failed: {type(e).__name__}: {e}", flush=True)
            finally:
                job[2].set()
        elif job:
            try:
                process_report(*job)
            except Exception as e:
                print(f"[worker] report {job[0]} failed: {e}", flush=True)
                notify.admin("adm_error", id=job[0])
                with db.tx() as c:
                    c.execute("UPDATE reports SET status='open', note='error' WHERE id=?", (job[0],))
        if time.time() - last_cleanup > 3600:
            cleanup()
            last_cleanup = time.time()


def counts(since: float = 0) -> dict:
    """Open reports by kind, and reports created since `since` (for the hourly stats and the bot's /status)."""
    with db.tx() as c:
        open_ = dict(c.execute("SELECT kind, COUNT(*) FROM reports WHERE status='open' GROUP BY kind").fetchall())
        new = dict(c.execute("SELECT kind, COUNT(*) FROM reports WHERE created_at>? GROUP BY kind", (since,)).fetchall())
        pub = [r[0] for r in c.execute(f"SELECT id FROM reports WHERE {PUBLIC_PHONE} AND created_at>?", (since,))]
        pub_open = c.execute(f"SELECT COUNT(*) FROM reports WHERE {PUBLIC_PHONE} AND status='open'").fetchone()[0]
    return {"lost": open_.get("lost", 0), "found": open_.get("found", 0),
            "new_lost": new.get("lost", 0), "new_found": new.get("found", 0), "queue": jobs.qsize(),
            "new_public": pub, "public_open": pub_open}


# "Found" reports whose phone everyone sees (volunteers and shelters, but also the way a scammer gets owners to call:
# no mutual "Yes" stands in the way). The admins see them in the hourly stats, /status and on top of /admin.
PUBLIC_PHONE = "kind='found' AND contact_public=1"


def public_line(n: dict) -> str:
    """A line for the admins about new reports with a public phone number; empty if there are none."""
    if not n["new_public"]:
        return ""
    return "\n" + i18n.t(config.ADMIN_LANG, "adm_public", n=len(n["new_public"]), ids=id_list(n["new_public"]),
                         total=n["public_open"])


def phone_key(phone: str) -> str:
    """+381 64 123-4567, 00381641234567 and 064/1234567 are the same number."""
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("381"):
        d = d[3:]
    return d.lstrip("0")


def from_phone_last_hour(phone: str, kind: str) -> int:
    """Reports of this kind posted with this phone number in the last hour."""
    key = phone_key(phone)
    if len(key) < 6:  # not a real number; the IP limit still applies
        return 0
    with db.tx() as c:
        rows = c.execute("SELECT contact_phone FROM reports WHERE kind=? AND created_at>? AND contact_phone<>''",
                         (kind, db.now() - 3600)).fetchall()
    return sum(phone_key(r[0]) == key for r in rows)


def hourly_stats():
    """Every full hour, to the admins in Telegram: new lost and found reports. Quiet hours (nothing new) are skipped,
    so a paused or calm site does not send a message every hour."""
    while True:
        time.sleep(3600 - time.time() % 3600 + 5)
        try:
            n = counts(db.now() - 3600)
            import posts
            pn = posts.counts(db.now() - 3600)
            if n["new_lost"] or n["new_found"] or pn["new_posts"] or pn["new_pairs"]:
                extra = public_line(n)
                if pn["new_posts"] or pn["new_pairs"]:
                    extra += "\n" + i18n.t(config.ADMIN_LANG, "adm_posts", **pn)
                if n["queue"]:
                    extra += "\n" + i18n.t(config.ADMIN_LANG, "adm_queue", n=n["queue"])
                if config.intake_paused():
                    extra += "\n" + i18n.t(config.ADMIN_LANG, "adm_paused_short")
                notify.admin("adm_hourly", extra=extra, **{k: n[k] for k in ("new_lost", "new_found", "lost", "found")})
        except Exception as e:
            print(f"[stats] failed: {type(e).__name__}", flush=True)


def start():
    db.init()
    get_embedder()          # load models before accepting work
    imaging.detector()
    backfill_hashes()
    rebuild_index()
    import posts
    posts.rebuild_index()
    posts.purge_pictures()
    posts.pair_all()
    import group_api
    group_api.rebuild_index()
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=hourly_stats, daemon=True).start()
    import feeds
    feeds.start()
    telegram_bot.start()
    notify.admin("adm_started")  # after a deploy or a crash: a restart nobody planned is worth knowing about
