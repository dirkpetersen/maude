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

assert_eq "agents, in order" "('Claude Code', 'Codex', 'Antigravity', 'Grok CLI', 'Kiro CLI', 'GitHub Copilot CLI', 'OpenCode', 'Crush')" "$(py 'AGENTS')"
assert_eq "agent_display shortens the three CLI names" "Grok|Kiro|GH Copilot|Codex" "$(py '"|".join(agent_display(a) for a in ("Grok CLI", "Kiro CLI", "GitHub Copilot CLI", "Codex"))')"
assert_eq "binaries come from AGENT_BINARIES" "{'Claude Code': 'claude', 'Codex': 'codex', 'Antigravity': 'agy', 'Grok CLI': 'grok', 'Kiro CLI': 'kiro-cli', 'GitHub Copilot CLI': 'copilot', 'OpenCode': 'opencode', 'Crush': 'crush'}" "$(py 'AGENT_BIN')"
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
assert_eq "save model keeps effort" "haiku,low" "$(py 'save_effort("low") or save_model("haiku") or MODEL_FILE.read_text()')"
assert_eq "save effort keeps model" "haiku,max" "$(py 'save_effort("max") or MODEL_FILE.read_text()')"
assert_eq "effort back to default"  "haiku"     "$(py 'save_effort("") or MODEL_FILE.read_text()')"
assert_eq "invalid effort ignored"  "haiku"     "$(py 'save_effort("bogus") or MODEL_FILE.read_text()')"
assert_eq "claude id saved"         "claude-opus-5-5" "$(py 'save_model("claude-opus-5-5") or MODEL_FILE.read_text()')"
assert_eq "other agent's id not saved in maude-model" "claude-opus-5-5" "$(py 'save_model("gpt-6.2-sol") or MODEL_FILE.read_text()')"
assert_eq "wrapper word not saved"  "claude-opus-5-5" "$(py 'save_model("update") or MODEL_FILE.read_text()')"
assert_eq "auto saved as empty field" ",high"   "$(py 'save_effort("high") or save_model("auto") or MODEL_FILE.read_text()')"
assert_eq "auto reads back"         "('auto', 'high')" "$(py 'read_model_effort()')"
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

# effort flags: Claude Code, Antigravity and Kiro CLI --effort; Codex -c model_reasoning_effort= (max -> xhigh); none elsewhere
assert_eq "effort args"         "['--effort', 'high']" "$(py 'effort_args("high")')"
assert_eq "effort args default" "[]"                   "$(py 'effort_args("")')"
assert_eq "effort args invalid" "[]"                   "$(py 'effort_args("x; id")')"
assert_eq "effort args codex"   "['-c', 'model_reasoning_effort=xhigh']" "$(py 'effort_args("xhigh","Codex")')"
assert_eq "codex has no max: max -> xhigh" "['-c', 'model_reasoning_effort=xhigh']" "$(py 'effort_args("max","Codex")')"
assert_eq "codex medium"        "['-c', 'model_reasoning_effort=medium']" "$(py 'effort_args("medium","Codex")')"
assert_eq "effort args agy"     "['--effort', 'max']"  "$(py 'effort_args("max","Antigravity")')"
assert_eq "effort args kiro"    "['--effort', 'max']"  "$(py 'effort_args("max","Kiro CLI")')"
assert_eq "effort args copilot" "[]"                   "$(py 'effort_args("max","GitHub Copilot CLI")')"
assert_eq "effort args grok"    "[]"                   "$(py 'effort_args("max","Grok CLI")')"
assert_eq "effort agents"       "('Claude Code', 'Codex', 'Antigravity', 'Kiro CLI')" "$(py 'EFFORT_AGENTS')"

