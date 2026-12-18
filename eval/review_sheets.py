"""Usage: .venv/bin/python eval/review_sheets.py [--found] [ID ...] (after external_pairs.py match).

Sheets for the look by eye: per lost animal (review.json), its crops on top, its 20 nearest found animals below,
numbered; and a text file with the posts' descriptions. Written to local/extdb/review/ (not in git, stays on the Mac).
--found: the other way round, per found animal compared by whole photos (review_found.json), its 20 nearest lost
animals, as review/fNNN.jpg.
--pairs [TOP]: a close look at each pair of the sheets: up to 3 crops of the lost animal on the left, of the candidate
on the right, large, as review/pairs/NNN_CC.jpg (CC: its place among the 20); only places 1..TOP (default 20)."""
import json
import os
import sys

from PIL import Image, ImageDraw, ImageFont

O = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "local", "extdb")
D = os.path.join(O, "review")
os.makedirs(D, exist_ok=True)
FOUND = "--found" in sys.argv
rows = json.load(open(os.path.join(O, "review_found.json" if FOUND else "review.json"), encoding="utf-8"))
HEAD, PRE = ("FOUND", "f") if FOUND else ("LOST", "")
HEAD_C = "LOST" if FOUND else "FOUND"
try:
    FONT = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 34)
    SMALL = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 22)
except OSError:
    FONT = SMALL = ImageFont.load_default()
_cache = {}


def crop(c, h):
    im = _cache.get(c["path"])
    if im is None:
        im = _cache[c["path"]] = Image.open(os.path.join(O, c["path"])).convert("RGB")
    x0, y0, x1, y1 = c["box"]
    gx, gy = (x1 - x0) * 0.15, (y1 - y0) * 0.15
    piece = im.crop((max(0, x0 - gx), max(0, y0 - gy), min(im.width, x1 + gx), min(im.height, y1 + gy)))
    piece.thumbnail((h * 2, h))
    return piece


def strip(crops, h, maxw):
    parts, w = [], 0
    for c in crops:
        p = crop(c, h)
        if w + p.width > maxw and parts:
            break
        parts.append(p)
        w += p.width + 6
    return parts


def label(p):
    n = p["number"]
    return f'#{n}' if n else p["key"]


def pair_view(r, i, path):
    c = r["cands"][i]
    left, right = [crop(x, 560) for x in r["crops"][:3]], [crop(x, 560) for x in c["crops"][:3]]
    col_w = lambda ps: max(p.width for p in ps) if ps else 0
    H = max(sum(p.height + 8 for p in ps) for ps in (left, right)) + 60
    W = col_w(left) + col_w(right) + 40
    sheet = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(sheet)
    d.text((10, 10), f"{HEAD} {r['id']}", fill="red", font=FONT)
    d.text((col_w(left) + 30, 10), f"{HEAD_C} {i + 1}  ({c['score']:.2f})", fill="#0a7d32", font=FONT)
    for x0, ps in ((10, left), (col_w(left) + 30, right)):
        y = 56
        for p in ps:
            sheet.paste(p, (x0, y))
            y += p.height + 8
    d.line((col_w(left) + 20, 0, col_w(left) + 20, H), fill="#888", width=3)
    sheet.save(path, quality=85)


def main():
    if "--pairs" in sys.argv:
        k = sys.argv.index("--pairs")
        top = int(sys.argv[k + 1]) if len(sys.argv) > k + 1 and sys.argv[k + 1].isdigit() else 20
        P = os.path.join(D, "pairs")
        os.makedirs(P, exist_ok=True)
        for r in rows:
            for i in range(min(top, len(r["cands"]))):
                pair_view(r, i, os.path.join(P, f"{PRE}{r['id']:03d}_{i + 1:02d}.jpg"))
            _cache.clear()
        print(len(os.listdir(P)), "pair views in", P)
        return
    only = set(int(x) for x in sys.argv[1:] if x != "--found")
    for r in rows:
        if only and r["id"] not in only:
            continue
        W, CW, CH, cols = 1500, 300, 300, 5
        top = strip(r["crops"], 340, W - 20)
        nrows = (len(r["cands"]) + cols - 1) // cols
        H = 360 + nrows * (CH + 10) + 10
        sheet = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(sheet)
        x = 10
        for p in top:
            sheet.paste(p, (x, 10))
            x += p.width + 6
        d.rectangle((0, 0, W - 1, 355), outline="red", width=4)
        d.text((W - 260, 14), f"{HEAD} {r['id']}", fill="red", font=FONT)
        for i, c in enumerate(r["cands"]):
            cx, cy = 6 + (i % cols) * CW, 365 + (i // cols) * (CH + 10)
            parts = strip(c["crops"], CH - 50, CW - 12)
            xx = cx
            for p in parts:
                sheet.paste(p, (xx, cy + 44))
                xx += p.width + 4
            d.rectangle((cx - 2, cy, cx + CW - 8, cy + CH), outline="#888", width=2)
            d.text((cx + 4, cy + 2), f"{i + 1}", fill="black", font=FONT)
            d.text((cx + 70, cy + 10), f"{c['score']:.2f}", fill="#555", font=SMALL)
        sheet.save(os.path.join(D, f"{PRE}{r['id']:03d}.jpg"), quality=82)
        with open(os.path.join(D, f"{PRE}{r['id']:03d}.txt"), "w", encoding="utf-8") as f:
            f.write(f"{HEAD} {r['id']} ({r['sp']}, sex {r['sex'] or '?'}):\n")
            for p in r["posts"]:
                f.write(f"  {label(p)} [{p['place']}] {p['text']}\n")
            for i, c in enumerate(r["cands"], 1):
                f.write(f"{i}. score {c['score']:.2f}, sex {c['sex'] or '?'}: " +
                        " | ".join(f"{label(p)} [{p['place']}] {p['text'][:200]}" for p in c["posts"]) + "\n")
    print(len(os.listdir(D)) // 2, "sheets in", D)


main()
