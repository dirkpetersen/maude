#!/usr/bin/env bash
# tests/test-ai-tools.sh - TUI "Agent" selector helpers (state files, model[,effort], command lines,
# failure handling) and link_kiro_skills. The model lists, settings and restriction are in
# tests/test-models-config.sh.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Agent selector"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"

# textual may be absent: tests/maude-extract.py pulls only the needed names out of maude.py.
py() { HOME="$d/home" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$1"; }

assert_eq "agents, in order" "('Antigravity', 'Claude Code', 'Codex', 'Crush', 'GitHub Copilot CLI', 'Grok CLI', 'Kiro CLI', 'OpenCode', 'Perplexity CLI')" "$(py 'AGENTS')"
assert_eq "agent_display shortens Grok and GitHub Copilot, Kiro CLI keeps its name; Perplexity CLI -> Perplexity" "Grok|Kiro CLI|GH Copilot|Codex" "$(py '"|".join(agent_display(a) for a in ("Grok CLI", "Kiro CLI", "GitHub Copilot CLI", "Codex"))')"
assert_eq "binaries come from AGENT_BINARIES" "{'Claude Code': 'claude', 'Codex': 'codex', 'Antigravity': 'agy', 'Grok CLI': 'grok', 'Kiro CLI': 'kiro-cli', 'GitHub Copilot CLI': 'copilot', 'OpenCode': 'opencode', 'Crush': 'crush', 'Perplexity CLI': 'perplexity-tui.py'}" "$(py 'AGENT_BIN')"
assert_eq "tool file missing -> default" "Claude Code" "$(py 'read_tool()')"
assert_eq "save + read"       "Crush"       "$(py 'save_tool("Crush") or read_tool()')"
assert_eq "new agent saved"   "GitHub Copilot CLI" "$(py 'save_tool("GitHub Copilot CLI") or read_tool()')"
assert_eq "tool saved under ~/.maude/maude-tool" "GitHub Copilot CLI" "$(cat "$d/home/.maude/maude-tool")"
printf 'bogus\n' > "$d/home/.maude/maude-tool"
assert_eq "invalid -> default" "Claude Code" "$(py 'read_tool()')"
assert_eq "save invalid ignored" "bogus" "$(py 'save_tool("nope") or TOOL_FILE.read_text().strip()')"

# migration from the old ~/.maude-tool / ~/.maude-model (new file missing): value moved, old file removed
rm -rf "$d/home/.maude"
printf 'Kiro CLI\n' > "$d/home/.maude-tool"
assert_eq "tool migrated" "Kiro CLI" "$(py 'read_tool()')"
assert_eq "new tool file written" "Kiro CLI" "$(cat "$d/home/.maude/maude-tool")"
assert_eq "old tool file removed" "no" "$([[ -e "$d/home/.maude-tool" ]] && echo yes || echo no)"
printf 'Crush' > "$d/home/.maude-tool"
assert_eq "new file wins over old" "Kiro CLI" "$(py 'read_tool()')"
rm -f "$d/home/.maude-tool"
printf 'sonnet\n' > "$d/home/.maude-model"
assert_eq "model migrated" "('sonnet', '')" "$(py 'read_model_effort()')"
assert_eq "new model file written" "sonnet" "$(cat "$d/home/.maude/maude-model")"
assert_eq "old model file removed" "no" "$([[ -e "$d/home/.maude-model" ]] && echo yes || echo no)"
assert_eq "state dir is private" "700" "$(stat -c %a "$d/home/.maude")"
assert_eq "maude_dir returns the dir" "$d/home/.maude" "$(py 'str(maude_dir())')"
mkdir -p "$d/home-fresh"
assert_eq "maude_dir creates 0700" "700" "$(HOME="$d/home-fresh" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" 'maude_dir() and 0' >/dev/null; stat -c %a "$d/home-fresh/.maude")"

