#!/usr/bin/env bash
# Run Labs' Django tests on a Linux machine that has no Postgres, GDAL or Python 3.13, without root.
#
#   tools/cloud_test.sh connect_labs/audit -q     # pytest, with any arguments
#   tools/cloud_test.sh --setup                   # start building in the background, and return
#   tools/cloud_test.sh --stop                    # stop its Postgres
#
# The first run builds everything (several minutes) and later ones reuse it. The build is always a process of
# its own, so a command that times out loses nothing: run it again. When it is not finished within
# LABS_TEST_WAIT seconds (default 100) the script says so and exits 75.
#
# Kept in LABS_TEST_HOME (default ~/.cache/connect-labs-tests), shared by every checkout; delete it to start over:
#   geo-<hash>     Postgres, PostGIS, GDAL and Python, from conda-forge
#   venv-<hash>    requirements/*.txt, from PyPI: one per version of those files
#   pg-scram       the Postgres data. It listens on a socket only its owner can reach, never on the network, and
#                  asks for a password as CI's does, so a test that logs in with a wrong one is refused
# In it, one migrated database per set of migrations. Each run gets its own copy, so checkouts do not collide.
#
# The tests see only the variables set below, not yours: no key or token of the machine reaches them.
set -euo pipefail

# As CI has them: `pg18-3.6` in .github/workflows/ci.yml, Python in .github/actions/setup-pytest/action.yml.
PACKAGES=(postgresql=18.6 postgis=3.6.4 gdal=3.13.3 geos=3.14.1 python=3.13.18)
MICROMAMBA=https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-1/micromamba-linux-64
MICROMAMBA_SHA256=73ffc9f5294c552c6abf3c647a014e3076a19e6dccd01286302e923a1cba9d1d
KEEP_DATABASES=4

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ROOT=${LABS_TEST_HOME:-$HOME/.cache/connect-labs-tests}
WAIT=${LABS_TEST_WAIT:-100}
cd "$REPO"

if [ "$(uname -sm)" != "Linux x86_64" ]; then
  echo "This is for 64-bit Intel Linux. Elsewhere use \`make test\`." >&2
  exit 2
fi

hash_of() { sha256sum | cut -c1-12; }
geo=$ROOT/geo-$(echo "${PACKAGES[@]}" | hash_of)
venv=$ROOT/venv-$(cat requirements/base.txt requirements/dev.txt - <<<"$geo" | hash_of)
# What decides the migrated database: CI's list, in .github/actions/setup-pytest/action.yml.
schema=$(git ls-files -z -- ':(glob)connect_labs/**/migrations/**' connect_labs/program/utils.py \
  connect_labs/opportunity/visit_import.py connect_labs/users/models.py requirements/base.txt \
  requirements/dev.txt config/settings/base.py config/settings/test.py connect_labs/testing/db_template.py |
  sort -z | xargs -0 sha256sum | hash_of)
migrated=labs_migrated_$schema
log=$ROOT/setup-$schema.log
pg=$ROOT/pg-scram
socket=$ROOT/socket-scram
# Not a secret: CI's, for a database of test data only this user can reach.
password=postgres
# Tests that open a connection of their own read the host, port and password from Django's settings, so all are given.
url=postgres://postgres:$password@:5432/$socket   # a path that starts with / is the socket folder, then the name

in_tests_env() { # NAME COMMAND...: a clean environment, with database NAME
  local name=$1
  shift
  env -i HOME="$HOME" USER="${USER:-$(id -un)}" LANG=C.UTF-8 TERM="${TERM:-dumb}" TMPDIR="${TMPDIR:-/tmp}" \
    PATH="$venv/bin:$geo/bin:$PATH" \
    GDAL_LIBRARY_PATH="$geo/lib/libgdal.so" GEOS_LIBRARY_PATH="$geo/lib/libgeos_c.so" \
    PGHOST="$socket" PGUSER=postgres DATABASE_URL="$url/$name" \
    SEMANTIC_TEST_DSN="host=$socket port=5432 user=postgres password=$password dbname=postgres" SEMANTIC_TEST_REQUIRE_DB=1 \
    LABS_TEST_DB_TEMPLATE=1 ANTHROPIC_API_KEY=sk-ant-dummy-key-not-real "$@"
}
sql() { PGPASSWORD=$password "$geo/bin/psql" -h "$socket" -U postgres -d postgres -v ON_ERROR_STOP=1 -qtAc "$1"; }
exists() { [ "$(sql "SELECT 1 FROM pg_database WHERE datname = '$1'")" = 1 ]; }
drop_all() { # QUERY that names databases
  local name
  for name in $(sql "$1"); do sql "DROP DATABASE IF EXISTS \"$name\" WITH (FORCE)" 2>/dev/null; done
}

