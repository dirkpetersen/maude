#!/usr/bin/env bash
# tests/test-claude-launch.sh - Maude starts Claude Code itself (light/maude.py claude_launch), no dok wrapper.
# Migration proof: a sandbox user with a Foundry clauderc gets the argv model, env and ~/.claude.json approval the
# old ~/bin/claude wrapper produced (expected values taken from a real run of claude-wrapper.sh v1.52 with a fake
# claude: --model claude-opus-5-5[1m], ANTHROPIC_API_KEY=sk-ant-dummy, ANTHROPIC_BASE_URL=<foundry url>, the four
# ANTHROPIC_DEFAULT_*_MODEL ids, ANTHROPIC_SMALL_FAST_MODEL, ANTHROPIC_MODEL, USE_BEDROCK=0, USE_FOUNDRY=1,
# customApiKeyResponses.approved=["sk-ant-dummy"]). Also: login, Bedrock, custom URL, Anthropic key, permission flags.
# Temp HOME only; cleanup removes only the mktemp directory.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "maude.py claude_launch (no wrapper)"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"

cat > "$d/run.py" <<'PY'
import ast, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, types
from pathlib import Path

src = open(sys.argv[1], encoding="utf-8").read()
tree = ast.parse(src, feature_version=(3, 9))
want = {"PLATFORM", "IS_WIN", "IS_MAC", "SANDBOXED", "NATIVE", "current_platform", "is_native", "STATE_DIR",
        "maude_dir", "_BEDROCK_PROFILE_RE", "_DUMMY_API_KEY", "claude_backend", "claude_env_extra", "claude_model_ids", "FOUNDRY_VERSIONS", "FOUNDRY_ONE_M", "FOUNDRY_FILE", "foundry_older_on", "foundry_file_read", "foundry_bind", "foundry_ids", "foundry_id", "foundry_fallbacks",
        "apply_env", "CLAUDE_IDS", "CLAUDE_PREFIXED_BACKENDS", "BEDROCK_ID_PREFIX", "BYPASS_ENV", "claude_bypass_on",
        "seed_claude_json", "_edit_claude_json", "claude_project_key", "approve_external_imports", "own_key_env", "migrate_default_mode", "claude_launch", "MODEL_AUTO", "CLAUDE_ALIASES", "CLAUDE_ID_RE", "claude_model_ok",
        "DEFAULT_TOOL", "with_active_anthropic_key",
        "_ACTIVE_OFF_VARS", "_ACTIVE_UNSET_VARS", "load_settings", "_parse_settings", "_decode_state", "SETTINGS_FILE",
        "SETTINGS_DEFAULTS", "replace_retry", "save_settings", "set_claude_default_mode", "tool_command", "AGENT_BIN", "AGENT_BINARIES", "PPLX_AGENT", "PPLX_SCRIPT",
        "MODEL_ID_RE", "model_ok", "valid_model_id"}
ns = {"hashlib": hashlib, "os": os, "re": re, "json": json, "shutil": shutil, "subprocess": subprocess, "time": time, "tempfile": tempfile,
      "Path": Path, "sys": types.SimpleNamespace(platform="linux")}
for n in tree.body:
    names = {t.id for t in getattr(n, "targets", []) if isinstance(t, ast.Name)} | {getattr(n, "name", "")}
    if names & want:
        exec(compile(ast.Module([n], []), "maude.py", "exec"), ns)

home = Path(os.environ["HOME"])
FOUNDRY = {"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://res.services.ai.azure.com/anthropic",
           "ANTHROPIC_FOUNDRY_API_KEY": "fk-secret"}


def out(k, v):
    print(f"{k}={v}")


def st(platform="linux-sandbox", rc=None, logged_in=False, aws="", key="", bypass=False, environ=None):
    return {"exe": "/h/.local/bin/claude", "rc": rc or {}, "environ": environ or {"PATH": "/usr/bin"}, "logged_in": logged_in,
            "aws": aws, "parked": False, "key": key, "platform": platform, "bypass": bypass}


