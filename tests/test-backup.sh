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
fn=$(sed -n '/^setup_claude_dir()/,/^setup_claude_dir$/p' "$L/maude-bootstrap.sh" | sed '$d')
assert_contains "function found" "setup_claude_dir()" "$fn"
# case <name> <setup shell code>
claude_case() {
    local name="$1" setup="$2" h="$d/c-$1"
    mkdir -p "$h"
    ( HOME="$h"; export HOME; eval "$setup"
      eval "$fn"
      set -e; setup_claude_dir ) > "$h/out.txt" 2>&1
}
find_state() { local h="$d/c-$1"; if [[ -L "$h/.claude" ]]; then echo "link"; elif [[ -d "$h/.claude" ]]; then echo "dir"; else echo "none"; fi; }
share_full='mkdir -p "$HOME/Maude/.claude"; echo old > "$HOME/Maude/.claude/h.jsonl"'
share_empty='mkdir -p "$HOME/Maude/.claude"'
claude_case existing-link "$share_full"'; ln -s "$HOME/Maude/.claude" "$HOME/.claude"'
assert_eq "existing link stays" "link" "$(find_state existing-link)"
assert_eq "existing link still reads the share" "old" "$(cat "$d/c-existing-link/.claude/h.jsonl")"
claude_case fresh-empty "$share_empty"
assert_eq "new sandbox, empty share: link" "link" "$(find_state fresh-empty)"
claude_case fresh-full "$share_full"
assert_eq "new sandbox, share with history: link" "link" "$(find_state fresh-full)"
assert_eq "... and the history is readable" "old" "$(cat "$d/c-fresh-full/.claude/h.jsonl")"
claude_case installer-empty "$share_full"'; mkdir -p "$HOME/.claude"'
assert_eq "empty installer-made folder does not stop the link" "link" "$(find_state installer-empty)"
claude_case installer-content "$share_full"'; mkdir -p "$HOME/.claude"; echo local > "$HOME/.claude/f"'
assert_eq "installer-made folder with files + share content: link" "link" "$(find_state installer-content)"
assert_eq "the local files are moved aside, not deleted" "local" "$(cat "$d"/c-installer-content/.claude.pre-link-*/f)"
claude_case migrated "$share_full"'; mkdir -p "$HOME/.claude"; echo local > "$HOME/.claude/f"; touch "$HOME/.claude/.maude-local"'
assert_eq "real folder with the .maude-local marker is kept" "dir" "$(find_state migrated)"
assert_eq "... with its file" "local" "$(cat "$d/c-migrated/.claude/f")"
claude_case no-share ":"
assert_eq "no share folder: local folder" "dir" "$(find_state no-share)"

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
run_e 'C:\Users\001x y\Home'
assert_contains "backslash before three octal digits is written as \\134" 'C:\Users\134001x\040y\Home ' "$(cat "$d/e/etc/fstab")"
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

