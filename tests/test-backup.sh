#!/usr/bin/env bash
# tests/test-backup.sh - backup of the sandbox dotfolders (design/plan.md A1 to A5).
# Everything runs against fake homes, fake destinations and fake /etc made with mktemp -d, removed by that path.
# Nothing here touches the real home, the real /etc or a real mount.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
L="$REPO/light"
suite_header "backup: files and syntax"
for f in enable-backup.sh maude-bootstrap.sh root-bootstrap.sh maude; do assert_exit_zero "bash -n $f" bash -n "$L/$f"; done
assert_exit_zero "python compiles" python3 -I -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$L/maude-backup.py"
assert_eq "tool shebang" "#!/usr/bin/env python3" "$(head -n 1 "$L/maude-backup.py")"
assert_eq "no rm -rf of ~/.claude in the bootstrap" "0" "$(grep -c 'rm -rf "\$HOME/.claude"' "$L/maude-bootstrap.sh" || true)"
for k in light/maude-backup.py light/enable-backup.sh; do
    assert_eq "installer downloads $k" "1" "$(grep -c "Key = \"$k\"" "$L/setup-wsl-maude.ps1")"
done
assert_contains "installer pipes the tool" 'Src = "maude-backup.py"' "$(cat "$L/setup-wsl-maude.ps1")"
assert_contains "installer has -NoRestore" '[switch]$NoRestore' "$(cat "$L/setup-wsl-maude.ps1")"
assert_eq "enable-backup.ps1 is plain ASCII" "0" "$(LC_ALL=C grep -c -P '[^\x00-\x7F]' "$L/enable-backup.ps1" || true)"
assert_eq "light/checksums.txt is made by make tag only" "0" "$(git -C "$REPO" diff --name-only HEAD -- light/checksums.txt | wc -l)"

d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT

suite_header "backup: python cases (A3, A4)"
out=$(python3 -I "$REPO/tests/backup_check.py" "$L/maude-backup.py" 2>&1) && rc=0 || rc=$?
while IFS= read -r line; do
    case "$line" in
        *"  PASS "*) PASS=$((PASS+1)); echo "$line" ;;
        *"  FAIL "*) FAIL=$((FAIL+1)); echo "$line" ;;
    esac
done <<< "$out"
if [[ $rc -ne 0 ]] && ! grep -q "  FAIL " <<< "$out"; then FAIL=$((FAIL+1)); echo "  FAIL backup_check.py crashed"; echo "$out" | tail -15; fi

suite_header "backup: tool command line with a fake home (not enabled)"
if mountpoint -q /mnt/maude-backup 2>/dev/null; then
    skip "/mnt/maude-backup is a real mount on this machine"
else
    mkdir -p "$d/h1"
    o=$(HOME="$d/h1" python3 -I "$L/maude-backup.py" save 2>&1) && rc=0 || rc=$?
    assert_eq "not enabled: save exits 0 and prints nothing" "0:" "$rc:$o"
    o=$(HOME="$d/h1" python3 -I "$L/maude-backup.py" save --hint 2>&1); o2=$(HOME="$d/h1" python3 -I "$L/maude-backup.py" save --hint 2>&1)
    assert_contains "hint is printed once ..." "enable-backup.ps1" "$o"
    assert_eq "... and not again the same day" "" "$o2"
    assert_contains "status says not enabled" "not enabled" "$(HOME="$d/h1" python3 -I "$L/maude-backup.py" status 2>&1)"
    assert_eq "restore without the mount exits 0" "0" "$(HOME="$d/h1" python3 -I "$L/maude-backup.py" restore >/dev/null 2>&1; echo $?)"
fi

