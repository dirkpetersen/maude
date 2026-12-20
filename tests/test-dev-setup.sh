#!/usr/bin/env bash
# tests/test-dev-setup.sh - light/lib/dev-setup.sh (shell settings, AWS CLI, Node.js, ~/bin/claude) and light/claude.sh.
# NO real network, no real installer: curl is a fake on a private PATH. Scratch HOME is a mktemp dir, removed by path.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB="$R/light/lib/dev-setup.sh"; SHIM="$R/light/claude.sh"
suite_header "dev-setup.sh and claude.sh (no dok)"

assert_exit_zero "bash -n dev-setup.sh" bash -n "$LIB"
assert_exit_zero "bash -n claude.sh" bash -n "$SHIM"
if grep -rIn "dirkpetersen/dok" "$R/light" >/dev/null 2>&1; then FAIL=$((FAIL+1)); echo "FAIL: dok URL left in light/"; grep -rIn "dirkpetersen/dok" "$R/light" | head -3
else PASS=$((PASS+1)); echo "PASS: no dok URL in light/"; fi

d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
fb="$d/bin"; serve="$d/serve"; mkdir -p "$fb" "$serve"
# private PATH: only the tools the code needs, so a real aws/node/npm on this machine is never seen
for t in bash sh env grep sed awk tar xz sha256sum cut mktemp rm mv mkdir cmp head dirname basename readlink cat touch chmod cp ln unzip python3 uname id date timeout sleep tr sort ls git vim stat true cksum; do
    p=$(command -v "$t") && ln -sf "$p" "$fb/$t"