suite_header "backup: wiring texts"
assert_contains "timer service needs the marker file (text lives in the tool)" "ConditionPathExists=/mnt/maude-backup/.maude-backup-root" "$(cat "$L/maude-backup.py")"
assert_eq "the unit text is not repeated in the bootstrap" "0" "$(grep -c 'OnCalendar' "$L/maude-bootstrap.sh" || true)"
assert_contains "bootstrap installs the timer through the tool" 'maude-backup.py" timer' "$(cat "$L/maude-bootstrap.sh")"
assert_contains "maude update installs the timer through the tool, only when enabled" 'timer </dev/null' "$(sed -n '/Saving the sandbox settings (backup)/,+2p' "$L/maude")"
assert_eq "maude only names the migration in its help (update does not offer it)" "1" "$(grep -c 'migrate' "$L/maude")"
assert_contains "maude finishes a half swap before any command" 'finish-swap' "$(sed -n '/A killed move of/,/^fi/p' "$L/maude")"
assert_contains "the half swap check is cheap (only when ~/.claude is missing)" '! -e "$HOME/.claude" && ! -L "$HOME/.claude" && -L "$HOME/.claude.link-old"' "$(cat "$L/maude")"
assert_eq "the TUI and --open call finish_claude_swap" "2" "$(grep -c '^ *finish_claude_swap()$' "$L/maude.py")"
assert_contains "setup still creates the share .claude (new sandboxes get the link in this round)" 'New-Item -ItemType Directory -Force -Path $claudeDir' "$(cat "$L/setup-wsl-maude.ps1")"
assert_contains "setup says it when the backup is local but -NoRestore skips it" "-NoRestore this sandbox links" "$(cat "$L/setup-wsl-maude.ps1")"
td="$(tr -d '\r' < "$L/teardown-wsl-maude.ps1")"
assert_contains "teardown saves before the unregister" "maude-backup.py" "$td"
assert_eq "teardown: the save step comes before wsl --unregister" "yes" "$(awk '/Invoke-BackupStep\)/ && !a {a=NR} /wsl --unregister \$DistroName/ && !b {b=NR} END {print (a && b && a<b) ? "yes" : "no"}' <<< "$td")"
assert_eq "teardown: the backup folder is removed in one place only" "1" "$(grep -c 'Remove-Item -LiteralPath \$BackupFolder' <<< "$td")"
assert_contains "teardown: ... and only after the answer" 'if (-not $script:DeleteBackupOk) { return }' "$td"
assert_contains "teardown: the question defaults to no and never hangs" "Default no. Without a terminal the answer is no" "$td"
assert_eq "teardown: only the Defender step is elevated" "1" "$(grep -c -e '-Verb RunAs' <<< "$td")"
assert_contains "teardown: ... and it only removes the exclusions" "Remove-MpPreference -ExclusionPath '\$q'" "$td"
assert_contains "teardown: the backup folder is only removed when the distro is really gone" 'if (Test-WslDistro $DistroName) {' "$(sed -n '/^function Remove-BackupFolder/,/^}/p' <<< "$td")"
assert_contains "teardown: a failed save stops the teardown unless -SkipBackup" 'if (-not $SkipBackup) {' "$td"
assert_eq "teardown: the folder of another sandbox stops it before the save and the unregister" "ok" "$(awk '/^if \(\$others\)/{a=NR} /^    if \(-not \(Invoke-BackupStep\)\)/{b=NR} /wsl --unregister \$DistroName/{c=NR} END{print (a && a<b && b<c) ? "ok" : a" "b" "c}' <<< "$td")"
assert_contains "teardown: never deletes a folder where a distro is still registered" '} elseif ($usedBy) {' "$td"
assert_contains "teardown: the save is repeated until it is complete, a hang is killed" 'timeout -k 5 600 python3 "$t" save --budget 86400 && exit 0' "$td"
assert_contains "teardown: a local ~/.claude without a backup is named as lost" "ALL your Claude chats and settings will be LOST" "$td"
assert_eq "teardown: no 60 s budget and no 'remove anyway' question any more" "0" "$(grep -c -e 'save --budget 60' -e 'Remove the sandbox anyway' <<< "$td" || true)"
assert_contains "teardown: the folder comes from the normal user's LOCALAPPDATA" 'Join-Path $env:LOCALAPPDATA "Maude\Home\$DistroName"' "$td"
assert_eq "teardown is CRLF" "0" "$(grep -c -v $'\r$' "$L/teardown-wsl-maude.ps1" || true)"
assert_eq "teardown: no non-ASCII in the new backup code" "0" "$(sed -n '/^\$interactive/,/^function Remove-BackupFolder/p' "$L/teardown-wsl-maude.ps1" | LC_ALL=C grep -c -P '[^\x00-\x7F]' || true)"
assert_contains "teardown: no backup asks before the remove, unless -SkipBackup" 'if (-not $SkipBackup -and -not (Read-YesNo $question)) {' "$td"
assert_eq "teardown: one question for a missing backup" "1" "$(grep -c 'Read-YesNo \$question' <<< "$td")"
assert_contains "teardown: the install folder is normalized before the guards" '$InstallDir = Get-NormalPath $InstallDir' "$td"
assert_contains "teardown: the Data guard compares with a trailing backslash" '$installSlash = "$InstallDir\"' "$td"
assert_contains "setup pipes the host folder as base64" 'GetBytes("$HostFolder`n")) | wsl' "$(cat "$L/setup-wsl-maude.ps1")"
assert_contains "setup checks that the share is mounted" 'mountpoint -q /home/$DefaultUser/Maude' "$(cat "$L/setup-wsl-maude.ps1")"
for f in setup-wsl-maude.ps1 teardown-wsl-maude.ps1; do
    assert_eq "$f: an unreadable Terminal file is not written, a readable one is copied first" "1:1:1" "$(grep -c "PSObject.Properties\['list'\]" "$L/$f"):$(grep -c 'Destination "\$wtSettingsPath.bak"' "$L/$f"):$(grep -c 'ConvertTo-Json -Depth 100$\|ConvertTo-Json -Depth 100.$' "$L/$f")"