suite_header "backup: ~/.claude setup in maude-bootstrap.sh (A1)"
fn=$(sed -n '/^bk_active()/,/^setup_claude_dir$/p' "$L/maude-bootstrap.sh" | sed '$d')
assert_contains "function found" "setup_claude_dir()" "$fn"
# case <name> <active 0|1> <archive 0|1> <setup shell code>; prints a listing
claude_case() {
    local name="$1" act="$2" arc="$3" setup="$4" h="$d/c-$1"
    mkdir -p "$h"
    ( HOME="$h"; export HOME; eval "$setup"
      eval "$fn"
      bk_active() { [[ $act == 1 ]]; }; bk_archive() { [[ $arc == 1 ]]; }
      set -e; setup_claude_dir ) > "$h/out.txt" 2>&1
}
find_state() { local h="$d/c-$1"; if [[ -L "$h/.claude" ]]; then echo "link"; elif [[ -d "$h/.claude" ]]; then echo "dir"; else echo "none"; fi; }
share_full='mkdir -p "$HOME/Maude/.claude"; echo old > "$HOME/Maude/.claude/h.jsonl"'
share_empty='mkdir -p "$HOME/Maude/.claude"'
claude_case existing-link 0 0 "$share_full"'; ln -s "$HOME/Maude/.claude" "$HOME/.claude"'
assert_eq "existing link stays" "link" "$(find_state existing-link)"
assert_eq "existing link still reads the share" "old" "$(cat "$d/c-existing-link/.claude/h.jsonl")"
claude_case real-share-noarc 0 0 "$share_full"'; mkdir -p "$HOME/.claude"; echo local > "$HOME/.claude/f"'
assert_eq "real folder + share content, no archive: link, share used" "link" "$(find_state real-share-noarc)"
assert_eq "local folder is moved aside, not deleted" "local" "$(cat "$d"/c-real-share-noarc/.claude.pre-link-*/f)"
claude_case real-share-arc 1 1 "$share_full"'; mkdir -p "$HOME/.claude"; echo restored > "$HOME/.claude/f"'
assert_eq "restored real folder is kept" "dir" "$(find_state real-share-arc)"
assert_eq "restored file is kept" "restored" "$(cat "$d/c-real-share-arc/.claude/f")"
assert_contains "old share copy is named, not silent" "old copy stays" "$(cat "$d/c-real-share-arc/out.txt")"
assert_eq "old share copy is untouched" "old" "$(cat "$d/c-real-share-arc/Maude/.claude/h.jsonl")"
claude_case real-empty-mount 1 0 "$share_empty"'; mkdir -p "$HOME/.claude"; echo local > "$HOME/.claude/f"'
assert_eq "real folder + empty share + mount: real folder kept" "local" "$(cat "$d/c-real-empty-mount/.claude/f")"
claude_case fresh-mount 1 0 "$share_empty"
assert_eq "new sandbox with mount: real local folder" "dir" "$(find_state fresh-mount)"
claude_case fresh-nomount 0 0 "$share_empty"
assert_eq "new sandbox without mount: link as before" "link" "$(find_state fresh-nomount)"
claude_case fresh-share-noarc 1 0 "$share_full"
assert_eq "share has content, mount but no archive: link kept, content in use" "link" "$(find_state fresh-share-noarc)"
assert_eq "... and the content is readable" "old" "$(cat "$d/c-fresh-share-noarc/.claude/h.jsonl")"
claude_case fresh-share-arc 1 1 "$share_full"
assert_eq "share has content, archive exists: real folder" "dir" "$(find_state fresh-share-arc)"
assert_contains "... with a line that names the old copy" "old copy stays" "$(cat "$d/c-fresh-share-arc/out.txt")"
claude_case fresh-nosharedir 0 0 ":"
assert_eq "no share folder at all: real folder" "dir" "$(find_state fresh-nosharedir)"

