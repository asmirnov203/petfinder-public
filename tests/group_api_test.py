"""API for volunteer groups (/api/v1, app/group_api.py), end to end in one process on fresh data.

DATA_DIR=/tmp/x .venv/bin/python tests/group_api_test.py DOG_DIR
DOG_DIR holds sub-folders per individual dog (e.g. eval/data/mpdd). Starts its own server on port 8792. Photo links
are not downloaded from the internet: the download is faked, only the host rules are real.
"""
import io
import os
import sys
import threading
import time

ROOT = os.path.abspath(sys.argv[1])
assert os.environ.get("DATA_DIR"), "set DATA_DIR to an empty scratch folder"
K1, K2 = "k" * 40, "z" * 40
os.environ.update(GROUP_API_KEYS=f"volonteri:{K1},drugi:{K2}", TELEGRAM_BOT_TOKEN="", ADMIN_PASSWORD="group-test",  # pragma: allowlist secret  (fake keys for the test)
                  BASE_URL="http://127.0.0.1:8792")
os.makedirs(os.path.join(os.environ["DATA_DIR"], "photos"), exist_ok=True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import requests
import uvicorn
from PIL import Image

import config
import db
import group_api
import group_records as records
import main  # noqa: F401  (the app)
import notify

notify.admin = lambda key, **kw: None
fetched = []


class FakeResp:  # what requests.get returns, for the photo links
    def __init__(self, path):
        self.status_code = 200 if path else 404
        data = open(path, "rb").read() if path else b""
        self.raw = type("Raw", (), {"read": lambda self, n=-1, decode_content=False: data[:n]})()

    def close(self):
        pass


LINKS = {}  # url -> local file
real_get = requests.get


def fake_get(url, **kw):
    if url.startswith("https://ik.imagekit.io/"):
        fetched.append((url, kw.get("allow_redirects")))
        return FakeResp(LINKS.get(url))
    return real_get(url, **kw)


group_api.requests.get = fake_get

class _Tee:
    """Keeps the server's "[group_api]" log lines (checked in 10.), passes the rest on."""
    def __init__(self, out):
        self.out, self.buf, self.lines = out, "", []

    def write(self, s):
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.startswith("[group_api]"):
                self.lines.append(line)
            else:
                self.out.write(line + "\n")
        return len(s)

    def __getattr__(self, name):  # isatty, encoding... (uvicorn's logging asks)
        return getattr(self.out, name)


sys.stdout = tee = _Tee(sys.stdout)
server = uvicorn.Server(uvicorn.Config(main.app, port=8792, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
BASE = "http://127.0.0.1:8792/api/v1"
for _ in range(300):
    try:
        if real_get("http://127.0.0.1:8792/health").ok:
            break
    except requests.ConnectionError:
        pass
    time.sleep(1)

dogs = sorted(d for d in os.listdir(ROOT) if os.path.isdir(os.path.join(ROOT, d)))
dogs = [d for d in dogs if len(os.listdir(os.path.join(ROOT, d))) >= 4][:2]
pic = lambda d, i: os.path.join(ROOT, d, sorted(os.listdir(os.path.join(ROOT, d)))[i])
H1, H2 = {"Authorization": f"Bearer {K1}"}, {"Authorization": f"Bearer {K2}"}
fails, n = [], 0


def check(name, ok, extra=""):
    global n
    n += 1
    if not ok:
        fails.append(f"{name} {extra}")
        print("FAIL", name, extra)


def put_files(ext, kind, paths, h=H1, species="dog", **fields):
    files = [("photo", (os.path.basename(p), open(p, "rb"), "image/jpeg") if isinstance(p, str)
              else (p[0], io.BytesIO(p[1]), "image/jpeg")) for p in paths]
    return requests.put(f"{BASE}/animals/{ext}", headers=h, data={"kind": kind, "species": species, **fields},
                        files=files)


def put_links(ext, kind, paths, h=H1, **fields):
    urls = []
    for p in paths:
        u = f"https://ik.imagekit.io/test/{ext}/{os.path.basename(p)}"
        LINKS[u] = p
        urls.append(u)
    return requests.put(f"{BASE}/animals/{ext}", headers=h,
                        json={"kind": kind, "species": "dog", "photos": urls, **fields})


def row_id(ext):
    with db.tx() as c:
        r = c.execute("SELECT id FROM group_animals WHERE grp='volonteri' AND ext_id=?", (ext,)).fetchone()
    return r and r["id"]


def files_of(aid):
    d = os.path.join(group_api.PHOTO_ROOT, str(aid))
    return sorted(os.listdir(d)) if aid and os.path.isdir(d) else []


def with_gps(path):
    """The photo, bigger than 1600 px and with a GPS position and a camera model in its EXIF."""
    im = Image.open(path).convert("RGB")
    im = im.resize((2400, int(2400 * im.height / im.width)))
    exif = Image.Exif()
    exif[0x0110] = "SecretPhone 9"  # Model
    exif.get_ifd(0x8825).update({1: "N", 2: (44.0, 39.0, 1.0), 3: "E", 4: (20.0, 9.0, 1.0)})  # GPS
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    raw = buf.getvalue()
    assert Image.open(io.BytesIO(raw)).getexif().get_ifd(0x8825), "test photo has no GPS"
    return ("gps.jpg", raw)


# 1. keys
r = requests.get(f"{BASE}/me")
check("no key -> 401", r.status_code == 401 and r.json() == {"error": "unauthorized"}, r.text)
check("wrong key -> 401", requests.get(f"{BASE}/me", headers={"Authorization": "Bearer " + "x" * 40}).status_code == 401)
r = requests.get(f"{BASE}/me", headers=H1)
check("me", r.ok and r.json()["group"] == "volonteri", r.text)
check("no-store", r.headers.get("cache-control") == "no-store", str(r.headers.get("cache-control")))

# 2. save: A and D lost (dogs 0 and 1), B and C found (dogs 0 and 1); B by link, the rest by file
d0, d1 = dogs
r = put_files("A", "lost", [pic(d0, 0), pic(d0, 1)])
check("put A", r.ok and r.json()["photos"] == 2 and r.json()["kind"] == "lost", r.text)
check("put A: 2 photo urls, empty fields", r.ok and r.json()["photo_urls"] == [
    f"{BASE}/animals/A/photos/1", f"{BASE}/animals/A/photos/2"] and r.json()["description"] == ""
    and r.json()["area"] == "" and r.json()["link"] == "", r.text)
check("put D", put_files("D", "lost", [pic(d1, 0), pic(d1, 1)]).ok)
r = put_links("B", "found", [pic(d0, 2)])
check("put B by link", r.ok and r.json()["photos"] == 1, r.text)
check("link fetched without redirects", fetched and fetched[-1][1] is False, str(fetched))
check("put C", put_files("C", "found", [pic(d1, 2)]).ok)
r = requests.get(f"{BASE}/animals/A", headers=H1)
check("get A", r.ok and r.json()["id"] == "A" and "updated_at" in r.json(), r.text)
check("get missing -> 404", requests.get(f"{BASE}/animals/nope", headers=H1).status_code == 404)
check("bad id -> 400", requests.get(f"{BASE}/animals/a%20b", headers=H1).status_code == 400)

# 2a. stored photos: cleaned (no EXIF, at most 1600 px), to the own group only
gps = with_gps(pic(d0, 3))
r = put_files("G", "lost", [gps])
check("put G with GPS", r.ok and len(r.json()["photo_urls"]) == 1, r.text)
r = requests.get(f"{BASE}/animals/G/photos/1", headers=H1)
check("photo: jpeg", r.ok and r.headers.get("content-type") == "image/jpeg", f"{r.status_code} {r.headers}")
check("photo: not cached", "no-store" in r.headers.get("cache-control", ""), str(r.headers.get("cache-control")))
im = Image.open(io.BytesIO(r.content)) if r.ok else None
check("photo: no EXIF", im is not None and not im.getexif() and "exif" not in im.info and b"SecretPhone" not in r.content
      and b"Exif" not in r.content, str(im and im.info.keys()))
check("photo: at most 1600 px", im is not None and max(im.size) == 1600, str(im and im.size))
disk = files_of(row_id("G"))
check("photo on disk", disk == ["1.jpg"], str(disk))
check("disk copy: no EXIF", disk and b"SecretPhone" not in open(
    os.path.join(group_api.PHOTO_ROOT, str(row_id("G")), "1.jpg"), "rb").read())
check("photo of other group -> 404", requests.get(f"{BASE}/animals/G/photos/1", headers=H2).status_code == 404)
check("photo without key -> 401", requests.get(f"{BASE}/animals/G/photos/1").status_code == 401)
for bad_n in ("0", "2", "x", "-1"):
    check(f"photo {bad_n} -> 404", requests.get(f"{BASE}/animals/G/photos/{bad_n}", headers=H1).status_code == 404)
check("photo of missing animal -> 404", requests.get(f"{BASE}/animals/nope/photos/1", headers=H1).status_code == 404)
check("delete G", requests.delete(f"{BASE}/animals/G", headers=H1).status_code == 204)

# 2b. optional fields: description (kept as sent, contacts too), area, link; absent -> kept, empty -> cleared
r = put_files("F", "found", [pic(d1, 3)], description="Crni pas, zvati 064 123 4567 ili pisati a.b@gmail.com\nmirna",
              area="  Barič,   centar ", link="https://t.me/volonteri/15")
j = r.json() if r.ok else {}
check("fields saved", r.ok and j["area"] == "Barič, centar" and j["link"] == "https://t.me/volonteri/15", r.text)
check("description kept as sent", r.ok and j["description"] ==
      "Crni pas, zvati 064 123 4567 ili pisati a.b@gmail.com\nmirna", r.text)
r = put_files("F", "found", [pic(d1, 3)])
check("PUT without fields keeps them", r.ok and r.json()["area"] == "Barič, centar"
      and r.json()["description"].startswith("Crni pas"), r.text)
r = put_links("F", "found", [pic(d1, 3)], description="", link=None)
check("empty / null clears, the rest kept", r.ok and r.json()["description"] == "" and r.json()["link"] == ""
      and r.json()["area"] == "Barič, centar", r.text)
for field, value, code in (("description", "x" * 501, "description_too_long"), ("area", "x" * 81, "area_too_long"),
                           ("link", "http://t.me/x", "bad_link"), ("link", "https://t.me/" + "x" * 300, "bad_link"),
                           ("link", "javascript:alert(1)", "bad_link"), ("link", "https://a b.rs/", "bad_link"),
                           ("description", 5, "bad_description")):
    r = put_links("F", "found", [pic(d1, 3)], **{field: value})
    check(f"{field} {str(value)[:20]} -> 400 {code}", r.status_code == 400 and r.json()["error"] == code, r.text)
r = requests.get(f"{BASE}/animals/F", headers=H1)
check("F unchanged after errors", r.ok and r.json()["area"] == "Barič, centar" and r.json()["description"] == "", r.text)
check("max lengths accepted", put_links("F", "found", [pic(d1, 3)], description="y" * 500, area="z" * 80,
                                        link="https://t.me/" + "x" * 287).ok)
# sex: male | female | unknown (stored NULL); absent -> kept, "" / null -> unknown; a soft factor (section 3)
check("sex unknown by default", requests.get(f"{BASE}/animals/F", headers=H1).json()["sex"] == "unknown")
r = put_files("F", "found", [pic(d1, 3)], sex=" Female ")
check("sex saved", r.ok and r.json()["sex"] == "female", r.text)
check("PUT without sex keeps it", put_files("F", "found", [pic(d1, 3)]).json()["sex"] == "female")
r = put_links("F", "found", [pic(d1, 3)], sex="pas")
check("sex pas -> 400 bad_sex", r.status_code == 400 and r.json()["error"] == "bad_sex", r.text)
r = put_links("F", "found", [pic(d1, 3)], sex="unknown")
with db.tx() as c:
    stored = c.execute("SELECT sex FROM group_animals WHERE grp='volonteri' AND ext_id='F'").fetchone()["sex"]
check("sex unknown -> NULL", r.ok and r.json()["sex"] == "unknown" and stored is None, f"{r.text} {stored}")
sexes = [(h["old"], h["new"]) for h in records.history("volonteri", animal="F") if h["what"] == "sex"]
check("sex changes in history", sorted(sexes) == [("female", "unknown"), ("unknown", "female")], str(sexes))
check("delete F", requests.delete(f"{BASE}/animals/F", headers=H1).status_code == 204)

# 2c. an animal saved before photos were kept (in production: test1) has no photo urls
with db.tx() as c:
    c.execute("INSERT INTO group_animals (grp, ext_id, kind, species, photos, detected, created_at, updated_at) "
              "VALUES ('volonteri', 'old1', 'lost', 'dog', 1, 1, ?, ?)", (time.time(), time.time()))
r = requests.get(f"{BASE}/animals/old1", headers=H1)
check("old record: 0 photos", r.ok and r.json()["photo_urls"] == [] and r.json()["description"] == "", r.text)
check("old record: photo -> 404", requests.get(f"{BASE}/animals/old1/photos/1", headers=H1).status_code == 404)
check("old record: delete", requests.delete(f"{BASE}/animals/old1", headers=H1).status_code == 204)

# 3. similar: found -> among lost, the same dog first; among=same -> the other found one
r = requests.get(f"{BASE}/animals/B/similar", headers=H1)
res = r.json().get("results", []) if r.ok else []
check("similar B: lost only", res and all(x["kind"] == "lost" for x in res), r.text)
check("similar B: A first", res and res[0]["id"] == "A", r.text)
check("similar has level", res and res[0]["level"] in ("high", "medium", "low"), r.text)
check("similar has rank", res and [x["rank"] for x in res] == list(range(1, len(res) + 1)), r.text)
# the nearest LOOK_TOP of the other kind are at least "medium" from LOOK_FLOOR on; not among the same kind
with db.tx() as c:
    aid = c.execute("SELECT id FROM group_animals WHERE grp='volonteri' AND ext_id='A'").fetchone()["id"]
    low = config.LOOK_FLOOR + 0.01
    hits = [(aid, low)] * (config.LOOK_TOP + 1) + [(aid, config.LOOK_FLOOR - 0.01)]
    lv = [x["level"] for x in group_api._results(c, "volonteri", hits, "dog")]
    lv_same = [x["level"] for x in group_api._results(c, "volonteri", hits, "dog", other_kind=False)]
check("nearest few: medium, then low", lv == ["medium"] * config.LOOK_TOP + ["low", "low"], str(lv))
check("among the same kind: thresholds only", lv_same == ["low"] * len(hits), str(lv_same))
# sex: both known and different -> kept, flagged, not raised; its place among the nearest goes to the next one
bid = row_id("B")  # its own transaction: not inside the one below
with db.tx() as c:
    c.execute("UPDATE group_animals SET sex='female' WHERE id=?", (aid,))
    hits = [(aid, low)] + [(bid, low)] * (config.LOOK_TOP + 1)
    rs = group_api._results(c, "volonteri", hits, "dog", sex="male")
    lv_none = [x["level"] for x in group_api._results(c, "volonteri", hits, "dog")]
    lv_same_sex = [x["level"] for x in group_api._results(c, "volonteri", hits, "dog", sex="female")]
    c.execute("UPDATE group_animals SET sex=NULL WHERE id=?", (aid,))
check("sex mismatch: not raised, next one is",
      [x["level"] for x in rs] == ["low"] + ["medium"] * config.LOOK_TOP + ["low"], str([x["level"] for x in rs]))
check("sex mismatch flagged only there", [x["sex_mismatch"] for x in rs] == [True] + [False] * (config.LOOK_TOP + 1)
      and [x["sex"] for x in rs] == ["female"] + ["unknown"] * (config.LOOK_TOP + 1), str(rs))
check("no sex or the same sex: as before", lv_none == lv_same_sex == ["medium"] * config.LOOK_TOP + ["low", "low"],
      f"{lv_none} {lv_same_sex}")
check("similar has photo urls and fields", res and len(res[0]["photo_urls"]) == 2 and "description" in res[0]
      and "area" in res[0] and "link" in res[0], r.text)
r = requests.get(f"{BASE}/animals/C/similar?limit=1", headers=H1)
check("similar C: D first, limit 1", r.ok and [x["id"] for x in r.json()["results"]] == ["D"], r.text)
r = requests.get(f"{BASE}/animals/B/similar?among=same", headers=H1)
check("among=same", r.ok and [x["id"] for x in r.json()["results"]] == ["C"], r.text)

# 4. search without saving
before = requests.get(f"{BASE}/me", headers=H1).json()
dirs_before = sorted(os.listdir(group_api.PHOTO_ROOT))
r = requests.post(f"{BASE}/search", headers=H1, data={"species": "dog", "among": "lost"},
                  files=[("photo", ("x.jpg", open(pic(d0, 3), "rb"), "image/jpeg"))])
check("search: A first", r.ok and r.json()["results"][0]["id"] == "A", r.text)
check("search saves nothing", requests.get(f"{BASE}/me", headers=H1).json() == before)
check("search keeps no photo", sorted(os.listdir(group_api.PHOTO_ROOT)) == dirs_before)
r = requests.post(f"{BASE}/search", headers=H1, data={"species": "dog", "among": "lost", "sex": "male"},
                  files=[("photo", ("x.jpg", open(pic(d0, 3), "rb"), "image/jpeg"))])
check("search with sex", r.ok and r.json()["results"][0]["id"] == "A"
      and r.json()["results"][0]["sex_mismatch"] is False, r.text)
r = requests.post(f"{BASE}/search", headers=H1, data={"species": "dog", "among": "lost", "sex": "m"},
                  files=[("photo", ("x.jpg", open(pic(d0, 3), "rb"), "image/jpeg"))])
check("search: bad sex -> 400", r.status_code == 400 and r.json()["error"] == "bad_sex", r.text)

# 5. one group does not see another's animals
check("other group: empty", requests.get(f"{BASE}/me", headers=H2).json()["lost"] == 0)
check("other group: A not found", requests.get(f"{BASE}/animals/A", headers=H2).status_code == 404)
r = requests.post(f"{BASE}/search", headers=H2, data={"species": "dog", "among": "lost"},
                  files=[("photo", ("x.jpg", open(pic(d0, 3), "rb"), "image/jpeg"))])
check("other group: search empty", r.ok and r.json()["results"] == [], r.text)

# 6. bad input
bad = lambda body: requests.put(f"{BASE}/animals/E", headers=H1, json=body)
r = bad({"kind": "found", "species": "dog", "photos": ["https://example.com/a.jpg"]})
check("other host -> 422", r.status_code == 422 and r.json()["error"] == "photo_host_not_allowed", r.text)
r = bad({"kind": "found", "species": "dog", "photos": ["http://ik.imagekit.io/a.jpg"]})
check("http -> 422", r.status_code == 422 and r.json()["error"] == "photo_host_not_allowed", r.text)
r = bad({"kind": "found", "species": "dog", "photos": ["https://ik.imagekit.io/missing.jpg"]})
check("missing photo -> 422", r.status_code == 422 and r.json()["error"] == "photo_unavailable", r.text)
r = bad({"kind": "stray", "species": "dog", "photos": []})
check("bad kind -> 400", r.status_code == 400, r.text)
r = bad({"kind": "found", "species": "dog", "photos": []})
check("no photos -> 400", r.status_code == 400 and r.json()["error"] == "no_photos", r.text)
r = requests.put(f"{BASE}/animals/E", headers=H1, data={"kind": "found", "species": "dog"},
                 files=[("photo", ("x.jpg", b"not a picture", "image/jpeg"))])
check("not an image -> 422", r.status_code == 422 and r.json()["error"] == "not_an_image", r.text)
check("E not saved", requests.get(f"{BASE}/animals/E", headers=H1).status_code == 404)

# 7. replace and delete (the photo files with them)
old_c = row_id("C")
check("C has 1 photo file", files_of(old_c) == ["1.jpg"], str(files_of(old_c)))
r = put_files("C", "found", [pic(d1, 2), pic(d1, 3)])
check("put again replaces", r.ok and r.json()["photos"] == 2 and len(r.json()["photo_urls"]) == 2, r.text)
check("new photo files", files_of(row_id("C")) == ["1.jpg", "2.jpg"], str(files_of(row_id("C"))))
check("old photo files gone", row_id("C") == old_c or not os.path.exists(os.path.join(group_api.PHOTO_ROOT, str(old_c))))
r = requests.get(f"{BASE}/animals/C/photos/2", headers=H1)
check("new photo 2 served", r.ok and r.content[:2] == b"\xff\xd8", str(r.status_code))
old_a = row_id("A")
check("A has photo files", files_of(old_a) == ["1.jpg", "2.jpg"], str(files_of(old_a)))
check("delete A", requests.delete(f"{BASE}/animals/A", headers=H1).status_code == 204)
check("A gone", requests.get(f"{BASE}/animals/A", headers=H1).status_code == 404)
check("A's photo files gone", not os.path.exists(os.path.join(group_api.PHOTO_ROOT, str(old_a))))
r = requests.get(f"{BASE}/animals/B/similar", headers=H1)
check("A not in results", r.ok and "A" not in [x["id"] for x in r.json()["results"]], r.text)
check("delete again: 204", requests.delete(f"{BASE}/animals/A", headers=H1).status_code == 204)

# 7a. the group's records (group_records.py): status, seekers (owners), showings, history; JSON and multipart
G = "volonteri"
r = put_files("L1", "lost", [pic(d0, 0)])
j = r.json() if r.ok else {}
check("new lost: status searching, no seekers", r.ok and j["status"] == "searching" and j["seekers"] == []
      and j["showings"] == [], r.text)
r = put_files("L1", "lost", [pic(d0, 0)], status="street")
check("found status for lost -> 400", r.status_code == 400 and r.json()["error"] == "bad_status", r.text)
r = put_links("L1", "lost", [pic(d0, 0)], status="found", owner_name="Jelena", owner_phone="+381 64 111 2233",
              owner_telegram="@vlasnik")
j = r.json() if r.ok else {}
sk = j.get("seekers", [])
check("PUT (JSON) with status and owner", r.ok and j["status"] == "found" and len(sk) == 1
      and sk[0]["name"] == "Jelena" and sk[0]["phone"] == "+381 64 111 2233" and sk[0]["telegram"] == "@vlasnik"
      and sk[0]["created_by"] == records.API and sk[0]["status"] == "searching", r.text)
sid = sk[0]["id"] if sk else 0
l1 = row_id("L1")
r = put_files("L1", "lost", [pic(d0, 1)])
check("PUT without the fields keeps status and seeker", r.ok and r.json()["status"] == "found"
      and [s["id"] for s in r.json()["seekers"]] == [sid], r.text)
check("PUT keeps the row id", row_id("L1") == l1)
r = put_files("L2", "lost", [pic(d1, 0)], owner_phone="064/111-22-33", owner_name="Drugo ime", owner_telegram="")
j = r.json() if r.ok else {}
check("PUT (multipart): same phone digits -> same seeker, name kept", r.ok and [s["id"] for s in j["seekers"]] == [sid]
      and j["seekers"][0]["name"] == "Jelena", r.text)
r = put_files("F1", "found", [pic(d0, 2)], owner_name="X")
check("owner for found -> 400", r.status_code == 400 and r.json()["error"] == "owner_for_found", r.text)
r = put_files("F1", "found", [pic(d0, 2)], status="searching")
check("lost status for found -> 400", r.status_code == 400 and r.json()["error"] == "bad_status", r.text)
r = put_files("F1", "found", [pic(d0, 2)], status="foster", owner_name="")
check("found: status foster, empty owner ignored", r.ok and r.json()["status"] == "foster", r.text)
for field, value, code in (("owner_name", "x" * 81, "owner_name_too_long"),
                           ("owner_phone", "1" * 31, "owner_phone_too_long"),
                           ("owner_telegram", "t" * 65, "owner_telegram_too_long")):
    r = put_files("L1", "lost", [pic(d0, 0)], **{field: value})
    check(f"{field} too long -> 400", r.status_code == 400 and r.json()["error"] == code, r.text)
r = put_links("L1", "lost", [pic(d0, 0)], owner_name=5)
check("owner_name not a string -> 400", r.status_code == 400 and r.json()["error"] == "bad_owner_name", r.text)
r = put_links("L1", "lost", [pic(d0, 0)], owner_phone="065 999 8877")
j = r.json() if r.ok else {}
check("new phone: the animal's API seeker gets it", r.ok and [s["id"] for s in j["seekers"]] == [sid]
      and j["seekers"][0]["phone"] == "065 999 8877", r.text)
r = requests.get(f"{BASE}/seekers/{sid}", headers=H1)
j = r.json() if r.ok else {}
check("GET seeker: animals, showings", r.ok and [a["id"] for a in j["animals"]] == ["L1", "L2"]
      and j["animals"][0]["status"] == "found" and j["showings"] == [] and "T" in j["updated_at"], r.text)
check("GET seeker of other group -> 404", requests.get(f"{BASE}/seekers/{sid}", headers=H2).status_code == 404)
check("GET seeker missing -> 404", requests.get(f"{BASE}/seekers/999999", headers=H1).status_code == 404)
check("GET seeker bad id -> 400", requests.get(f"{BASE}/seekers/x1", headers=H1).status_code == 400)


def err(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except records.RecordError as e:
        return e.status, e.code
    return None


# module functions (for /grupa): group rights, seekers, search
m = records.create_seeker(G, "Ana", name="Marko Đorđević", phone="063 555 4444", note="zvati posle 17h", animal="L1")
check("create seeker linked to L1", [x["id"] for x in records.get_seeker(G, m)["animals"]] == ["L1"])
check("create in other group linked to our animal -> 404", err(records.create_seeker, "drugi", "Ana", name="Z",
                                                                animal="L1") == (404, "not_found"))
check("other group's seeker -> 404", err(records.get_seeker, "drugi", m) == (404, "not_found")
      and err(records.update_seeker, "drugi", m, "Ana", status="found") == (404, "not_found")
      and err(records.link_animal, "drugi", m, "L1", "Ana") == (404, "not_found"))
check("empty seeker -> 400", err(records.create_seeker, G, "Ana", note="samo beleška") == (400, "empty_seeker"))
check("no who -> 400", err(records.create_seeker, G, "  ", name="Z") == (400, "no_who"))
check("link to found -> 400", err(records.link_animal, G, m, "F1", "Ana") == (400, "need_lost"))
check("bad seeker status -> 400", err(records.update_seeker, G, m, "Ana", status="x") == (400, "bad_status"))
check("phone too long -> 400", err(records.update_seeker, G, m, "Ana", phone="1" * 31) == (400, "phone_too_long"))
s = records.update_seeker(G, m, "Bojan", status="found", note="zvati posle 17h")
check("update seeker", s["status"] == "found" and s["note"] == "zvati posle 17h")
for q in ("djordjevic", "ĐORĐ", "Ђорђевић", "marko", "063 555", "+381 63 555 44", "5554444", "0635554444"):
    check(f"find {q!r}", [x["id"] for x in records.find_seekers(G, q)] == [m], str(records.find_seekers(G, q)))
check("find in other group: nothing", records.find_seekers("drugi", "marko") == [])
check("find by phone: Jelena", [x["id"] for x in records.find_seekers(G, "065 999")] == [sid])
check("find nothing", records.find_seekers(G, "nepostoji") == [] and records.find_seekers(G, "") == [])
page, total = records.list_seekers(G)
check("list seekers", total == 2 and {x["id"] for x in page} == {sid, m}, str(page))
check("list by status", [x["id"] for x in records.list_seekers(G, "found")[0]] == [m])
check("unlink", records.unlink_animal(G, sid, "L2", "Ana") and not records.unlink_animal(G, sid, "L2", "Ana"))
check("link again", records.link_animal(G, sid, "L2", "Ana") and not records.link_animal(G, sid, "L2", "Ana"))

# animal status from /grupa
check("set status", records.set_animal_status(G, "F1", "shelter", "Ana") == "shelter")
check("set lost status on found -> 400", err(records.set_animal_status, G, "F1", "closed", "Ana") == (400, "bad_status"))
check("set status other group -> 404", err(records.set_animal_status, "drugi", "F1", "street", "Ana") == (404,
                                                                                                         "not_found"))
check("status in GET", requests.get(f"{BASE}/animals/F1", headers=H1).json()["status"] == "shelter")

# showings
w = records.add_showing(G, m, "F1", "maybe", "Ana", note="slične oči", lost="L1")
check("showing again -> same one", records.add_showing(G, m, "F1", "yes", "Bojan") == w)
ws = records.update_showing(G, w, "Ana", note="")
check("update showing", ws["result"] == "yes" and ws["note"] is None and ws["lost"] == "L1" and ws["who"] == "Ana",
      str(ws))
check("showing of a lost animal -> 400", err(records.add_showing, G, m, "L2", "no", "Ana") == (400, "need_found"))
check("bad result -> 400", err(records.add_showing, G, m, "F1", "možda", "Ana") == (400, "bad_result"))
check("showing other group -> 404", err(records.update_showing, "drugi", w, "Ana", result="no") == (404, "not_found")
      and err(records.add_showing, "drugi", m, "F1", "no", "Ana") == (404, "not_found"))
w2 = records.add_showing(G, sid, "F1", "no", "Ana")
r = requests.get(f"{BASE}/animals/F1", headers=H1)
check("GET found: its showings", r.ok and {x["id"] for x in r.json()["showings"]} == {w, w2}
      and r.json()["seekers"] == [], r.text)
r = requests.get(f"{BASE}/animals/L1", headers=H1)
check("GET lost: its seekers' showings", r.ok and {x["id"] for x in r.json()["showings"]} == {w, w2}
      and {x["id"] for x in r.json()["seekers"]} == {sid, m}, r.text)
r = requests.get(f"{BASE}/seekers/{m}", headers=H1)
check("GET seeker: showing", r.ok and [(x["animal"], x["result"], x["lost"]) for x in r.json()["showings"]]
      == [("F1", "yes", "L1")], r.text)

# history
h = records.history(G, showing=w)
check("showing history", [(e["what"], e["old"], e["new"], e["who"]) for e in h] == [
    ("note", "slične oči", None, "Ana"), ("result", "maybe", "yes", "Bojan"), ("note", None, "slične oči", "Ana"),
    ("showing", None, "maybe", "Ana")], str(h))
h = records.history(G, animal="L1")
whats = [(e["what"], e["who"]) for e in h]
check("L1 history: created, status, photos, link", ("created", records.API) in whats and ("status", records.API)
      in whats and ("photos", records.API) in whats and ("link", "Ana") in whats and ("link", records.API) in whats,
      str(whats))
check("L1 status event", any(e["what"] == "status" and e["old"] == "searching" and e["new"] == "found" for e in h))
h = records.history(G, seeker=sid)
check("seeker history: phone change by API", any(e["what"] == "phone" and e["old"] == "+381 64 111 2233"
                                                 and e["new"] == "065 999 8877" and e["who"] == records.API for e in h))
check("seeker history: unlink", any(e["what"] == "unlink" and e["old"] == "L2" for e in h))
check("history other group -> 404", err(records.history, "drugi", seeker=sid) == (404, "not_found"))

# deleting an animal: its links, its showings, their history; the seekers stay
f1 = row_id("F1")
check("delete F1", requests.delete(f"{BASE}/animals/F1", headers=H1).status_code == 204)
with db.tx() as c:
    left = c.execute("SELECT COUNT(*) FROM group_showings").fetchone()[0]
    hist = c.execute("SELECT COUNT(*) FROM group_history WHERE animal_id=? OR showing_id IN (?, ?)",
                     (f1, w, w2)).fetchone()[0]
check("F1's showings and history gone", left == 0 and hist == 0, f"{left} {hist}")
check("seekers stay", records.get_seeker(G, m)["showings"] == [] and records.get_seeker(G, sid)["id"] == sid)
r = requests.put(f"{BASE}/animals/L2", headers=H1, json={"kind": "found", "species": "dog",
                                                          "photos": [list(LINKS)[0]]})
check("L2 lost -> found: status reset", r.ok and r.json()["status"] == "street", r.text)
check("delete L2", requests.delete(f"{BASE}/animals/L2", headers=H1).status_code == 204)
check("L2 link gone", [a["id"] for a in records.get_seeker(G, sid)["animals"]] == ["L1"])

# expiry: a seeker without animals and changes for GROUP_DAYS; an expired animal takes its links with it
old = time.time() - (config.GROUP_DAYS + 1) * 86400
records.unlink_animal(G, m, "L1", "Ana")
with db.tx() as c:
    c.execute("UPDATE group_seekers SET updated_at=? WHERE id=?", (old, m))
group_api.cleanup()
check("seeker without animals expired", err(records.get_seeker, G, m) == (404, "not_found"))
with db.tx() as c:
    check("its history gone", c.execute("SELECT COUNT(*) FROM group_history WHERE seeker_id=?", (m,)).fetchone()[0] == 0)
    c.execute("UPDATE group_seekers SET updated_at=? WHERE id=?", (old, sid))
group_api.cleanup()
check("old seeker with an animal kept", records.get_seeker(G, sid)["id"] == sid)
with db.tx() as c:
    c.execute("UPDATE group_animals SET updated_at=? WHERE id=?", (old, l1))
group_api.cleanup()
check("expired L1 and its now lone old seeker gone", requests.get(f"{BASE}/animals/L1", headers=H1).status_code == 404
      and err(records.get_seeker, G, sid) == (404, "not_found"))
with db.tx() as c:
    n_left = [c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
              ("group_seekers", "group_seeker_animals", "group_showings", "group_history")]
    n_hist = c.execute("SELECT COUNT(*) FROM group_history WHERE animal_id=?", (l1,)).fetchone()[0]
check("nothing left of the records", n_left[:3] == [0, 0, 0] and n_hist == 0, str(n_left))

# 7b. posts from elsewhere ("post": true): only the link and the embeddings are kept, compared like any animal
IG = "https://www.instagram.com/p/AbC123/"
r = put_files("P1", "found", [with_gps(pic(d0, 3))], post="true", link=IG + "?igsh=secretaccount&utm_source=x#c",
              area="Barič", sex="male")
j = r.json() if r.ok else {}
check("post saved", r.ok and j["post"] is True and j["photos"] == 1 and j["area"] == "Barič" and j["sex"] == "male", r.text)
check("post: no photo kept", r.ok and j["photo_urls"] == [] and files_of(row_id("P1")) == []
      and not os.path.exists(os.path.join(group_api.PHOTO_ROOT, str(row_id("P1")))), r.text)
check("post: link without tracking", r.ok and j["link"] == IG, r.text)
check("post: photo -> 404", requests.get(f"{BASE}/animals/P1/photos/1", headers=H1).status_code == 404)
check("an animal is no post", put_files("Q1", "lost", [pic(d0, 0)]).json()["post"] is False)
check("Q2 (the other dog)", put_files("Q2", "lost", [pic(d1, 0)]).ok)
res = requests.get(f"{BASE}/animals/Q1/similar?limit=50", headers=H1).json()["results"]
p1 = next((x for x in res if x["id"] == "P1"), None)
check("lost animal -> finds the post, with its link", p1 and p1["post"] is True and p1["link"] == IG
      and p1["photo_urls"] == [], str(res))
res = [x["id"] for x in requests.get(f"{BASE}/animals/P1/similar?limit=50", headers=H1).json()["results"]]
check("post -> finds the lost animal, the same dog first", "Q1" in res and "Q2" in res
      and res.index("Q1") < res.index("Q2"), str(res))
check("post of other group -> 404", requests.get(f"{BASE}/animals/P1", headers=H2).status_code == 404)
r = put_files("P1", "found", [pic(d0, 3)])  # repeated without "post" and link: still a post, still no photo
check("PUT without post keeps it a post", r.ok and r.json()["post"] is True and r.json()["link"] == IG
      and r.json()["photo_urls"] == [] and files_of(row_id("P1")) == [], r.text)
r = put_links("P2", "lost", [pic(d1, 3)], post=True, link="https://www.facebook.com/groups/1/posts/2/")
check("post in JSON", r.ok and r.json()["post"] is True and r.json()["photo_urls"] == [], r.text)
for ext, kind, fields, code in (
        ("P3", "found", {"post": True}, "link_required"),
        ("P1", "found", {"link": ""}, "link_required"),
        ("P3", "found", {"post": True, "link": "http://instagram.com/p/1"}, "bad_link"),
        ("P3", "found", {"post": True, "link": IG, "description": "zvati 064 123 4567"}, "text_for_post"),
        ("P1", "found", {"description": "zvati 064 123 4567"}, "text_for_post"),
        ("P3", "lost", {"post": True, "link": IG, "owner_phone": "064 123 4567"}, "text_for_post"),
        ("P3", "found", {"post": "da", "link": IG}, "bad_post"),
        ("P3", "found", {"post": 2, "link": IG}, "bad_post"),
        ("P1", "found", {"post": False}, "post_fixed"),
        ("Q1", "lost", {"post": True, "link": IG}, "post_fixed")):
    r = put_links(ext, kind, [pic(d0, 3)], **fields)
    check(f"{ext} {fields} -> 400 {code}", r.status_code == 400 and r.json()["error"] == code, r.text)
check("refused posts not saved", row_id("P3") is None)
check("Q1 still has its photo", files_of(row_id("Q1")) == ["1.jpg"])
with db.tx() as c:  # a post lives POST_DAYS, an animal GROUP_DAYS
    c.execute("UPDATE group_animals SET updated_at=? WHERE ext_id IN ('P2', 'Q2')",
              (time.time() - (config.POST_DAYS + 1) * 86400,))
group_api.cleanup()
check("expired post deleted, the animal of that age stays", row_id("P2") is None and row_id("Q2") and row_id("P1"))
for ext in ("P1", "Q1", "Q2"):
    check(f"delete {ext}", requests.delete(f"{BASE}/animals/{ext}", headers=H1).status_code == 204)

# 8. on disk: the photos of the animals there are, and only in PHOTO_ROOT (not in the site's PHOTO_DIR)
check("no site photo files", not os.listdir(config.PHOTO_DIR), str(os.listdir(config.PHOTO_DIR)))
with db.tx() as c:
    cols = {r["name"] for r in c.execute("PRAGMA table_info(group_animals)")}
    ids = {str(r["id"]) for r in c.execute("SELECT id FROM group_animals")}
check("no personal columns", cols == {"id", "grp", "ext_id", "kind", "species", "photos", "detected",
                                      "created_at", "updated_at", "stored", "description", "area", "link", "status",
                                      "place", "keeper", "sex", "post"},
      str(cols))  # owners' names and phones: group_seekers, never columns of group_animals
check("photo folders = animals", set(os.listdir(group_api.PHOTO_ROOT)) == ids,
      f"{sorted(os.listdir(group_api.PHOTO_ROOT))} {sorted(ids)}")

# 9. expiry and the hourly limit
with db.tx() as c:
    c.execute("UPDATE group_animals SET updated_at=? WHERE ext_id='D'", (time.time() - (config.GROUP_DAYS + 1) * 86400,))
old_d = row_id("D")
os.makedirs(os.path.join(group_api.PHOTO_ROOT, "999999"))  # an orphan folder (crash between the row and the files)
group_api.cleanup()
check("expired D deleted", requests.get(f"{BASE}/animals/D", headers=H1).status_code == 404)
check("D's photo files gone", old_d and not os.path.exists(os.path.join(group_api.PHOTO_ROOT, str(old_d))))
check("orphan folder swept", not os.path.exists(os.path.join(group_api.PHOTO_ROOT, "999999")))
check("others' photos kept", files_of(row_id("B")) == ["1.jpg"], str(files_of(row_id("B"))))
with db.tx() as c:
    check("its vectors too", c.execute("SELECT COUNT(*) FROM group_vectors v LEFT JOIN group_animals a "
                                       "ON a.id=v.animal_id WHERE a.id IS NULL").fetchone()[0] == 0)
config.GROUP_REQUESTS_PER_HOUR = len(group_api._hits["drugi"])
r = requests.get(f"{BASE}/me", headers=H2)
check("hourly limit -> 429", r.status_code == 429 and r.json()["error"] == "rate_limited", r.text)

# 10. the server log: a line per API request, never the key
has = lambda part: any(part in line for line in tee.lines)
check("log: no key", has("[group_api] - GET /api/v1/me 401 unauthorized no_header "), str(tee.lines[:3]))
check("log: wrong key", has("[group_api] - GET /api/v1/me 401 unauthorized unknown_key len=40 "), str(tee.lines[:3]))
requests.get(f"{BASE}/me", headers={"Authorization": K1})
check("log: not bearer", has(" 401 unauthorized not_bearer "))
requests.get(f"{BASE}/me", headers={"Authorization": f'Bearer "{K1}"'})
check("log: quoted key", has(" 401 unauthorized unknown_key len=42 quoted "))
check("log: group", has("[group_api] volonteri GET /api/v1/me 200 "))
check("log: upload", has("[group_api] volonteri PUT /api/v1/animals/"))
check("log: limit", has("[group_api] drugi GET /api/v1/me 429 rate_limited "))
check("log: keys never logged", not any(K1 in line or K2 in line for line in tee.lines))

print(f"{n - len(fails)} of {n} checks passed")
server.should_exit = True
sys.exit(1 if fails else 0)
