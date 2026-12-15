"""Photo hygiene and animal cropping.

* Re-encodes every upload from pixels only, so EXIF (GPS position, phone
  model, time) never reaches the disk.
* Finds the dog or cat with a YOLO detector and crops it with a margin, so
  the background (street, room, people) does not drive the similarity.
"""
from __future__ import annotations

import io
import os
from functools import lru_cache

import numpy as np
from PIL import Image, ImageOps

try:  # iPhone photos (HEIC)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

from config import PHOTO_DIR

COCO = {"cat": 15, "dog": 16}
DISPLAY_MAX = 1600
# A tiny PNG can claim 13000x13000 pixels and take over 1 GB of RAM to decode. Phone photos are 12-50 MP
# (JPEGs above that are decoded at reduced scale, see sanitize); anything bigger is refused.
MAX_PIXELS = 50_000_000
# Pillow's own guard runs already in Image.open(), before draft() could shrink a big JPEG, and would refuse
# 200 MP phone photos. sanitize() checks the size itself before any pixel is decoded.
Image.MAX_IMAGE_PIXELS = None
# What phones and browsers produce (MPO: multi-picture JPEG from some cameras). Pillow can read dozens of other
# formats; their rarely used decoders are needless attack surface for a public upload form.
FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "HEIF", "AVIF", "GIF", "BMP"}


class TooLarge(ValueError):
    pass


@lru_cache(maxsize=1)
def detector():
    from ultralytics import YOLO

    return YOLO(os.environ.get("DETECTOR_WEIGHTS", "yolo11s.pt"))


def sanitize(raw: bytes) -> Image.Image:
    Image.init()
    allowed = [f for f in FORMATS if f in Image.OPEN]  # HEIF/AVIF only when their plugin is installed
    im = Image.open(io.BytesIO(raw), formats=allowed)  # reads only the header, no pixels yet
    if im.format in ("JPEG", "MPO"):
        im.draft("RGB", (DISPLAY_MAX, DISPLAY_MAX))  # decode at 1/2, 1/4 or 1/8 scale: cheap even for 200 MP
    if im.width * im.height > MAX_PIXELS:
        raise TooLarge(f"{im.width}x{im.height}")
    im = ImageOps.exif_transpose(im)  # apply phone rotation, then drop all metadata
    im = im.convert("RGB")
    im.thumbnail((DISPLAY_MAX, DISPLAY_MAX))
    clean = Image.new("RGB", im.size)
    clean.paste(im)
    return clean


def find_animal(im: Image.Image, species: str):
    """Return (box, detected). box = (x0, y0, x1, y1) of the largest dog/cat."""
    classes = [COCO[species]] if species in COCO else list(COCO.values())
    r = detector().predict(im, classes=classes, conf=0.25, verbose=False)[0]
    if r.boxes is None or len(r.boxes) == 0:
        return (0, 0, im.width, im.height), False
    xyxy = r.boxes.xyxy.cpu().numpy()
    areas = (xyxy[:, 2] - xyxy[:, 0]) * (xyxy[:, 3] - xyxy[:, 1])
    x0, y0, x1, y1 = xyxy[areas.argmax()]
    mx, my = 0.08 * (x1 - x0), 0.08 * (y1 - y0)
    box = (max(0, int(x0 - mx)), max(0, int(y0 - my)), min(im.width, int(x1 + mx)), min(im.height, int(y1 + my)))
    return box, True


def save_photo(photo_id: str, im: Image.Image, crop: Image.Image):
    os.makedirs(PHOTO_DIR, exist_ok=True)
    im.save(os.path.join(PHOTO_DIR, f"{photo_id}.jpg"), "JPEG", quality=85)
    crop.save(os.path.join(PHOTO_DIR, f"{photo_id}_crop.jpg"), "JPEG", quality=90)


def photo_path(photo_id: str, crop: bool = False) -> str:
    return os.path.join(PHOTO_DIR, f"{photo_id}{'_crop' if crop else ''}.jpg")


def delete_photo_files(photo_id: str):
    for crop in (False, True):
        try:
            os.remove(photo_path(photo_id, crop))
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- copied photos
# A scammer can download an owner's photo from the public list and post it as "found": the matcher then shows a
# near-perfect match. Two different people never take pixel-identical pictures, so a photo that is the same as one
# in a report on the other side is flagged. Perceptual hashes survive re-saving, resizing, brightness changes
# (full-image dHash), and cropping, screenshots and mirroring (pHash of the animal crop, both orientations).
# Thresholds: Hamming distance out of 64 bits. Measured (13.12.2026) on DogReID phone photos, MPDD and cats with
# re-saved, resized, recompressed, brightened, mirrored, rotated, cropped and screenshot copies: caught 100% of plain
# re-uploads, 98-100% of screenshots, 91-100% of mirrored ones; zero of ~180 000 pairs of different animals flagged;
# different photos of one animal flagged only when they were frames of one video (MPDD).
SAME_FULL_DHASH = 6
SAME_CROP_PHASH = 8

_DCT = np.array([[np.sqrt((1 if k == 0 else 2) / 32) * np.cos(np.pi * (2 * n + 1) * k / 64) for n in range(32)]
                 for k in range(32)])


def _trim(im: Image.Image) -> Image.Image:
    """Cut plain borders (black bars of video stills, white margins of screenshots): on their own they would
    make unrelated pictures look alike, and a screenshot of a photo hashes like the photo without them."""
    g = im.convert("L")
    g.thumbnail((256, 256))
    a = np.asarray(g, dtype=np.float32)
    rows, cols = np.where(a.std(axis=1) > 6)[0], np.where(a.std(axis=0) > 6)[0]
    if len(rows) < 8 or len(cols) < 8:
        return im
    sx, sy = im.width / a.shape[1], im.height / a.shape[0]
    return im.crop((int(cols[0] * sx), int(rows[0] * sy), int((cols[-1] + 1) * sx), int((rows[-1] + 1) * sy)))


def _dhash(im: Image.Image) -> bytes:
    g = np.asarray(_trim(im).convert("L").resize((9, 8), Image.LANCZOS), dtype=np.int16)
    return np.packbits((g[:, 1:] > g[:, :-1]).flatten()).tobytes()


def _phash(im: Image.Image) -> bytes:
    g = np.asarray(im.convert("L").resize((32, 32), Image.LANCZOS), dtype=np.float64)
    d = (_DCT @ g @ _DCT.T)[:8, :8].flatten()[1:]
    return np.packbits(d > np.median(d)).tobytes()


def photo_hash(im: Image.Image, crop: Image.Image) -> bytes:
    """24 bytes: dHash of the whole photo, pHash of the animal crop, pHash of the mirrored crop."""
    return _dhash(im) + _phash(crop) + _phash(crop.transpose(Image.FLIP_LEFT_RIGHT))


def _bits(a: bytes, b: bytes) -> int:
    return int(np.unpackbits(np.frombuffer(a, np.uint8) ^ np.frombuffer(b, np.uint8)).sum())


def picture_distance(h1: bytes, h2: bytes) -> tuple[int, int]:
    """(whole-photo dHash distance, animal-crop pHash distance allowing a mirror image), in bits out of 64."""
    return _bits(h1[:8], h2[:8]), min(_bits(h1[8:16], h2[8:16]), _bits(h1[8:16], h2[16:24]))


def same_picture(h1: bytes | None, h2: bytes | None) -> bool:
    if not (h1 and h2 and len(h1) == len(h2) == 24):
        return False
    full, crop = picture_distance(h1, h2)
    return full <= SAME_FULL_DHASH or crop <= SAME_CROP_PHASH
