#!/usr/bin/env bash
# test-no-update.sh - MAUDE_NO_UPDATE / ~/.maude/no-update (old: ~/.maude-no-update) switch, and the parallel libs job of 'maude update'.
# curl, claude and urlopen are faked; the real HOME is never touched.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
suite_header "update switch and parallel libs"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
CYAN=''; NC=''; YELLOW=''

# ── Bash side ─────────────────────────────────────────────────────
eval "$(sed -n '/^maude_no_update() {/,/^}/p;/^maude_maybe_update() {/,/^}/p;/^claude_maybe_update() {/,/^}/p' "$R/light/maude")"
update_all() { echo "UPDATE-RAN"; }
pause_if_update_failed() { :; }
mkdir -p "$d/bin" "$d/h/.claude" "$d/h/.local/share/maude"
printf '#!/bin/sh\necho x >> "%s/claude.calls"\n' "$d" > "$d/bin/claude"; chmod +x "$d/bin/claude"
mkdir -p "$d/h/.local/bin"; cp "$d/bin/claude" "$d/h/.local/bin/claude"

# run NAME ENVVALUE(or -) FILE(0/1)  -> prints what maude_maybe_update printed
sw() { # $1 = env value or "-" for unset, $2 = 1 to create the flag file
    rm -f "$d/h/.maude-no-update" "$d/h/.maude/no-update" "$d/claude.calls"; rm -f "$d/h/.local/share/maude/.last-maude-update" "$d/h/.claude/.last-update-check"
    [[ "$2" == 1 ]] && : > "$d/h/.maude-no-update"
    ( HOME="$d/h"; unset MAUDE_NO_UPDATE; [[ "$1" != - ]] && export MAUDE_NO_UPDATE="$1"
      maude_maybe_update; claude_maybe_update; echo "rc=$?" ) 2>&1
}
out=$(sw - 0)
assert_contains "no switch: weekly maude update runs" "UPDATE-RAN" "$out"
assert_file_exists "no switch: stamp written" "$d/h/.local/share/maude/.last-maude-update"
assert_file_exists "no switch: claude updated" "$d/claude.calls"
for c in "1 0" "yes 0" "- 1"; do
    out=$(sw $c)
    assert_eq "switch on ($c): nothing printed" "rc=0" "$out"
    [[ ! -e "$d/h/.local/share/maude/.last-maude-update" && ! -e "$d/h/.claude/.last-update-check" && ! -e "$d/claude.calls" ]] && r=none || r=written
    assert_eq "switch on ($c): no stamp, no claude update" "none" "$r"
done
out=$(sw 0 1)
assert_contains "MAUDE_NO_UPDATE=0 overrides the file" "UPDATE-RAN" "$out"
out=$(sw "" 1)
assert_eq "empty variable falls back to the file" "rc=0" "$out"
mkdir -p "$d/h/.maude"
for c in new both; do
    : > "$d/h/.maude/no-update"; rm -f "$d/h/.maude-no-update"; [[ $c == both ]] && : > "$d/h/.maude-no-update"
    assert_eq "flag file ($c place): switch on" "0" "$( (HOME="$d/h"; unset MAUDE_NO_UPDATE; maude_no_update); echo $?)"
done
rm -f "$d/h/.maude/no-update" "$d/h/.maude-no-update"
assert_contains "help lists the switch" "Automatic updates are off" \
  "$( (HOME="$d/h"; MAUDE_NO_UPDATE=1; YELLOW=''; CYAN=''; BOLD=''; NC=''; eval "$(sed -n '/^show_help() {/,/^}/p' "$R/light/maude")"; show_help) 2>&1 )"

# refresh-md.sh: no download when switch on and cache exists; missing copy still fetched
printf '#!/bin/sh\necho "$@" >> "%s/curl.calls"\nout=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\nprintf "# Maude Sandbox\\n%%0300d\\n" 0 > "$out"\n' "$d" > "$d/bin/curl"; chmod +x "$d/bin/curl"
md() { rm -f "$d/curl.calls" "$d/h/.maude-no-update"; ( HOME="$d/h"; PATH="$d/bin:$PATH"; unset MAUDE_NO_UPDATE; [[ "$1" != - ]] && export MAUDE_NO_UPDATE="$1"
      source "$R/light/lib/refresh-md.sh"; eval "$(sed -n '/^maude_no_update() {/,/^}/p' "$R/light/maude")"; refresh_claude_md ); }