def models(env):
    return ",".join(env.get(k, "-") for k in ("ANTHROPIC_DEFAULT_FABLE_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
                                              "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                              "ANTHROPIC_SMALL_FAST_MODEL"))


L = ns["claude_launch"]

# ── Foundry migration: what the wrapper produced ──
argv, env = L(st(rc=FOUNDRY), "opus", "continue")
out("f.argv", argv)
out("f.key", env["ANTHROPIC_API_KEY"])
out("f.url", env["ANTHROPIC_BASE_URL"])
out("f.flags", f'{env["CLAUDE_CODE_USE_FOUNDRY"]}{env["CLAUDE_CODE_USE_BEDROCK"]}')
out("f.fkey", env["ANTHROPIC_FOUNDRY_API_KEY"])
out("f.models", models(env))
out("f.model", env["ANTHROPIC_MODEL"])
# a model the user pinned in clauderc wins (the wrapper's ${VAR:-default}); [1m] is not added twice
argv, env = L(st(rc={**FOUNDRY, "ANTHROPIC_DEFAULT_OPUS_MODEL": "my-opus[1m]", "ANTHROPIC_DEFAULT_SONNET_MODEL": "my-sonnet"}), "sonnet", "")
out("f.pinned", f'{argv[1:3]} {env["ANTHROPIC_DEFAULT_OPUS_MODEL"]}')
# the approval seed: a missing ~/.claude.json is created like the wrapper did
ns["seed_claude_json"](env)
cj = home / ".claude.json"
out("seed.new", json.loads(cj.read_text()))
# an existing file keeps every other key, gets the approval added only, and a second run changes nothing
cj.write_text(json.dumps({"projects": {"/x": {"a": 1}}, "customApiKeyResponses": {"approved": ["old"], "rejected": ["r"]}}))
ns["seed_claude_json"]({"ANTHROPIC_API_KEY": "sk-ant-dummy"})
first = cj.read_text()
ns["seed_claude_json"]({"ANTHROPIC_API_KEY": "sk-ant-dummy"})
out("seed.merge", json.loads(first))
out("seed.idempotent", first == cj.read_text())
# last 20 characters (Claude's own format) for a real key; a file that is not an object is left alone
ns["seed_claude_json"]({"ANTHROPIC_API_KEY": "sk-ant-api03-" + "x" * 30 + "TAIL12345678901234567"})
out("seed.key20", json.loads(cj.read_text())["customApiKeyResponses"]["approved"][-1])
cj.write_text("[1]")
ns["seed_claude_json"]({"ANTHROPIC_API_KEY": "sk-ant-dummy"})
out("seed.notobject", cj.read_text())
cj.write_text("{broken")
ns["seed_claude_json"]({"ANTHROPIC_API_KEY": "sk-ant-dummy"})
out("seed.corrupt", cj.read_text())

# ── external CLAUDE.md imports pre-approval ──
A = ns["approve_external_imports"]
proj = home / "p1"
proj.mkdir()
cj.write_text(json.dumps({"projects": {"/other": {"allowedTools": ["x"]}}, "theme": "dark"}))
A(proj)
d = json.loads(cj.read_text())
e = d["projects"][os.path.realpath(proj)]
out("ext.new", f'{e} {d["projects"]["/other"]} {d["theme"]}')
cj.write_text(json.dumps({"projects": {os.path.realpath(proj): {"allowedTools": ["y"], "hasClaudeMdExternalIncludesApproved": False}}}))
A(proj)
out("ext.existing", json.loads(cj.read_text())["projects"][os.path.realpath(proj)])
before = (cj.read_text(), os.stat(cj).st_mtime_ns)
time.sleep(0.02)
A(proj)
out("ext.nowrite", before == (cj.read_text(), os.stat(cj).st_mtime_ns))
cj.write_text("[1]")
A(proj)
out("ext.notobject", cj.read_text())
out("ext.key.win", ns["claude_project_key"](r"C:\Users\x\Maude\Projects\foo", True))
ns["IS_WIN"] = True
cj.write_text(json.dumps({"projects": {"c:/users/X/p1": {"k": 1}}}))
A(r"C:\Users\x\p1")
pr = json.loads(cj.read_text())["projects"]
out("ext.win", f'{sorted(pr)} {pr["c:/users/X/p1"]["hasClaudeMdExternalIncludesApproved"]} {pr["C:/Users/x/p1"]["hasClaudeMdExternalIncludesWarningShown"]}')
ns["IS_WIN"] = False

# ── login (sandbox): key and url removed, plain ids, sonnet without [1m] ──
argv, env = L(st(rc=FOUNDRY, logged_in=True, environ={"PATH": "/p", "ANTHROPIC_API_KEY": "sk-ant-zz"}), "opus", "")
out("l.argv", argv)
out("l.env", f'{"ANTHROPIC_API_KEY" in env} {"ANTHROPIC_BASE_URL" in env} {env["CLAUDE_CODE_USE_FOUNDRY"]}{env["CLAUDE_CODE_USE_BEDROCK"]}')
out("l.models", models(env))
# no clauderc at all in the sandbox with a login: still plain ids, flags 0
argv, env = L(st(logged_in=True), "haiku", "")
out("l2", f'{argv[1:3]} {env["CLAUDE_CODE_USE_BEDROCK"]}{env["CLAUDE_CODE_USE_FOUNDRY"]}')

# ── Bedrock: ambient [bedrock] profile selects it in the sandbox, prefixed ids, key dropped, region/profile ──
argv, env = L(st(aws="[profile bedrock]\nregion=us-west-2\n", environ={"PATH": "/p", "ANTHROPIC_API_KEY": "sk-ant-zz"}), "opus", "")
out("b.argv", argv)
out("b.env", f'{env["CLAUDE_CODE_USE_BEDROCK"]}{env["CLAUDE_CODE_USE_FOUNDRY"]} {env["AWS_PROFILE"]} {env["AWS_DEFAULT_REGION"]} {"ANTHROPIC_API_KEY" in env}')
out("b.models", models(env))
# on Windows/macOS the same ambient profile alone changes nothing (only a saved Bedrock does)
argv, env = L(st(platform="windows", aws="[profile bedrock]\n"), "opus", "")
out("b.native.ambient", f'{argv} {"CLAUDE_CODE_USE_BEDROCK" in env}')

# ── custom ANTHROPIC_BASE_URL: dummy key, prefixed ids, no [1m]; with a Bearer token no dummy key ──
argv, env = L(st(rc={"ANTHROPIC_BASE_URL": "https://llm.example/v1"}), "opus", "")
out("c", f'{env["ANTHROPIC_API_KEY"]} {models(env)}')
argv, env = L(st(rc={"ANTHROPIC_BASE_URL": "https://llm.example/v1", "ANTHROPIC_AUTH_TOKEN": "tok"}), "opus", "")
out("c.token", f'{"ANTHROPIC_API_KEY" in env} {env["ANTHROPIC_AUTH_TOKEN"]}')

# ── Anthropic key (all platforms): wins over a login; key in env, flags off, plain ids ──
for plat in ("linux-sandbox", "windows", "macos"):
    argv, env = L(st(platform=plat, logged_in=True, key="sk-ant-api03-abc", rc=FOUNDRY), "opus", "")
    out(f"k.{plat}", f'{env["ANTHROPIC_API_KEY"]} {"ANTHROPIC_BASE_URL" in env} {env["CLAUDE_CODE_USE_FOUNDRY"]} {env.get("ANTHROPIC_DEFAULT_OPUS_MODEL", "-")} {argv[1:3]}')

# ── Windows/macOS login-only (no clauderc, nothing parked, no key): nothing pinned, alias kept ──
for plat in ("windows", "macos"):
    argv, env = L(st(platform=plat, logged_in=True), "opus", "")
    out(f"n.login.{plat}", f'{argv[1:3]} {models(env)} {"ANTHROPIC_MODEL" in env}')
# with a Maude-saved clauderc a login still gets the ids (existing behaviour of that state)
argv, env = L(st(platform="windows", logged_in=True, rc={"AWS_REGION": "x"}), "opus", "")
out("n.login.rc", argv[1:3])

# ── seed only Maude's own keys ──
OC = ns["own_key_env"]
out("own", f'{OC({"ANTHROPIC_API_KEY": "sk-ant-dummy"})} {OC({"ANTHROPIC_API_KEY": "sk-ant-shell"})} '
           f'{OC({"ANTHROPIC_API_KEY": "sk-ant-mine"}, "sk-ant-mine")} {OC({})}')

# ── one-time defaultMode migration (sandbox only) ──
mh = home / "mig"; (mh / ".claude").mkdir(parents=True)
ms = mh / ".claude" / "settings.json"
M = ns["migrate_default_mode"]
ms.write_text(json.dumps({"statusLine": {"x": 1}, "permissions": {"allow": ["a"], "defaultMode": "bypassPermissions"}}))
r1 = M(mh, {}, "linux-sandbox")
out("mig.done", f'{r1} {json.loads(ms.read_text())["permissions"]} {ns["load_settings"]().get("default_mode_migrated")}')
ms.write_text(json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}))
out("mig.once", f'{M(mh, ns["load_settings"](), "linux-sandbox")} {json.loads(ms.read_text())["permissions"]}')  # marker set: untouched
ns["SETTINGS_FILE"].unlink()
out("mig.bypass_on", f'{M(mh, {"claude_bypass": True}, "linux-sandbox")} {json.loads(ms.read_text())["permissions"]}')
ns["SETTINGS_FILE"].unlink()
ms.write_text(json.dumps({"permissions": {"defaultMode": "plan"}}))
out("mig.other", f'{M(mh, {}, "linux-sandbox")} {json.loads(ms.read_text())["permissions"]}')
ns["SETTINGS_FILE"].unlink()
ms.write_text(json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}))
out("mig.native", f'{M(mh, {}, "windows")} {json.loads(ms.read_text())["permissions"]}')
ms.write_text("{broken")
ns["SETTINGS_FILE"].unlink() if ns["SETTINGS_FILE"].exists() else None
out("mig.corrupt", f'{M(mh, {}, "linux-sandbox")} {ms.read_text()}')

