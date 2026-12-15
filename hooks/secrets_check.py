"""detect-secrets against the committed baseline: fails only on a secret that is not in .secrets.baseline.

Compares by file, type and secret hash, not by line number, so moving code around does not fail a commit.
Usage (check.sh does this): .venv-tools/bin/python hooks/secrets_check.py FILE...
"""
import os
import sys

from detect_secrets import SecretsCollection
from detect_secrets.core import baseline

BASE = ".secrets.baseline"
SKIP = {BASE, ".bandit-baseline.json"}

known = baseline.load(baseline.load_from_file(BASE), BASE)  # also applies the plugins and filters saved in it
seen = {(f, s.type, s.secret_hash) for f, s in known}
found = SecretsCollection()
for f in sys.argv[1:]:
    if f in SKIP or not os.path.isfile(f):
        continue
    with open(f, "rb") as fh:
        if b"\0" in fh.read(8192):  # binary (pictures, weights)
            continue
    found.scan_file(f)
new = [(f, s) for f, s in found if (f, s.type, s.secret_hash) not in seen]
for f, s in new:
    print(f"detect-secrets: NEW {s.type} in {f}:{s.line_number}")
sys.exit(1 if new else 0)
