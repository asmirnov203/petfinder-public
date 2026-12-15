#!/bin/bash
# Downloads and prepares the test photo sets into eval/data/.
#   dogfacenet/  — 1342 dogs, face close-ups (GitHub mirror of DogFaceNet)
#   cats/        — 22 cats, ordinary phone photos (Cat-Faces-Identification)
#   mpdd/        — 191 street dogs, full body, several cameras (Multi-Pose Dog Dataset, CC BY 4.0)
#   dogreid1553/ — optional, 1553 dogs, 1.5 GB (Harvard Dataverse, CC0)
#
# MPDD sits behind a "are you a robot" check on Mendeley: download it in a browser from
# https://data.mendeley.com/datasets/v5j6m8dzhv/1 ("Download All") and put the zip
# (MPDD.zip or Multi-pose_dog_dataset.zip) into eval/data/ before running this script.
set -e
cd "$(dirname "$0")"
mkdir -p data && cd data

if [ ! -d dogfacenet ]; then
  GIT_LFS_SKIP_SMUDGE=1 git clone -q --depth 1 https://github.com/magostinacosta/dogfacenet-dataset dogfacenet_repo
  mv dogfacenet_repo/data/dogfacenet/aligned/after_4_bis dogfacenet && rm -rf dogfacenet_repo
  echo "dogfacenet: $(ls dogfacenet | wc -l) dogs"
fi

if [ ! -d cats ]; then
  GIT_LFS_SKIP_SMUDGE=1 git clone -q --depth 1 https://github.com/gpriamo/Cat-Faces-Identification cats_repo
  python3 - <<'PY'
import os, shutil
src = "cats_repo/images/dataset/unprocessed"
for d in sorted(os.listdir(src)):
    if d == "sophie+romeo":          # two cats in one folder, skip
        continue
    os.makedirs(f"cats/{d}", exist_ok=True)
    for f in os.listdir(f"{src}/{d}"):  # only files directly in the folder (skip "discard" subfolders)
        p = f"{src}/{d}/{f}"
        if os.path.isfile(p) and f.lower().endswith((".jpg", ".jpeg", ".png")):
            shutil.copy(p, f"cats/{d}/{f}")
PY
  rm -rf cats_repo
  echo "cats: $(ls cats | wc -l) cats"
fi

if [ ! -d mpdd ]; then
  ZIP=$(ls MPDD.zip Multi-pose_dog_dataset.zip 2>/dev/null | head -1 || true)
  if [ -z "$ZIP" ]; then
    echo "mpdd: put MPDD.zip from Mendeley into eval/data/ (see the note at the top) and run again"
  else
    python3 - "$ZIP" <<'PY'
import hashlib, io, os, shutil, sys, zipfile, glob
z = zipfile.ZipFile(sys.argv[1])
inner = z.read("Multi-pose dog dataset/MPDD.zip") if "Multi-pose dog dataset/MPDD.zip" in z.namelist() else open(sys.argv[1], "rb").read()
assert hashlib.sha256(inner).hexdigest() == "6c800c1b4aa67629544dec7444dee85bc57781abde1ae1d077ea9ef1804284cd", "unexpected MPDD archive"
zipfile.ZipFile(io.BytesIO(inner)).extractall("mpdd_raw")
for p in glob.glob("mpdd_raw/MPDD/pytorch/*/*.jpg"):      # one folder per dog: id_cCAMERAsSCENE_n.jpg
    dog = os.path.basename(p).split("_")[0]
    os.makedirs(f"mpdd/{dog}", exist_ok=True)
    shutil.copy(p, f"mpdd/{dog}/{os.path.basename(p)}")
shutil.rmtree("mpdd_raw")
print("mpdd:", len(os.listdir("mpdd")), "dogs")
PY
  fi
fi

if [ "$1" = "--with-dogreid" ] && [ ! -d dogreid1553 ]; then
  curl -L -o dogreid_images.zip "https://dataverse.harvard.edu/api/access/datafile/13652926"
  curl -L -o dogreid_splits.tab "https://dataverse.harvard.edu/api/access/datafile/13670578"
  mkdir -p dogreid1553 && python3 -c "import zipfile; zipfile.ZipFile('dogreid_images.zip').extractall('dogreid1553')"
  rm -f dogreid_images.zip
fi

# DogReID layout: dogreid1553/Images/<dog>/<dog>-<video>.jpg, one full video frame per video.
# splits.tab column GROUP (0/1) is the recording session. To mimic lost/found we keep, per dog,
# all session-0 frames (owner photos, sorted first as g0_*) plus one session-1 frame (finder photo, g1_*),
# so `eval_reid.py data/dogreid --query last` always searches with a photo from another session.
if [ -d dogreid1553 ] && [ ! -d dogreid ]; then
  python3 - <<'PY'
import collections, csv, os
by = collections.defaultdict(lambda: {"0": [], "1": []})
for r in csv.DictReader(open("dogreid_splits.tab"), delimiter="\t"):
    by[r["DOG_ID"]][r["GROUP"]].append(r["VIDEO_ID"])
n = 0
for dog, g in by.items():
    if not g["0"] or not g["1"]:
        continue  # need both sessions
    os.makedirs(f"dogreid/{dog}", exist_ok=True)
    for grp, v in [("0", v) for v in sorted(g["0"])] + [("1", sorted(g["1"])[0])]:
        src = os.path.abspath(f"dogreid1553/Images/{dog}/{dog}-{v}.jpg")
        if os.path.exists(src):
            os.symlink(src, f"dogreid/{dog}/g{grp}_{v}.jpg")
    n += 1
print("dogreid:", n, "dogs with two sessions")
PY
fi
echo "done"