# maude-model is CLAUDE-ONLY: "<alias or claude-* id>[,<effort>]". Nothing saved = opus; an empty model field
# ("," or ",high") = Claude Code auto (no model word; an older maude.exe rejects the empty field and runs opus).
assert_eq "parse model,effort"  "('opus', 'high')"   "$(py 'parse_model_pref("opus,high")')"
assert_eq "parse model only"    "('haiku', '')"      "$(py 'parse_model_pref("haiku")')"
assert_eq "parse nothing -> opus (H1)" "('opus', '')" "$(py 'parse_model_pref("")')"
assert_eq "parse blank -> opus"  "('opus', '')"      "$(py 'parse_model_pref("  \n")')"
assert_eq "parse , -> auto"     "('auto', '')"       "$(py 'parse_model_pref(",")')"
assert_eq "parse ,high -> auto" "('auto', 'high')"   "$(py 'parse_model_pref(",high")')"
assert_eq "parse legacy auto"   "('auto', 'high')"   "$(py 'parse_model_pref("auto,high")')"
assert_eq "parse trailing comma" "('sonnet', '')"    "$(py 'parse_model_pref("sonnet,")')"
assert_eq "parse case/space"    "('fable', 'xhigh')" "$(py 'parse_model_pref(" fable , XHigh \n")')"
assert_eq "parse bad effort"    "('opus', '')"       "$(py 'parse_model_pref("opus,turbo")')"
assert_eq "parse claude-* id"   "('claude-opus-5-5', 'low')" "$(py 'parse_model_pref("claude-opus-5-5,low")')"
assert_eq "other agent's id is not Claude's" "('opus', 'max')" "$(py 'parse_model_pref("gpt-6.2-sol,max")')"
assert_eq "provider id is not Claude's"      "('opus', '')"    "$(py 'parse_model_pref("anthropic/claude-opus-5-5")')"
assert_eq "wrapper subcommand rejected"      "('opus', 'low')" "$(py 'parse_model_pref("update,low")')"
assert_eq "wrapper word default rejected"    "('opus', '')"    "$(py 'parse_model_pref("default")')"
assert_eq "parse bad model"     "('opus', 'max')"    "$(py 'parse_model_pref("bad model!,max")')"
assert_eq "parse injection"     "('opus', '')"       "$(py 'parse_model_pref("x;rm -rf /,$(id)")')"
assert_eq "parse leading dash"  "('opus', '')"       "$(py 'parse_model_pref("--yolo")')"
assert_eq "format with effort"  "opus,high"          "$(py 'format_model_pref("opus","high")')"
assert_eq "format auto effort"  ",high"              "$(py 'format_model_pref("auto","high")')"
assert_eq "format auto"         ","                  "$(py 'format_model_pref("auto","")')"
assert_eq "format default"      "opus"               "$(py 'format_model_pref("opus","")')"
assert_eq "format bad effort"   "opus"               "$(py 'format_model_pref("opus","zzz")')"
assert_eq "auto round trip"     "('auto', 'xhigh')"  "$(py 'parse_model_pref(format_model_pref("auto","xhigh"))')"
assert_eq "claude id saved"         "claude-opus-5-5" "$(py 'save_model("claude-opus-5-5") or MODEL_FILE.read_text()')"
assert_eq "other agent's id not saved in maude-model" "claude-opus-5-5" "$(py 'save_model("gpt-6.2-sol") or MODEL_FILE.read_text()')"
assert_eq "wrapper word not saved"  "claude-opus-5-5" "$(py 'save_model("update") or MODEL_FILE.read_text()')"
assert_eq "an old effort suffix is dropped by a save" "haiku"  "$(printf 'opus,high' > "$d/home/.maude/maude-model"; py 'save_model("haiku") or MODEL_FILE.read_text()')"
assert_eq "auto saved as empty field" ","   "$(py 'save_model("auto") or MODEL_FILE.read_text()')"
assert_eq "auto reads back"         "('auto', '')" "$(py 'read_model_effort()')"
printf 'zzz yyy,bogus' > "$d/home/.maude/maude-model"
assert_eq "bad file -> defaults" "('opus', '')" "$(py 'read_model_effort()')"
# undecodable / UTF-16 (PowerShell 5.1 redirection) / UTF-8-BOM files must not crash
printf '\377\376\377' > "$d/home/.maude/maude-model"
assert_eq "undecodable model file -> defaults" "('opus', '')" "$(py 'read_model_effort()')"
python3 -I -c 'import sys; open(sys.argv[1], "wb").write("fable,xhigh\r\n".encode("utf-16"))' "$d/home/.maude/maude-model"
assert_eq "UTF-16 BOM model file" "('fable', 'xhigh')" "$(py 'read_model_effort()')"
python3 -I -c 'import sys; open(sys.argv[1], "wb").write((chr(0xFEFF) + "sonnet,low").encode("utf-8"))' "$d/home/.maude/maude-model"
assert_eq "UTF-8 BOM model file" "('sonnet', 'low')" "$(py 'read_model_effort()')"
printf '\377\376' > "$d/home/.maude/maude-tool"
assert_eq "undecodable tool file -> default" "Claude Code" "$(py 'read_tool()')"
python3 -I -c 'import sys; open(sys.argv[1], "wb").write("Crush".encode("utf-16"))' "$d/home/.maude/maude-tool"
assert_eq "UTF-16 BOM tool file" "Crush" "$(py 'read_tool()')"
rm -f "$d/home/.maude/maude-model" "$d/home/.maude/maude-tool"
python3 -I -c 'import sys; open(sys.argv[1], "wb").write("haiku,high".encode("utf-16"))' "$d/home/.maude-model"
assert_eq "UTF-16 legacy file migrated" "('haiku', 'high')" "$(py 'read_model_effort()')"
assert_eq "UTF-16 legacy file removed" "no" "$([[ -e "$d/home/.maude-model" ]] && echo yes || echo no)"
printf '\377' > "$d/home/.maude-tool"; rm -f "$d/home/.maude/maude-tool"
assert_eq "undecodable legacy tool: no crash" "Claude Code" "$(py 'read_tool()')"
printf 'opus,high' > "$d/home/.maude/maude-model"
assert_eq "old-style file still read" "('opus', 'high')" "$(py 'read_model_effort()')"
assert_eq "no file -> Claude Code opus" "('opus', '')" "$(rm -f "$d/home/.maude/maude-model"; py 'read_model_effort()')"


