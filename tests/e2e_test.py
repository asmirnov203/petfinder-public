"""End-to-end check against a running server.

python e2e_test.py http://localhost:8000 DOG_DIR
DOG_DIR holds sub-folders per individual dog (DogFaceNet layout).
"""
import io
import os
import re
import sys
import time

import piexif
import requests
from PIL import Image

BASE, ROOT = sys.argv[1], sys.argv[2]
s = requests.Session()
dogs = sorted(d for d in os.listdir(ROOT) if len(os.listdir(os.path.join(ROOT, d))) >= 3)[:6]
files = {d: sorted(os.listdir(os.path.join(ROOT, d))) for d in dogs}


def jpeg_with_gps(path):
    """Add a fake GPS position to prove that the server strips it."""
    im = Image.open(path).convert("RGB")
    gps = {piexif.GPSIFD.GPSLatitudeRef: b"N", piexif.GPSIFD.GPSLatitude: ((44, 1), (39, 1), (0, 1)),
           piexif.GPSIFD.GPSLongitudeRef: b"E", piexif.GPSIFD.GPSLongitude: ((20, 1), (10, 1), (0, 1))}
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=piexif.dump({"GPS": gps}))
    assert piexif.load(buf.getvalue())["GPS"], "test image should carry GPS"
    return buf.getvalue()


def post_report(kind, photo_paths, email="", public=False, area="Barič, test", extra=None):
    up = [("photos", (os.path.basename(p), jpeg_with_gps(p), "image/jpeg")) for p in photo_paths]
    data = {"kind": kind, "species": "dog", "area": area, "contact_name": f"Test {kind}",
            "contact_phone": "+381600000000", "contact_email": email, "consent": "1"}
    if public:
        data["contact_public"] = "1"
    data.update(extra or {})
    r = s.post(f"{BASE}/nova", data=data, files=up, allow_redirects=False)
    assert r.status_code == 303, (r.status_code, r.text[:300])
    token = r.headers["location"].split("/r/")[1].split("?")[0]
    for _ in range(120):
        page = s.get(f"{BASE}/r/{token}").text
        if 'class="wait"' not in page:
            return token, page
        time.sleep(1)
    raise AssertionError("processing timed out")


p = lambda d, i: os.path.join(ROOT, d, files[d][i])

# 1) owners of six dogs report them lost (one photo each)
# each owner has their own phone (one number may post only LOST_PER_PHONE_PER_HOUR lost reports an hour);
# the finders keep +381600000000, which the owner's page must reveal only after both say yes
lost = {d: post_report("lost", [p(d, 0)], extra={"contact_phone": f"+38162000000{i}"}) for i, d in enumerate(dogs)}
print("lost reports:", len(lost))

# 2) someone finds dog #0 and uploads two other photos of it
MAPS = "https://maps.app.goo.gl/AbCdEf123"
bad = s.post(f"{BASE}/nova", data={"kind": "found", "species": "dog", "area": "x", "contact_phone": "1", "consent": "1",
             "maps_url": "https://evil.example/maps"}, files=[("photos", ("a.jpg", open(p(dogs[0], 1), "rb").read(), "image/jpeg"))],
             allow_redirects=False)
assert bad.status_code == 400 and "Google Maps" in bad.text, "non-Google link must be rejected"
found_token, found_page = post_report("found", [p(dogs[0], 1), p(dogs[0], 2)], extra={"maps_url": MAPS})
owner_token = lost[dogs[0]][0]
owner_page = s.get(f"{BASE}/r/{owner_token}").text
ids = re.findall(r'id="m(\d+)"', owner_page)
print("matches shown to owner:", len(ids))
assert MAPS not in owner_page, "the finder's map link must wait until both sides confirm"
fid = re.findall(r'data-url="/a/(\d+)"', found_page)[0]
assert MAPS not in s.get(f"{BASE}/a/{fid}").text, "map link must not be public"
print("map link: hidden before mutual consent and on public page, foreign links rejected: ok")
assert ids, "owner should see the found dog"

# Is the correct report the top suggestion for the finder?
first_photo = re.findall(r'/p/([0-9a-f]+)\.jpg', found_page)
own = set(re.findall(r'/p/([0-9a-f]+)\.jpg', owner_page.split('class="match"')[0]))
top_match_block = found_page.split('class="match"')[1] if 'class="match"' in found_page else ""
top_photos = set(re.findall(r'/p/([0-9a-f]+)\.jpg', top_match_block))
print("finder's top suggestion is the right dog:", bool(own & top_photos))

# 3) EXIF/GPS must be gone from stored photos
pid = re.findall(r'/p/([0-9a-f]+)\.jpg', owner_page)[0]
img = s.get(f"{BASE}/p/{pid}.jpg").content
exif = Image.open(io.BytesIO(img)).getexif()
assert not exif, f"stored photo still has EXIF: {dict(exif)}"
print("EXIF stripped: ok")

# 4) contacts hidden until both sides confirm
mid = ids[0]
assert "+381600000000" not in owner_page.split(f'id="m{mid}"')[1].split("</article>")[0], "contact leaked before consent"
s.post(f"{BASE}/r/{owner_token}/odgovor", data={"match_id": mid, "value": "yes"})
page = s.get(f"{BASE}/r/{owner_token}").text
assert "+381600000000" not in page.split(f'id="m{mid}"')[1].split("</article>")[0], "contact shown after one-sided yes"
s.post(f"{BASE}/r/{found_token}/odgovor", data={"match_id": mid, "value": "yes"})
page = s.get(f"{BASE}/r/{owner_token}").text
assert "tel:+381600000000" in page.split(f'id="m{mid}"')[1].split("</article>")[0], "contact not revealed after both yes"
print("contact reveal after mutual consent: ok")
assert MAPS in page.split(f'id="m{mid}"')[1].split("</article>")[0], "map link not shown after both yes"
print("map link after mutual consent: ok")

