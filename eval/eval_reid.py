"""Retrieval test that mimics the lost/found workflow.

Dataset layout: ROOT/<animal_id>/<image>.jpg (several photos of the same animal).

For every animal the first photo is the "lost" report the owner uploaded
(gallery). Another photo of the same animal is the "found" report (query).
All other animals stay in the gallery as distractors. We measure how often
the right animal is the top-1 / in the top-5 / top-10 suggestions, both
with one owner photo and with up to three owner photos.

Usage: python eval_reid.py ROOT --embedder clip --max-ids 0 --out results.json
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from embedders import get_embedder, load_image  # noqa: E402


def collect(root, max_ids, seed=0):
    ids = []
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            continue
        files = sorted(f for f in os.listdir(p) if f.lower().endswith((".jpg", ".jpeg", ".png")))
        if len(files) >= 2:
            ids.append((d, [os.path.join(p, f) for f in files]))
    random.Random(seed).shuffle(ids)
    if max_ids:
        ids = ids[:max_ids]
    return ids


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--embedder", default="clip")
    ap.add_argument("--max-ids", type=int, default=0)
    ap.add_argument("--cache", default="cache")
    ap.add_argument("--out", default=None)
    ap.add_argument("--species", default="dog")
    ap.add_argument("--group-regex", default=None,
                    help="regex capturing a camera/session id from the file name; owner and finder photos then come "
                         "from different cameras (no near-duplicate shots)")
    ap.add_argument("--detect", action="store_true", help="crop the animal with YOLO first, as the app does")
    ap.add_argument("--query", default="next", choices=["next", "middle", "last", "all"],
                    help="which photo is the 'found' one; middle/last avoid near-duplicate burst shots")
    a = ap.parse_args()

    ids = collect(a.root, a.max_ids)
    def qidx(ps, n_gal):
        if a.query == "next":
            return n_gal
        if a.query == "last":
            return len(ps) - 1
        return max(n_gal, len(ps) // 2)

    import re as _re

    def split(ps, n_gal):
        """Return (gallery, queries) for one animal, or None to skip it."""
        if a.group_regex:
            groups = {}
            for p in ps:
                m = _re.search(a.group_regex, os.path.basename(p))
                groups.setdefault(m.group(1) if m else "?", []).append(p)
            keys = sorted(groups)
            if len(keys) <= n_gal:
                return None
            gal = [groups[k][0] for k in keys[:n_gal]]
            qs = [p for k in keys[n_gal:] for p in groups[k]]
            return gal, (qs if a.query == "all" else qs[:1])
        gal = ps[:n_gal] if len(ps) > n_gal else ps[:-1]
        qs = ps[len(gal):] if a.query == "all" else [ps[qidx(ps, len(gal))]]
        return gal, qs

    need = set()
    if a.query == "all" or a.group_regex:
        for _, ps in ids:
            need.update(ps)
    for _, ps in ids:
        g = 3 if len(ps) > 3 else len(ps) - 1
        need.update(ps[:g]); need.add(ps[qidx(ps, 1)]); need.add(ps[qidx(ps, g)])
    paths = sorted(need)
    os.makedirs(a.cache, exist_ok=True)
    tag = os.path.basename(os.path.normpath(a.root))
    cache = os.path.join(a.cache, f"{tag}_{a.embedder}_{len(ids)}{'_det' if a.detect else ''}_{a.query}{'_grp' if a.group_regex else ''}.npz")
    t0 = time.time()
    if os.path.exists(cache):
        z = np.load(cache, allow_pickle=True)
        emb = dict(zip(z["paths"], z["emb"]))
    else:
        e = get_embedder(a.embedder)
        vecs = []
        for i in range(0, len(paths), 64):
            ims = [load_image(p) for p in paths[i : i + 64]]
            if a.detect:
                import imaging
                ims = [im.crop(imaging.find_animal(im, a.species)[0]) for im in ims]
            vecs.append(e.embed(ims))
            print(f"  {min(i + 64, len(paths))}/{len(paths)} images", flush=True)
        vecs = np.concatenate(vecs)
        np.savez(cache, paths=np.array(paths), emb=vecs)
        emb = dict(zip(paths, vecs))
    secs = time.time() - t0

    res = {"dataset": tag, "embedder": a.embedder, "detect": a.detect, "query": a.query, "cross_camera": bool(a.group_regex), "animals": len(ids), "images": len(paths),
           "sec_per_image": round(secs / len(paths), 3)}
    for n_gal in (1, 3):
        g_vecs, g_owner, q_vecs, q_owner = [], [], [], []
        for k, (aid, ps) in enumerate(ids):
            sp = split(ps, n_gal)
            if sp is None:
                continue
            for p in sp[0]:
                g_vecs.append(emb[p]); g_owner.append(k)
            for q in sp[1]:
                q_vecs.append(emb[q]); q_owner.append(k)
        G, Q = np.stack(g_vecs), np.stack(q_vecs)
        g_owner = np.array(g_owner)
        S = Q @ G.T
        # best score per animal (max over that owner's photos)
        res[f"gallery{n_gal}_queries"] = len(Q)
        per_animal = np.full((len(Q), len(ids)), -9.0, dtype=np.float32)
        for j, o in enumerate(g_owner):
            per_animal[:, o] = np.maximum(per_animal[:, o], S[:, j])
        order = np.argsort(-per_animal, axis=1)
        ranks = np.array([int(np.where(order[i] == q_owner[i])[0][0]) for i in range(len(Q))])
        pos = per_animal[np.arange(len(Q)), q_owner]
        neg = per_animal.copy(); neg[np.arange(len(Q)), q_owner] = -9
        best_neg = neg.max(1)
        res[f"gallery{n_gal}"] = {
            "top1": round(float((ranks < 1).mean()), 3),
            "top5": round(float((ranks < 5).mean()), 3),
            "top10": round(float((ranks < 10).mean()), 3),
            "median_rank": int(np.median(ranks)) + 1,
            "pos_score_median": round(float(np.median(pos)), 3),
            "best_wrong_score_median": round(float(np.median(best_neg)), 3),
            # calibration: how often a random wrong animal scores above a threshold
            "wrong_p99": round(float(np.percentile(neg[neg > -9], 99)), 3),
            "wrong_p999": round(float(np.percentile(neg[neg > -9], 99.9)), 3),
            "right_p25": round(float(np.percentile(pos, 25)), 3),
        }
    print(json.dumps(res, ensure_ascii=False))
    if a.out:
        with open(a.out, "a") as f:
            f.write(json.dumps(res, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