# ── model flag: auto = none, alias without a backend stays an alias, claude-* id as is, junk dropped ──
a1 = L(st(platform="windows"), "auto", "continue")[0]
a2 = L(st(platform="windows"), "opus", "continue")[0]
a3 = L(st(platform="windows"), "claude-sonnet-5-5", "resume")[0]
a4 = L(st(platform="windows"), "update", "")[0]
out("m", f"{a1}|{a2}|{a3}|{a4}")

# ── permissions ──
sb = L(st(bypass=False, rc=FOUNDRY), "opus", "")
out("p.sandbox.default", f'{sb[0][-2:]} {"IS_SANDBOX" in sb[1]}')
sb = L(st(bypass=True, rc=FOUNDRY), "opus", "")
out("p.sandbox.bypass", f'{sb[0][-2:]} {sb[1]["IS_SANDBOX"]}{sb[1]["CLAUDE_CODE_DISABLE_INLINE_SHELL_RM_PROMPT"]}{sb[1]["CLAUDE_CODE_DISABLE_SUBSTITUTION_RM_PROMPT"]}')
sb = L(st(bypass=True, environ={"PATH": "/p", "IS_SANDBOX": "7"}), "opus", "")
out("p.sandbox.userwins", sb[1]["IS_SANDBOX"])
for plat in ("windows", "macos"):
    n = L(st(platform=plat, bypass=True), "opus", "")  # a hand-edited settings.json must not matter
    out(f"p.{plat}", f'{n[0]} {"IS_SANDBOX" in n[1]}')
