"""Security headers stay as they are: CSP (exact string), no framing, no referrer, no sniffing, no caching of
private pages, HSTS on https.

python tests/headers_test.py URL    (local server or the live site: GET only, creates nothing)
Changing the CSP on purpose (only with Andrey's consent, see «Защиты» in CLAUDE.md) means changing CSP here too.
"""
import sys

import requests

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
COMMON = {"Content-Security-Policy": CSP, "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
          "X-Content-Type-Options": "nosniff"}
CASES = [("page", "/", (200,)), ("redirect", "/o-sajtu/", (301, 307, 308)), ("error page", "/nema-takve-strane", (404,)),
         ("private page", "/r/not-a-real-token", (404,))]


def check(base):
    base = base.rstrip("/")
    for name, path, want in CASES:
        r = requests.get(base + path, allow_redirects=False, timeout=30)
        assert r.status_code in want, f"{name} {path}: status {r.status_code}"
        for h, v in COMMON.items():
            assert r.headers.get(h) == v, f"{name} {path}: {h} is {r.headers.get(h)!r}"
        if path.startswith("/r/"):
            assert r.headers.get("Cache-Control") == "no-store", f"{name} {path}: may be cached"
    if base.startswith("https://"):
        assert "max-age=" in requests.get(base + "/", timeout=30).headers.get("Strict-Transport-Security", ""), "no HSTS"
    return len(CASES)


if __name__ == "__main__":
    print(f"headers: {check(sys.argv[1])} kinds of response ok")