done
REALCURL=$(command -v curl)
cat > "$fb/curl" <<EOS
#!/usr/bin/env bash
out="" url=""
while [[ \$# -gt 0 ]]; do case "\$1" in -o) out="\$2"; shift 2 ;; --max-time) shift 2 ;; -*) shift ;; *) url="\$1"; shift ;; esac; done
case "\$url" in file://*) exec "$REALCURL" -fsSL "\$url" -o "\$out" ;; esac
echo "\$url" >> "$d/curl.log"
[[ "\${FAKE_FAIL:-}" == all ]] && exit 22
f="$serve/\$(basename "\$url")"; [[ -f "\$f" ]] || exit 22
cp "\$f" "\$out"
EOS
chmod +x "$fb/curl"

# fake AWS CLI zip: aws/install creates <-b dir>/aws
mkdir -p "$d/zipsrc/aws"
cat > "$d/zipsrc/aws/install" <<'EOS'
#!/bin/bash
while [[ $# -gt 0 ]]; do case "$1" in -b) b="$2"; shift 2 ;; *) shift ;; esac; done
printf '#!/bin/sh\necho aws-cli/2.0 fake\n' > "$b/aws"; chmod +x "$b/aws"
EOS
chmod +x "$d/zipsrc/aws/install"
( cd "$d/zipsrc" && python3 -I -c 'import zipfile,os; z=zipfile.ZipFile("'"$serve"'/awscliv2.zip","w"); z.write("aws/install")' )
for a in x86_64 aarch64; do cp "$serve/awscliv2.zip" "$serve/awscli-exe-linux-$a.zip"; done
# fake node tarball
V=v24.24.0; case "$(uname -m)" in aarch64|arm64) NA=arm64 ;; *) NA=x64 ;; esac
mkdir -p "$d/nsrc/node/bin"; printf '#!/bin/sh\necho v24\n' > "$d/nsrc/node/bin/node"; printf '#!/bin/sh\necho 10\n' > "$d/nsrc/node/bin/npm"; chmod +x "$d/nsrc/node/bin/"*
( cd "$d/nsrc" && tar -cJf "$serve/node-$V-linux-$NA.tar.xz" node )
( cd "$serve" && echo "$(sha256sum node-$V-linux-$NA.tar.xz | cut -d' ' -f1)  node-$V-linux-$NA.tar.xz" > SHASUMS256.txt )

# run a snippet with a fresh fake HOME ($1) and the private PATH
run() { local h="$1"; shift; env -i HOME="$h" PATH="$fb" MAUDE_RAW="file://$R/light" MAUDE_NODE_BASE="http://fake/dist" ${FAKE_FAIL:+FAKE_FAIL=$FAKE_FAIL} bash -c ". '$LIB'; $*"; }
newhome() { local h; h=$(mktemp -d -p "$d"); echo "$h"; }

# ── shell settings ──
h=$(newhome); run "$h" dev_setup_shell >/dev/null 2>&1; run "$h" dev_setup_shell >/dev/null 2>&1
assert_eq "shell: convenience block once" "1" "$(grep -Fc '# Convenience environment settings (shell-setup.sh)' "$h/.bashrc")"
assert_eq "shell: XDG block once" "1" "$(grep -Fc '# Container support (shell-setup.sh)' "$h/.bashrc")"
assert_contains "shell: history size" "HISTSIZE=10000" "$(cat "$h/.bashrc")"
assert_eq "shell: git default branch main" "main" "$(HOME="$h" git config --global init.defaultBranch)"
assert_file_exists "shell: vim desert" "$h/.vimrc"
assert_executable "shell: edr command" "$h/bin/edr"
h=$(newhome); printf '# Convenience environment settings (shell-setup.sh)\n# Container support (shell-setup.sh)\n' > "$h/.bashrc"
run "$h" dev_setup_shell >/dev/null 2>&1
assert_eq "shell: markers from dok setup, nothing added twice" "2" "$(wc -l < "$h/.bashrc")"

# ── AWS CLI ──
h=$(newhome); : > "$d/curl.log"
run "$h" dev_setup_aws >/dev/null 2>&1
assert_executable "aws: installed in ~/.local/bin" "$h/.local/bin/aws"
assert_contains "aws: official host" "https://awscli.amazonaws.com/awscli-exe-linux-" "$(cat "$d/curl.log")"
: > "$d/curl.log"; run "$h" dev_setup_aws >/dev/null 2>&1
assert_eq "aws: present, no download" "0" "$(wc -c < "$d/curl.log")"
h=$(newhome); FAKE_FAIL=all run "$h" dev_setup_aws >/dev/null 2>&1; rc=$?
assert_eq "aws: download failure returns non-zero" "1" "$rc"

# ── Node.js ──
h=$(newhome); : > "$d/curl.log"
run "$h" dev_setup_node >/dev/null 2>&1
assert_executable "node: npm in NVM layout" "$h/.nvm/versions/node/$V/bin/npm"
assert_eq "node: alias default" "$V" "$(cat "$h/.nvm/alias/default")"
: > "$d/curl.log"; run "$h" dev_setup_node >/dev/null 2>&1
assert_eq "node: present, no download" "0" "$(wc -c < "$d/curl.log")"
h=$(newhome); echo "0000  node-$V-linux-$NA.tar.xz" > /dev/null
cp "$serve/SHASUMS256.txt" "$d/sums.bak"; sed -i 's/^./Z/' "$serve/SHASUMS256.txt"
run "$h" dev_setup_node >/dev/null 2>&1; rc=$?
assert_eq "node: bad checksum fails" "1" "$rc"
assert_eq "node: bad checksum installs nothing" "no" "$([[ -e "$h/.nvm/versions/node/$V" ]] && echo yes || echo no)"
cp "$d/sums.bak" "$serve/SHASUMS256.txt"
# one failing step does not stop dev_setup_all
h=$(newhome); FAKE_FAIL=all run "$h" dev_setup_all >/dev/null 2>&1; rc=$?
assert_eq "dev_setup_all continues after failures" "0" "$rc"
assert_file_exists "dev_setup_all: shell step still ran" "$h/.bashrc"

h=$(newhome); run "$h" dev_setup_node >/dev/null 2>&1; run "$h" dev_setup_node >/dev/null 2>&1
assert_eq "node: PATH marker once in .bashrc" "1" "$(grep -Fc '# Node.js bin (maude dev-setup)' "$h/.bashrc")"
assert_contains "node: bin appended, not in front" 'PATH="$PATH:$HOME/.nvm' "$(cat "$h/.bashrc")"

# ── ~/bin/claude install ──
h=$(newhome); mkdir -p "$h/bin"
run "$h" dev_claude_shim >/dev/null 2>&1
assert_contains "shim: installed" "maude-claude-shim" "$(head -2 "$h/bin/claude")"
assert_executable "shim: executable" "$h/bin/claude"
i1=$(stat -c %i "$h/bin/claude"); run "$h" dev_claude_shim >/dev/null 2>&1
assert_eq "shim: second run changes nothing" "$i1" "$(stat -c %i "$h/bin/claude")"
h=$(newhome); mkdir -p "$h/bin"; printf '#!/bin/bash\n# my own\n' > "$h/bin/claude"; s0=$(sha256sum "$h/bin/claude")
run "$h" dev_claude_shim >/dev/null 2>&1
assert_eq "own ~/bin/claude untouched" "$s0" "$(sha256sum "$h/bin/claude")"
for kind in link file; do
    h=$(newhome); mkdir -p "$h/bin"
    printf '#!/bin/bash\n# claude-wrapper.sh\n\nSCRIPT_NAME="claude-wrapper.sh"\necho dok\n' > "$h/bin/claude-wrapper.sh"
    if [[ $kind == link ]]; then ln -s claude-wrapper.sh "$h/bin/claude"; else cp "$h/bin/claude-wrapper.sh" "$h/bin/claude"; fi
    run "$h" dev_claude_shim >/dev/null 2>&1
    assert_contains "dok wrapper ($kind) replaced" "maude-claude-shim" "$(head -2 "$h/bin/claude")"
    assert_eq "dok wrapper ($kind) is a plain file now" "no" "$([[ -L "$h/bin/claude" ]] && echo yes || echo no)"
    assert_contains "dok wrapper ($kind) kept as .dok-old" "echo dok" "$(cat "$h/bin/claude-wrapper.sh.dok-old")"
    i1=$(stat -c %i "$h/bin/claude"); run "$h" dev_claude_shim >/dev/null 2>&1
    assert_eq "dok wrapper ($kind): second run changes nothing" "$i1" "$(stat -c %i "$h/bin/claude")"
done
h=$(newhome); mkdir -p "$h/bin"; echo SENTINEL > "$h/bin/claude-wrapper.sh.dok-old"
printf 'SCRIPT_NAME="claude-wrapper.sh"\necho other\n' > "$h/bin/claude"
run "$h" dev_claude_shim >/dev/null 2>&1
assert_eq ".dok-old kept once (not overwritten)" "SENTINEL" "$(cat "$h/bin/claude-wrapper.sh.dok-old")"

# ── claude.sh behaviour ──
h=$(newhome); mkdir -p "$h/bin" "$h/.local/bin"
cat > "$h/.local/bin/claude" <<'EOS'
#!/bin/bash
{ printf 'ARG[%s]\n' "$@"; echo "KEY=${ANTHROPIC_API_KEY:-none}"; echo "URL=${ANTHROPIC_BASE_URL:-none}"; echo "CLOUD=${CLAUDE_CODE_USE_BEDROCK:-none}${CLAUDE_CODE_USE_FOUNDRY:-}${CLAUDE_CODE_USE_VERTEX:-}"; echo "TOK=${ANTHROPIC_AUTH_TOKEN:-none}"; [[ -t 0 ]] || echo "STDIN=$(cat)"; } > "$OUTF"
EOS
chmod +x "$h/.local/bin/claude"; cp "$SHIM" "$h/bin/claude"; chmod +x "$h/bin/claude"
cat > "$h/.local/bin/maude.py" <<'EOS'
import os,sys
if os.environ.get("PYFAIL"): sys.exit(1)
print("export ANTHROPIC_API_KEY='sk-secret'\nexport ANTHROPIC_BASE_URL='https://x.example'")
if os.environ.get("PYBYPASS"): print("export IS_SANDBOX=1")
EOS
sh_run() { OUTF="$d/out.txt" env -i HOME="$h" PATH="$fb" OUTF="$d/out.txt" ${XENV:-} "$h/bin/claude" "$@"; }
o=$(sh_run -p "a b" 'c"d' </dev/null 2>&1); out=$(cat "$d/out.txt")
assert_eq "shim prints nothing itself" "" "$o"
assert_contains "args: space kept" "ARG[a b]" "$out"
assert_contains "args: quote kept" 'ARG[c"d]' "$out"
assert_contains "env: key given for a normal start" "KEY=sk-secret" "$out"
assert_eq "no permission option added with -p" "0" "$(grep -c 'permission-mode' <<<"$out")"
sh_run </dev/null; out=$(cat "$d/out.txt")
assert_contains "interactive: permission mode auto" "ARG[auto]" "$out"
XENV=PYBYPASS=1 sh_run </dev/null; out=$(cat "$d/out.txt")
assert_contains "bypass only when Maude env says so" "ARG[bypassPermissions]" "$out"
XENV= sh_run --permission-mode plan </dev/null; out=$(cat "$d/out.txt")
assert_eq "own permission option wins" "1" "$(grep -c 'ARG\[plan\]' <<<"$out")"; assert_eq "no second mode" "1" "$(grep -c 'permission-mode' <<<"$out")"
for args in "auth login" "/login" "mcp list" "update" "--version"; do
    sh_run $args </dev/null; out=$(cat "$d/out.txt")
    assert_contains "plain env for: $args (no key)" "KEY=none" "$out"
    assert_contains "plain env for: $args (no url)" "URL=none" "$out"
    assert_eq "no mode for: $args" "0" "$(grep -c 'permission-mode' <<<"$out")"
done
echo "piped" | sh_run -p x; assert_contains "stdin reaches claude" "STDIN=piped" "$(cat "$d/out.txt")"
XENV=PYFAIL=1 sh_run -p x </dev/null; rc=$?; out=$(cat "$d/out.txt")
assert_eq "maude.py fails: claude still starts" "0" "$rc"; assert_contains "maude.py fails: plain env" "KEY=none" "$out"
mv "$h/.local/bin/maude.py" "$h/maude.py.off"; XENV= sh_run -p x </dev/null; assert_contains "maude.py missing: plain env" "KEY=none" "$(cat "$d/out.txt")"
mv "$h/maude.py.off" "$h/.local/bin/maude.py"
o=$(sh_run --aws </dev/null 2>&1); rc=$?
assert_eq "--aws exits 2" "2" "$rc"; assert_contains "--aws points to Settings" "Settings" "$o"
o=$(sh_run default x </dev/null 2>&1); assert_contains "claude default points to Settings" "Settings" "$o"
# claude opus (old wrapper / maude.exe style)
XENV= sh_run opus --effort high --continue </dev/null; out=$(cat "$d/out.txt")
assert_eq "claude opus: --model opus first" "ARG[--model]
ARG[opus]
ARG[--permission-mode]
ARG[auto]
ARG[--effort]
ARG[high]
ARG[--continue]" "$(grep '^ARG' <<<"$out")"
sh_run sonnet -p hi </dev/null; out=$(cat "$d/out.txt")
assert_contains "claude sonnet -p: model flag" "ARG[sonnet]" "$out"; assert_eq "claude sonnet -p: no permission mode" "0" "$(grep -c 'permission-mode' <<<"$out")"
# login family: shell credentials never reach claude
for args in "auth login" "/login" "login" "logout" "/logout" "auth status" "setup-token"; do
    XENV="ANTHROPIC_API_KEY=shellkey ANTHROPIC_AUTH_TOKEN=tok ANTHROPIC_BASE_URL=https://u CLAUDE_CODE_USE_BEDROCK=1 CLAUDE_CODE_USE_FOUNDRY=1 CLAUDE_CODE_USE_VERTEX=1" sh_run $args </dev/null; out=$(cat "$d/out.txt")
    assert_eq "no key/url/token/cloud for: $args" "KEY=none URL=none CLOUD=none TOK=none" "$(grep -E '^(KEY|URL|CLOUD|TOK)=' <<<"$out" | tr '\n' ' ' | sed 's/ $//')"
done
# maude.py fails: one stderr line, no key
o=$(XENV=PYFAIL=1 sh_run -p x </dev/null 2>&1)
assert_contains "maude.py fails: one line on stderr" "claude: Maude could not read its settings" "$o"
assert_eq "maude.py fails: no key printed" "0" "$(grep -c 'sk-secret' <<<"$o")"

cp "$SHIM" "$h/.local/bin/claude.real"; ln -sf "$h/bin/claude" "$h/.local/bin/claude"
o=$(sh_run -p x </dev/null 2>&1); rc=$?
assert_eq "no recursion when claude points to the shim" "127" "$rc"

# ── dangling and absolute links ──
h=$(newhome); mkdir -p "$h/bin"; ln -s claude-wrapper.sh "$h/bin/claude"
run "$h" dev_claude_shim >/dev/null 2>&1
assert_contains "dangling link to claude-wrapper.sh replaced" "maude-claude-shim" "$(head -2 "$h/bin/claude")"
assert_eq "dangling link replaced by a plain file" "no" "$([[ -L "$h/bin/claude" ]] && echo yes || echo no)"
h=$(newhome); mkdir -p "$h/bin"; ln -s /nonexistent/mine "$h/bin/claude"
run "$h" dev_claude_shim >/dev/null 2>&1
assert_eq "dangling link to something else stays" "/nonexistent/mine" "$(readlink "$h/bin/claude")"
h=$(newhome); mkdir -p "$h/bin"
printf '#!/bin/bash\n# claude-wrapper.sh\nSCRIPT_NAME="claude-wrapper.sh"\necho dok\n' > "$h/bin/claude-wrapper.sh"; ln -s "$h/bin/claude-wrapper.sh" "$h/bin/claude"
run "$h" dev_claude_shim >/dev/null 2>&1
assert_contains "absolute link to the wrapper replaced" "maude-claude-shim" "$(head -2 "$h/bin/claude")"
assert_contains "absolute link: wrapper kept as .dok-old" "echo dok" "$(cat "$h/bin/claude-wrapper.sh.dok-old")"
assert_eq "absolute link: old wrapper file removed" "no" "$([[ -e "$h/bin/claude-wrapper.sh" ]] && echo yes || echo no)"
assert_executable "~/bin/claude exists after replacement" "$h/bin/claude"

suite_summary