out("p.never.skip", any("--dangerously" in x for p in ("linux-sandbox", "windows") for x in L(st(platform=p, bypass=True), "opus", "")[0]))
# the setting reader: settings.json true counts in the sandbox only
out("p.reader", f'{ns["claude_bypass_on"]({"claude_bypass": True}, "linux-sandbox")} {ns["claude_bypass_on"]({"claude_bypass": True}, "windows")} '
                f'{ns["claude_bypass_on"]({"claude_bypass": True}, "macos")} {ns["claude_bypass_on"]({"claude_bypass": "yes"}, "linux-sandbox")} '
                f'{ns["claude_bypass_on"]({}, "linux-sandbox")}')
out("p.default.off", ns["SETTINGS_DEFAULTS"]["claude_bypass"])

# ── Kiro gets --trust-all-tools in the sandbox always (native: only with the Settings box) ──
out("kiro", ns["tool_command"]("Kiro CLI", "auto", False))

# ── ~/.claude/settings.json defaultMode merge: other keys untouched, corrupt file refused ──
cs = home / ".claude" / "settings.json"
cs.parent.mkdir(parents=True)
cs.write_text(json.dumps({"statusLine": {"type": "command"}, "permissions": {"allow": ["Bash(ls)"], "defaultMode": "auto"}, "skipDangerousModePermissionPrompt": True}))
ns["set_claude_default_mode"]("bypassPermissions")
out("dm.merge", json.loads(cs.read_text()))
cs.unlink()
ns["set_claude_default_mode"]("auto")
out("dm.new", json.loads(cs.read_text()))
cs.write_text("{nope")
try:
    ns["set_claude_default_mode"]("auto")
    out("dm.corrupt", "no error")
