"""Wrong /admin passwords: after 5 from one IP within 5 minutes, that IP gets 429 for the rest of the window, even
with the right password; a right password before that clears the count; requests without a password do not count.

python tests/admin_lock_test.py URL    (a local server from tests/serve_local.py, password local-test-only)
Locks /admin for this machine for 5 minutes on that server: run_all.sh runs it after the other /admin tests.
"""
import sys

import requests

BASE = sys.argv[1].rstrip("/")
RIGHT, WRONG = ("admin", "local-test-only"), ("admin", "wrong-password")  # pragma: allowlist secret


def status(auth=None):
    return requests.get(BASE + "/admin", auth=auth, allow_redirects=False).status_code


assert [status() for _ in range(8)] == [401] * 8, "no password"
assert [status(WRONG) for _ in range(4)] == [401] * 4
assert status(RIGHT) == 200, "right password before the limit"
print("requests without a password do not count, a right password clears the count: ok")
assert [status(WRONG) for _ in range(5)] == [401] * 5
r = requests.get(BASE + "/admin", auth=WRONG)
assert r.status_code == 429 and int(r.headers.get("Retry-After", 0)) > 0, (r.status_code, r.headers.get("Retry-After"))
assert status(RIGHT) == 429, "right password while locked"
assert requests.get(BASE + "/").status_code == 200, "public pages must stay open"
print("5 wrong passwords lock /admin for this address (429, even the right one), the rest of the site works: ok")
print("ALL ADMIN LOCK CHECKS PASSED")
