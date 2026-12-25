# Sourced by the other scripts here. Everything installed lives in WF_HOME, outside the repository.
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
WF_HOME=${WF_HOME:-/opt/waterflow-dev}
STATE=$WF_HOME/state          # root's alone: what root writes must not sit where WF_USER could plant a link
APPDATA=$WF_HOME/data/app
RESULTS=$WF_HOME/data/results
VENV=$WF_HOME/venv
PGBIN=$WF_HOME/pgbin
WF_USER=wfdev
TEST_PORTS="5491 5492 5493 5494"
DEV_PORT=5499
# the private repos, where the team keeps them: set one to nothing to do without it
WF_DOCS=${WF_DOCS-$(dirname "$REPO")/waterflow-docs}
WF_LANDING=${WF_LANDING-$(dirname "$REPO")/waterflow-landing}

# $1 stamp file, then the files that decide what a step installs
done_already() { sha256sum --check --status "$1" 2>/dev/null && [ "$(wc -l <"$1")" = $(($# - 1)) ]; }
stamp() { local out=$1; shift; sha256sum "$@" >"$out"; }

# Runs a command as the unprivileged user with a clean environment: PostgreSQL refuses root, and as root the
# server splits into the Docker image's two users. DEV is for background jobs, whose pid must be the program's.
DEV=()
[ "$(id -u)" != 0 ] || DEV=(setpriv --reuid "$WF_USER" --regid "$WF_USER" --init-groups)
DEV+=(env -i HOME="$WF_HOME/home" PATH="$VENV/bin:$PGBIN:/usr/local/bin:/usr/bin:/bin" LANG=C.UTF-8
  PYTHONDONTWRITEBYTECODE=1)
as_dev() { "${DEV[@]}" "$@"; }

faketime_env() {
  [ -z "${WF_FAKETIME:-}" ] || printf '%s\n' "LD_PRELOAD=$WF_HOME/pg/lib/faketime/libfaketime.so.1" "FAKETIME=$WF_FAKETIME"
}
