#!/bin/bash
# test.sh                     the whole backend suite, split over four clusters
# test.sh tests/test_x.py -q  any pytest arguments, on one cluster
set -euo pipefail
. "$(dirname "$0")/clean.sh"
. "$(dirname "$0")/env.sh"
cd "$REPO/backend"

pytest_on() {
  local port=$1; shift
  as_dev TEST_ADMIN_URL="postgresql+psycopg://postgres@127.0.0.1:$port/postgres" \
    "$VENV/bin/python" -m pytest -p no:cacheprovider "$@"
}

if [ $# -gt 0 ]; then
  "$REPO/scripts/cloud/pg.sh" start 5491
  pytest_on 5491 "$@"
  exit
fi

"$REPO/scripts/cloud/pg.sh" start $TEST_PORTS
rm -f "$STATE"/pytest-*
as_dev rm -rf "$RESULTS"
as_dev mkdir -p "$RESULTS"
# largest files first, each to the shard with the least so far
shards=("" "" "" ""); sizes=(0 0 0 0)
while read -r size file; do
  least=0
  for i in 1 2 3; do [ "${sizes[i]}" -ge "${sizes[least]}" ] || least=$i; done
  shards[least]+="$file "; sizes[least]=$((sizes[least] + size))
done < <(stat -c '%s %n' tests/test_*.py | sort -rn)

pids=(); i=0
for port in $TEST_PORTS; do
  # shellcheck disable=SC2086
  pytest_on "$port" -q --junitxml="$RESULTS/pytest-$port.xml" ${shards[i]} >"$STATE/pytest-$port.log" 2>&1 &
  pids+=($!); i=$((i + 1))
done
status=0
for pid in "${pids[@]}"; do wait "$pid" || status=1; done

grep -hE '^(FAILED|ERROR) ' "$STATE"/pytest-*.log || true
as_dev "$VENV/bin/python" -I - "$RESULTS"/pytest-*.xml <<'PY'
import sys, xml.etree.ElementTree as ET
total = dict.fromkeys(("tests", "failures", "errors", "skipped"), 0)
for path in sys.argv[1:]:
    for suite in ET.parse(path).getroot().iter("testsuite"):
        for key in total:
            total[key] += int(suite.get(key, 0))
passed = total["tests"] - total["failures"] - total["errors"] - total["skipped"]
print(f"{len(sys.argv) - 1} shards: {total['tests']} tests, {passed} passed, {total['failures']} failed, "
      f"{total['errors']} errors, {total['skipped']} skipped")
PY
echo "logs: $STATE/pytest-*.log"
exit $status