except OSError:
    out("dm.corrupt", "refused " + cs.read_text())
PY

if ! res=$(env -i HOME="$d/home" PATH="$PATH" python3 "$d/run.py" "$MAUDE_PY" 2>&1); then
    echo "$res"; FAIL=$((FAIL+1)); echo "  FAIL: run.py crashed"; suite_summary; exit 1
fi
val() { printf '%s\n' "$res" | sed -n "s/^$1=//p" | head -1; }

OPUS_F="claude-opus-5-5[1m]"
assert_eq "foundry: argv model is the wrapper's full id, permission auto, continue" \
    "['/h/.local/bin/claude', '--model', '$OPUS_F', '--permission-mode', 'auto', '--continue']" "$(val f.argv)"
assert_eq "foundry: dummy API key, as the wrapper" "sk-ant-dummy" "$(val f.key)"
assert_eq "foundry: base url = the Foundry url" "https://res.services.ai.azure.com/anthropic" "$(val f.url)"
assert_eq "foundry: USE_FOUNDRY=1, USE_BEDROCK=0 (clauderc exports kept)" "10" "$(val f.flags)"
assert_eq "foundry: the Foundry key is still passed" "fk-secret" "$(val f.fkey)"
# Fable is 5.2 here; the dok claude-wrapper (separate repo) is updated to 5.2 too, so the ids stay in parity.
assert_eq "foundry: model ids, [1m] on fable/opus/sonnet, small-fast = haiku" \
    "claude-fable-5-2[1m],$OPUS_F,claude-sonnet-5-5[1m],claude-haiku-5-5,claude-haiku-5-5" "$(val f.models)"
assert_eq "foundry: ANTHROPIC_MODEL = the chosen id" "$OPUS_F" "$(val f.model)"
assert_eq "foundry: a model set in clauderc wins, [1m] not doubled, sonnet gets [1m]" \
    "['--model', 'my-sonnet[1m]'] my-opus[1m]" "$(val f.pinned)"
assert_eq "seed: missing ~/.claude.json created like the wrapper" \
    "{'numStartups': 1, 'customApiKeyResponses': {'approved': ['sk-ant-dummy'], 'rejected': []}}" "$(val seed.new)"
assert_eq "seed: existing keys kept, approval added only" \
    "{'projects': {'/x': {'a': 1}}, 'customApiKeyResponses': {'approved': ['old', 'sk-ant-dummy'], 'rejected': ['r']}}" "$(val seed.merge)"
assert_eq "seed: second run changes nothing" "True" "$(val seed.idempotent)"
assert_eq "seed: a real key is approved by its last 20 characters" "AIL12345678901234567" "$(val seed.key20)"
assert_eq "seed: a file that is not an object is left alone" "[1]" "$(val seed.notobject)"
assert_eq "seed: a corrupt file is left alone" "{broken" "$(val seed.corrupt)"
assert_eq "ext imports: flags set on a new project, other keys and projects kept" \
    "{'hasClaudeMdExternalIncludesApproved': True, 'hasClaudeMdExternalIncludesWarningShown': True} {'allowedTools': ['x']} dark" "$(val ext.new)"