# command lines per agent (model id + effort + resume)
assert_eq "claude + effort"     "['claude', 'opus', '--effort', 'high', '--continue']" "$(py 'tool_command("Claude Code","opus",False,"high")')"
assert_eq "claude fresh effort" "['claude', 'opus', '--effort', 'max']"                 "$(py 'tool_command("Claude Code","opus",True,"max")')"
assert_eq "claude auto: no model" "['claude', '--effort', 'high', '--continue']"        "$(py 'tool_command("Claude Code","auto",False,"high")')"
assert_eq "claude auto fresh"   "['claude']"                                            "$(py 'tool_command("Claude Code","auto",True)')"
assert_eq "claude resume"       "['claude', 'opus', '--continue']"  "$(py 'tool_command("Claude Code","opus",False)')"
assert_eq "claude fresh"        "['claude', 'haiku']"               "$(py 'tool_command("Claude Code","haiku",True)')"
assert_eq "claude full id"      "['claude', 'claude-opus-5-5']"     "$(py 'tool_command("Claude Code","claude-opus-5-5",True)')"
for bad in 'update' 'default' '--evil x' 'gpt-6.2-sol' 'opus\n' 'mcp' 'anthropic/claude-opus-5-5'; do
    assert_eq "claude never gets '$bad'" "['claude']" "$(py "tool_command('Claude Code','$bad',True)")"
done
assert_eq "codex resume"        "['codex', '-m', 'gpt-6.2-sol', '-c', 'model_reasoning_effort=high', 'resume', '--last']" "$(py 'tool_command("Codex","gpt-6.2-sol",False,"high")')"
assert_eq "codex fresh auto"    "['codex']"                         "$(py 'tool_command("Codex","auto",True)')"
assert_eq "codex max -> xhigh"  "['codex', '-c', 'model_reasoning_effort=xhigh']" "$(py 'tool_command("Codex","auto",True,"max")')"
assert_eq "agy resume"          "['agy', '--model', 'gemini-4-neon', '--effort', 'low', '-c']" "$(py 'tool_command("Antigravity","gemini-4-neon",False,"low")')"
assert_eq "agy fresh auto"      "['agy']"                           "$(py 'tool_command("Antigravity","auto",True)')"
assert_eq "grok resume"         "['grok', '-m', 'grok-4.7', '-c']"  "$(py 'tool_command("Grok CLI","grok-4.7",False,"high")')"
assert_eq "grok fresh auto"     "['grok']"                          "$(py 'tool_command("Grok CLI","auto",True)')"
assert_eq "kiro resume"         "['kiro-cli', 'chat', '--model', 'claude-opus-5.5', '--resume']" "$(py 'tool_command("Kiro CLI","claude-opus-5.5",False)')"
assert_eq "kiro effort"         "['kiro-cli', 'chat', '--model', 'claude-opus-5.5', '--effort', 'low', '--resume']" "$(py 'tool_command("Kiro CLI","claude-opus-5.5",False,"low")')"
assert_eq "kiro auto resume"    "['kiro-cli', 'chat', '--resume']"  "$(py 'tool_command("Kiro CLI","auto",False)')"
assert_eq "kiro fresh"          "['kiro-cli', 'chat', '--effort', 'max']" "$(py 'tool_command("Kiro CLI","auto",True,"max")')"
assert_eq "copilot resume"      "['copilot', '--model', 'gpt-6.2-sol', '--continue']" "$(py 'tool_command("GitHub Copilot CLI","gpt-6.2-sol",False,"max")')"
assert_eq "copilot fresh auto"  "['copilot']"                       "$(py 'tool_command("GitHub Copilot CLI","auto",True)')"
assert_eq "opencode resume"     "['opencode', '--model', 'anthropic/claude-sonnet-5-5', '--continue']" "$(py 'tool_command("OpenCode","anthropic/claude-sonnet-5-5",False)')"
assert_eq "opencode fresh auto" "['opencode']"                      "$(py 'tool_command("OpenCode","auto",True)')"
assert_eq "crush resume"        "['crush', '--model', 'openai/gpt-6.2-sol', '--continue']" "$(py 'tool_command("Crush","openai/gpt-6.2-sol",False)')"
assert_eq "crush fresh auto"    "['crush']"                         "$(py 'tool_command("Crush","auto",True)')"
assert_eq "id with newline is not a model" "['codex']"              "$(py 'tool_command("Codex","gpt-6.2-sol\n",True)')"

