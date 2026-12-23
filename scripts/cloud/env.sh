# Sourced by the other scripts here. Everything installed lives in WF_HOME, outside the repository.
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
WF_HOME=${WF_HOME:-/opt/waterflow-dev}
STATE=$WF_HOME/state
VENV=$WF_HOME/venv
PGBIN=$WF_HOME/pgbin
WF_USER=wfdev
TEST_PORTS="5491 5492 5493 5494"
DEV_PORT=5499

# Runs a command as the unprivileged user with a clean environment: PostgreSQL refuses root, and as root the
# server splits into the Docker image's two users.
as_dev() {
  local drop=()
  [ "$(id -u)" != 0 ] || drop=(setpriv --reuid "$WF_USER" --regid "$WF_USER" --init-groups)
  "${drop[@]}" env -i HOME="$WF_HOME/home" PATH="$VENV/bin:$PGBIN:/usr/local/bin:/usr/bin:/bin" \
    LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 "$@"
}

faketime_env() {
  [ -z "${WF_FAKETIME:-}" ] || printf '%s\n' "LD_PRELOAD=$WF_HOME/pg/lib/faketime/libfaketime.so.1" "FAKETIME=$WF_FAKETIME"
}
