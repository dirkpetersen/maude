#!/usr/bin/env bash
# tests/test-launch-env.sh - launch environment per agent/provider/tag and the Foundry upgrade proof
# (existing Foundry user: migration tags the projects Work + foundry, same argv and env as before, no question).
# Needs textual (imports light/maude.py); skipped without it. Temp HOME only; cleanup removes only the mktemp dir.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "launch env and Home/Work upgrade"
PY="${MAUDE_TEST_PY:-python3}"
if ! "$PY" -c "import textual" 2>/dev/null; then
  skip "textual not installed (set MAUDE_TEST_PY to a python with textual)"
  suite_summary
  exit 0
fi
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"
out=$(HOME="$d/home" USERPROFILE="$d/home" "$PY" "${SCRIPT_DIR}/launch_env_check.py" "${SCRIPT_DIR}/../light" 2>&1) && rc=0 || rc=$?
while IFS= read -r line; do
  case "$line" in
    *"  PASS "*) PASS=$((PASS+1)); echo "$line" ;;
    *"  FAIL "*) FAIL=$((FAIL+1)); echo "$line" ;;
  esac
done <<< "$out"
if [[ $rc -ne 0 ]] && ! grep -q "  FAIL " <<< "$out"; then FAIL=$((FAIL+1)); echo "  FAIL script crashed"; echo "$out" | tail -15; fi
suite_summary