done
assert_contains "setup pipes the backup folder as base64" "ToBase64String([Text.Encoding]::UTF8.GetBytes(\$BackupFolder))" "$(cat "$L/setup-wsl-maude.ps1")"
assert_eq "setup passes no user name in the restore command" "0" "$(grep -c 'maude-backup.py restore' "$L/setup-wsl-maude.ps1" | grep -c 'DefaultUser' || true)"
assert_contains "root-bootstrap reads the base64 file" "--b64" "$(cat "$L/root-bootstrap.sh")"
assert_contains "maude update runs the backup only with the marker" 'maude-backup/.maude-backup-root ]]; then' "$(cat "$L/maude")"
assert_contains "setup passes --new-home to the archive restore" "archive --new-home" "$(cat "$L/setup-wsl-maude.ps1")"
assert_eq "maude update has no hint for users without backup" "0" "$(grep -c 'save --budget 40 --hint' "$L/maude")"

suite_header "backup: hook after an agent closes (A5)"
HK=("$REPO/tests/maude-extract.py" "$L/maude.py")
hook() { python3 -I "${HK[@]}" "$1"; }
pre='calls = []
class P:
    returncode = 0
    pid = 99999999
    def __init__(self, argv, **kw): calls.append((argv, kw))
    def communicate(self, timeout=None): return (None, "")
d = r"'"$d"'/hk"; os.makedirs(d, exist_ok=True)
marker = Path(d) / "marker"; tool = Path(d) / "tool.py"
BACKUP_MARKER = marker; BACKUP_TOOL = tool
import io, contextlib
def quiet(f, *a):
    b = io.StringIO()
    with contextlib.redirect_stdout(b): f(*a)
    return b.getvalue()
'
assert_eq "no marker: nothing runs" "0" "$(hook "$pre"'quiet(backup_after_agent, P); len(calls)')"
assert_eq "no tool: nothing runs" "0" "$(hook "$pre"'marker.write_text("x"); quiet(backup_after_agent, P); len(calls)')"
assert_eq "marker and tool: one save call with a budget" "1 save --budget" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); quiet(backup_after_agent, P); "%d %s %s" % (len(calls), calls[0][0][2], calls[0][0][3])')"
assert_eq "the child runs in its own session" "True" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); quiet(backup_after_agent, P); calls[0][1]["start_new_session"]')"
assert_eq "one 'Saving backup' line" "1" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); len(quiet(backup_after_agent, P).strip().splitlines())')"
assert_eq "not the sandbox: nothing runs" "0" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); IS_MAC = True; quiet(backup_after_agent, P); len(calls)')"
assert_eq "windows: nothing runs" "0" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x"); IS_WIN = True; quiet(backup_after_agent, P); len(calls)')"
assert_eq "start fails: never raises, skipped line" "1" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x")
def boom(*a, **k): raise OSError("x")
len([l for l in quiet(backup_after_agent, boom).splitlines() if "skipped" in l])')"
assert_eq "timeout: kills the group, does not wait, skipped line" "killed skipped" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x")
class T(P):
    def communicate(self, timeout=None): raise subprocess.TimeoutExpired("x", 1)
killed = []
os.killpg = lambda pid, sig: killed.append(pid)
o = quiet(backup_after_agent, T)
("killed" if killed else "no") + " " + ("skipped" if "skipped" in o else "")')"
assert_eq "Ctrl+C: skips the save, no traceback, group killed" "killed skipped" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x")
class K(P):
    def communicate(self, timeout=None): raise KeyboardInterrupt()
killed = []
os.killpg = lambda pid, sig: killed.append(pid)
o = quiet(backup_after_agent, K)
("killed" if killed else "no") + " " + ("skipped" if "skipped" in o else "")')"
assert_eq "exit code 0 with a warning line: the line is shown" "1" "$(hook "$pre"'marker.write_text("x"); tool.write_text("x")
class W(P):
    def communicate(self, timeout=None): return (None, "Backup: 1 file(s) had a problem; see x.\n")
len([l for l in quiet(backup_after_agent, W).splitlines() if "had a problem" in l])')"
assert_eq "hook is wired into open_project" "1" "$(grep -c '^            backup_after_agent()' "$L/maude.py")"
assert_eq "maude has the backup command" "1" "$(grep -c '^    backup)' "$L/maude")"

