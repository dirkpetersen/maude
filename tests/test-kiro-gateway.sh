#!/usr/bin/env bash
# tests/test-kiro-gateway.sh - light/lib/kiro-gateway.sh (installer). The launch code is tested by tests/launch_env_check.py.
# NO network, no kiro-cli, no login: the repo is a local one, uv and curl are fakes on PATH. Scratch dir = mktemp, removed by path.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$REPO_ROOT/light/lib/kiro-gateway.sh"
suite_header "kiro-gateway.sh: pinned install"

assert_exit_zero "bash -n kiro-gateway.sh" bash -n "$LIB"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/bin" "$d/src"

# local stand-in for the gateway repo
( cd "$d/src" && git init -q . && git config user.email t@t && git config user.name t \
  && echo "print('gw')" > main.py && git add main.py && git commit -q -m one )
good=$(git -C "$d/src" rev-parse HEAD)

cat > "$d/bin/uv" <<'EOS'
#!/usr/bin/env bash
echo "UV $* BIN=${UV_PYTHON_INSTALL_BIN:-}" >> "$FAKE_LOG"
case "$1 $2" in
  "python find") [[ "${FAKE_MODE:-}" == nopython ]] && exit 1; exit 0 ;;
  "python install") exit 0 ;;
esac
[[ "$1" == sync ]] && { [[ "${FAKE_MODE:-}" == syncfail ]] && exit 1; mkdir -p .venv/bin; exit 0; }
exit 0
EOS
cat > "$d/bin/curl" <<'EOS'
#!/usr/bin/env bash
out="" url=""
while [[ $# -gt 0 ]]; do case "$1" in -o) out="$2"; shift 2 ;; --max-time|--proto|--proto-redir) shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac; done
echo "CURL $url" >> "$FAKE_LOG"
[[ "${FAKE_MODE:-}" == badvocab ]] && { echo "tampered" > "$out"; exit 0; }
echo "vocab-bytes" > "$out"
EOS
chmod +x "$d/bin/uv" "$d/bin/curl"

run() {  # run <home> <mode> [commit]; RUN_OUT, RUN_RC
    : > "$d/log"
    RUN_OUT=$(HOME="$1" PATH="$d/bin:$PATH" FAKE_LOG="$d/log" FAKE_MODE="$2" MAUDE_KG_REPO="$d/src" MAUDE_PKG_TIMEOUT="${KT:-20}" \
        bash -c ". '$LIB'; KG_COMMIT='${3:-$good}'; KG_VOCAB_SHA256=\$(printf 'vocab-bytes\n' | sha256sum | cut -d' ' -f1); update_kiro_gateway" 2>&1)
    RUN_RC=$?
}
name=$(printf '%s' https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken | sha1sum | cut -d' ' -f1)
assert_eq "tiktoken cache file name is the SHA-1 of the URL" "9b5ad71b2ce5302211f9c61530b329a4922fc6a4" "$name"

h="$d/h1"; mkdir -p "$h"
run "$h" ok
kg="$h/.local/share/maude/kiro-gateway"
assert_eq "install: exit 0" "0" "$RUN_RC"
assert_contains "install: status line" "cli: installed" "$RUN_OUT"
assert_eq "install: pinned commit checked out" "$good" "$(git -C "$kg" rev-parse HEAD)"
assert_file_exists "install: vocabulary seeded under the tiktoken name" "$kg/tiktoken-cache/$name"
assert_file_exists "install: ok marker" "$kg/.maude-ok"
assert_eq "install: empty 0600 .env stops load_dotenv" "0 600" "$(stat -c '%s %a' "$kg/.env")"
assert_contains "install: uv sync frozen, no dev, no project build" "sync --frozen --no-dev --no-install-project --python 3.14" "$(cat "$d/log")"
assert_eq "install: python 3.14 found, not installed" "0" "$(grep -c 'python install' "$d/log")"
assert_eq "install: only the vocabulary was downloaded" "1" "$(grep -c '^CURL' "$d/log")"

run "$h" ok
assert_eq "second run: exit 0" "0" "$RUN_RC"
assert_eq "second run: vocabulary not downloaded again" "0" "$(grep -c '^CURL' "$d/log")"

# an update whose fetch hangs must time out, not hang (git shim in front of the real git)
real_git=$(command -v git)
printf '#!/usr/bin/env bash\n[[ "${FAKE_MODE:-}" == fetchhang && " $* " == *" fetch "* ]] && exec sleep 30\nexec %s "$@"\n' "$real_git" > "$d/bin/git"
chmod +x "$d/bin/git"
SECONDS=0
KT=2 run "$h" fetchhang
assert_eq "update: hanging fetch fails" "1" "$RUN_RC"
assert_contains "update: hanging fetch status" "cli: failed (update)" "$RUN_OUT"
assert_eq "update: hanging fetch returns within the limit" "yes" "$([[ $SECONDS -lt 10 ]] && echo yes || echo "no ($SECONDS s)")"

mkdir -p "$d/h2"
run "$d/h2" nopython
assert_contains "no python 3.14: uv installs it, without a bin shim" "UV python install 3.14 BIN=0" "$(cat "$d/log")"

h="$d/h3"; mkdir -p "$h"
run "$h" ok "0000000000000000000000000000000000000000"
assert_eq "wrong pin: exit 1" "1" "$RUN_RC"
assert_contains "wrong pin: status" "cli: failed" "$RUN_OUT"

h="$d/h4"; mkdir -p "$h"
run "$h" badvocab
assert_eq "bad vocabulary hash: exit 1" "1" "$RUN_RC"
assert_contains "bad vocabulary hash: status" "cli: failed (vocabulary file)" "$RUN_OUT"
assert_eq "bad vocabulary hash: no cache file left" "no" "$([[ -e "$h/.local/share/maude/kiro-gateway/tiktoken-cache/$name" ]] && echo yes || echo no)"
assert_eq "bad vocabulary hash: no ok marker" "no" "$([[ -e "$h/.local/share/maude/kiro-gateway/.maude-ok" ]] && echo yes || echo no)"

h="$d/h5"; mkdir -p "$h"
run "$h" syncfail
assert_eq "uv sync fails: exit 1" "1" "$RUN_RC"
assert_contains "uv sync fails: status" "cli: failed (uv sync)" "$RUN_OUT"

# the download check itself
echo "x" > "$d/f"
assert_exit_nonzero "_kg_download: wrong hash fails" env PATH="$d/bin:$PATH" FAKE_LOG="$d/log" bash -c ". '$LIB'; _kg_download https://x/y '$d/f' deadbeef"
assert_eq "_kg_download: bad file removed" "no" "$([[ -e "$d/f" ]] && echo yes || echo no)"
assert_eq "uv pin has two 64-hex checksums" "2" "$(grep -cE '^KG_UV_SHA256_[A-Z0-9_]+=[0-9a-f]{64}$' "$LIB")"
assert_eq "commit pin is 40 hex" "1" "$(grep -cE '^KG_COMMIT=[0-9a-f]{40}$' "$LIB")"
assert_eq "bootstrap fetches the lib" "1" "$(grep -c 'pplx.sh kiro-gateway.sh dev-setup.sh; do' "$REPO_ROOT/light/maude-bootstrap.sh")"

assert_eq "maude update refreshes an installed gateway (background job)" "1" "$(grep -c '( update_kiro_gateway ) > ' "$REPO_ROOT/light/maude")"
assert_eq "maude update: only when already installed" "1" "$(grep -c 'kiro-gateway/.maude-ok" \]\] && declare -F update_kiro_gateway' "$REPO_ROOT/light/maude")"
assert_exit_zero "bash -n maude" bash -n "$REPO_ROOT/light/maude"

# launch code (needs textual): fake gateway process, fake kiro-cli
PY="${MAUDE_TEST_PY:-python3}"
if "$PY" -c "import textual" 2>/dev/null; then
    mkdir -p "$d/home"
    out=$(HOME="$d/home" USERPROFILE="$d/home" "$PY" "$REPO_ROOT/tests/kiro_gateway_check.py" "$REPO_ROOT/light" 2>&1) && rc=0 || rc=$?
    while IFS= read -r line; do
        case "$line" in
            *"  PASS "*) PASS=$((PASS+1)); echo "$line" ;;
            *"  FAIL "*) FAIL=$((FAIL+1)); echo "$line" ;;
        esac
    done <<< "$out"
    if [[ $rc -ne 0 ]] && ! grep -q "  FAIL " <<< "$out"; then FAIL=$((FAIL+1)); echo "  FAIL launch check crashed"; echo "$out" | tail -15; fi
else
    skip "textual not installed (set MAUDE_TEST_PY to a python with textual)"
fi

suite_summary
