#!/usr/bin/env bash
# Daily re-vendor of the CEA models into Labs, run by ACE (a canopy schedule on ACE's runner, with ACE's own GitHub
# access: connect-cea-models is private and this repository holds no secret that can read it). It replaces the
# retired .github/workflows/cea-models-revendor.yml and does the same steps (docs/EFFECTIVENESS.md § Automatic re-vendor):
#
#   1. fetch dimagi-internal/connect-cea-models main into $CEA_MODELS_DIR (cloned on first run);
#   2. run `manage.py effectiveness_vendor --from` it in this checkout;
#   3. when a spec, an evidence card, an input's history or the workforce file changed, commit the refresh to ONE branch
#      (ace/cea-models-sync), force-push it, open or update its PR and arm squash auto-merge. CI runs the
#      effectiveness tests, including the one that proves Labs reproduces every spec's own results.
#
# Its LAST line is the result, one of:
#   SYNC: up to date @ <sha>
#   SYNC: PR <url> @ <sha>
#   SYNC: FAILED <what failed>
#
# Run it from a clean checkout of connect-labs main (the caller does `git fetch && git reset --hard origin/main`).
#
# Python environment: ~/work/cea-env/venv, built here with uv when it is missing (a cloud runner has neither
# python3-venv nor GDAL, so GDAL and GEOS come from the rasterio wheel). To rebuild it, delete that folder and run this
# again. $CEA_ENV_PY names another interpreter to use as it is. effectiveness_vendor needs Django's imports, not a
# database or Redis.
#
# The body is one function called on the last line, so bash has read all of it before the script checks out a branch.

set -uo pipefail