suite_header "backup: a half swap is finished at the start of Maude (A6)"
fh="$d/fs/home"; mkdir -p "$fh"
fs_run() { hook "$pre"'h = Path(r"'"$fh"'"); calls2 = []
tool.write_text("x")
class H:
    pass
import pathlib
pathlib.Path.home = staticmethod(lambda: h)
BACKUP_TOOL = tool
'"$1"; }
assert_eq "normal case (~/.claude exists): no process is started" "0" "$(mkdir -p "$fh/.claude"; fs_run 'finish_claude_swap(lambda *a, **k: calls2.append(a)); len(calls2)')"
rmdir "$fh/.claude"
assert_eq "nothing there at all (a sandbox in setup): no process is started" "0" "$(fs_run 'finish_claude_swap(lambda *a, **k: calls2.append(a)); len(calls2)')"
ln -s "$d/fs/share" "$fh/.claude.link-old"
assert_eq "half swap: the tool is started once with finish-swap" "1 finish-swap" "$(fs_run 'finish_claude_swap(lambda *a, **k: calls2.append(a)); "%d %s" % (len(calls2), calls2[0][0][2])')"
assert_eq "a failing start never raises" "ok" "$(fs_run '
def boom(*a, **k): raise OSError("x")
finish_claude_swap(boom); "ok"')"

suite_header "backup: other code that reads ~/.claude works with a real folder (A6)"
rh="$d/rd/home"; mkdir -p "$rh/.claude" "$d/rd/raw/light" "$d/rd/raw/.claude/skills/codex" "$d/rd/bin"
cp "$L/MAUDE.md" "$d/rd/raw/light/MAUDE.md"; echo "user template" > "$d/rd/raw/light/CLAUDE.template.md"
cp "$REPO/.claude/skills/codex/SKILL.md" "$d/rd/raw/.claude/skills/codex/SKILL.md"
# a fake git that "clones" two skill folders
printf '#!/bin/sh\nfor a; do last="$a"; done\nmkdir -p "$last/skills/pdf" "$last/skills/docx"; echo s > "$last/skills/pdf/SKILL.md"; echo s > "$last/skills/docx/SKILL.md"\n' > "$d/rd/bin/git"; chmod +x "$d/rd/bin/git"
rd() { ( export HOME="$rh" PATH="$d/rd/bin:$PATH" MAUDE_RAW="file://$d/rd/raw/light"; . "$L/lib/llm-mode.sh"; . "$L/lib/refresh-md.sh"; . "$L/lib/update-skills.sh"; . "$L/lib/cli-tools.sh"; eval "$1" ) 2>&1; }
assert_contains "maude_fetch_skill installs into a real folder" "installed (new)" "$(rd 'maude_fetch_skill codex')"
assert_file_exists "... the skill file is there" "$rh/.claude/skills/codex/SKILL.md"
rd 'refresh_claude_md' >/dev/null
assert_file_exists "refresh_claude_md writes MAUDE.md into a real folder" "$rh/.claude/MAUDE.md"
assert_eq "... and the user template once" "user template" "$(cat "$rh/.claude/CLAUDE.md")"
assert_eq "update_skills copies into a real folder" "2" "$(rd 'update_skills')"
assert_file_exists "... a skill folder is there" "$rh/.claude/skills/pdf/SKILL.md"
rd 'link_kiro_skills' >/dev/null
assert_eq "link_kiro_skills points ~/.kiro/skills at the real folder" "$rh/.claude/skills" "$(readlink "$rh/.kiro/skills")"
assert_contains "llm-mode.sh comment says the dangling link is only possible while it is a link" "while it is a link" "$(cat "$L/lib/llm-mode.sh")"

suite_header "backup: SIGKILL at random moments (30 kills) and at every step of the migration (A6)"
out=$(python3 -I "$REPO/tests/backup_kill.py" "$L/maude-backup.py" 30 2>&1) && rc=0 || rc=$?
while IFS= read -r line; do
    case "$line" in
        *"  PASS "*) PASS=$((PASS+1)); echo "$line" ;;
        *"  FAIL "*) FAIL=$((FAIL+1)); echo "$line" ;;
    esac
done <<< "$out"
if [[ $rc -ne 0 ]] && ! grep -q "  FAIL " <<< "$out"; then FAIL=$((FAIL+1)); echo "  FAIL backup_kill.py crashed"; echo "$out" | tail -15; fi

suite_summary