start_postgres() {
  if [ ! -e "$pg/PG_VERSION" ]; then
    rm -rf "$pg.new"
    "$geo/bin/initdb" -D "$pg.new" -U postgres --auth=scram-sha-256 --pwfile=<(echo "$password") --encoding=UTF8 --locale=C.UTF-8 >/dev/null
    # Test data only: speed over surviving a crash.
    cat >>"$pg.new/postgresql.conf" <<EOF
listen_addresses = ''
unix_socket_directories = '$socket'
unix_socket_permissions = 0700
max_connections = 60
fsync = off
synchronous_commit = off
full_page_writes = off
EOF
    mv "$pg.new" "$pg"
  fi
  mkdir -p -m 700 "$socket"
  "$geo/bin/pg_ctl" -D "$pg" status >/dev/null 2>&1 ||
    "$geo/bin/pg_ctl" -D "$pg" -l "$ROOT/postgres.log" -w start 9>&- >/dev/null
}

build() { # Each step is skipped when done, and one that was interrupted leaves nothing a later run would trust.
  if [ ! -e "$geo/.done" ]; then
    echo "1/3 Postgres, PostGIS, GDAL and Python (about 180 MB)"
    curl -sSfL --retry 3 -o "$ROOT/micromamba.new" "$MICROMAMBA"
    echo "$MICROMAMBA_SHA256  $ROOT/micromamba.new" | sha256sum -c --quiet
    chmod +x "$ROOT/micromamba.new"
    rm -rf "$geo"
    "$ROOT/micromamba.new" create --no-rc --yes --quiet --root-prefix "$ROOT/mamba" --prefix "$geo" \
      --override-channels --strict-channel-priority -c conda-forge "${PACKAGES[@]}"
    rm -rf "$ROOT/mamba" "$ROOT/micromamba.new"
    touch "$geo/.done"
  fi
  if [ ! -e "$venv/.done" ]; then
    echo "2/3 Python packages"
    rm -rf "$venv"
    "$geo/bin/python" -m venv "$venv"
    "$venv/bin/pip" install --quiet --disable-pip-version-check -r requirements-dev.txt
    touch "$venv/.done"
  fi
  start_postgres
  if ! exists "$migrated"; then
    echo "3/3 The test database: every migration, a few minutes"
    # pytest's own set-up makes it, so it is what the tests expect. It gets its real name only once it is whole.
    in_tests_env "building_$schema" "$venv/bin/pytest" -q --create-db -p no:cacheprovider \
      connect_labs/testing/tests/test_db_isolation.py
    sql "ALTER DATABASE \"test_building_$schema\" RENAME TO \"$migrated\""
    drop_all "SELECT datname FROM pg_database WHERE datname LIKE 'labs\\_migrated\\_%'
              ORDER BY oid DESC OFFSET $KEEP_DATABASES"
  fi
}

ready() {
  [ -e "$geo/.done" ] && [ -e "$venv/.done" ] && [ -e "$pg/PG_VERSION" ] && start_postgres && exists "$migrated"
}

mkdir -p -m 700 "$ROOT"

case "${1:-}" in
  --stop)
    exec "$geo/bin/pg_ctl" -D "$pg" -m fast stop
    ;;
  --build) # what the background process runs; not for people
    exec 9>"$ROOT/build.lock"
    flock 9
    trap 'echo $? >"$log.status"' EXIT
    build
    echo "Ready."
    exit
    ;;
esac

if ! ready; then
  if flock -n "$ROOT/build.lock" true; then
    rm -f "$log.status"
    # Through a subshell, so it is nobody's child: whatever stops this command does not stop the build.
    (setsid nohup "$REPO/tools/cloud_test.sh" --build >"$log" 2>&1 </dev/null &)
  fi
  echo "Building the test environment in the background. Its log: $log"
  [ "${1:-}" = --setup ] && exit
  for ((s = 0; s < WAIT; s++)); do
    [ -s "$log.status" ] && break
    sleep 1
  done
  if ! ready; then
    if [ -s "$log.status" ]; then
      tail -n 40 "$log" >&2
      echo "The build failed. Its log: $log" >&2
      exit 1
    fi
    echo "Still building after $WAIT seconds: $(tail -n 1 "$log"). It carries on; run this again." >&2
    exit 75
  fi
fi
if [ "${1:-}" = --setup ]; then
  echo "Ready."
  exit
fi

# One run at a time in a checkout, on fresh copies of the migrated database. Worker processes (-n 2) copy theirs
# from the `_tpl` one (connect_labs/testing/db_template.py).
mine=labs_$(echo "$REPO" | hash_of)
exec 8>"$ROOT/$mine.lock"
flock -n 8 || {
  echo "Another run of this checkout is going; waiting for it." >&2
  flock 8
}
drop_mine() { drop_all "SELECT datname FROM pg_database WHERE datname LIKE 'test_$mine%'"; }
drop_mine
trap drop_mine EXIT
for copy in "test_$mine" "test_${mine}_tpl"; do
  sql "CREATE DATABASE \"$copy\" TEMPLATE \"$migrated\""
done
[ $# -gt 0 ] || set -- connect_labs/
in_tests_env "$mine" "$venv/bin/pytest" "$@"
