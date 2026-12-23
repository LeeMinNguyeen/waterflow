#!/bin/bash
# pg.sh start|stop [port...]   Throwaway PostgreSQL 17 clusters on 127.0.0.1 with trust auth.
#                              Default ports: 5491-5494 for the tests (fsync off) and 5499 for the app.
set -euo pipefail
. "$(dirname "$0")/clean.sh"
. "$(dirname "$0")/env.sh"
action=${1:?usage: pg.sh start|stop [port...]}; shift
[ $# -gt 0 ] || set -- $TEST_PORTS $DEV_PORT

one() {
  local port=$1 data=$WF_HOME/data/pg$1 options
  case $action in
    start)
      "$PGBIN/pg_isready" -q -h 127.0.0.1 -p "$port" && return
      [ -f "$data/PG_VERSION" ] || as_dev "$PGBIN/initdb" -D "$data" -U postgres -A trust -E UTF8 >/dev/null
      options="-p $port -c listen_addresses=127.0.0.1 -c unix_socket_directories=''"
      [ "$port" = "$DEV_PORT" ] || options+=" -c fsync=off"
      local faked=(); [ "$port" != "$DEV_PORT" ] || mapfile -t faked < <(faketime_env)
      as_dev "${faked[@]}" "$PGBIN/pg_ctl" -w -D "$data" -l "$data.log" -o "$options" start >/dev/null ||
        { as_dev tail -n 20 "$data.log" >&2; return 1; }
      ;;
    stop) [ ! -f "$data/postmaster.pid" ] || as_dev "$PGBIN/pg_ctl" -w -D "$data" -m fast stop >/dev/null ;;
    *) echo "usage: pg.sh start|stop [port...]" >&2; return 2 ;;
  esac
}
for port in "$@"; do one "$port"; done
