#!/usr/bin/env bash
# tests/test-foundry-models.sh - Foundry model-version check against a local fake Foundry server.
# Needs textual (imports light/maude.py); skipped without it. Temp HOME only; cleanup removes only the mktemp dir.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Foundry model versions"
PY="${MAUDE_TEST_PY:-python3}"
if ! "$PY" -c "import textual" 2>/dev/null; then
  skip "textual not installed (set MAUDE_TEST_PY to a python with textual)"
  suite_summary
  exit 0
fi
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"
out=$(HOME="$d/home" USERPROFILE="$d/home" no_proxy=127.0.0.1 "$PY" "${SCRIPT_DIR}/foundry_models_check.py" "${SCRIPT_DIR}/../light" 2>&1) && rc=0 || rc=$?
while IFS= read -r line; do
  case "$line" in
    *"  PASS "*) PASS=$((PASS+1)); echo "$line" ;;
    *"  FAIL "*) FAIL=$((FAIL+1)); echo "$line" ;;
  esac
done <<< "$out"
if [[ $rc -ne 0 ]] && ! grep -q "  FAIL " <<< "$out"; then FAIL=$((FAIL+1)); echo "  FAIL script crashed"; echo "$out" | tail -15; fi
suite_summary
