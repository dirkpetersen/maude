#!/usr/bin/env bash
# tests/test-kiro-min.sh - Kiro CLI minimum version: parse/compare, prompt, installer calls, `maude update` path.
# No network. Fake kiro-cli and fake installer; fake HOME from mktemp, removed by path.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Kiro CLI minimum version"
MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
CLI="${SCRIPT_DIR}/../light/lib/cli-tools.sh"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home/.local/bin"
py() { HOME="$d/home" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$1"; }

fake() {  # fake <version output>
  printf '#!/bin/sh\necho "%s"\n' "$1" > "$d/home/.local/bin/kiro-cli"; chmod +x "$d/home/.local/bin/kiro-cli"
}
K="$d/home/.local/bin/kiro-cli"

assert_eq "min version agrees in maude.py and cli-tools.sh" \
  "$(grep -m1 '^KIRO_MIN_VERSION=' "$CLI" | cut -d'"' -f2)" "$(py 'KIRO_MIN_VERSION')"
for v in 3.8.2 3.12.0 3.13.0; do
  fake "kiro-cli $v"
  assert_eq "parse $v" "('$(echo $v | sed 's/\./, /g')')" "$(py "kiro_version('$K')" | sed "s/(\(.*\))/('\1')/")"
done
fake "garbage"; assert_eq "garbage -> None" "None" "$(py "kiro_version('$K')")"
assert_eq "missing binary -> None" "None" "$(py "kiro_version('$d/nope')")"

# prompt + installer: ask/upgrade are fakes; the upgrade rewrites the fake binary to 3.13.0
chk() {  # chk <version> <answer> -> prints calls
  fake "kiro-cli $1"
  py "
import subprocess
calls=[]
def up():
    calls.append('up'); open('$K','w').write('#!/bin/sh\necho kiro-cli 3.13.0\n')
asks=[]
kiro_min_check('$K', up, ask=lambda q: asks.append(q) or '$2', say=lambda m: calls.append('say:'+m))
str(len(asks))+' '+str(calls)
" | tail -1
}
assert_eq "3.13.0: no prompt" "0 []" "$(chk 3.13.0 y)"
assert_eq "3.12.0: no prompt" "0 []" "$(chk 3.12.0 y)"
assert_contains "3.8.2 yes: prompt, installer, no warning" "1 ['up']" "$(chk 3.8.2 y)"
assert_contains "3.8.2 no: prompt, no installer, one line" "say:Sign-in with a work email needs Kiro CLI 3.12.0" "$(chk 3.8.2 n)"
assert_eq "3.8.2 no: installer not called" "0" "$(chk 3.8.2 n | grep -c "'up'" || true)"
fake "kiro-cli 3.8.2"
assert_contains "prompt text" "Kiro CLI 3.8.2 is too old (Maude needs 3.12.0 or newer" \
  "$(py "kiro_min_check('$K', lambda: None, ask=lambda q: print(q) or 'n', say=lambda m: None)")"

# maude update path (update_kiro_if_old) with a fake installer curl and bash: fake HOME
cat > "$d/home/.local/bin/curl" <<'EOS'
#!/bin/sh
while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done
printf '#!/bin/sh\nprintf "#!/bin/sh\\necho kiro-cli 3.13.0\\n" > "$HOME/.local/bin/kiro-cli"; chmod +x "$HOME/.local/bin/kiro-cli"\n' > "$out"
EOS
chmod +x "$d/home/.local/bin/curl"
run_old() { HOME="$d/home" PATH="$d/home/.local/bin:$PATH" bash -c ". '$CLI'; update_kiro_if_old"; }
fake "kiro-cli 3.8.2"
assert_contains "old kiro-cli is updated" "updating" "$(run_old)"
assert_contains "now 3.13.0" "kiro-cli 3.13.0" "$("$K" --version 2>&1 || "$K")"
assert_eq "current kiro-cli: silent" "" "$(run_old)"
rm -f "$K"
assert_eq "missing kiro-cli: not installed" "no" "$(run_old >/dev/null; [[ -e "$K" ]] && echo yes || echo no)"
suite_summary
