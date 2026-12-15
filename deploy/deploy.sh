#!/bin/bash
# Upload the code from this Mac to the server and (re)start the site.
#   deploy/deploy.sh petfinder@SERVER_IP [--fresh]
# --fresh: rebuild the image from scratch and pull Caddy again: brings the Debian security fixes of the pinned
#   base image and of Caddy's tag. Python packages are pinned (requirements.txt, torch in the Dockerfile) and stay
#   the same; new versions only on purpose with deploy/pin-versions.sh. A normal deploy reuses Docker's cache.
#   Run with --fresh about once a month or after a security advisory; it takes 10-20 minutes.
# After any deploy check the site read-only: .venv/bin/python tests/smoke_test.py https://DOMAIN
# First run: creates /opt/petfinder/.env from .env.example with a random
# admin password and stops, so you can fill in DOMAIN etc. Run again after that.
# Data (data/), .env and backups on the server are never overwritten.
# Only committed code is uploaded (git HEAD): unfinished local edits stay here.
set -euo pipefail
TARGET=${1:?usage: deploy/deploy.sh petfinder@SERVER_IP [--fresh]}
FRESH=0
case "${2:-}" in
  --fresh) FRESH=1 ;;
  "") ;;
  *) echo "unknown option: $2 (only --fresh)"; exit 1 ;;
esac
DIR=/opt/petfinder
cd "$(dirname "$0")/.."

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Note: uncommitted changes are NOT deployed (deploying $(git rev-parse --short HEAD))."
fi
EXPORT=$(mktemp -d)
trap 'rm -rf "$EXPORT"' EXIT
git archive HEAD | tar -x -C "$EXPORT"
git rev-parse --short HEAD > "$EXPORT/VERSION"

rsync -az --delete \
  --exclude .env --exclude data/ --exclude backups/ \
  "$EXPORT/" "$TARGET:$DIR/"

ssh "$TARGET" "bash -s" <<EOF
set -euo pipefail
cd $DIR
chmod +x backup.sh deploy/*.sh
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  sed -i "s|^ADMIN_PASSWORD=.*|ADMIN_PASSWORD=\$(openssl rand -base64 24 | tr -d '/+=')|" .env
  echo
  echo ">>> Created $DIR/.env with a random admin password."
  echo ">>> Fill in DOMAIN, BASE_URL, CONTROLLER_NAME, CONTROLLER_CONTACT:"
  echo ">>>   ssh $TARGET nano $DIR/.env"
  echo ">>> then run deploy/deploy.sh again."
  exit 0
fi
if grep -qE 'example\.rs|Ime Prezime' .env; then
  echo ">>> .env still has example values: set DOMAIN, BASE_URL, CONTROLLER_NAME, CONTROLLER_CONTACT first (ssh $TARGET nano $DIR/.env)"
  exit 1
fi
mkdir -p data
# The container runs as this uid, so it can write data/ (see Dockerfile)
grep -q '^APP_UID=' .env || echo "APP_UID=\$(id -u)" >> .env
# Files left by an older container that ran as root
if [ -n "\$(find data ! -user "\$(id -u)" -print -quit)" ]; then sudo chown -R "\$(id -u):\$(id -g)" data; fi
if [ "$FRESH" = 1 ]; then
  echo "Full rebuild: security fixes of the base image and Caddy (Python packages stay pinned)..."
  docker compose pull caddy
  docker compose build --pull --no-cache app
fi
docker compose up -d --build
echo "Waiting for the app to load the model..."
for i in \$(seq 1 60); do
  if docker compose exec -T app python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" 2>/dev/null; then
    echo "App is up."; docker compose ps; exit 0
  fi
  sleep 5
done
echo "App did not answer /health in 5 minutes. Logs:"
docker compose logs --tail 50 app
exit 1
EOF

# The deployed code goes to GitHub too (Andrey, 14.12.2026): the server and origin/main stay the same commit.
# After the deploy, so a GitHub outage never blocks one; a failed push is reported, not fatal.
if [ "$(git rev-parse --abbrev-ref HEAD)" = main ]; then
  if git push origin main; then echo "Pushed $(git rev-parse --short HEAD) to GitHub."
  else echo ">>> Deployed, but the push to GitHub failed: run git push origin main by hand."; fi
else
  echo ">>> Deployed from branch $(git rev-parse --abbrev-ref HEAD), not main: not pushed to GitHub."
fi
