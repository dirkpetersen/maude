#!/usr/bin/env bash
# tests/test-project-menu.sh - pure helpers of the project context menu and Rename (light/maude.py): Claude Code
# history dir encoding and move, project-tags.json record move and tag removal, Perplexity chat file move, name
# validation, clash handling, rename_project. Uses a mktemp HOME only (never the real ~/.maude or ~/.claude).
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Project menu and rename helpers"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home" "$d/proj"

py() { HOME="$d/home" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$1"; }

# Claude dir encoding: every non-alphanumeric becomes "-"
assert_eq "encoding" "-tmp-my-app-v1-2" "$(py "claude_history_names('/tmp/my_app/v1.2', {})[0]")"
assert_eq "encoding too long = unknown" "[]" "$(py "claude_history_names('/' + 'a'*250, {})")"
assert_eq "encoding with pinned dir name = unknown" "[]" "$(py "claude_history_names('/tmp/x', {'CLAUDE_CODE_PROJECT_DIR_NAME': 'x'})")"

# name validation
V='P = "'$d'/proj"
for n in ("alpha", "Beta"): os.makedirs(P + "/" + n, exist_ok=True)
v = lambda raw, cur="alpha": valid_project_name(raw, P, cur)
'
assert_eq "spaces become hyphens" "('my-new', '')" "$(py "$V
v('my new')")"
assert_eq "empty" "True" "$(py "$V
v('   ')[1] != ''")"
assert_eq "separator" "True" "$(py "$V
'/' in v('a/b')[1]")"
assert_eq "backslash" "True" "$(py "$V
v(chr(97) + chr(92) + chr(98))[0] == ''")"
assert_eq "leading dot" "True" "$(py "$V
v('.deleted')[0] == ''")"
assert_eq "dot dot" "True" "$(py "$V
v('..')[0] == ''")"
assert_eq "same name" "True" "$(py "$V
v('alpha')[0] == ''")"
assert_eq "clash exact" "True" "$(py "$V
v('Beta')[0] == ''")"
assert_eq "clash by case" "True" "$(py "$V
v('beta')[0] == ''")"
assert_eq "case-only change of the own name" "('ALPHA', '')" "$(py "$V
v('ALPHA')")"

# Claude history move
C="$d/home/.claude/projects"
mkdir -p "$C/-a-b-old" "$C/-a-b-taken" "$C/-a-b-new2"
assert_eq "history moved" "moved" "$(py "move_claude_history(['-a-b-old'], ['-a-b-new'], {})")"
assert_eq "history at new name" "yes" "$([[ -d "$C/-a-b-new" ]] && echo yes || echo no)"
assert_eq "old history dir is gone" "no" "$([[ -e "$C/-a-b-old" ]] && echo yes || echo no)"
assert_eq "history clash keeps both" "clash" "$(py "move_claude_history(['-a-b-new2'], ['-a-b-taken'], {})")"
assert_eq "clash: source kept" "yes" "$([[ -d "$C/-a-b-new2" ]] && echo yes || echo no)"
assert_eq "no history" "none" "$(py "move_claude_history(['-zzz'], ['-yyy'], {})")"
assert_eq "unknown names" "unknown" "$(py "move_claude_history([], [], {})")"

# record move and tag removal
assert_eq "record moves, tag and choice kept" "{'tag': 'work', 'agent': 'Codex', 'provider': 'openai', 'model': 'm1'}" "$(py "
save_project('$d/proj/one', tag='work', agent='Codex', provider='openai', model='m1')
move_project_record(_project_key('$d/proj/one'), _project_key('$d/proj/two'))
load_projects()[_project_key('$d/proj/two')]")"
assert_eq "old key gone after move" "None" "$(py "load_projects().get(_project_key('$d/proj/one'))")"
assert_eq "remove flag keeps agent/provider/model" "(None, 'Codex', 'openai', 'm1')" "$(py "
clear_project_tag('$d/proj/two'); x = load_projects()[_project_key('$d/proj/two')]
(project_tag('$d/proj/two'), x['agent'], x['provider'], x['model'])")"
assert_eq "remove flag of a tag-only record drops the record" "None" "$(py "
save_project('$d/proj/three', tag='home'); clear_project_tag('$d/proj/three'); load_projects().get(_project_key('$d/proj/three'))")"

# Perplexity chat file
assert_eq "pplx file moves" "True" "$(py "
b = Path('$d/pp'); b.mkdir(exist_ok=True)
pplx_history_file('$d/proj/aa', b).write_text('[]')
r = move_pplx_history('$d/proj/aa', '$d/proj/bb', b)
r and pplx_history_file('$d/proj/bb', b).exists() and not pplx_history_file('$d/proj/aa', b).exists()")"
assert_eq "pplx file name is the sha256 prefix of the real path" "True" "$(py "
pplx_history_file('$d/proj/bb', Path('$d/pp')).name == hashlib.sha256(os.path.realpath('$d/proj/bb').encode()).hexdigest()[:16] + '.json'")"
assert_eq "pplx clash keeps both" "False" "$(py "
b = Path('$d/pp'); pplx_history_file('$d/proj/c1', b).write_text('1'); pplx_history_file('$d/proj/c2', b).write_text('2')
move_pplx_history('$d/proj/c1', '$d/proj/c2', b)")"

# rename_project end to end (fake HOME, fake Claude dir, fake Perplexity dir)
R="$d/rn"
mkdir -p "$R/Projects/old-app" "$R/Projects/other" "$R/Projects/wt" "$R/outside/x" "$R/Projects/c1" "$R/Projects/c2x"
echo "gitdir: /elsewhere" > "$R/Projects/wt/.git"
RP=$(cd "$R/Projects" && pwd -P)
ENC=$(printf '%s' "$RP/old-app" | sed 's/[^A-Za-z0-9]/-/g'); NEW=$(printf '%s' "$RP/new-app" | sed 's/[^A-Za-z0-9]/-/g')
mkdir -p "$d/home/.claude/projects/$ENC" "$d/home/.maude/perplexity"
echo s > "$d/home/.claude/projects/$ENC/a.jsonl"
out=$(py "P = '$RP'
save_project(P + '/old-app', tag='work', agent='Claude Code', provider='foundry', model='opus')
pplx_history_file(P + '/old-app').write_text('[]')
save_dates({P + '/old-app': 5.0})
new, msg = rename_project(P + '/old-app', 'new app', P)
assert _read_dates() == {P + '/new-app': 5.0}, _read_dates()
(str(new), msg, project_tag(P + '/new-app'), project_tag(P + '/old-app'), pplx_history_file(P + '/new-app').exists(), os.path.isdir(P + '/old-app'))")
assert_contains "rename returns the new path" "$RP/new-app" "$out"
assert_contains "rename message about other agents" "Other agents start a new session in the renamed folder." "$out"
assert_contains "rename message about Claude Code" "Claude Code keeps its history." "$out"
assert_contains "tag moved, old untagged, chat moved, old folder gone" "'work', None, True, False" "$out"
assert_file_exists "Claude session moved with the folder" "$d/home/.claude/projects/$NEW/a.jsonl"
assert_eq "refuse a clash" "(None, True)" "$(py "P='$RP'
r = rename_project(P + '/new-app', 'OTHER', P); (r[0], 'exists' in r[1])")"
assert_eq "refuse a worktree (.git is a file)" "True" "$(py "P='$RP'
r = rename_project(P + '/wt', 'wt2', P); r[0] is None and 'worktree' in r[1]")"
assert_eq "refuse outside the Projects folder" "True" "$(py "P='$RP'
r = rename_project('$R/outside/x', 'y', P); r[0] is None and os.path.isdir('$R/outside/x')")"
# Rename from inside the folder: Maude moves its own cwd home first (drvfs refuses to rename a held cwd: EACCES)
mkdir -p "$RP/held/sub"
assert_eq "rename moves out of its own cwd" "(True, True)" "$(py "P='$RP'
os.chdir(P + '/held/sub'); new, msg = rename_project(P + '/held', 'held2', P)
(new is not None and os.path.isdir(P + '/held2'), os.getcwd() == os.path.expanduser('~'))")"
# Claude history clash: both kept, warning, folder still renamed
E1=$(printf '%s' "$RP/c1" | sed 's/[^A-Za-z0-9]/-/g'); E2=$(printf '%s' "$RP/c2" | sed 's/[^A-Za-z0-9]/-/g')
mkdir -p "$d/home/.claude/projects/$E1" "$d/home/.claude/projects/$E2"
assert_eq "history clash: renamed, warned" "(True, True)" "$(py "P='$RP'
r = rename_project(P + '/c1', 'c2', P); (r[0] is not None, 'not moved' in r[1])")"
assert_eq "history clash: old history kept" "yes" "$([[ -d "$d/home/.claude/projects/$E1" ]] && echo yes || echo no)"
assert_eq "history clash: target history kept" "yes" "$([[ -d "$d/home/.claude/projects/$E2" ]] && echo yes || echo no)"

# partial, case-only (same dir) and the Windows sandbox-side history
mkdir -p "$C/-p-a" "$C/-p-b" "$C/-q-b"
assert_eq "partial: one moved, one clashed" "partial" "$(py "move_claude_history(['-p-a', '-p-b'], ['-p-a2', '-q-b'], {})")"
mkdir -p "$d/cc/projects/x"; ln -s x "$d/cc/projects/X"
assert_eq "same directory under another name is no clash" "none" "$(py "move_claude_history(['x'], ['X'], {'CLAUDE_CONFIG_DIR': '$d/cc'})")"
# Windows: the sandbox-side history is moved inside the sandbox by one fixed wsl.exe command (names as separate arguments).
# Here the command is run with local python3 and a fake home instead of wsl.exe. The fake runner removes the wsl.exe words.
SBH="$d/sbhome"; mkdir -p "$SBH/.claude/projects/-home-u-Maude-Projects-old-w" "$d/win/share/Projects/old-w"
mkdir -p "$d/win/share/Projects/old-t" "$d/win/share/Projects/old-c" "$SBH/.claude/projects/-home-u-Maude-Projects-old-c" "$SBH/.claude/projects/-home-u-Maude-Projects-new-c"
mkdir -p "$d/win/share/Projects/old-f"
out=$(py "IS_WIN = True; HAS_SANDBOX = True
import subprocess as sp
class mx: project_key = staticmethod(os.path.normpath)
calls = []
def fake(argv, **kw):
    calls.append(argv)
    assert argv[:5] == ['wsl.exe', '-d', 'Maude', '-e', 'python3'] and kw['timeout'] == 20 and 'shell' not in kw
    return sp.run(argv[4:], env={'HOME': '$SBH', 'PATH': os.environ['PATH']}, timeout=kw['timeout'])
_orig = wsl_move_history
wsl_move_history = lambda o, n, run=None: _orig(o, n, fake)
P = '$d/win/share/Projects'
r = rename_project(P + '/old-w', 'new-w', P)
moved = (r[0] is not None, os.path.isdir('$SBH/.claude/projects/-home-u-Maude-Projects-new-w'), os.path.isdir('$SBH/.claude/projects/-home-u-Maude-Projects-old-w'), 'trust' in r[1], len(calls), calls[0][5:7] == ['-I', '-c'] and calls[0][-2:] == ['old-w', 'new-w'])
r = rename_project(P + '/old-c', 'new-c', P)
clash = (r[0] is not None, os.path.isdir('$SBH/.claude/projects/-home-u-Maude-Projects-old-c'), 'sandbox was not moved' in r[1])
def slow(argv, **kw): raise sp.TimeoutExpired(argv, kw['timeout'])
wsl_move_history = lambda o, n, run=None: _orig(o, n, slow)
r = rename_project(P + '/old-t', 'new-t', P)
slowres = (r[0] is not None, os.path.isdir(P + '/new-t'), 'did not answer in 20 seconds' in r[1])
def nowsl(argv, **kw): raise FileNotFoundError('wsl.exe')
wsl_move_history = lambda o, n, run=None: _orig(o, n, nowsl)
r = rename_project(P + '/old-f', 'new-f', P)
(moved, clash, slowres, (r[0] is not None, 'by hand' in r[1]), _orig('a b', 'x', fake), _orig('a', 'x;y', fake))")
assert_eq "Windows: history moved inside the sandbox by a fixed wsl.exe command, trust note shown" "((True, True, False, True, 1, True), (True, True, True), (True, True, True), (True, True), 'failed', 'failed')" "$out"

suite_summary
