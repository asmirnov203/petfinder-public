"""Usage: .venv/bin/python eval/ext_pairs_export.py (after external_pairs.py match).

The pairs checked by eye (local/extdb/eye_pairs.json) as one small file for the group's tab "From other sites"
(/grupa/sajtovi; Andrey, 16.12.2026): links to the posts on pomoc.vmtech.rs and Nestale sape, links to their photos
with where the animal is on each, our note and the model's similarity, and the signs read from the posts' texts
(eval/text_signs.py: coat, marks, breed as class names, and whether the two sides agree; Andrey, 16.12.2026). No
photos, no post texts, no contacts: the page loads the photos from those sites. Written to local/extdb/ext_pairs.json; copy it to DATA_DIR on the server.
"""
import datetime
import json
import os
import sqlite3
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "eval"), os.path.join(ROOT, "app")]
import external_pairs as E  # noqa: E402
import text_signs as T  # noqa: E402

O = os.path.join(ROOT, "local", "extdb")
PHOTOS = 3  # per side


def focus(path: str, box) -> list:
    """[x %, y %, zoom]: the centre of the animal on the photo and how much to enlarge a square view of it."""
    w, h = Image.open(os.path.join(O, path)).size
    x0, y0, x1, y1 = box
    bw, bh = max((x1 - x0) / w, 0.01), max((y1 - y0) / h, 0.01)
    zoom = min(max(0.9 / max(bw, bh), 1.0), 3.0)
    return [round(100 * (x0 + x1) / 2 / w, 1), round(100 * (y0 + y1) / 2 / h, 1), round(zoom, 2)]


def main():
    db = sqlite3.connect(os.path.join(O, "ext.db"))
    db.row_factory = sqlite3.Row
    review = json.load(open(os.path.join(O, "review.json"), encoding="utf-8"))
    eye = json.load(open(os.path.join(O, "eye_pairs.json"), encoding="utf-8"))
    cache_path = os.path.join(O, "vmtech_photo_urls.json")
    cache = json.load(open(cache_path, encoding="utf-8")) if os.path.exists(cache_path) else {}

    animals = {}  # post key -> (posts, crops, score to its lost animal or None)
    for x in review:
        for p in x["posts"]:
            animals[p["key"]] = x
        for c in x["cands"]:
            for p in c["posts"]:
                animals.setdefault(p["key"], c)

    def photo_url(source, ext_id, k):
        if source == "nestale":
            return f"{E.NESTALE}/photo/{E.requests.utils.quote(ext_id, safe='')}" if k == 0 else None
        if ext_id not in cache:
            kind = db.execute("SELECT kind FROM items WHERE source='vmtech' AND ext_id=?", (ext_id,)).fetchone()[0]
            cache[ext_id] = E.vmtech_item(kind, ext_id)[1]
        urls = cache[ext_id]
        return urls[k] if k < len(urls) else None

    def side(key):
        a = animals[key]
        keys = [key] + [p["key"] for p in a["posts"] if p["key"] != key]
        posts = []
        for k in keys:
            source, ext_id = k.split(":", 1)
            r = db.execute("SELECT * FROM items WHERE source=? AND ext_id=?", (source, ext_id)).fetchone()
            if r is None or r["gone"]:
                continue
            posts.append({"source": source, "url": r["url"], "number": r["number"], "kind": r["kind"],
                          "date": (r["date"] or "")[:10], "name": E.mask(r["name"] or "")[:60],
                          "place": E.mask(r["place"] or "")[:80]})
        photos, seen = [], set()
        crops = sorted(a["crops"], key=lambda c: keys.index(next((k for k in keys if c["path"].startswith(
            "photos/" + k.split(":")[0] + "/" + E.re.sub(r"[^\w-]", "_", k.split(":", 1)[1]) + "/")), keys[-1])))
        for c in crops:
            parts = c["path"].split("/")  # photos/<source>/<folder>/<k>.jpg
            source, folder, n = parts[1], parts[2], int(parts[3].split(".")[0])
            ext_id = next((k.split(":", 1)[1] for k in keys if k.startswith(source + ":")
                           and E.re.sub(r"[^\w-]", "_", k.split(":", 1)[1]) == folder), None)
            if ext_id is None or (source, ext_id, n) in seen:
                continue
            url = photo_url(source, ext_id, n)
            if url:
                seen.add((source, ext_id, n))
                photos.append({"src": url, "focus": focus(c["path"], c["box"])})
            if len(photos) == PHOTOS:
                break
        return {"posts": posts, "photos": photos}

    def signs(key):
        """The signs of one side from all its posts' texts (facts and description; names for the breed only)."""
        a = animals[key]
        keys = [key] + [p["key"] for p in a["posts"] if p["key"] != key]
        rows = [db.execute("SELECT * FROM items WHERE source=? AND ext_id=?", tuple(k.split(":", 1))).fetchone()
                for k in keys]
        rows = [r for r in rows if r is not None]
        return T.signs(["\n".join(x for x in (r["facts"], r["description"]) if x) for r in rows],
                       [r["name"] or "" for r in rows])

    def text(g_lost, g_found):
        cmp = T.compare(g_lost, g_found)
        show = lambda g: {"coat": sorted(g["named"]), "marks": sorted(g["marks"]), "breed": sorted(g["breed"])}
        return {"lost": show(g_lost), "found": show(g_found), "colour": cmp["colour"], "breed": cmp["breed"]}

    pairs = []
    for p in eye:
        if p["lost"] not in animals or p["found"] not in animals:
            print("skipped (not in review.json):", p["lost"], p["found"])
            continue
        lost = animals[p["lost"]]
        score = next((c["score"] for c in lost.get("cands", []) if any(q["key"] == p["found"] for q in c["posts"])), None)
        s_lost, s_found = side(p["lost"]), side(p["found"])
        if not s_lost["posts"] or not s_found["posts"]:
            print("skipped (post gone):", p["lost"], p["found"])
            continue
        pairs.append({"level": p["level"], "note": p["note"], "score": round(score, 2) if score is not None else None,
                      "lost": s_lost, "found": s_found, "text": text(signs(p["lost"]), signs(p["found"]))})
    pairs.sort(key=lambda q: ({"strong": 0, "maybe": 1}.get(q["level"], 2), -(q["score"] or 0)))
    json.dump(cache, open(cache_path, "w", encoding="utf-8"), indent=1)
    out = os.path.join(O, "ext_pairs.json")
    json.dump({"made": datetime.date.today().isoformat(), "pairs": pairs}, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"{len(pairs)} pairs, {sum(len(q['lost']['photos']) + len(q['found']['photos']) for q in pairs)} photo links"
          f" -> {out}")


if __name__ == "__main__":
    main()