rm -f "$d/h/.local/share/maude/MAUDE.md" "$d/h/.claude/MAUDE.md" "$d/h/.local/share/maude/.last-md-refresh"
md 1
assert_file_exists "first use still downloads MAUDE.md with the switch on" "$d/h/.claude/MAUDE.md"
echo cached > "$d/h/.local/share/maude/MAUDE.md"; rm -f "$d/curl.calls" "$d/h/.local/share/maude/.last-md-refresh" "$d/h/.claude/CLAUDE.md"
md 1; : > "$d/h/.claude/CLAUDE.md"
[[ -e "$d/h/.local/share/maude/.last-md-refresh" ]] && r=stamp || r=nostamp
assert_eq "switch on: no MAUDE.md stamp" "nostamp" "$r"
assert_eq "switch on: cached copy put in place" "cached" "$(cat "$d/h/.claude/MAUDE.md")"
[[ -e "$d/curl.calls" ]] && grep -q 'MAUDE.md' "$d/curl.calls" && r=fetched || r=skipped
assert_eq "switch on: MAUDE.md not downloaded" "skipped" "$r"
md -
assert_eq "no switch: MAUDE.md refreshed" "# Maude Sandbox" "$(head -1 "$d/h/.claude/MAUDE.md")"

# ── Parallel libs job ─────────────────────────────────────────────
libs_job() { # $1 = name that fails
    ( HOME="$d/h"; PATH="$d/bin:$PATH"; GH_RAW=https://x/light; ts=1; MAUDE_LIB_DIR="$d/lib"; JOUT=(); declare -A JOUT JPID
      _alloc_job() { :; }; JOUT[libs]="$d/libs.out"; FAILING="$1"; export FAILING
      eval "$(sed -n '/^    _alloc_job libs$/,/^    JPID\[libs\]=\$!/p' "$R/light/maude")"
      wait "${JPID[libs]}"; echo "rc=$?" >> "$d/libs.out" )
}
cat > "$d/bin/curl" <<'FAKE'
#!/bin/sh
out=""; url=""
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; url=$1; shift; done
case "$url" in *"$FAILING"*) [ -z "${PARTIAL:-}" ] || printf 'half() {\n:\n}\n' > "$out"; exit 28;; esac
sleep 0.3; n=${url##*/}; n=${n%%\?*}; n=${n%.part}; n=$(echo "$n" | tr '.-' '__')
printf '%s() {\n:\n}\n' "$n" > "$out"
FAKE
chmod +x "$d/bin/curl"
mkdir -p "$d/lib"; echo 'old_codex() { :; }' > "$d/lib/codex.sh"
s=$SECONDS; libs_job none; el=$((SECONDS - s))
n=$(ls "$d/lib" | grep -c 'sh$')
assert_eq "all 12 libs installed" "12" "$n"
assert_contains "success exit code" "rc=0" "$(cat "$d/libs.out")"
[[ $el -le 2 ]] && r=parallel || r="serial($el s)"
assert_eq "libs fetched in parallel" "parallel" "$r"
echo 'old_codex() { :; }' > "$d/lib/codex.sh"
libs_job grok.sh
assert_contains "failed lib reported" "could not fetch grok.sh (kept cached copy)" "$(cat "$d/libs.out")"
assert_contains "failure gives nonzero exit" "rc=1" "$(cat "$d/libs.out")"
assert_eq "other libs still installed" "codex_sh() {" "$(head -1 "$d/lib/codex.sh")"
ls "$d/lib" | grep -q '^\.' && r=partial || r=clean
assert_eq "no temp or partial file left" "clean" "$r"
echo 'keep() { :; }' > "$d/lib/grok.sh"; libs_job grok.sh
assert_eq "failing lib keeps cached copy" "keep() { :; }" "$(head -1 "$d/lib/grok.sh")"

export PARTIAL=1; libs_job grok.sh; unset PARTIAL
assert_eq "a download that breaks off is never installed" "keep() { :; }" "$(head -1 "$d/lib/grok.sh")"
assert_contains "a download that breaks off gives nonzero exit" "rc=1" "$(cat "$d/libs.out")"

# a new sandbox: the bootstrap writes the weekly stamp, so the first start runs no update; an old stamp stays
stamp="$d/h/.local/share/maude/.last-maude-update"
boot() { ( HOME="$d/h"; eval "$(sed -n '/^_upd_stamp=/,/^unset _upd_stamp/p' "$R/light/maude-bootstrap.sh")" ); }
rm -f "$stamp"; boot
assert_eq "new sandbox: no update at the first start" "" "$( HOME="$d/h"; unset MAUDE_NO_UPDATE; rm -f "$d/h/.maude-no-update"; maude_maybe_update )"
echo 5 > "$stamp"; boot
assert_eq "bootstrap keeps an existing stamp" "5" "$(cat "$stamp")"

# ── Python side ───────────────────────────────────────────────────
cat > "$d/py.py" <<'PY'
import ast, os, sys, time, datetime as _dt, urllib.request
from pathlib import Path
home = Path(sys.argv[2]); os.environ["HOME"] = str(home)
src = open(sys.argv[1]).read(); tree = ast.parse(src)
want = {"flag_on", "set_flag", "migrate_flags", "updates_off", "migrate_update_stamp", "maybe_self_update", "maybe_update_models", "agent_update_question", "offer_agent_update", "agent_update_due"}
class DT(_dt.datetime):
    @classmethod
    def now(cls, tz=None): return cls(2026, 1, 5, 13, 0)
calls = []
ns = dict(__file__=str(home/"maude.py"), os=os, sys=sys, time=time, Path=Path, urllib=urllib, datetime=DT, UPDATE_HOUR=12, UPDATE_STAMP=home/"stamp", OLD_UPDATE_STAMP=home/"oldstamp",
          MODELS_STAMP=home/"mstamp", UPDATE_URL="u", MODELS_URL="u", DEFAULT_TOOL="Claude Code", PPLX_AGENT="Perplexity CLI",
          AGENT_BIN={"Codex": "codex"},
          NOUPDATE_FLAGS=(home/".maude"/"no-update", home/".maude-no-update"), IS_WIN=False, IS_MAC=False, AGENT_UPDATE_SECS=7*86400, FROZEN=False,
          sandbox_agent_path=lambda b: "/x", read_agent_updates=lambda: {}, agent_update_prompt=lambda t, s, n: "Update? [Y/n] ",
          record_agent_update=lambda t, n=None: calls.append("record"), agent_display=lambda t: t,
          validate_models_bytes=lambda b: False, maude_dir=lambda: None, Path_=Path)
for n in tree.body:
    if isinstance(n, ast.FunctionDef) and n.name in want:
        exec(compile(ast.Module([n], []), "m", "exec"), ns)
def fake(*a, **k): calls.append("urlopen"); raise OSError("fake")
urllib.request.urlopen = fake
def run(env, flag):
    calls.clear(); (home/".maude-no-update").unlink(missing_ok=True)
    os.environ.pop("MAUDE_NO_UPDATE", None)
    if env is not None: os.environ["MAUDE_NO_UPDATE"] = env
    if flag: (home/".maude-no-update").touch()
    ns["maybe_self_update"](); ns["maybe_update_models"](fetch=lambda: calls.append("fetch") or b"")
    q = ns["agent_update_question"]("Codex", installed=True)
    ns["offer_agent_update"]("Codex", lambda t: calls.append("upgrade"), ask=lambda p: calls.append("ask") or "y", say=lambda m: None)
    return calls[:], q, (home/"stamp").exists() or (home/"mstamp").exists()
c, q, st = run(None, False)
print("on-none", "urlopen" in c and "fetch" in c and "ask" in c and "upgrade" in c and q == "Update?")
for env, flag in (("1", False), (None, True), ("yes", False)):
    c, q, st = run(env, flag); print("off", env, flag, c == [] and q is None and not st)
c, q, st = run("0", True); print("zero-overrides", "urlopen" in c and "ask" in c)
ns["UPDATE_STAMP"] = new = home/"fresh"/".maude"/"tui-last-update"; old = home/"oldstamp"
new.parent.parent.mkdir(); old.write_text("2026-01-05\n")
calls.clear(); os.environ["MAUDE_NO_UPDATE"] = "0"; ns["maybe_self_update"]()
old_flag, new_flag = home/".maude-no-update", home/".maude"/"no-update"
ns["DISABLE_FLAGS"] = ns["PERPLEXITY_FLAGS"] = (home/".maude"/"x", home/".x")
old_flag.touch(); ns["migrate_flags"]()
print("flag-moved", new_flag.exists() and not old_flag.exists())
old_flag.touch(); ns["set_flag"](ns["NOUPDATE_FLAGS"], False)
print("flag-off", not old_flag.exists() and not new_flag.exists())
print("migrated", not old.exists() and new.read_text() == "2026-01-05\n" and calls == [], oct(new.parent.stat().st_mode & 0o777))
PY
out=$(python3 "$d/py.py" "$R/light/maude.py" "$d/h" 2>&1)
assert_contains "python: updates run without the switch" "on-none True" "$out"
assert_contains "python: variable switches off" "off 1 False True" "$out"
assert_contains "python: flag file switches off" "off None True True" "$out"
assert_contains "python: any non-zero value switches off" "off yes False True" "$out"
assert_contains "python: 0 overrides the file" "zero-overrides True" "$out"
assert_contains "python: old flag file moved into ~/.maude" "flag-moved True" "$out"
assert_contains "python: switching off removes both places" "flag-off True" "$out"
assert_contains "python: old stamp moved to ~/.maude (0700), no download" "migrated True 0o700" "$out"
# ── bash: 'maude update' moves the flags only when the installed readers know the new place ──
eval "$(sed -n '/^_knows() {/,/^# Gemini was replaced/p' "$R/light/maude")"
m="$d/mig"
mig() { # $1 = login script text, $2 = maude.py text
    rm -rf "$m"; mkdir -p "$m/lib"
    echo "$1" > "$m/lib/welcome.sh"; echo "$2" > "$m/maude.py"
    : > "$m/.maude-tui-disabled"; : > "$m/.maude-perplexity"; : > "$m/.maude-no-update"
    ( HOME="$m"; MAUDE_LIB_DIR="$m/lib"; MAUDE_PY="$m/maude.py"; MAUDE_BACKUP_PY="$m/none"; _move_flags "$m/nostub" )
    (cd "$m" && ls -d .maude-* .maude/* 2>/dev/null | LC_ALL=C sort | tr '\n' ' ')
}
new='"tui-disabled" "perplexity-mcp" "no-update"'
assert_eq "new readers: all three moved" ".maude/no-update .maude/perplexity-mcp .maude/tui-disabled " "$(mig .maude/tui-disabled "$new")"
assert_eq "old welcome.sh: Autostart flag stays" ".maude-tui-disabled .maude/no-update .maude/perplexity-mcp " "$(mig .maude-tui-disabled "$new")"
assert_eq "old maude.py: nothing moves" ".maude-no-update .maude-perplexity .maude-tui-disabled " "$(mig .maude/tui-disabled old)"
mkdir -p "$m/.maude"; : > "$m/.maude/tui-disabled"
( HOME="$m"; MAUDE_LIB_DIR="$m/lib"; MAUDE_PY="$m/maude.py"; MAUDE_BACKUP_PY="$m/none"; echo "$new" > "$MAUDE_PY"; echo .maude/tui-disabled > "$m/lib/welcome.sh"; _move_flags "$m/nostub" )
assert_eq "both places set: only the new one stays" "new" "$([[ -f "$m/.maude/tui-disabled" ]] && echo -n new; [[ -f "$m/.maude-tui-disabled" ]] && echo -n old)"
# ── python: with an old login script, Autostart off is also written to the place that script reads ──
if python3 -c "import textual" 2>/dev/null; then
    auto() { # $1 = login script text
        local h="$d/auto"; rm -rf "$h"; mkdir -p "$h/.local/lib/maude"; echo "$1" > "$h/.local/lib/maude/welcome.sh"
        echo '. ~/.local/lib/maude/welcome.sh' > "$h/stub"
        HOME="$h" MAUDE_NO_UPDATE=1 python3 -c "
import sys; sys.path.insert(0, '$R/light')
import maude
real = maude._login_knows_new
maude._login_knows_new = lambda: real('$h/stub')
maude.set_flag(maude.DISABLE_FLAGS, True)
print([p.exists() for p in maude.DISABLE_FLAGS])"
    }
    assert_eq "old login script: both places" "[True, True]" "$(auto .maude-tui-disabled)"
    assert_eq "new login script: only ~/.maude" "[True, False]" "$(auto .maude/tui-disabled)"
fi
suite_summary
