#!/bin/sh
# Security checks: bandit (app/), detect-secrets, pip-audit. Only NEW findings fail: the known ones are in the
# committed baselines .bandit-baseline.json and .secrets.baseline. Review a finding before adding it there
# (see docs/features/checks.md), never re-baseline blindly.
#   ./check.sh                  everything: all tracked files, pip-audit always (needs the network)
#   ./check.sh --staged FILE... pre-commit (hooks/pre-commit): secrets in these files; bandit if app/*.py is among
#                               them; pip-audit if requirements* or the Dockerfile is
# The tools live in .venv-tools (created on the first run from requirements-dev.txt), never in the image.
set -u
cd "$(dirname "$0")"
T=.venv-tools/bin/python
if ! "$T" -c "import bandit, detect_secrets, pip_audit" 2>/dev/null; then
  PY=$(command -v python3.12 || command -v python3)
  echo "check.sh: installing the tools into .venv-tools..."
  "$PY" -m venv .venv-tools && "$T" -m pip install -q -r requirements-dev.txt || { echo "check.sh: cannot install the tools"; exit 1; }
fi
STAGED=0
if [ "${1:-}" = "--staged" ]; then STAGED=1; shift; FILES="$*"; else FILES=$(git ls-files); fi
has() { printf '%s\n' $FILES | grep -qE "$1"; }
FAIL=0

if [ $STAGED = 0 ] || has '^app/.*\.py$'; then
  "$T" -m bandit -q -r app -b .bandit-baseline.json -f custom \
    --msg-template "bandit: NEW {test_id} {severity} {relpath}:{line} {msg}" || FAIL=1
fi

[ -n "$FILES" ] && { "$T" hooks/secrets_check.py $FILES || FAIL=1; }

if [ $STAGED = 0 ] || has '^(requirements.*|Dockerfile)$'; then
  AUDIT=$(mktemp)
  { grep -E '==' requirements.txt; grep -oE 'torch(vision)?==[0-9.]+' Dockerfile; } > "$AUDIT"
  OUT=$("$T" -m pip_audit --no-deps --disable-pip --progress-spinner off -r "$AUDIT" 2>&1) || FAIL=1
  printf '%s\n' "$OUT" | grep -vE '^WARNING:pip_audit' | sed 's/^/pip-audit: /'
  rm -f "$AUDIT"
fi
exit $FAIL
