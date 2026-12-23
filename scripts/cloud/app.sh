#!/bin/bash
# app.sh start|stop|reset   The server from this checkout on http://127.0.0.1:8000, daily jobs off. A fresh database
#                           gets the made-up data of waterflow-docs/testdata/seed.py when that repo is present, with
#                           the clock 15 days back; otherwise a test admin and an empty book. The admin's password is
#                           in $STATE/admin.password. WF_FAKETIME=-3d picks another offset, WF_FAKETIME= real time.
#                           reset deletes the app's database.
set -euo pipefail
. "$(dirname "$0")/env.sh"
URL=http://127.0.0.1:8000
SEED=${WF_DOCS:+$WF_DOCS/testdata/seed.py}
[ -f "$SEED" ] || SEED=
[ -z "$SEED" ] || WF_FAKETIME=${WF_FAKETIME--15d}
export WF_FAKETIME=${WF_FAKETIME-}

stop() {
  if [ -f "$STATE/app.pid" ]; then
    local pid; pid=$(cat "$STATE/app.pid")
    # the pid is a process group of its own; check it is still ours before signalling it
    if grep -qa app.launch "/proc/$pid/cmdline" 2>/dev/null; then
      kill -TERM -- "-$pid" 2>/dev/null || true
      for _ in $(seq 50); do kill -0 -- "-$pid" 2>/dev/null || break; sleep 0.2; done
    fi
    rm -f "$STATE/app.pid"
  fi
}

start() {
  stop
  "$REPO/scripts/cloud/setup.sh" >"$STATE/setup.log" 2>&1 || { cat "$STATE/setup.log" >&2; exit 1; }
  if curl -fs "$URL/v1/instance" >/dev/null 2>&1; then echo "app.sh: port 8000 is already in use" >&2; exit 1; fi
  # restarted so that WF_FAKETIME, set or unset, applies to it
  "$REPO/scripts/cloud/pg.sh" stop "$DEV_PORT"
  "$REPO/scripts/cloud/pg.sh" start "$DEV_PORT"
  as_dev mkdir -p "$STATE/secrets" "$STATE/backups"
  local faked; mapfile -t faked < <(faketime_env)
  cd "$REPO/backend"
  # the password is ignored (trust auth); the launcher needs one to derive logins that a later branch adds
  as_dev "${faked[@]}" \
    ADMIN_DATABASE_URL="postgresql://postgres:unused@127.0.0.1:$DEV_PORT/postgres?sslmode=disable" \
    SECRETS_DIR="$STATE/secrets" BACKUP_DIR="$STATE/backups" PG_DUMP="$PGBIN/pg_dump" \
    WEB_DIR="$REPO/web/dist" PORT=8000 RUN_JOBS=off \
    setsid sh -c 'echo $$ >"$0"; exec "$@"' "$STATE/app.pid" "$VENV/bin/python" -m app.launch \
    >"$STATE/app.log" 2>&1 </dev/null &
  local job=$!
  for _ in $(seq 300); do
    curl -fs "$URL/v1/instance" >/dev/null 2>&1 && break
    kill -0 "$job" 2>/dev/null || { tail -n 30 "$STATE/app.log" >&2; exit 1; }
    sleep 0.2
  done
  printf '%s' "$WF_FAKETIME" >"$STATE/faketime"
  "$VENV/bin/python" "$REPO/scripts/cloud/test_admin.py" "$URL" "$STATE" "$SEED" \
    "$PGBIN/psql -h 127.0.0.1 -p $DEV_PORT -U postgres -d postgres" "${faked[@]}"
  echo "app.sh: $URL, sign in as admin with the password in $STATE/admin.password, log in $STATE/app.log"
}

reset() {
  stop
  "$REPO/scripts/cloud/pg.sh" stop "$DEV_PORT"
  rm -rf "$WF_HOME/data/pg$DEV_PORT" "$STATE/secrets" "$STATE/backups" "$STATE"/admin.* "$STATE/seeded"
}

case ${1:-} in
  start) start ;;
  stop) stop ;;
  reset) reset ;;
  *) echo "usage: app.sh start|stop|reset" >&2; exit 2 ;;
esac
