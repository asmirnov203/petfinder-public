# Demo reports for the about-page screenshots: one dog (CC0 photos from Wikimedia Commons), lost and found.
import json, re, sys, time, requests
B = "http://localhost:8769"; W = "/private/tmp/claude-501/s/283537286882/scratchpad/wm/"
def post(kind, photos, **f):
    data = {"kind": kind, "species": "dog", "consent": "1", **f}
    files = [("photos", (p, open(W + p, "rb").read(), "image/jpeg")) for p in photos]
    r = requests.post(B + "/nova", data=data, files=files, allow_redirects=False)
    assert r.status_code == 303, (r.status_code, r.text[:300])
    return re.search(r"/r/([^?]+)", r.headers["location"]).group(1)
lost = post("lost", ["mutt3.jpg"], area="Barič", contact_phone="+381 60 000 1111", name="Žuća")
time.sleep(8)
found = post("found", ["mutt1c.jpg", "mutt4.jpg"], area="Obrenovac", contact_phone="+381 64 000 2222")
for _ in range(60):
    page = requests.get(f"{B}/r/{lost}").text
    if 'id="m' in page: break
    time.sleep(2)
mids = re.findall(r'id="m(\d+)"', page)
print("matches for owner:", mids)
json.dump({"lost": lost, "found": found, "mid": mids[0] if mids else None}, open(W + "tokens.json", "w"))
