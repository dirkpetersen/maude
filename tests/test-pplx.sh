#!/usr/bin/env bash
# tests/test-pplx.sh - light/lib/pplx.sh: install and update of the pplx search CLI, plus its wiring.
# NO real network and no real installer: curl is a fake on PATH. Scratch HOME is a mktemp dir, removed by path.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$REPO_ROOT/light/lib/pplx.sh"
suite_header "pplx.sh: install and update"

assert_exit_zero "bash -n pplx.sh" bash -n "$LIB"
# shellcheck source=/dev/null
source "$LIB"
assert_exit_zero "function update_pplx defined" declare -F update_pplx

d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/bin" "$d/serve"

# stand-in for the official install.sh: installs a fake pplx that logs its arguments
cat > "$d/serve/install.sh" <<'EOS'
#!/bin/sh
echo "INSTALLER-RAN" >> "$FAKE_LOG"
echo "ENV path=${PPLX_INSTALL_PATH:-} base=${PPLX_INSTALL_BASE_URL:-}" >> "$FAKE_LOG"
[ "${FAKE_MODE:-}" = "installfail" ] && { echo "noise" >&2; echo "boom: no release for this CPU" >&2; exit 1; }
[ "${FAKE_MODE:-}" = "installhang" ] && sleep 30
mkdir -p "$HOME/.local/bin"
printf '#!/bin/sh\necho "PPLX $*" >> "$FAKE_LOG"\n[ "${FAKE_MODE:-}" = "updatefail" ] && { echo "update boom: no receipt" >&2; exit 1; }\n[ "${FAKE_MODE:-}" = "updatehang" ] && sleep 30\nexit 0\n' > "$HOME/.local/bin/pplx"
chmod +x "$HOME/.local/bin/pplx"
EOS
cat > "$d/bin/curl" <<'EOS'
#!/usr/bin/env bash
out="" url=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -o) out="$2"; shift 2 ;;
        --max-time|--proto|--proto-redir) echo "FLAG $1 $2" >> "$FAKE_LOG"; shift 2 ;;
        -*) shift ;;
        *) url="$1"; shift ;;
    esac
done
echo "$url" >> "$FAKE_LOG"
[[ "${FAKE_MODE:-}" == "offline" ]] && exit 6
[[ "$url" == https://github.com/perplexityai/perplexity-cli/releases/latest/download/install.sh ]] || exit 22
cp "$FAKE_SERVE/install.sh" "$out"
EOS
chmod +x "$d/bin/curl"

run() {  # run <home-dir> <mode>; output in $RUN_OUT, status in $RUN_RC
    : > "$d/log"
    RUN_OUT=$(HOME="$1" PATH="$d/bin:$PATH" FAKE_LOG="$d/log" FAKE_SERVE="$d/serve" FAKE_MODE="$2" MAUDE_PKG_TIMEOUT=2 \
        bash -c ". '$LIB'; update_pplx" 2>&1)
    RUN_RC=$?
}

h="$d/h1"; mkdir -p "$h"
PPLX_INSTALL_PATH=/tmp/elsewhere PPLX_INSTALL_BASE_URL=https://evil.example run "$h" ok
assert_eq "install: exit 0" "0" "$RUN_RC"
assert_contains "install: status line" "cli: installed" "$RUN_OUT"
assert_executable "install: binary in ~/.local/bin" "$h/.local/bin/pplx"
assert_contains "install: official URL" "https://github.com/perplexityai/perplexity-cli/releases/latest/download/install.sh" "$(cat "$d/log")"
assert_contains "install: path pinned" "path=$h/.local/bin/pplx" "$(cat "$d/log")"
assert_contains "install: base URL pinned" "base=https://github.com/perplexityai/perplexity-cli" "$(cat "$d/log")"
assert_contains "install: https only" "FLAG --proto =https" "$(cat "$d/log")"

run "$h" ok
assert_eq "update: exit 0" "0" "$RUN_RC"
assert_contains "update: status line" "cli: installed (updated)" "$RUN_OUT"
assert_contains "update: runs pplx update" "PPLX update" "$(cat "$d/log")"
assert_eq "update: installer not run again" "0" "$(grep -c INSTALLER-RAN "$d/log")"

run "$h" updatefail
assert_eq "update failure: exit 1" "1" "$RUN_RC"
assert_contains "update failure: status" "cli: update failed" "$RUN_OUT"
assert_contains "update failure: shows the error" "update boom: no receipt" "$RUN_OUT"

SECONDS=0
run "$h" updatehang
assert_eq "update timeout: exit 1" "1" "$RUN_RC"
assert_contains "update timeout: message" "update timed out after 2 s" "$RUN_OUT"
assert_eq "update timeout: returns within the limit" "yes" "$([[ $SECONDS -lt 20 ]] && echo yes || echo no)"

h="$d/h2"; mkdir -p "$h"
run "$h" offline
assert_eq "offline: exit 1" "1" "$RUN_RC"
assert_contains "offline: status" "cli: failed" "$RUN_OUT"

run "$h" installfail
assert_eq "installer fails: exit 1" "1" "$RUN_RC"
assert_contains "installer fails: status" "cli: failed" "$RUN_OUT"
assert_contains "installer fails: shows last error line" "boom: no release for this CPU" "$RUN_OUT"
assert_eq "installer fails: only the last line" "0" "$(printf %s "$RUN_OUT" | grep -c noise)"

run "$h" installhang
assert_eq "installer hangs: exit 1" "1" "$RUN_RC"
assert_contains "installer hangs: message" "install timed out after 2 s" "$RUN_OUT"

# wiring
assert_eq "bootstrap fetches pplx.sh" "1" "$(grep -c 'cli-tools.sh pplx.sh kiro-gateway.sh dev-setup.sh; do' "$REPO_ROOT/light/maude-bootstrap.sh")"
assert_eq "bootstrap installs pplx" "1" "$(grep -c '^if update_pplx' "$REPO_ROOT/light/maude-bootstrap.sh")"
assert_eq "maude fetches pplx.sh" "1" "$(grep -c 'cli-tools.sh pplx.sh kiro-gateway.sh dev-setup.sh"' "$REPO_ROOT/light/maude")"
assert_eq "maude sources pplx.sh" "1" "$(grep -c 'pplx.sh" 2>/dev/null' "$REPO_ROOT/light/maude")"
assert_eq "maude job closes fd 8" "1" "$(grep -c '( update_pplx ) .* 8>&- &' "$REPO_ROOT/light/maude")"
assert_exit_zero "bash -n maude" bash -n "$REPO_ROOT/light/maude"
assert_exit_zero "bash -n maude-bootstrap.sh" bash -n "$REPO_ROOT/light/maude-bootstrap.sh"

suite_summary
