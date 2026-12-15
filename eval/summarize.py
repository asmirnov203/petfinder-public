"""Prints a comparison table from results.jsonl and a weighted score (dogs 88 %, cats 12 %)."""
import json
import sys
from collections import defaultdict

DOG_W, CAT_W = 0.88, 0.12
rows = [json.loads(l) for l in open(sys.argv[1] if len(sys.argv) > 1 else "results.jsonl") if l.strip()]
latest = {}
for r in rows:  # keep the last run per (dataset, model, setting)
    latest[(r["dataset"], r["embedder"], r.get("query"), r.get("detect"), r.get("cross_camera"))] = r

table = defaultdict(dict)
for (ds, model, *_), r in latest.items():
    table[model][ds] = r

print(f"{'model':18} {'dataset':12} {'top1 (1 photo)':>15} {'top5':>6} {'top1 (3 photos)':>16} {'top5':>6}")
for model, per in sorted(table.items()):
    for ds, r in sorted(per.items()):
        g1, g3 = r["gallery1"], r["gallery3"]
        print(f"{model:18} {ds:12} {g1['top1']:>15.0%} {g1['top5']:>6.0%} {g3['top1']:>16.0%} {g3['top5']:>6.0%}")

print("\nWeighted score (top-5 with 1 owner photo): dogs = street dogs (mpdd), cats = cats")
for model, per in sorted(table.items()):
    if "mpdd" in per and "cats" in per:
        s = DOG_W * per["mpdd"]["gallery1"]["top5"] + CAT_W * per["cats"]["gallery1"]["top5"]
        print(f"  {model:18} {s:.1%}")