# default model when nothing is saved (H1): Claude Code opus, every other agent auto
assert_eq "default Claude Code"  "opus"  "$(py 'default_model("Claude Code")')"
assert_eq "default Codex"        "auto"  "$(py 'default_model("Codex")')"
assert_eq "new user starts on Claude Code opus" "('Claude Code', 'opus')" "$(py 'initial_selection(read_tool(), read_model(), read_agent_models(), {"native_only_approved": False}, False)')"
assert_eq "Claude Code explicit auto kept"      "('Claude Code', 'auto')" "$(py 'initial_selection("Claude Code", "auto", {}, {}, False)')"
assert_eq "Claude Code unknown model -> opus"   "('Claude Code', 'opus')" "$(py 'initial_selection("Claude Code", "sonnet-x", {}, {}, False)')"
assert_eq "other agent: nothing saved -> auto"  "('Codex', 'auto')"       "$(py 'initial_selection("Codex", "opus", {}, {}, False)')"
assert_eq "other agent: remembered id kept"     "('Codex', 'gpt-6.2-sol')" "$(py 'initial_selection("Codex", "opus", {"Codex": "gpt-6.2-sol"}, {}, False)')"
assert_eq "other agent: remembered id gone -> auto" "('Codex', 'auto')"    "$(py 'initial_selection("Codex", "opus", {"Codex": "gone"}, {}, False)')"
assert_eq "restricted start: Kiro, its own model" "('Kiro CLI', 'claude-opus-5.5')" "$(py 'initial_selection("Claude Code", "opus", {"Kiro CLI": "claude-opus-5.5", "Claude Code": "x"}, {"native_only_approved": True}, True)')"
assert_eq "restricted start writes nothing"     "no" "$(mkdir -p "$d/h2"; HOME="$d/h2" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" 'initial_selection("Codex", "opus", {}, {"native_only_approved": True}, True)' >/dev/null; [[ -e "$d/h2/.maude" ]] && echo yes || echo no)"
assert_eq "sandbox: no restriction"             "('Codex', 'auto')"        "$(py 'initial_selection("Codex", "opus", {}, {"native_only_approved": True}, False)')"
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
assert_eq "exit note, model + thinking"        "Kiro CLI exited with code 3. A model (claude-opus-5.5) and Thinking (high) were passed: if that is the problem, try Model: auto / Thinking: auto. Press Enter to go back. " "$(py 'agent_exit_note("Kiro CLI","claude-opus-5.5",3,"high")')"
assert_eq "exit note, thinking only (agy)"     "Antigravity exited with code 1. Thinking (low) was passed: if that is the problem, try Thinking: auto. Press Enter to go back. " "$(py 'agent_exit_note("Antigravity","auto",1,"low")')"
assert_eq "exit note, thinking not for Copilot" "GitHub Copilot CLI exited with code 1. Press Enter to go back. " "$(py 'agent_exit_note("GitHub Copilot CLI","auto",1,"high")')"
assert_eq "exit note, auto"                    "Codex exited with code 1. Press Enter to go back. " "$(py 'agent_exit_note("Codex","auto",1)')"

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
assert_eq "prompt: days"   "Check for a Kiro update? (last checked 12 days ago) [Y/n] " "$(py 'agent_update_prompt("Kiro CLI", 1000000 - 12*86400 - 5, 1000000)')"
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
assert_eq "every non-Claude agent has a lib function" "[]" "$(py "[a for a in AGENTS if a != DEFAULT_TOOL and a not in AGENT_LIB]")"

suite_summary
