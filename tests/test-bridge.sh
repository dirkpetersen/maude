#!/usr/bin/env bash
# tests/test-bridge.sh - the browser bridge: light/bridge/xdg-open (run here with a fake HOME) and static checks of
# light/bridge/maude-bridge.ps1 (the Windows behaviour is checked on Windows with tests/bridge_check.ps1).
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
S="$R/light/bridge/xdg-open"; P="$R/light/bridge/maude-bridge.ps1"
suite_header "browser bridge"

d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
h="$d/home"; o="$h/Maude/.maude/open"; mkdir -p "$h/Maude"
run() { env HOME="$h" MAUDE_BINFMT="$d/nobinfmt" bash "$S" "$@"; }
count() { find "$o" -type f -name '*.json' 2>/dev/null | wc -l | tr -d ' '; }

assert_exit_zero "bash -n" bash -n "$S"
for bad in "" "file:///etc/passwd" "javascript:alert(1)" "-h" "https://a b" $'https://a\nb' "https://é.example" "https://x/$(printf 'a%.0s' {1..2048})"; do
    assert_exit_nonzero "refused: ${bad:0:30}" run "$bad"
done
assert_exit_nonzero "two arguments refused" run https://a.example https://b.example
assert_eq "no request for a refused link" "0" "$(count)"

u='https://claude.ai/a?x="q"&y=\z&s=$(id)'
out=$(run "$u" 2>&1); rc=$?
assert_eq "exit 0" "0" "$rc"
assert_eq "link printed" "Open this link in your Windows browser: $u" "$out"
assert_eq "one request file" "1" "$(count)"
assert_eq "no temp file left" "0" "$(find "$o" -type f ! -name '*.json' | wc -l | tr -d ' ')"
# The Windows helper accepts exactly this line: check the output against its own pattern.
got=$(python3 -I - "$P" "$o"/req-*.json <<'PY'
import json, re, sys
pat = re.search(r"\$script:RequestPattern = '(.*)'\n", open(sys.argv[1]).read()).group(1).replace(r"\z", r"\Z")
text = open(sys.argv[2]).read()
o = json.loads(text)
print(bool(re.match(pat, text)), sorted(o), o["url"])
PY
)
assert_eq "request matches the Windows pattern, quotes escaped" "True ['agent', 't', 'url', 'v'] $u" "$got"

# A link planted on the share is never followed.
h="$d/h2"; o="$h/Maude/.maude/open"; mkdir -p "$h/Maude/.maude" "$d/elsewhere"; ln -s "$d/elsewhere" "$o"
out=$(run https://a.example 2>&1); assert_eq "link folder: exit 0" "0" "$?"
assert_contains "link folder: link still printed" "https://a.example" "$out"
assert_eq "link folder: nothing written through it" "" "$(ls -A "$d/elsewhere")"
h="$d/h3"; mkdir -p "$h"
assert_exit_zero "no share: exit 0" run https://a.example
assert_exit_nonzero "no share: nothing created" test -e "$h/Maude"

# dev mode (interop on) with a system tool present is left to that tool: only the pass-through condition is checked here.
assert_contains "pass-through only with interop" 'WSLInterop' "$(cat "$S")"

# Installer: Maude's own files only.
h="$d/h4"; mkdir -p "$h/bin"; printf '#!/bin/sh\necho mine\n' > "$h/bin/wslview"
( HOME="$h"; MAUDE_RAW="file://$R/light"; . "$R/light/lib/dev-setup.sh"; dev_bridge_shim && dev_bridge_shim )
assert_executable "installed as xdg-open" "$h/bin/xdg-open"
assert_eq "user's own wslview untouched" "mine" "$(sh "$h/bin/wslview")"
assert_eq "no temp files left in ~/bin" "wslview xdg-open " "$(ls -A "$h/bin" | tr '\n' ' ')"

# The Kiro sign-in shim (maude.py kiro_login) uses the bridge and keeps its printed lines.
h="$d/h5"; o="$h/Maude/.maude/open"; mkdir -p "$h/Maude" "$h/bin" "$h/.local/bin" "$d/nobinfmt"
cp "$S" "$h/bin/wslview"; chmod +x "$h/bin/wslview"
printf '#!/bin/sh\nwslview https://app.kiro.dev/signin\n' > "$h/.local/bin/kiro-wsl"; chmod +x "$h/.local/bin/kiro-wsl"
# MAUDE_BINFMT must reach the shim: without it a machine with interop would pass through to a real wslview.
code='is_native = lambda: False
kiro_login("/x/kiro-cli", {"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "MAUDE_BINFMT": os.environ["MAUDE_BINFMT"]}, home=Path(os.environ["HOME"]),
           binfmt=Path(os.environ["HOME"]) / "nobinfmt", which=lambda n: None, drives=[], device_flow=False)'
out=$(env HOME="$h" MAUDE_BINFMT="$d/nobinfmt" python3 -I "$R/tests/maude-extract.py" "$R/light/maude.py" "$code" 2>&1)
assert_contains "kiro: link printed" "Open this link in your Windows browser: https://app.kiro.dev/signin" "$out"
assert_eq "kiro: printed once" "1" "$(grep -c 'Open this link' <<<"$out")"
assert_eq "kiro: request written" "1" "$(count)"

# Static checks of the Windows helper.
code=$(grep -v '^ *#' "$P")
assert_eq "no cmd.exe / Invoke-Expression / iex / Start-Process" "" "$(grep -iE 'cmd\.exe|cmd /c|Invoke-Expression|\biex\b|Start-Process' <<<"$code")"
assert_eq "the opened process gets no arguments" "" "$(grep -E '\.Arguments' <<<"$code")"
for need in 'FileName = \$Uri.AbsoluteUri' 'ReparsePoint' 'Length -gt 4096' 'TryCreate' 'UserInfo' 'Local\\MaudeBridge' '\[IO.File\]::Delete' 'PausedUntil' 'bridge-allowed.json'; do
    assert_eq "helper has: $need" "yes" "$(grep -q -- "$need" <<<"$code" && echo yes)"
done

suite_summary
