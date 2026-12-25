#!/bin/bash
# The team's workspace around this checkout: links to the rules and agents in the private waterflow-docs, when it is
# cloned beside it, and the Node packages of the sibling repos.
set -euo pipefail
. "$(dirname "$0")/clean.sh"
. "$(dirname "$0")/env.sh"
ROOT=$(dirname "$REPO")

link() {
  if [ -L "$2" ] || [ ! -e "$2" ]; then
    mkdir -p "$(dirname "$2")" && ln -sfn "$1" "$2"
  else
    echo "workspace: $2 exists and is not a link, left alone"
  fi
}

link "$VENV" "$ROOT/.venv"
if [ -d "$WF_DOCS/workspace" ]; then
  link "$WF_DOCS/workspace/CLAUDE.md" "$ROOT/CLAUDE.md"
  link "$WF_DOCS/workspace/agents" "$ROOT/.claude/agents"
  echo "workspace: rules in $ROOT/CLAUDE.md (read them), agents in $ROOT/.claude/agents"
else
  echo "workspace: waterflow-docs is not beside this checkout: no workspace rules, agents or seeded test data"
fi

for repo in "$WF_DOCS" "$WF_LANDING"; do
  [ -f "$repo/package-lock.json" ] || continue
  if ! done_already "$repo/node_modules/.wf-stamp" "$repo/package.json" "$repo/package-lock.json"; then
    (cd "$repo" && npm ci --ignore-scripts --no-audit --no-fund --loglevel=error) ||
      { echo "workspace: npm ci failed in $repo, carrying on"; continue; }
    stamp "$repo/node_modules/.wf-stamp" "$repo/package.json" "$repo/package-lock.json"
  fi
  echo "workspace: packages installed in $repo"
done