suite_header "backup: enable-backup.sh (A2), a copy run against a scratch /etc"
mkdir -p "$d/e/etc" "$d/e/bin" "$d/e/mnt"
printf '[user]\ndefault=tester\n' > "$d/e/etc/wsl.conf"
printf '#!/bin/sh\n[ "$1" = "-u" ] && [ -z "$2" ] && { echo 0; exit 0; }\necho 1001\n' > "$d/e/bin/id"
printf '#!/bin/sh\necho MOUNT "$@" >> "%s/e/mount.log"\nexit 0\n' "$d" > "$d/e/bin/mount"
printf '#!/bin/sh\nexit 1\n' > "$d/e/bin/mountpoint"
chmod +x "$d/e/bin"/*
# id -u with no user prints 0 (root); with a name the stub prints 1001
printf '#!/bin/sh\ncase "$1" in -u) [ -n "$2" ] && echo 1001 || echo 0;; -g) echo 1001;; esac\n' > "$d/e/bin/id"
sed -e "s#/etc/#$d/e/etc/#g" -e "s#/mnt/#$d/e/mnt/#g" "$L/enable-backup.sh" > "$d/e/enable.sh"
run_e() { PATH="$d/e/bin:$PATH" bash "$d/e/enable.sh" "$@" >/dev/null 2>&1; }
rc=0; run_e 'relative\path' || rc=$?;           assert_eq "bad path rejected" "1" "$rc"
rc=0; run_e 'C:\x"y' || rc=$?;                  assert_eq "quote in path rejected" "1" "$rc"
rc=0; run_e || rc=$?;                           assert_eq "no argument rejected" "1" "$rc"
rc=0; run_e --b64 'bm90IGEgcGF0aA==' || rc=$?;  assert_eq "bad base64 path rejected" "1" "$rc"
assert_eq "no fstab after rejects" "no" "$([ -s "$d/e/etc/fstab" ] && echo yes || echo no)"
run_e 'C:\Users\a b\Maude\Home\Maude'
assert_eq "fstab line (spaces as 040, umask 077)" "C:\\Users\\a\\040b\\Maude\\Home\\Maude $d/e/mnt/maude-backup drvfs defaults,uid=1001,gid=1001,umask=077 0 0" "$(cat "$d/e/etc/fstab")"
run_e 'C:\Users\a b\Maude\Home\Maude'
assert_eq "second run: still one line" "1" "$(wc -l < "$d/e/etc/fstab")"
printf 'LABEL=x / ext4 defaults 0 1\n' >> "$d/e/etc/fstab"
b64=$(printf '%s' 'D:\Backup\Maude' | base64 -w0)
run_e --b64 "$b64"
assert_eq "new path replaces the old line, others stay" "2" "$(wc -l < "$d/e/etc/fstab")"
assert_contains "base64 form works" 'D:\Backup\Maude ' "$(cat "$d/e/etc/fstab")"
assert_eq "mount point folder made" "yes" "$([ -d "$d/e/mnt/maude-backup" ] && echo yes || echo no)"
assert_contains "mount is tried" "MOUNT" "$(cat "$d/e/mount.log")"
assert_eq "wsl.conf is not changed" "default=tester" "$(sed -n 2p "$d/e/etc/wsl.conf")"

suite_header "backup: maude.exe still finds the share with a second drvfs line (A2)"
F='C:\Users\bob\AppData\Local\Maude\Data\Maude /home/maude/Maude drvfs defaults,uid=1000,gid=1000 0 0
C:\Users\bob\AppData\Local\Maude\Home\Maude /mnt/maude-backup drvfs defaults,uid=1000,gid=1000,umask=077 0 0'
got=$(python3 -I - "$L/maude_exe.py" "$F" <<'PY'
import importlib.util, sys
sys.dont_write_bytecode = True
s = importlib.util.spec_from_file_location("mx", sys.argv[1]); m = importlib.util.module_from_spec(s)
try:
    s.loader.exec_module(m)
    print(m.parse_fstab_share(sys.argv[2]))
except Exception as e:
    print("ERR", type(e).__name__)
PY
)
assert_eq "two-line fstab returns the share" 'C:\Users\bob\AppData\Local\Maude\Data\Maude' "$got"

suite_header "backup: fetch function of the maude script (A3)"
mkdir -p "$d/f/bin" "$d/f/srv" "$d/f/home"
chk=$(sed -n "/^_MAUDE_PY_CHECK='/,/^'\$/p" "$L/maude")
fetch=$(sed -n '/^_fetch_backup_tool()/,/^}/p' "$L/maude")
printf '#!/bin/sh\nout=""; url=""\nwhile [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2;; -*) shift;; *) url="$1"; shift;; esac; done\ncp "%s/srv/$(basename "${url%%%%\\?*}")" "$out"\n' "$d/f" > "$d/f/bin/curl"
chmod +x "$d/f/bin/curl"
try_fetch() { ( export HOME="$d/f/home" PATH="$d/f/bin:$PATH"; YELLOW="" NC=""; GH_RAW="http://x"; eval "$chk"; MAUDE_BACKUP_PY="$HOME/.local/bin/maude-backup.py"; eval "$fetch"; _fetch_backup_tool 1 ) >/dev/null 2>&1; }
cp "$L/maude-backup.py" "$d/f/srv/maude-backup.py"
try_fetch && rc=0 || rc=$?
assert_eq "fetch installs a valid tool" "0:yes" "$rc:$([ -x "$d/f/home/.local/bin/maude-backup.py" ] && echo yes || echo no)"
head -c 3000 "$L/maude-backup.py" > "$d/f/srv/maude-backup.py"
try_fetch && rc=0 || rc=$?
assert_eq "truncated download refused, old copy kept" "1:0" "$rc:$(cmp -s "$L/maude-backup.py" "$d/f/home/.local/bin/maude-backup.py"; echo $?)"
printf '#!/bin/sh\necho hi\n%.0s' $(seq 400) > "$d/f/srv/maude-backup.py"
try_fetch && rc=0 || rc=$?
assert_eq "wrong shebang refused" "1" "$rc"

suite_header "backup: hook after an agent closes (A5)"
HK=("$REPO/tests/maude-extract.py" "$L/maude.py")
hook() { python3 -I "${HK[@]}" "$1"; }
pre='import types
calls = []
class R: returncode = 0; stderr = ""
def fake(*a, **k): calls.append(a[0]); return R()
d = r"'"$d"'/hk"; os.makedirs(d, exist_ok=True)
marker = Path(d) / "marker"; tool = Path(d) / "tool.py"
BACKUP_MARKER = marker; BACKUP_TOOL = tool
'
assert_eq "no marker: nothing runs" "0" "$(hook "$pre"'backup_after_agent(fake); len(calls)')"
assert_eq "no tool: nothing runs" "0" "$(hook "$pre"'marker.write_text("x"); backup_after_agent(fake); len(calls)')"
assert_eq "marker and tool: save is called once with a budget" "1 save --budget" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); backup_after_agent(fake); "%d %s %s" % (len(calls), calls[0][2], calls[0][3])')"
assert_eq "not the sandbox: nothing runs" "0" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); IS_MAC = True; backup_after_agent(fake); len(calls)')"
assert_eq "windows: nothing runs" "0" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); IS_WIN = True; backup_after_agent(fake); len(calls)')"
assert_eq "exception: never raises, one yellow line" "1" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x")
def boom(*a, **k): raise OSError("x")
import io, contextlib
b = io.StringIO()
with contextlib.redirect_stdout(b): backup_after_agent(boom)
len(b.getvalue().strip().splitlines())')"
assert_eq "timeout: never raises" "ok" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x")
def slow(*a, **k): raise subprocess.TimeoutExpired("x", 1)
import io, contextlib
with contextlib.redirect_stdout(io.StringIO()): backup_after_agent(slow)
"ok"')"
assert_eq "hook is wired into open_project" "1" "$(grep -c '^            backup_after_agent()' "$L/maude.py")"
assert_eq "maude has the backup command" "1" "$(grep -c '^    backup)' "$L/maude")"

suite_summary
