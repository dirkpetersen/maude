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

# ── Web UI stop ──
assert_eq "stop_kanna kills the group and leaves the port" "(True, [])" "$(py "
killed = []
kill_port = killed.append
KANNA_PORT = 3210
p = subprocess.Popen(['sleep', '30'], start_new_session=True)
stop_kanna(p, free_port=False)
(p.wait(2) != 0, killed)")"

suite_summary