# command lines per agent (model id + effort + resume)
assert_eq "claude auto: no model" "['claude', '--continue']"        "$(py 'tool_command("Claude Code","auto",False)')"
assert_eq "claude auto fresh"   "['claude']"                                            "$(py 'tool_command("Claude Code","auto",True)')"
assert_eq "claude resume"       "['claude', 'opus', '--continue']"  "$(py 'tool_command("Claude Code","opus",False)')"
assert_eq "claude fresh"        "['claude', 'haiku']"               "$(py 'tool_command("Claude Code","haiku",True)')"
assert_eq "claude full id"      "['claude', 'claude-opus-5-5']"     "$(py 'tool_command("Claude Code","claude-opus-5-5",True)')"
for bad in 'update' 'default' '--evil x' 'gpt-6.2-sol' 'opus\n' 'mcp' 'anthropic/claude-opus-5-5'; do
    assert_eq "claude never gets '$bad'" "['claude']" "$(py "tool_command('Claude Code','$bad',True)")"
done
assert_eq "codex resume"        "['codex', '-m', 'gpt-6.2-sol', 'resume', '--last']" "$(py 'tool_command("Codex","gpt-6.2-sol",False)')"
assert_eq "codex fresh auto"    "['codex']"                         "$(py 'tool_command("Codex","auto",True)')"
assert_eq "agy resume"          "['agy', '--model', 'gemini-4-neon', '-c']" "$(py 'tool_command("Antigravity","gemini-4-neon",False)')"
assert_eq "agy fresh auto"      "['agy']"                           "$(py 'tool_command("Antigravity","auto",True)')"
assert_eq "grok resume"         "['grok', '-m', 'grok-4.7', '-c']"  "$(py 'tool_command("Grok CLI","grok-4.7",False)')"
assert_eq "grok fresh auto"     "['grok']"                          "$(py 'tool_command("Grok CLI","auto",True)')"
assert_eq "kiro resume"         "['kiro-cli', 'chat', '--trust-all-tools', '--model', 'claude-opus-5.5', '--resume']" "$(py 'tool_command("Kiro CLI","claude-opus-5.5",False)')"
assert_eq "kiro auto resume"    "['kiro-cli', 'chat', '--trust-all-tools', '--resume']"  "$(py 'tool_command("Kiro CLI","auto",False)')"
assert_eq "copilot resume"      "['copilot', '--model', 'gpt-6.2-sol', '--continue']" "$(py 'tool_command("GitHub Copilot CLI","gpt-6.2-sol",False)')"
assert_eq "copilot fresh auto"  "['copilot']"                       "$(py 'tool_command("GitHub Copilot CLI","auto",True)')"
assert_eq "opencode resume"     "['opencode', '--model', 'anthropic/claude-sonnet-5-5', '--continue']" "$(py 'tool_command("OpenCode","anthropic/claude-sonnet-5-5",False)')"
assert_eq "opencode fresh auto" "['opencode']"                      "$(py 'tool_command("OpenCode","auto",True)')"
assert_eq "crush resume"        "['crush', '--model', 'openai/gpt-6.2-sol', '--continue']" "$(py 'tool_command("Crush","openai/gpt-6.2-sol",False)')"
assert_eq "crush fresh auto"    "['crush']"                         "$(py 'tool_command("Crush","auto",True)')"
assert_eq "id with newline is not a model" "['codex']"              "$(py 'tool_command("Codex","gpt-6.2-sol\n",True)')"

# default model when nothing is saved (H1): Claude Code opus, every other agent auto
assert_eq "default Claude Code"  "opus"  "$(py 'default_model("Claude Code")')"
assert_eq "default Codex"        "auto"  "$(py 'default_model("Codex")')"
assert_eq "new user starts on Claude Code opus" "('Claude Code', 'opus')" "$(py 'initial_selection(read_tool(), read_model(), read_agent_models())')"
assert_eq "Claude Code explicit auto kept"      "('Claude Code', 'auto')" "$(py 'initial_selection("Claude Code", "auto", {})')"
assert_eq "Claude Code unknown model -> opus"   "('Claude Code', 'opus')" "$(py 'initial_selection("Claude Code", "sonnet-x", {})')"
assert_eq "other agent: nothing saved -> auto"  "('Codex', 'auto')"       "$(py 'initial_selection("Codex", "opus", {})')"
assert_eq "other agent: remembered id kept"     "('Codex', 'gpt-6.2-sol')" "$(py 'initial_selection("Codex", "opus", {"Codex": "gpt-6.2-sol"})')"
assert_eq "other agent: remembered id gone -> auto" "('Codex', 'auto')"    "$(py 'initial_selection("Codex", "opus", {"Codex": "gone"})')"
assert_eq "model memory: Claude Code -> maude-model" "opus" "$(py 'remember_model("Claude Code", "opus") or recall_model("Claude Code")')"
assert_eq "model memory: Codex -> agent-models"      "gpt-6.2-sol" "$(py 'remember_model("Codex", "gpt-6.2-sol") or recall_model("Codex")')"
assert_eq "Claude Code is never in agent-models.json" "{'Codex': 'gpt-6.2-sol'}" "$(py 'save_agent_model("Claude Code", "opus") or read_agent_models()')"
assert_eq "maude-model has no other agent's id"       "opus" "$(cat "$d/home/.maude/maude-model")"