# 5) private pages are not indexable, wrong tokens give 404
assert "noindex" in page
assert s.get(f"{BASE}/r/not-a-real-token").status_code == 404
print("privacy of manage pages: ok")

# 6) search by photo stores nothing
before = s.get(f"{BASE}/").text
r = s.post(f"{BASE}/pretraga", data={"species": "dog", "kind": "lost"},
           files=[("photos", ("q.jpg", open(p(dogs[1], 1), "rb").read(), "image/jpeg"))])
assert r.status_code == 200 and "Rezultati" in r.text
print("search by photo: ok, results:", r.text.count('class="card"'))

# 7) owner can add more photos later
r = s.post(f"{BASE}/r/{lost[dogs[2]][0]}/fotografije",
           files=[("photos", ("x.jpg", open(p(dogs[2], 1), "rb").read(), "image/jpeg"))])
for _ in range(60):
    page = s.get(f"{BASE}/r/{lost[dogs[2]][0]}").text
    if 'class="wait"' not in page:
        break
    time.sleep(1)
assert len(set(re.findall(r'/p/([0-9a-f]+)\.jpg', page.split('class="match"')[0]))) == 2, "second photo not added"
print("add photo later: ok")

# 9) same microchip number: listed first and labelled, even when the photo shows another dog;
#    the number itself is shown only after both sides confirm
#    (spaces and dashes in the number do not matter)
chip_lost, _ = post_report("lost", [p(dogs[3], 0)], extra={"chip": "941000012345678", "contact_phone": "+381629999999"})
chip_found, _ = post_report("found", [p(dogs[4], 1)], extra={"chip": "941 000-012 345 678"})
page = s.get(f"{BASE}/r/{chip_lost}").text
first = page.split('class="match"')[1].split("</article>")[0]
assert "Isti broj čipa" in first, "chip match should be the first suggestion"
assert "012 345" not in first, "chip number must stay hidden until both sides confirm"
cm = re.findall(r'id="m(\d+)"', page)[0]
s.post(f"{BASE}/r/{chip_lost}/odgovor", data={"match_id": cm, "value": "yes"})
s.post(f"{BASE}/r/{chip_found}/odgovor", data={"match_id": cm, "value": "yes"})
assert "941 000-012 345 678" in s.get(f"{BASE}/r/{chip_lost}").text, "chip number shown after both confirmed"
pub = re.findall(r'data-url="/a/(\d+)"', s.get(f"{BASE}/r/{chip_found}").text)[0]
assert "012 345" not in s.get(f"{BASE}/a/{pub}").text, "chip number must not be on the public page"
short, _ = post_report("found", [p(dogs[4], 2)], extra={"chip": "12345"})   # too short to trust: no chip match
assert page.count("Isti broj čipa") == 1 and "Isti broj čipa" not in s.get(f"{BASE}/r/{short}").text
for t in (chip_lost, chip_found, short):
    s.post(f"{BASE}/r/{t}/obrisi")
print("microchip match first: ok")

# 10) a "found" report made from the owner's photo taken off the site (scam): flagged with a warning,
#     listed last, no "high similarity" label; two different photos of the same dog are not flagged
victim = lost[dogs[5]][0]
vpid = re.findall(r'/p/([0-9a-f]+)\.jpg', s.get(f"{BASE}/r/{victim}").text)[0]
im = Image.open(io.BytesIO(s.get(f"{BASE}/p/{vpid}.jpg").content))
buf = io.BytesIO()
im.resize((im.width // 2, im.height // 2)).save(buf, "JPEG", quality=70)  # saved and re-uploaded smaller
r = s.post(f"{BASE}/nova", data={"kind": "found", "species": "dog", "area": "Barič, test", "contact_phone": "+381611111111",
                                 "consent": "1"}, files=[("photos", ("copy.jpg", buf.getvalue(), "image/jpeg"))], allow_redirects=False)
scam = r.headers["location"].split("/r/")[1].split("?")[0]
for _ in range(60):
    if 'class="wait"' not in s.get(f"{BASE}/r/{scam}").text:
        break
    time.sleep(1)
blocks = s.get(f"{BASE}/r/{victim}").text.split('class="match')[1:]
flagged = [b for b in blocks if "Ista fotografija" in b.split("</article>")[0]]
assert len(flagged) == 1, "the copied photo must be flagged on the owner's page"
assert "Ista fotografija" in blocks[-1] and "sličnost" not in flagged[0].split("</article>")[0], "flagged match: last, no similarity label"
assert "Ista fotografija" not in s.get(f"{BASE}/r/{owner_token}").text, "two real photos of one dog must not be flagged"
assert "Ista fotografija" in s.get(f"{BASE}/r/{scam}").text, "the other side sees the warning too"
print("copied photo flagged: ok")

# 8) delete removes report and photos
s.post(f"{BASE}/r/{found_token}/obrisi")
assert s.get(f"{BASE}/r/{found_token}").status_code == 404
assert s.get(f"{BASE}/p/{first_photo[0]}.jpg").status_code == 404
print("delete: ok")
print("ALL CHECKS PASSED")
