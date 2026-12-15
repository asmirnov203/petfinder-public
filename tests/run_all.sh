#!/bin/sh
# All tests, locally, on fresh scratch data (never the live site): one line per test, details only for failures.
#   tests/run_all.sh          DOG_DIR (default eval/data/mpdd) and CAT_DIR (default eval/data/cats): photo folders
# Needs .venv, the model in the local Hugging Face cache (or HF_TOKEN in .env) and Google Chrome (or CHROME=...)
# for the browser test. Nothing is sent anywhere (tests/local_env.py). Takes a few minutes.
# The live site after a deploy: tests/smoke_test.py URL (read-only).
set -u
cd "$(dirname "$0")/.."
PY=$(pwd)/.venv/bin/python
DOG_DIR=${DOG_DIR:-eval/data/mpdd}
CAT_DIR=${CAT_DIR:-eval/data/cats}
PORT=${PORT:-8780}
URL=http://127.0.0.1:$PORT
SCR=$(mktemp -d /tmp/pf-tests.XXXXXX)
N=0
FAIL=0
run() {
  name=$1; shift; N=$((N + 1)); t0=$(date +%s)
  if "$@" > "$SCR/$name.log" 2>&1; then
    echo "ok    $name ($(($(date +%s) - t0)) s)"
  else
    echo "FAIL  $name ($(($(date +%s) - t0)) s): $SCR/$name.log, last lines:"
    tail -12 "$SCR/$name.log" | sed 's/^/      /'
    FAIL=$((FAIL + 1))
  fi
}

run translit "$PY" tests/translit_test.py

"$PY" tests/serve_local.py "$PORT" "$SCR/site" > "$SCR/server.log" 2>&1 &
SRV=$!
trap 'kill $SRV 2>/dev/null' EXIT INT TERM
up=0
for _ in $(seq 1 180); do
  if curl -sf "$URL/health" > /dev/null; then up=1; break; fi
  kill -0 $SRV 2>/dev/null || break
  sleep 1
done
if [ $up = 1 ]; then
  run headers "$PY" tests/headers_test.py "$URL"
  run smoke "$PY" tests/smoke_test.py "$URL"
  run e2e "$PY" tests/e2e_test.py "$URL" "$DOG_DIR"
  run lang "$PY" tests/lang_test.py "$URL" "$SCR/site/petfinder.db"
  run ui "$PY" tests/ui_test.py "$URL" "$CAT_DIR"
  run admin_log "$PY" tests/local_env.py "$PY" tests/admin_log_test.py "$URL" "$SCR/site/petfinder.db" "$DOG_DIR"
  run admin_lock "$PY" tests/admin_lock_test.py "$URL"  # last: locks /admin for 5 minutes
else
  N=$((N + 1)); FAIL=$((FAIL + 1))
  echo "FAIL  local server did not start: $SCR/server.log, last lines:"; tail -12 "$SCR/server.log" | sed 's/^/      /'
fi
kill $SRV 2>/dev/null; wait $SRV 2>/dev/null

# These start their own server in the same process, each on its own scratch data
run posts "$PY" tests/local_env.py env DATA_DIR="$SCR/posts" "$PY" tests/posts_test.py "$DOG_DIR"
run feeds "$PY" tests/local_env.py env DATA_DIR="$SCR/feeds" "$PY" tests/feeds_test.py "$DOG_DIR"
run group_api "$PY" tests/local_env.py env DATA_DIR="$SCR/group" "$PY" tests/group_api_test.py "$DOG_DIR"
run group_web "$PY" tests/local_env.py env DATA_DIR="$SCR/group_web" "$PY" tests/group_web_test.py "$DOG_DIR"
run group_login "$PY" tests/local_env.py env DATA_DIR="$SCR/group_login" "$PY" tests/group_login_test.py

echo "$((N - FAIL)) of $N passed$([ $FAIL = 0 ] && echo || echo ", logs in $SCR")"
[ $FAIL = 0 ] && rm -rf "$SCR"
exit $FAIL