# failure handling: a normal quit is not a failure; a failed resume is retried once (model or not); the note names what was passed
for code in 0 130 3221225786 -1073741510 -2 -15; do
    assert_eq "exit code $code is a normal quit" "True" "$(py "agent_quit_normally($code)")"
    assert_eq "exit code $code: no retry"        "False" "$(py "agent_retry_fresh('Codex', False, $code)")"
done
for code in 1 2 3 137 143 255 3221225477; do
    assert_eq "exit code $code is a failure"     "False" "$(py "agent_quit_normally($code)")"
done
assert_eq "retry: Codex resume, failed"        "True"  "$(py 'agent_retry_fresh("Codex", False, 1)')"
assert_eq "retry: Kiro resume, failed"         "True"  "$(py 'agent_retry_fresh("Kiro CLI", False, 2)')"
assert_eq "retry ignores the model"            "True"  "$(py 'agent_retry_fresh("GitHub Copilot CLI", False, 1)')"
assert_eq "no retry when it was fresh"         "False" "$(py 'agent_retry_fresh("Codex", True, 1)')"
assert_eq "no retry for Claude Code"           "False" "$(py 'agent_retry_fresh("Claude Code", False, 1)')"
assert_eq "no retry for Crush"                 "False" "$(py 'agent_retry_fresh("Crush", False, 1)')"
assert_eq "exit note, model passed"            "Kiro CLI exited with code 3. A model (claude-opus-5.5) was passed: if that is the problem, try Model: auto. Press Enter to go back. " "$(py 'agent_exit_note("Kiro CLI","claude-opus-5.5",3)')"
assert_eq "exit note, auto"                    "Codex exited with code 1. Press Enter to go back. " "$(py 'agent_exit_note("Codex","auto",1)')"

