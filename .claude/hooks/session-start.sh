#!/bin/bash
# Cloud sessions only: installs the development setup (scripts/cloud/setup.sh) and puts its tools on PATH.
set -euo pipefail
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0

cd "${CLAUDE_PROJECT_DIR:-$(dirname "$0")/../..}"
scripts/cloud/setup.sh

if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
  . scripts/cloud/env.sh
  {
    echo "export PATH=\"$VENV/bin:$PGBIN:\$PATH\""
    echo "export TEST_ADMIN_URL=postgresql+psycopg://postgres@127.0.0.1:5491/postgres"
  } >>"$CLAUDE_ENV_FILE"
fi