main() {
  local here repo models venv py gdal geos branch data sha short url existing body
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  repo="$(cd "$here/.." && pwd)"
  models="${CEA_MODELS_DIR:-$(dirname "$repo")/connect-cea-models}"
  venv="$HOME/work/cea-env/venv"
  py="${CEA_ENV_PY:-$venv/bin/python}"
  branch="ace/cea-models-sync"
  data="connect_labs/effectiveness/data"

  fail() { echo "SYNC: FAILED $*"; exit 1; }

  if [ ! -x "$py" ]; then
    [ -z "${CEA_ENV_PY:-}" ] || fail "no Python at $CEA_ENV_PY (named by CEA_ENV_PY)"
    command -v uv >/dev/null || fail "no Python environment at $venv, and uv is not installed to build it"
    # Built whole or not at all: a half-built one would pass the check above tomorrow.
    if ! { uv venv -q --clear --python 3.13 "$venv" \
        && uv pip install -q --python "$py" -r "$repo/requirements-dev.txt" rasterio; }; then
      rm -rf "$venv"
      fail "could not build the Python environment at $venv with uv"
    fi
  fi
  # Both from one wheel, so GDAL and GEOS agree. Without them (a machine with system GDAL) Django finds its own.
  gdal="$(compgen -G "$venv/lib/python*/site-packages/rasterio.libs/libgdal-*.so*" | head -1)"
  geos="$(compgen -G "$venv/lib/python*/site-packages/rasterio.libs/libgeos_c-*.so*" | head -1)"
  if [ -z "${CEA_ENV_PY:-}" ] && [ -n "$gdal" ] && [ -n "$geos" ]; then
    export GDAL_LIBRARY_PATH="${GDAL_LIBRARY_PATH:-$gdal}" GEOS_LIBRARY_PATH="${GEOS_LIBRARY_PATH:-$geos}"
  fi
  command -v gh >/dev/null || fail "gh is not installed"

  if [ ! -d "$models/.git" ]; then
    gh repo clone dimagi-internal/connect-cea-models "$models" -- -q || fail "could not clone dimagi-internal/connect-cea-models into $models"
  fi
  git -C "$models" fetch -q origin main && git -C "$models" reset -q --hard origin/main \
    || fail "could not fetch connect-cea-models main into $models"
  sha="$(git -C "$models" rev-parse HEAD)"
  short="${sha:0:7}"

  cd "$repo" || fail "no checkout at $repo"
  [ -z "$(git status --porcelain -- "$data")" ] || fail "$repo has uncommitted changes under $data; reset it to origin/main first"

  local log
  log="$(mktemp)"
  if ! DJANGO_SETTINGS_MODULE=config.settings.test \
      DATABASE_URL="${DATABASE_URL:-postgres://unused:unused@localhost:1/unused}" \
      CELERY_BROKER_URL="${CELERY_BROKER_URL:-redis://localhost:1/0}" \
      REDIS_URL="${REDIS_URL:-redis://localhost:1/0}" \
      ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-unused}" \
      "$py" manage.py effectiveness_vendor --from "$models" >"$log" 2>&1; then
    tail -5 "$log"
    fail "manage.py effectiveness_vendor --from $models exited non-zero (last lines above)"
  fi
  tail -2 "$log"

  # SOURCE.json moves with every upstream commit and cea_models.json with every derived figure; only a change to a
  # spec, a card, an input's history or the workforce file is worth a PR (a moved figure always comes from a moved spec).
  if git diff --quiet -- "$data"/chc.json "$data"/kc.json "$data"/mbw.json "$data"/evidence "$data"/history "$data"/workforce.json \
     && [ -z "$(git ls-files --others --exclude-standard -- "$data"/evidence "$data"/history)" ]; then
    git checkout -q -- "$data"
    echo "SYNC: up to date @ $sha"
    return 0
  fi

  git checkout -q -B "$branch" || fail "could not create branch $branch"
  git add -- "$data"
  git -c user.name="ACE" -c user.email="ace@dimagi-ai.com" commit -q -m "Re-vendor the CEA models at connect-cea-models ${short}" \
    || fail "could not commit the refresh"
  git push -q -f origin "$branch" >/dev/null 2>&1 || fail "could not push $branch"

  body="$(mktemp)"
  {
    echo "Labs' copy of the CEA models, refreshed from [dimagi-internal/connect-cea-models@${short}](https://github.com/dimagi-internal/connect-cea-models/commit/${sha}) by ACE's daily re-vendor (\`scripts/cea_models_sync.sh\`)."
    echo
    echo "The models change over time on purpose, so moved figures are expected. Check the changes below against connect-cea-models' release notes."
    echo
    echo "## What this version changes"
    echo
    python3 "$repo/connect_labs/effectiveness/model_changes.py" --base HEAD~1 || echo "(the change summary could not be worked out; see the files below)"
    echo
    echo "## Checks"
    echo
    echo "CI runs the effectiveness tests. They compare Labs with the vendored model, whatever its version, so they fail only when Labs does not reproduce the new model, never because a figure moved. Auto-merge is armed: it merges when they pass. If they fail, the failing test names what Labs gets wrong (docs/EFFECTIVENESS.md § When a new model version arrives)."
    echo
    echo "Merging this makes it the **live** model version: every Labs page and cea_ tool reads it. To see it in Labs first, vendor the same ref as a draft (\`manage.py effectiveness_vendor --draft <name> --from <checkout> --ref ${short}\`) and open \`/labs/cea/versions/?draft=<name>\`."
    echo
    echo "Files changed:"
    echo
    git diff --stat HEAD~1 -- "$data" | sed 's/^/    /'
  } >"$body"

  existing="$(gh pr list --head "$branch" --state open --json number --jq '.[0].number')"
  if [ -n "$existing" ]; then
    gh pr edit "$existing" --title "Re-vendor the CEA models at connect-cea-models ${short}" --body-file "$body" >/dev/null \
      || fail "could not update PR #$existing"
    url="$(gh pr view "$existing" --json url --jq .url)"
  else
    url="$(gh pr create --base main --head "$branch" \
      --title "Re-vendor the CEA models at connect-cea-models ${short}" --body-file "$body")" \
      || fail "could not open the PR for $branch"
  fi
  gh pr merge "$url" --squash --auto >/dev/null || fail "could not arm auto-merge on $url"

  git checkout -q --detach origin/main 2>/dev/null || true
  echo "SYNC: PR $url @ $sha"
}

main "$@"