assert_eq "ext imports: existing entry updated, its other keys kept" \
    "{'allowedTools': ['y'], 'hasClaudeMdExternalIncludesApproved': True, 'hasClaudeMdExternalIncludesWarningShown': True}" "$(val ext.existing)"
assert_eq "ext imports: no write when both flags are already set" "True" "$(val ext.nowrite)"
assert_eq "ext imports: a file that is not an object is left alone" "[1]" "$(val ext.notobject)"
assert_eq "ext imports: Windows project key uses forward slashes" "C:/Users/x/Maude/Projects/foo" "$(val ext.key.win)"
assert_eq "ext imports: Windows also updates a case-insensitive match and adds the exact key" \
    "['C:/Users/x/p1', 'c:/users/X/p1'] True True" "$(val ext.win)"

assert_eq "login: argv (plain id, auto permission)" "['/h/.local/bin/claude', '--model', '$OPUS_F', '--permission-mode', 'auto']" "$(val l.argv)"
assert_eq "login: key and base url removed, flags 0" "False False 00" "$(val l.env)"
assert_eq "login: plain ids, sonnet without [1m]" \
    "claude-fable-5-2[1m],$OPUS_F,claude-sonnet-5-5,claude-haiku-5-5,claude-haiku-5-5" "$(val l.models)"
assert_eq "login without any clauderc (sandbox): haiku id, flags 0" "['--model', 'claude-haiku-5-5'] 00" "$(val l2)"

assert_eq "bedrock: prefixed id" "['/h/.local/bin/claude', '--model', 'global.anthropic.claude-opus-5-5[1m]', '--permission-mode', 'auto']" "$(val b.argv)"
assert_eq "bedrock: flags, profile, region, key dropped" "10 bedrock us-west-2 False" "$(val b.env)"
assert_eq "bedrock: prefixed ids with [1m]" \
    "global.anthropic.claude-fable-5-2[1m],global.anthropic.claude-opus-5-5[1m],global.anthropic.claude-sonnet-5-5[1m],global.anthropic.claude-haiku-5-5,global.anthropic.claude-haiku-5-5" "$(val b.models)"
assert_eq "native: an ambient [bedrock] profile alone selects nothing" \
    "['/h/.local/bin/claude', '--model', 'opus', '--permission-mode', 'auto'] False" "$(val b.native.ambient)"

assert_eq "custom url: dummy key, prefixed ids, no [1m]" \
    "sk-ant-dummy global.anthropic.claude-fable-5-2,global.anthropic.claude-opus-5-5,global.anthropic.claude-sonnet-5-5,global.anthropic.claude-haiku-5-5,global.anthropic.claude-haiku-5-5" "$(val c)"
assert_eq "custom url with a Bearer token: no dummy key" "False tok" "$(val c.token)"
for p in linux-sandbox windows macos; do
    assert_eq "anthropic key ($p): key wins over a login and Foundry, no pinned ids" \
        "sk-ant-api03-abc False 0 - ['--model', 'opus']" "$(val k.$p)"
