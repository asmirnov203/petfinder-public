#!/usr/bin/env bash
# Public copy of the site's code (Andrey, 14.12.2026): github.com/asmirnov203/petfinder-public, without the internal
# notes and without the private repository's history. Each run adds one commit "current build (<sha>)" on top of the
# copy's own history (15.12.2026: a volunteer developer works in it with branches and pull requests, so its history
# must go on; nobody but this script writes to its main). --fresh replaces the copy with one new commit and no history.
#   deploy/publish-public.sh [--fresh] [COMMIT]        COMMIT: default origin/main, i.e. what is deployed
set -euo pipefail
cd "$(dirname "$0")/.."

REPO="https://github.com/asmirnov203/petfinder-public.git"
FRESH=0
if [ "${1:-}" = "--fresh" ]; then FRESH=1; shift; fi
REF="${1:-origin/main}"
# Not public: notes and decisions, the server and the domain, how the volunteers' group works (names, its bot),
# security scanners' baselines
EXCLUDE=(CLAUDE.md docs/decisions.md docs/status.md docs/planning.md docs/features/deploy-and-server.md
         docs/features/domain.md docs/features/volunteers.md .claude .secrets.baseline .bandit-baseline.json)

git fetch -q origin
SHA=$(git rev-parse --short "$REF")
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir "$TMP/tree"
git archive --format=tar "$REF" -- . $(printf ":!%s " "${EXCLUDE[@]}") | tar -x -C "$TMP/tree"

# Never the server's address: it is written in CLAUDE.md (not published), and must not appear anywhere else
ADDR=$(git show "$REF:CLAUDE.md" | grep -o -E '[a-z]+@[0-9]{1,3}(\.[0-9]{1,3}){3}' | head -1 | cut -d@ -f2 || true)
if [ -n "$ADDR" ] && grep -rIlF "$ADDR" "$TMP/tree"; then
  echo "Not published: the server's address is in the files above (write <сервер> there instead)"; exit 1
fi

export GIT_AUTHOR_NAME="Pronadji ljubimca" GIT_AUTHOR_EMAIL="noreply@pronadji-ljubimca.rs"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
if [ "$FRESH" = 1 ]; then
  cd "$TMP/tree"
  git init -q -b main
  git add -A
  git commit -q -m "Pronađi ljubimca: current build ($SHA)"
  git push -q --force "$REPO" main
else
  git clone -q "$REPO" "$TMP/pub"
  cd "$TMP/pub"
  git rm -rq --ignore-unmatch . && cp -a "$TMP/tree/." .
  git add -A
  if git diff --cached --quiet; then echo "Nothing new: the copy already holds $SHA"; exit 0; fi
  git commit -q -m "Pronađi ljubimca: current build ($SHA)"
  git push -q "$REPO" main
fi
echo "Published $SHA to $REPO ($(git ls-files | wc -l | tr -d ' ') files)"
