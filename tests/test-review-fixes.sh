#!/usr/bin/env bash
# tests/test-review-fixes.sh - light/maude.py: delete never removes an older deleted copy, the ~/.bashrc repair never
# cuts off user text, Windows never opens a network path named by a project's git files, stop_kanna spares the port.
# Uses a mktemp HOME only.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Delete, bashrc repair, git paths, Web UI stop"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home" "$d/proj"

py() { HOME="$d/home" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$1"; }

# ── delete ──
DEL="P = Path('$d/proj'); DELETED_DIR = P / '.deleted'; forget_project = lambda p: None
def make(t):
    (P / 'a').mkdir(); (P / 'a' / t).write_text(t)
"
assert_eq "three deletes of one name keep all" "['1', '2', '3']" "$(py "$DEL
for t in '123':
    make(t); soft_delete(P / 'a')
sorted(f.name for f in DELETED_DIR.glob('*/*'))")"
mv "$d/proj/.deleted" "$d/elsewhere"; ln -s "$d/elsewhere" "$d/proj/.deleted"
assert_eq "linked .deleted is refused, project stays" "(True, True)" "$(py "$DEL
make('4')
try:
    soft_delete(P / 'a'); r = False
except OSError as e:
    r = 'is a link' in str(e)
(r, (P / 'a').is_dir())")"

# ── ~/.bashrc ──
rc="$d/home/.bashrc"
fix() { py "c, m = fix_bashrc_orphan_fi()
c"; }
block='# >>> Maude keychain BEGIN
# Maude: ssh-agent via keychain (TUI loads the key)
true
# >>> Maude keychain END'
printf 'if true; then\n  :\nfi\n%s\n' "$block" > "$rc"
fix >/dev/null
assert_eq "user fi above the block is kept" "3" "$(sed -n '1,3p' "$rc" | grep -cE '^(if true; then|  :|fi)$')"
assert_exit_zero "result parses" bash -n "$rc"
printf 'echo a\nfi\nfi\n\n%s\n' "$block" > "$rc"; chmod 640 "$rc"
assert_eq "orphan fi is repaired" "True" "$(fix)"
assert_exit_zero "repaired file parses" bash -n "$rc"
assert_eq "mode kept" "640" "$(stat -c %a "$rc")"
printf '# >>> Maude keychain BEGIN\nexport KEEP=1\n' > "$rc"; cp "$rc" "$d/want"
assert_eq "BEGIN without END: not changed" "False" "$(fix)"
assert_eq "add_keychain also leaves it" "False" "$(py "add_keychain_to_bashrc()")"
assert_exit_zero "file is identical" cmp "$rc" "$d/want"
printf '# Maude: ssh-agent via keychain\nif true; then\nexport KEEP=1\n' > "$rc"; cp "$rc" "$d/want"
fix >/dev/null
assert_exit_zero "legacy block without fi: identical" cmp "$rc" "$d/want"
# the marker without Maude's own `if` block: the user's lines and his own if...fi stay
printf '# Maude: ssh-agent via keychain\neval "$(keychain --eval id_rsa)"\nexport KEEP=1\nalias ll=ls\nif true; then\n  :\nfi\n' > "$rc"; cp "$rc" "$d/want"
fix >/dev/null
assert_exit_zero "marker followed by other lines: identical" cmp "$rc" "$d/want"
for old in '    if [[ -f "$HOME/.ssh/id_ed25519" ]]; then\n        eval "$(keychain --quiet --eval --agents ssh id_ed25519)"\n    fi' \
           '    eval "$(keychain --quiet --eval --agents ssh)"'; do
    printf '# Maude: ssh-agent via keychain\nif command -v keychain >/dev/null 2>&1; then\n%b\nfi\nexport KEEP=1\n' "$old" > "$rc"
    assert_eq "old block is replaced, rest kept" "True 1 1" "$(fix) $(grep -c KEEP=1 "$rc") $(grep -c 'command -v keychain' "$rc")"
done
printf 'export A=1\n' > "$d/real"; rm "$rc"; ln -s "$d/real" "$rc"
py "add_keychain_to_bashrc()" >/dev/null
assert_eq "symlink stays, target written" "True" "$([[ -L "$rc" ]] && grep -q 'keychain END' "$d/real" && echo True)"
printf 'cat <<X\nX\n' > "$rc"
assert_eq "a write that would break a good file is refused" "False" "$(py "_write_bashrc(Path.home() / '.bashrc', 'true', 'fi')")"

# ── git files that point to the network (Windows) ──
G="IS_WIN = True
P = Path('$d/proj/g'); P.mkdir(exist_ok=True)
seen = []
def spy(mod, name):
    real = getattr(mod, name)
    def f(*a, **k):
        seen.append(str(a[0])); return real(*a, **k)
    setattr(mod, name, f)
def run_spy(cmd, **k):
    seen.append(' '.join(cmd)); raise AssertionError('git ran')
def probe():
    for m, n in ((os, 'open'), (os, 'stat'), (os, 'lstat'), (subprocess, 'run')):
        if n != 'run': spy(m, n)
    real_run, subprocess.run = subprocess.run, run_spy
    git_exe = None
    r = git_remote_origin_url(P)
    return repr(r), any('evil' in s for s in seen)
git_exe = lambda: 'git'
"
printf 'gitdir: //evil/share/x\n' > "$d/g.git"
mkdir -p "$d/proj/g"; cp "$d/g.git" "$d/proj/g/.git"
assert_eq "UNC gitdir: never opened" "(\"''\", False)" "$(py "$G
probe()")"
printf 'gitdir: wt\n' > "$d/proj/g/.git"; mkdir -p "$d/proj/g/wt"; printf '//evil/share\n' > "$d/proj/g/wt/commondir"
assert_eq "UNC commondir: never opened" "(\"''\", False)" "$(py "$G
probe()")"
rm "$d/proj/g/wt/commondir"; ln -s //evil/share/c "$d/proj/g/wt/config"
assert_eq "symlink to UNC: never followed" "(\"''\", False)" "$(py "$G
def chk():
    r = git_remote_origin_url(P)
    return repr(r), any(s.startswith('//evil') for s in seen)
spy(os, 'open'); spy(os, 'stat'); subprocess.run = run_spy; chk()")"
rm "$d/proj/g/wt/config"; mkdir -p "$d/proj/main"
printf '[remote "origin"]\n  url = git@github.com:o/r.git\n' > "$d/proj/main/config"
printf '../../main\n' > "$d/proj/g/wt/commondir"
assert_eq "local worktree still works" "git@github.com:o/r.git" "$(py "$G
git_remote_origin_url(P)")"
printf '[include]\n  path = //evil/share/inc\n' >> "$d/proj/main/config"
assert_eq "include: git reads one file, no includes" "True" "$(py "$G
got = []
class R: returncode, stdout = 0, 'u\n'
subprocess.run = lambda cmd, **k: got.append(cmd) or R()
git_remote_origin_url(P)
'--no-includes' in got[0] and '--file' in got[0] and '-C' not in got[0]")"

# the Windows path forms, with ntpath: nothing outside the root's drive is even looked at
assert_eq "Windows forms" "[] []" "$(py "
import types
from pathlib import PureWindowsPath as W
seen = []
def lstat(p):
    seen.append(str(p)); raise FileNotFoundError
os = types.SimpleNamespace(path=ntpath, lstat=lstat)
Path = W
root = W(r'C:\\Users\\u\\Maude\\Projects\\g')
def ok(form):  # as _git_config_path builds it
    g = W(form)
    return _win_local(g if g.is_absolute() else root / g, root)
net = [r'\\\\host\\share', '//host/share/x', r'\\\\?\\UNC\\host\\share', r'\\\\.\\pipe\\x', r'\\\\?\\C:\\x', 'D:rel', r'D:\\x', r'..\\..//\\D:\\x' if False else r'E:/a/..\\b']
loc = ['C:rel', r'\\rooted', '/rooted', r'..\\..\\x', r'../..\\x/y', r'..\\..\\..\\..\\..\\..\\host\\share', r'C:\\x\\..\\y', 'sub']
bad = [f for f in net if ok(f)]
assert not seen, seen
(bad, [f for f in loc if not ok(f)])" | sed 's/^(\(.*\), \(.*\))$/\1 \2/')"
mkdir -p "$d/real-share/Projects/p"; ln -s "$d/real-share" "$d/linked-share"; ln -s //evil/share "$d/real-share/Projects/bad"
assert_eq "share behind a link lists; a link entry to the network does not" "True False" "$(py "
root = Path('$d/linked-share/Projects')
(_win_local(root / 'p', root), _win_local(root / 'bad', root))" | tr -d '(),')"

# ── Web UI stop ──
assert_eq "stop_kanna kills the group and leaves the port" "(True, [])" "$(py "
killed = []
kill_port = killed.append
KANNA_PORT = 3210
p = subprocess.Popen(['sleep', '30'], start_new_session=True)
stop_kanna(p, free_port=False)
(p.wait(2) != 0, killed)")"

suite_summary