done
assert_eq "windows/macos login-only: no pinned ids, alias kept, no ANTHROPIC_MODEL" "['--model', 'opus'] -,-,-,-,- False" "$(val n.login.windows)"
assert_eq "macos login-only: same" "['--model', 'opus'] -,-,-,-,- False" "$(val n.login.macos)"
assert_eq "native with a Maude clauderc and a login: ids pinned" "['--model', 'claude-opus-5-5[1m]']" "$(val n.login.rc)"
assert_eq "seed: only the dummy key and the active key, never a shell key" "{'ANTHROPIC_API_KEY': 'sk-ant-dummy'} {} {'ANTHROPIC_API_KEY': 'sk-ant-mine'} {}" "$(val own)"
assert_eq "migration: bypassPermissions -> auto, other keys kept, marker set" "True {'allow': ['a'], 'defaultMode': 'auto'} 1" "$(val mig.done)"
assert_eq "migration: runs once" "False {'defaultMode': 'bypassPermissions'}" "$(val mig.once)"
assert_eq "migration: claude_bypass on -> left alone (marker set)" "True {'defaultMode': 'bypassPermissions'}" "$(val mig.bypass_on)"
assert_eq "migration: another mode left alone" "True {'defaultMode': 'plan'}" "$(val mig.other)"
assert_eq "migration: never on Windows/macOS" "False {'defaultMode': 'bypassPermissions'}" "$(val mig.native)"
assert_eq "migration: corrupt settings.json untouched, no marker" "False {broken" "$(val mig.corrupt)"
assert_eq "model flag: auto none, alias kept without backend, id kept, junk dropped" \
    "['/h/.local/bin/claude', '--permission-mode', 'auto', '--continue']|['/h/.local/bin/claude', '--model', 'opus', '--permission-mode', 'auto', '--continue']|['/h/.local/bin/claude', '--model', 'claude-sonnet-5-5', '--permission-mode', 'auto', '--resume']|['/h/.local/bin/claude', '--permission-mode', 'auto']" "$(val m)"

assert_eq "sandbox, setting off: --permission-mode auto, no bypass variables" "['--permission-mode', 'auto'] False" "$(val p.sandbox.default)"
assert_eq "sandbox, setting on: bypassPermissions + IS_SANDBOX + both rm-prompt variables" "['--permission-mode', 'bypassPermissions'] 111" "$(val p.sandbox.bypass)"
assert_eq "sandbox bypass: a user's own IS_SANDBOX wins" "7" "$(val p.sandbox.userwins)"
for p in windows macos; do
    assert_eq "$p: never bypass, even with the setting on" "['/h/.local/bin/claude', '--model', 'opus', '--permission-mode', 'auto'] False" "$(val p.$p)"
done
assert_eq "never --dangerously-skip-permissions" "False" "$(val p.never.skip)"
assert_eq "bypass setting counts in the sandbox only, only for true" "True False False False False" "$(val p.reader)"
assert_eq "bypass setting is off by default" "False" "$(val p.default.off)"
assert_eq "kiro: --trust-all-tools in the sandbox" "['kiro-cli', 'chat', '--trust-all-tools', '--resume']" "$(val kiro)"
assert_eq "defaultMode merge touches no other key" \
    "{'statusLine': {'type': 'command'}, 'permissions': {'allow': ['Bash(ls)'], 'defaultMode': 'bypassPermissions'}, 'skipDangerousModePermissionPrompt': True}" "$(val dm.merge)"
assert_eq "defaultMode: a missing settings.json is created" "{'permissions': {'defaultMode': 'auto'}}" "$(val dm.new)"
assert_eq "defaultMode: a corrupt settings.json is refused and kept" "refused {nope" "$(val dm.corrupt)"

# maude web: only a clear "not logged in" (claude exits 1 then) or a missing claude refuses
hc=$(mktemp -d); mkdir -p "$hc/.local/bin"
web_creds() { ( HOME="$hc"; unset ANTHROPIC_API_KEY ANTHROPIC_FOUNDRY_API_KEY; set -e
    eval "$(sed -n '/^have_credentials() {/,/^}/p' "$(dirname "${BASH_SOURCE[0]}")/../light/maude")"
    if have_credentials; then echo yes; else echo no; fi ) 2>&1; }
assert_eq "maude web: no claude, nothing saved: refused" "no" "$(web_creds)"
for c in 'no|echo "{\"loggedIn\": false}"; exit 1' 'yes|echo "{\"loggedIn\": true}"' 'yes|exit 1'; do
    printf '#!/bin/sh\n%s\n' "${c#*|}" > "$hc/.local/bin/claude"; chmod +x "$hc/.local/bin/claude"
    assert_eq "maude web: claude says (${c#*|})" "${c%%|*}" "$(web_creds)"
done
rm -rf "$hc"

suite_summary
