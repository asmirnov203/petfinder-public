#!/bin/bash
# Compares the matching models on the test sets; results are appended to eval/results.jsonl.
# Run eval/get_data.sh first. On a Mac with Apple Silicon the models use the GPU (DEVICE=mps) automatically.
set -e
cd "$(dirname "$0")"
MODELS=${MODELS:-"clip megadescriptor-b dinov2 megadescriptor"}

python3 speed.py $MODELS          # seconds per photo on this machine

for m in $MODELS; do
  # Main test: street dogs in full body; owner and finder photos come from different cameras
  python3 eval_reid.py data/mpdd --embedder "$m" --group-regex '_c(\d+)' --query all --out results.jsonl
  # Cats: ordinary phone photos, the animal is cropped by the detector like on the site
  python3 eval_reid.py data/cats --embedder "$m" --species cat --query all --detect --out results.jsonl
  # Dog face close-ups (secondary)
  python3 eval_reid.py data/dogfacenet --embedder "$m" --max-ids 300 --out results.jsonl
  # Large set (get_data.sh --with-dogreid): 1359 dogs, video frames, finder photo from another session
  if [ -d data/dogreid ]; then
    python3 eval_reid.py data/dogreid --embedder "$m" --species dog --detect --query last --out results.jsonl
  fi
done

python3 summarize.py results.jsonl