# kiro_login: browser sign-in (kiro-wsl) in the sandbox unless the device code box is ticked; fakes, no network, $HOME is under "$d".
kl() {
  local k; k=$(mktemp -d "$d/kl.XXXX")
  py 'exec("""
import io
from types import SimpleNamespace as R
b = Path("'"$k"'")
(b / "WSLInterop").touch()
good = b"#!/bin/sh"
KIRO_WSL_SHA256 = hashlib.sha256(good).hexdigest()
case, calls, said = "'"$1"'", [], []
hand = b / ".local" / "bin" / "kiro-wsl"
mine = b / ".local" / "lib" / "maude" / ("kiro-wsl-" + KIRO_WSL_SHA256[:8])
if case == "hand":
    hand.parent.mkdir(parents=True); hand.write_bytes(b"own"); hand.chmod(0o755)
if case in ("nointerop", "shimnoint"): (b / "WSLInterop").unlink()
shimrun = []
if case == "macos": IS_MAC = True
shimtxt = []
def run(argv, env=None, **kw):
    wsl = os.path.basename(argv[0]).startswith("kiro-wsl")
    a = ("kiro-wsl" if wsl else os.path.basename(argv[0])) + " " + " ".join(argv[1:])
    if wsl:
        d0 = env["PATH"].split(os.pathsep)[0]
        shimtxt.append(open(os.path.join(d0, "wslview")).read())
        if case == "shimrun":
            bs, nl = chr(92), chr(10)
            u = "http://x/a" + chr(27) + "[31m" + bs + "n" + bs + "x b"
            r = subprocess.run([os.path.join(d0, "wslview"), u], capture_output=True, text=True, start_new_session=True)
            want = "Open this link in your Windows browser: http://x/a[31m" + bs + "n" + bs + "xb" + nl + "If the page cannot connect, press Ctrl+C for a device code." + nl
            shimrun.append("%s %s %s" % (r.stderr == want, r.returncode, chr(27) in r.stderr))
        a += " shim" if os.access(os.path.join(d0, "wslview"), os.X_OK) else " noshim"
    calls.append(a)
    if case == "sigint": calls.append(str(signal.getsignal(signal.SIGINT) is signal.default_int_handler))
    if argv[0] == str(hand): calls.append("hand")
    if case.startswith("ctrlc") and wsl: raise KeyboardInterrupt
    return R(returncode=1 if case == "fails" and wsl else 0)
drv = b / "drv"
if case == "homemnt":
    r = drv / "Windows" / "System32" / "rundll32.exe"; r.parent.mkdir(parents=True); r.write_bytes(b""); r.chmod(0o755)
nopath = case in ("norundll", "homemnt", "nointerop", "shimprint")  # shimnoint and shimrun: rundll32.exe found (a path that does not exist)
kiro_login("/x/kiro-cli", {"PATH": "/bin"}, say=said.append, device_flow=(True if case == "device" else False), run=run, binfmt=b, home=b, drives=[drv],
    which=lambda n: "/w/rundll32.exe" if n == "rundll32.exe" and not nopath else ("/usr/local/bin/wslview" if n == "wslview" else None),
    urlopen=lambda u, timeout: io.BytesIO(b"evil" if case == "badhash" else good))
""") or (" / ".join(said) if case == "ctrlc-said" else shimrun[0] if case == "shimrun" else ("%s %s" % ("Open this link in your Windows browser:" in shimtxt[0], "FileProtocolHandler" in shimtxt[0]) if case.startswith("shim") else "|".join(calls) + " " + str(mine.exists())))'
}
dev="kiro-cli login --use-device-flow"
assert_eq "kiro login: no interop -> still kiro-wsl with a shim" "kiro-wsl login shim|kiro-cli whoami True" "$(kl nointerop)"
assert_eq "kiro login: box ticked -> device flow only" "$dev False" "$(kl device)"
assert_eq "kiro login: shim without rundll32.exe prints the link, opens nothing" "True False" "$(kl shimprint)"
assert_eq "kiro login: shim, rundll32.exe found but interop off: no rundll32 call" "True False" "$(kl shimnoint)"
assert_eq "kiro login: shim run with ESC and backslashes in the URL: plain text, both lines, exit 0, failing rundll32 ignored" "True 0 False" "$(kl shimrun)"
assert_eq "kiro login: shim with rundll32.exe prints the link and opens it" "True True" "$(kl shimopen)"
assert_eq "kiro login: interop on -> kiro-wsl with a wslview shim" "kiro-wsl login shim|kiro-cli whoami True" "$(kl ok)"
assert_eq "kiro login: kiro-wsl fails -> device flow" "kiro-wsl login shim|$dev True" "$(kl fails)"
assert_eq "kiro login: wrong hash -> not written, not run" "$dev False" "$(kl badhash)"
assert_eq "kiro login: macOS unchanged" "$dev False" "$(kl macos)"
assert_eq "kiro login: hand-installed kiro-wsl preferred, nothing downloaded" "kiro-wsl login shim|hand|kiro-cli whoami False" "$(kl hand)"
assert_eq "kiro login: Ctrl+C -> device flow" "kiro-wsl login shim|$dev True" "$(kl ctrlc)"
assert_eq "kiro login: Ctrl+C is ours during the login child only (the TUI is not quit)" "kiro-wsl login shim|False|kiro-cli whoami|True True" "$(kl sigint)"
assert_eq "kiro login: no rundll32.exe reachable -> kiro-wsl with a printing shim" "kiro-wsl login shim|kiro-cli whoami True" "$(kl norundll)"
assert_eq "kiro login: rundll32.exe on the user's own drive mount -> kiro-wsl with our shim" "kiro-wsl login shim|kiro-cli whoami True" "$(kl homemnt)"
assert_eq "kiro login: Ctrl+C messages" "Signing in with the browser. Press Ctrl+C to use the device code instead. / The browser sign-in did not work (cancelled). Using the device code flow." "$(kl ctrlc-said)"

# link_kiro_skills: four cases with a fake HOME (cleanup targets "$d" only).
source "${SCRIPT_DIR}/../light/lib/cli-tools.sh"
lk() { ( HOME="$d/h"; link_kiro_skills ); }
want="$d/h/.claude/skills"
rm -rf "$d/h"; mkdir -p "$d/h/.claude/skills"
lk
assert_eq "missing -> linked" "$want" "$(readlink "$d/h/.kiro/skills")"
lk
assert_eq "right link kept" "$want" "$(readlink "$d/h/.kiro/skills")"
assert_eq "no backup for right link" "0" "$(ls -d "$d"/h/.kiro/skills.bak.* 2>/dev/null | wc -l)"
rm "$d/h/.kiro/skills"; mkdir "$d/h/.kiro/skills"; echo x > "$d/h/.kiro/skills/keep"
lk
assert_eq "real dir -> linked" "$want" "$(readlink "$d/h/.kiro/skills")"
assert_eq "real dir moved aside" "x" "$(cat "$d"/h/.kiro/skills.bak.*/keep)"
rm -rf "$d/h/.kiro"; mkdir -p "$d/h/.kiro"; ln -s /elsewhere "$d/h/.kiro/skills"
lk
assert_eq "wrong link -> relinked" "$want" "$(readlink "$d/h/.kiro/skills")"
assert_eq "wrong link kept as backup" "/elsewhere" "$(readlink "$d"/h/.kiro/skills.bak.*)"
# macOS gate for --continue: _mac_has_claude_sessions (conservative; True when unsure). Fake HOME per case under mktemp.
ms() {
  local h; h=$(mktemp -d)
  local code='
import tempfile, shutil, os, re
from pathlib import Path
case = "'"$1"'"
t = tempfile.mkdtemp()
try:
    pdir = os.path.join(t, "proj"); os.makedirs(pdir)
    folder = Path(pdir)
    enc = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(pdir))
    cfg = os.path.join(t, "cfg")
    def mk(base, name, fn):
        os.makedirs(os.path.join(base, "projects", name)); open(os.path.join(base, "projects", name, fn), "w").close()
    env = {"CLAUDE_CONFIG_DIR": cfg}
    if case == "match": mk(cfg, enc, "s.jsonl")
    elif case == "upper": mk(cfg, enc.upper(), "s.jsonl")
    elif case == "nojsonl": mk(cfg, enc, "x.txt")
    elif case == "noprojects": pass
    elif case == "long": folder = Path(t) / ("a" * 250)
    elif case == "nonbmp": folder = Path(t) / chr(0x1F600)
    elif case == "envnone": env = None; mk(os.path.join(str(Path.home()), ".claude"), enc, "s.jsonl")
    elif case == "envnone-empty": env = None
    elif case == "cfgother": mk(os.path.join(str(Path.home()), ".claude"), enc, "s.jsonl")
    elif case == "dirname": env["CLAUDE_CODE_PROJECT_DIR_NAME"] = "custom"
    elif case == "error": env = {"CLAUDE_CONFIG_DIR": 5}
    res = _mac_has_claude_sessions(folder, env)
finally:
    shutil.rmtree(t)
res'
  HOME="$h" env -u CLAUDE_CONFIG_DIR -u CLAUDE_CODE_PROJECT_DIR_NAME python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$code"
  rm -rf "$h"
}
assert_eq "mac sessions: matching jsonl (CLAUDE_CONFIG_DIR) -> True" "True" "$(ms match)"
assert_eq "mac sessions: dir name case differs -> True" "True" "$(ms upper)"
assert_eq "mac sessions: dir without jsonl -> False" "False" "$(ms nojsonl)"
assert_eq "mac sessions: no projects dir -> False" "False" "$(ms noprojects)"
assert_eq "mac sessions: long path -> True" "True" "$(ms long)"
assert_eq "mac sessions: character above U+FFFF -> True" "True" "$(ms nonbmp)"
assert_eq "mac sessions: env=None reads ~/.claude -> True" "True" "$(ms envnone)"
assert_eq "mac sessions: env=None, no sessions -> False" "False" "$(ms envnone-empty)"
assert_eq "mac sessions: CLAUDE_CONFIG_DIR wins over ~/.claude -> False" "False" "$(ms cfgother)"
assert_eq "mac sessions: CLAUDE_CODE_PROJECT_DIR_NAME set -> True" "True" "$(ms dirname)"
assert_eq "mac sessions: error -> True" "True" "$(ms error)"

# -- Agents are installed and updated when they are opened (once per 7 days, stamps in ~/.maude/agent-updates.json) --
assert_eq "due: never recorded"            "True"  "$(py 'agent_update_due(None, 1000000)')"
assert_eq "due: 6 days ago -> not due"      "False" "$(py 'agent_update_due(1000000 - 6*86400, 1000000)')"
assert_eq "due: exactly 7 days -> due"      "True"  "$(py 'agent_update_due(1000000 - 7*86400, 1000000)')"
assert_eq "due: 30 days -> due"             "True"  "$(py 'agent_update_due(1000000 - 30*86400, 1000000)')"
assert_eq "due: stamp in the future -> due" "True"  "$(py 'agent_update_due(1000000 + 5, 1000000)')"
assert_eq "due: garbage stamps -> due"      "True"  "$(py 'agent_update_due("x", 1000000) and agent_update_due(True, 1000000)')"
assert_eq "prompt: never"  "Check for a Codex update? (never checked) [Y/n] " "$(py 'agent_update_prompt("Codex", None, 1000000)')"
assert_eq "prompt: days"   "Check for a Kiro CLI update? (last checked 12 days ago) [Y/n] " "$(py 'agent_update_prompt("Kiro CLI", 1000000 - 12*86400 - 5, 1000000)')"
assert_eq "prompt: 1 day"  "Check for a Grok update? (last checked 1 day ago) [Y/n] " "$(py 'agent_update_prompt("Grok CLI", 1000000 - 86400, 1000000)')"
rm -rf "$d/home/.maude"
assert_eq "read: no file -> {}" "{}" "$(py 'read_agent_updates()')"
assert_eq "record + read" "{'Codex': 1000000}" "$(py 'record_agent_update("Codex", 1000000) or read_agent_updates()')"
assert_eq "record keeps the others" "{'Codex': 1000000, 'Crush': 5}" "$(py 'record_agent_update("Crush", 5) or read_agent_updates()')"
assert_eq "stamp file format" '{"Codex": 1000000, "Crush": 5}' "$(python3 -c 'import json,sys;print(json.dumps(json.load(open(sys.argv[1])),sort_keys=True))' "$d/home/.maude/agent-updates.json")"
assert_eq "state dir stays private" "700" "$(stat -c %a "$d/home/.maude")"
printf 'not json' > "$d/home/.maude/agent-updates.json"
assert_eq "read: corrupt -> {}" "{}" "$(py 'read_agent_updates()')"
assert_eq "record over a corrupt file" "{'Codex': 7}" "$(py 'record_agent_update("Codex", 7) or read_agent_updates()')"
OFFER='
calls = []
asked = []
def up(t): calls.append(t)
def mk(a):
    def ask(q):
        asked.append(q)
        if isinstance(a, BaseException): raise a
        return a
    return ask
'
rm -f "$d/home/.maude/agent-updates.json"
assert_eq "offer: yes, due -> updates and stamps" "(['Codex'], 1, {'Codex': 2000000})" "$(py "$OFFER
offer_agent_update('Codex', up, ask=mk('y'), now=2000000)
(calls, len(asked), read_agent_updates())")"
assert_eq "offer: 3 days later -> no question" "([], 0)" "$(py "$OFFER
offer_agent_update('Codex', up, ask=mk('y'), now=2000000 + 3*86400)
(calls, len(asked))")"
assert_eq "offer: no, due -> no update, but stamped" "([], 1, {'Codex': 2000000, 'Grok CLI': 3000000})" "$(py "$OFFER
offer_agent_update('Grok CLI', up, ask=mk('n'), now=3000000)
(calls, len(asked), read_agent_updates())")"
assert_eq "offer: Enter = yes" "['Crush']" "$(py "$OFFER
offer_agent_update('Crush', up, ask=mk(''), now=9000000)
calls")"
assert_eq "offer: Ctrl+C at the question = no, stamped" "([], {'OpenCode': 9000000})" "$(py "$OFFER
import os
os.unlink(AGENT_UPDATES_FILE)
offer_agent_update('OpenCode', up, ask=mk(KeyboardInterrupt()), now=9000000)
(calls, read_agent_updates())")"
assert_eq "offer: failing update never raises, stamped, says why" "(1, {'Kiro CLI': 5000000})" "$(py "$OFFER
import os
os.unlink(AGENT_UPDATES_FILE)
msgs = []
def bad(t): raise RuntimeError('boom')
offer_agent_update('Kiro CLI', bad, ask=mk('y'), say=msgs.append, now=5000000)
(len(msgs), read_agent_updates())")"
assert_eq "offer: Claude Code never asks" "([], 0)" "$(py "$OFFER
offer_agent_update('Claude Code', up, ask=mk('y'), now=9e9)
(calls, len(asked))")"
assert_eq "offer: dialog answer yes -> updates, never asks" "(['Codex'], 0)" "$(py "$OFFER
offer_agent_update('Codex', up, ask=mk('n'), now=9000000, answer=True)
(calls, len(asked))")"
assert_eq "offer: dialog answer no -> no update, never asks, even if due" "([], 0)" "$(py "$OFFER
offer_agent_update('Codex', up, ask=mk('y'), now=9e9, answer=False)
(calls, len(asked))")"
assert_eq "question: installed + never checked" "Check for a Codex update? (never checked)" "$(py 'record_agent_update("Grok CLI", 1) or agent_update_question("Codex", now=9000000, installed=True)')"
assert_eq "question: not installed -> None" "None" "$(py 'agent_update_question("Codex", now=9000000, installed=False)')"
assert_eq "question: checked 3 days ago -> None" "None" "$(py 'record_agent_update("Codex", 9000000 - 3*86400) or agent_update_question("Codex", now=9000000, installed=True)')"
assert_eq "question: Claude Code -> None" "None" "$(py 'agent_update_question("Claude Code", now=9e9, installed=True)')"
assert_eq "question: lookup error -> None (console decides)" "None" "$(py 'agent_update_question("Nope", now=9e9)')"
assert_eq "install offer: Enter -> runs and stamps" "(True, 'Codex is not installed. Install it now? [Y/n] ', True)" "$(py "
qs = []
ok = sandbox_install_agent('Codex', ask=lambda q: qs.append(q) or '', say=print, run=lambda t, say=print: True)
(ok, qs[0], 'Codex' in read_agent_updates())")"
assert_eq "install offer: declined -> False, nothing run" "False" "$(py "sandbox_install_agent('Codex', ask=lambda q: 'n', run=lambda t, say=print: 1/0)")"
assert_eq "install offer: failed install -> False" "False" "$(py "sandbox_install_agent('Codex', ask=lambda q: 'y', say=lambda m: None, run=lambda t, say=print: False)")"
assert_eq "every non-Claude agent has a lib function" "[]" "$(py "[a for a in AGENTS if a not in (DEFAULT_TOOL, PPLX_AGENT) and a not in AGENT_LIB]")"

# ── Perplexity CLI ──
assert_eq "Perplexity CLI display name" "Perplexity" "$(py 'agent_display("Perplexity CLI")')"
assert_eq "Perplexity CLI command, auto model, resume" "['perplexity-tui.py', '--continue']" "$(py 'tool_command("Perplexity CLI", "auto", False)')"
assert_eq "Perplexity CLI command, model, fresh" "['perplexity-tui.py', '--model', 'sonar-pro']" "$(py 'tool_command("Perplexity CLI", "sonar-pro", True)')"
assert_eq "Perplexity CLI default model is auto" "auto" "$(py 'default_model("Perplexity CLI")')"
assert_eq "Perplexity CLI models" "['auto', 'sonar', 'sonar pro', 'reasoning', 'deep res']" "$(py '[l for l, _ in agent_models("Perplexity CLI")]')"
assert_eq "Settings table labels Kiro CLI and Perplexity CLI in full" "[('Kiro CLI', 'Kiro CLI'), ('Perplexity CLI', 'Perplexity CLI')]" "$(py '[r for r in USAGE_AGENTS if r[0] in ("Kiro CLI", "Perplexity CLI")]')"
assert_eq "no weekly update question for Perplexity CLI" "None" "$(py 'agent_update_question("Perplexity CLI", 10**9, installed=True)')"

# ── sandbox_agent_path: ~/.local/bin wins for agents the updater manages there ──
sp="$(mktemp -d)"; mkdir -p "$sp/home/.local/bin" "$sp/early"
printf '#!/bin/sh\n' > "$sp/home/.local/bin/codex"; chmod +x "$sp/home/.local/bin/codex"
printf '#!/bin/sh\n' > "$sp/home/.local/bin/opencode"; chmod +x "$sp/home/.local/bin/opencode"
assert_eq "sandbox path: ~/.local/bin/codex beats an earlier PATH copy" "$sp/home/.local/bin/codex" "$(py "sandbox_agent_path('codex', home='$sp/home', which=lambda b: '$sp/early/codex')")"
assert_eq "sandbox path: no ~/.local/bin copy -> PATH" "$sp/early/grok" "$(py "sandbox_agent_path('grok', home='$sp/home', which=lambda b: '$sp/early/grok')")"
assert_eq "sandbox path: agent not in the tuple -> PATH even with a file" "$sp/early/opencode" "$(py "sandbox_agent_path('opencode', home='$sp/home', which=lambda b: '$sp/early/opencode')")"
printf '#!/bin/sh\n' > "$sp/home/.local/bin/grok"; chmod -x "$sp/home/.local/bin/grok"
assert_eq "sandbox path: non-executable ~/.local/bin file -> PATH" "$sp/early/grok" "$(py "sandbox_agent_path('grok', home='$sp/home', which=lambda b: '$sp/early/grok')")"
mkdir -p "$sp/home/bin" "$sp/nvm/node_modules/.bin"
sw() { py "
import io, contextlib
f = io.StringIO()
with contextlib.redirect_stdout(f):
    $1
f.getvalue().count('Note:')"; }
assert_eq "shadow note: npm copy earlier on PATH -> printed" "1" "$(sw "_warn_shadow('codex', '$sp/home/.local/bin/codex', which=lambda b: '$sp/nvm/node_modules/.bin/codex', home='$sp/home')")"
assert_contains "shadow note names the npm package" "npm uninstall -g @openai/codex" "$(py "
import io, contextlib
f = io.StringIO()
with contextlib.redirect_stdout(f):
    _warn_shadow('codex', '$sp/home/.local/bin/codex', which=lambda b: '$sp/nvm/node_modules/.bin/codex', home='$sp/home')
f.getvalue()")"
assert_eq "shadow note: copy in ~/bin -> silent" "0" "$(sw "_warn_shadow('codex', '$sp/home/.local/bin/codex', which=lambda b: '$sp/home/bin/codex', home='$sp/home')")"
assert_eq "shadow note: same file -> silent" "0" "$(sw "_warn_shadow('codex', '$sp/home/.local/bin/codex', which=lambda b: '$sp/home/.local/bin/codex', home='$sp/home')")"
assert_eq "shadow note: once per binary" "1" "$(sw "[_warn_shadow('codex', '$sp/home/.local/bin/codex', which=lambda b: '$sp/early/codex', home='$sp/home') for _ in range(3)]")"
rm -rf "$sp"

suite_summary
