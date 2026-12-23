#!/bin/bash
# Installs the development setup on a cloud session (Ubuntu, x86_64). Safe to run again: finished steps are skipped.
set -euo pipefail
umask 022
. "$(dirname "$0")/env.sh"

PYTHON_VERSION=3.14.4
MICROMAMBA_VERSION=2.10.0-1
MICROMAMBA_SHA256=73ffc9f5294c552c6abf3c647a014e3076a19e6dccd01286302e923a1cba9d1d

[ "$(uname -m)" = x86_64 ] || { echo "setup.sh: only x86_64 is supported" >&2; exit 1; }
for tool in uv npm curl setpriv; do
  command -v "$tool" >/dev/null || { echo "setup.sh: $tool is not installed" >&2; exit 1; }
done

mkdir -p "$WF_HOME" "$PGBIN"
if [ "$(id -u)" = 0 ] && ! id "$WF_USER" >/dev/null 2>&1; then
  useradd --system --user-group --no-create-home --home-dir "$WF_HOME/home" "$WF_USER"
fi
mkdir -p "$WF_HOME/home" "$WF_HOME/data" "$STATE"
[ "$(id -u)" != 0 ] || chown "$WF_USER:$WF_USER" "$WF_HOME/home" "$WF_HOME/data" "$STATE"
as_dev test -r "$REPO/backend/requirements.txt" ||
  { echo "setup.sh: $WF_USER can't read $REPO: clone it outside private folders such as /root" >&2; exit 1; }

# $1 stamp file, then the files that decide what the step installs
done_already() { sha256sum --check --status "$1" 2>/dev/null && [ "$(wc -l <"$1")" = $(($# - 1)) ]; }
stamp() { local out=$1; shift; sha256sum "$@" >"$out"; }

cd "$REPO"
if ! done_already "$WF_HOME/pg.sha256" scripts/cloud/pg17.lock scripts/cloud/setup.sh; then
  rm -rf "$WF_HOME/pg" "$WF_HOME/pg.sha256"
  curl -fsSL -o "$WF_HOME/micromamba" \
    "https://github.com/mamba-org/micromamba-releases/releases/download/$MICROMAMBA_VERSION/micromamba-linux-64"
  echo "$MICROMAMBA_SHA256  $WF_HOME/micromamba" | sha256sum --check --quiet
  chmod +x "$WF_HOME/micromamba"
  "$WF_HOME/micromamba" create --yes --quiet --root-prefix "$WF_HOME/mamba" --prefix "$WF_HOME/pg" \
    --file scripts/cloud/pg17.lock
  rm -rf "$WF_HOME/mamba"
  # the system's zones, as in the postgres image: conda's still has old aliases such as Asia/Saigon
  rm -rf "$WF_HOME/pg/share/zoneinfo"
  ln -s /usr/share/zoneinfo "$WF_HOME/pg/share/zoneinfo"
  for tool in initdb pg_ctl pg_isready pg_dump pg_restore psql; do ln -sf "$WF_HOME/pg/bin/$tool" "$PGBIN/$tool"; done
  stamp "$WF_HOME/pg.sha256" scripts/cloud/pg17.lock scripts/cloud/setup.sh
fi

pyfiles=(backend/requirements.txt backend/requirements-dev.txt scripts/cloud/setup.sh)
if ! done_already "$VENV/.stamp" "${pyfiles[@]}"; then
  rm -rf "$VENV"
  export UV_PYTHON_INSTALL_DIR="$WF_HOME/python"
  uv python install --quiet "$PYTHON_VERSION"
  uv venv --quiet --seed --python-preference only-managed --python "$PYTHON_VERSION" "$VENV"
  uv pip install --quiet --python "$VENV/bin/python" -r backend/requirements-dev.txt
  stamp "$VENV/.stamp" "${pyfiles[@]}"
fi

if ! done_already web/node_modules/.wf-stamp web/package.json web/package-lock.json; then
  (cd web && npm ci --no-audit --no-fund --loglevel=error)
  stamp web/node_modules/.wf-stamp web/package.json web/package-lock.json
fi

mapfile -t webfiles < <(git ls-files -co --exclude-standard web | while read -r f; do [ ! -f "$f" ] || echo "$f"; done)
if [ ! -f web/dist/index.html ] || ! done_already web/dist/.wf-stamp "${webfiles[@]}"; then
  (cd web && npm run build --silent)
  stamp web/dist/.wf-stamp "${webfiles[@]}"
fi

echo "setup.sh: ready. $("$VENV/bin/python" --version), $("$PGBIN/pg_dump" --version), node $(node --version)"
