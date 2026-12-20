#!/usr/bin/env bash
# tests/test-settings.sh - the Settings screen helpers of light/maude.py (no textual needed):
#   * the OpenCode custom-provider merge into ~/.config/opencode/opencode.json (non-destructive, backup, symlink,
#     removal, URL validation, key kept in its own 0600 file and referenced as {file:...})
#   * the Anthropic API key active/inactive round trip, Windows/macOS only (injected by plat_claude_env, beats a
#     login); in the sandbox the mode is disabled: a stale flag is ignored and nothing is written
#   * "Default to AWS Bedrock" parking with both clauderc files present
#   * ~/.maude/settings.json persistence
# Pulls only the needed names out of maude.py. Uses a mktemp HOME only (never the real ~/.maude, ~/.config, ~/.aws).
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "maude.py Settings helpers"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"

cat > "$d/run.py" <<'PY'
import ast, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, types, urllib.parse
from pathlib import Path

src = open(sys.argv[1], encoding="utf-8").read()
tree = ast.parse(src, feature_version=(3, 9))
want = {"PLATFORM", "IS_WIN", "IS_MAC", "SANDBOXED", "NATIVE", "current_platform", "is_native", "STATE_DIR",
        "SETTINGS_FILE", "SETTINGS_DEFAULTS", "_parse_settings", "_decode_state", "load_settings", "save_settings",
        "maude_dir", "clauderc_path", "clauderc_inactive_path", "CRED_KEY_RE", "parse_clauderc",
        "_unquote_rc_value", "_sh_quote", "_write_private", "_decode_text_strict", "read_clauderc", "write_clauderc",
        "merge_clauderc", "remove_clauderc_keys", "_parse_rc_strict", "park_clauderc", "ANTHROPIC_ACTIVE_SETTING",
        "_ACTIVE_OFF_VARS", "_ACTIVE_UNSET_VARS", "anthropic_key_file", "opencode_key_file",
        "_one_line", "read_secret", "write_secret", "remove_secret", "active_anthropic_key",
        "with_active_anthropic_key", "apply_anthropic_key", "OPENCODE_PROVIDER", "OPENCODE_NPM", "OPENCODE_KEY_REF",
        "opencode_config_path", "opencode_url_error", "_opencode_load", "_opencode_store", "read_opencode_custom",
        "merge_opencode_config", "remove_opencode_custom", "KEY_AGENTS",
        "OPENCODE_PREV_MODEL_SETTING", "replace_retry", "bedrock_parked_state", "has_backend_selector",
        "claude_env_from", "plat_claude_env", "plat_tool_env", "claude_backend", "claude_env_extra", "claude_state",
        "claude_model_ids", "FOUNDRY_VERSIONS", "FOUNDRY_ONE_M", "FOUNDRY_FILE", "foundry_older_on", "foundry_file_read", "foundry_bind", "foundry_ids", "foundry_id", "foundry_fallbacks", "apply_env", "CLAUDE_IDS", "CLAUDE_PREFIXED_BACKENDS", "BEDROCK_ID_PREFIX", "BYPASS_ENV",
        "claude_bypass_on", "have_claude_login", "plat_real_claude",
        "drop_parked_key_dup", "_PARKED_ENV_VARS", "_AMBIENT_ENV_VAR", "_load_ambient_snapshot", "_AMBIENT_AT_START", "parked_env_to_drop", "_DUMMY_API_KEY", "_BEDROCK_PROFILE_RE", "AWS_CONFIG_PATH", "credentials_configured", "NATIVE_CRED_ENV",
        "AGENTS", "USAGE_MODES", "USAGE_AGENTS", "USAGE_PLATFORMS", "USAGE_WORK_BY_DEFAULT", "USAGE_HOME_TOO", "USAGE_OFF_BY_DEFAULT", "usage_defaults", "load_usage", "split_on", "eff_tag", "usage_share_file", "USAGE_SHARE", "SHARE_DIR", "_share_dir_linked", "_read_share_json",
        "agent_allowed_in", "platform_allowed_in", "CUSTOM_TYPES", "load_custom"}

def load(platform, login=False):
    ns = {"hashlib": hashlib, "os": os, "re": re, "json": json, "shutil": shutil, "subprocess": subprocess, "time": time,
          "tempfile": tempfile, "urllib": urllib, "Path": Path, "sys": types.SimpleNamespace(platform=platform)}
    for n in tree.body:
        names = {t.id for t in getattr(n, "targets", []) if isinstance(t, ast.Name)} | {getattr(n, "name", "")}
        if names & want:
            exec(compile(ast.Module([n], []), "maude.py", "exec"), ns)
    ns["PROJECTS_DIR"] = Path(tempfile.gettempdir()) / "maude-no-share" / "Projects"  # its parent does not exist: no shared ticks
    ns["have_claude_login"] = lambda: login
    ns["plat_real_claude"] = lambda: "claude-fake"
    return ns

def check(name, cond, detail=""):
    print(f"{name}={'ok' if cond else 'FAIL ' + str(detail)}")

def mode(p):
    return oct(p.stat().st_mode & 0o777)

home = Path(os.environ["HOME"])
for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_FOUNDRY_API_KEY"):
    os.environ.pop(v, None)
sj = home / ".maude" / "settings.json"
akey = home / ".maude" / "anthropic-key"
okey = home / ".maude" / "opencode-key"

def reset():
    for p in (sj, akey, okey, home / ".maude" / "clauderc", home / ".maude" / "clauderc.inactive",
              home / ".azure" / "clauderc", home / ".azure" / "clauderc.inactive"):
        if p.exists() or p.is_symlink():
            p.unlink()

# ── settings.json ──
ns = load("win32")
check("settings.default", ns["load_settings"]() == {"native_only_approved": True, "claude_bypass": False, "kiro_allow_all": False, "foundry_older_models": True}, ns["load_settings"]())
s = ns["load_settings"](); s["native_only_approved"] = False; s["x"] = 1
check("settings.save", ns["save_settings"](s) is True)
check("settings.roundtrip", ns["load_settings"]() == {"native_only_approved": False, "claude_bypass": False, "kiro_allow_all": False, "foundry_older_models": True, "x": 1}, ns["load_settings"]())
check("settings.mode0600", mode(sj) == "0o600", mode(sj))
reset()

# ── Anthropic key, Windows/macOS: kept in ~/.maude/anthropic-key, injected by plat_claude_env ──
for plat, tag in (("win32", "win"), ("darwin", "mac")):
    ns = load(plat)
    rc = ns["clauderc_path"]()
    ns["merge_clauderc"]({"AWS_REGION": "us-west-2", "CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f",
                          "ANTHROPIC_FOUNDRY_API_KEY": "fk"})
    ns["apply_anthropic_key"]("sk-ant-k1", True)
    check(f"{tag}.active.files", akey.read_text() == "sk-ant-k1" and mode(akey) == "0o600" and mode(sj) == "0o600", (mode(akey), mode(sj)))
    check(f"{tag}.active.flag", ns["load_settings"]().get("anthropic_key_active") is True)
    check(f"{tag}.active.clauderc_untouched", "ANTHROPIC_API_KEY" not in rc.read_text() and "sk-ant-k1" not in sj.read_text(), rc.read_text())
    e = ns["plat_claude_env"]()
    check(f"{tag}.active.env", e.get("ANTHROPIC_API_KEY") == "sk-ant-k1" and e.get("CLAUDE_CODE_USE_FOUNDRY") == "0", e)
    ns2 = load(plat, login=True)  # a native Claude login does not beat the active key
    e2 = ns2["plat_claude_env"]()
    check(f"{tag}.active.beats_login", e2.get("ANTHROPIC_API_KEY") == "sk-ant-k1", e2)
    check(f"{tag}.active.toolenv", ns["plat_tool_env"]("OpenCode").get("ANTHROPIC_API_KEY") == "sk-ant-k1" and ns["plat_tool_env"]("Crush").get("ANTHROPIC_API_KEY") == "sk-ant-k1")
    check(f"{tag}.active.toolenv_only_key_agents", all("ANTHROPIC_API_KEY" not in ns["plat_tool_env"](a) for a in ("Kiro CLI", "GitHub Copilot CLI", "Codex", None)))
    ns["merge_clauderc"]({"OPENAI_API_KEY": "o"})   # pasted exports: unchanged behaviour for every agent
    check(f"{tag}.toolenv.pasted_exports_kept", ns["plat_tool_env"]("Kiro CLI").get("OPENAI_API_KEY") == "o")
    ns["remove_clauderc_keys"](["OPENAI_API_KEY"])
    os.environ["ANTHROPIC_BASE_URL"] = "https://proxy.example"  # ambient base URL is removed for claude only
    check(f"{tag}.active.unsets_base_url", ns["plat_claude_env"]().get("ANTHROPIC_BASE_URL", "x") is None, ns["plat_claude_env"]())
    del os.environ["ANTHROPIC_BASE_URL"]
    ns["apply_anthropic_key"]("", False)  # inactive: kept, not used
    check(f"{tag}.inactive.kept", akey.read_text() == "sk-ant-k1" and ns["load_settings"]().get("anthropic_key_active") is False)
    e = ns["plat_claude_env"]()
    check(f"{tag}.inactive.env", e.get("ANTHROPIC_API_KEY") != "sk-ant-k1" and e.get("CLAUDE_CODE_USE_FOUNDRY") == "1", e)
    check(f"{tag}.inactive.clauderc_flags_unchanged", ns["read_clauderc"]().get("CLAUDE_CODE_USE_FOUNDRY") == "1")
    check(f"{tag}.inactive.not_in_toolenv", "ANTHROPIC_API_KEY" not in ns["plat_tool_env"]("OpenCode"))
    # a clauderc rewrite / parking (Default to AWS Bedrock) cannot strand the key: it is not in clauderc
    ns["apply_anthropic_key"]("", True)
    ns["park_clauderc"](True)
    check(f"{tag}.parked.key_still_injected", ns["plat_claude_env"]().get("ANTHROPIC_API_KEY") == "sk-ant-k1" and ns["clauderc_inactive_path"]().exists())
    ns["park_clauderc"](False)
    # a key pasted into clauderc (Paste pane) stays while a key file exists (the stored key wins, the file is never overwritten)
    ns["apply_anthropic_key"]("", False)
    ns["merge_clauderc"]({"ANTHROPIC_API_KEY": "sk-ant-pasted"})
    ns["apply_anthropic_key"]("", False)
    check(f"{tag}.paste_kept_when_key_file_exists", ns["read_clauderc"]().get("ANTHROPIC_API_KEY") == "sk-ant-pasted" and akey.read_text() == "sk-ant-k1", (ns["read_clauderc"](), akey.read_text()))
    ns["apply_anthropic_key"]("", False); ns["remove_clauderc_keys"](["ANTHROPIC_API_KEY"])
    # activate with no key at all: error, nothing written
    reset()
    try:
        ns["apply_anthropic_key"]("", True); check(f"{tag}.nokey", False, "no error")
    except ValueError:
        check(f"{tag}.nokey", not akey.exists() and not sj.exists())
    ns["apply_anthropic_key"]("", False)
    check(f"{tag}.noop", not akey.exists() and not sj.exists())
    # the gate counts an active key
    ns["apply_anthropic_key"]("sk-ant-g", True)
    check(f"{tag}.gate.counts_key", ns["credentials_configured"]() is True)
    ns["apply_anthropic_key"]("", False)
    check(f"{tag}.gate.inactive_not_counted", ns["credentials_configured"]() is False)
    reset()

# ── Sandbox: API key mode works too (Maude starts Claude itself): flag + key file inject the key, a stale flag
# without the key file does not, apply_anthropic_key stores like on Windows/macOS ──
ns = load("linux")
rc = ns["clauderc_path"]()
ns["merge_clauderc"]({"ANTHROPIC_API_KEY": "sk-ant-pasted"})
ns["write_secret"](akey, "sk-ant-stale"); s = ns["load_settings"](); s["anthropic_key_active"] = True; ns["save_settings"](s)
check("lin.flag_active", ns["active_anthropic_key"]() == "sk-ant-stale" and ns["plat_claude_env"]()["ANTHROPIC_API_KEY"] == "sk-ant-stale")
check("lin.tool_env_only_key_agents", ns["plat_tool_env"]("OpenCode") == {"ANTHROPIC_API_KEY": "sk-ant-stale"} and ns["plat_tool_env"]("Kiro CLI") == {})
ns["apply_anthropic_key"]("sk-ant-new", True)
check("lin.apply_stores", akey.read_text() == "sk-ant-new" and ns["active_anthropic_key"]() == "sk-ant-new")
ns["apply_anthropic_key"]("", False)
check("lin.apply_off", ns["active_anthropic_key"]() == "" and ns["plat_claude_env"]().get("ANTHROPIC_API_KEY") != "sk-ant-new")
rc.unlink()
check("lin.gate.flag_off_not_counted", ns["credentials_configured"]() is False)
sj.parent.mkdir(parents=True, exist_ok=True); sj.write_text("[" * 200000 + "]" * 200000)
ns = load("win32")
check("settings.deep_json_defaults", ns["load_settings"]() == {"native_only_approved": True, "claude_bypass": False, "kiro_allow_all": False, "foundry_older_models": True})
reset()
# _write_private is atomic: 0600 even over a wider file, no temp left, a symlinked target is written through
ns = load("win32")
rcp = ns["clauderc_path"](create=True); rcp.write_text("export A='1'\n"); rcp.chmod(0o644)
ns["write_clauderc"]({"B": "2"})
check("write_private.mode_0600_over_wider", mode(rcp) == "0o600" and rcp.read_text() == "export B='2'\n", mode(rcp))
check("write_private.no_tmp_left", not [q for q in rcp.parent.iterdir() if q.name.startswith(".tmp-")])
tgt = home / "real-clauderc"; tgt.write_text("old"); rcp.unlink(); os.symlink(tgt, rcp)
ns["write_clauderc"]({"C": "3"})
check("write_private.symlink_written_through", rcp.is_symlink() and tgt.read_text() == "export C='3'\n" and mode(tgt) == "0o600", tgt.read_text())
rcp.unlink(); tgt.unlink()
reset()
# bedrock_parked_state(): the one predicate for the Settings box reader and plat_claude_env()
ns = load("win32")
rc, inactive = ns["clauderc_path"](), ns["clauderc_inactive_path"]()
check("parked.none", ns["bedrock_parked_state"]() is False)
ns["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2"}, inactive)
check("parked.only_inactive", ns["bedrock_parked_state"]() is True)
rc.write_text("")
check("parked.empty_active", ns["bedrock_parked_state"]() is True)
rc.write_bytes(b"\xff\xfe\x00bad\xff")
check("parked.undecodable_active", ns["bedrock_parked_state"]() is True)
ns["write_clauderc"]({"AWS_REGION": "eu-west-1"}, rc)
check("parked.both_active_without_foundry_flag", ns["bedrock_parked_state"]() is True)
ns["write_clauderc"]({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk"}, rc)
check("parked.both_active_foundry_means_not_parked", ns["bedrock_parked_state"]() is False)
for what, vals in (("base_url", {"ANTHROPIC_BASE_URL": "https://my.proxy/v1", "ANTHROPIC_API_KEY": "k"}), ("api_key_only", {"ANTHROPIC_API_KEY": "sk-ant-x"}),
                   ("auth_token_only", {"ANTHROPIC_AUTH_TOKEN": "t"})):
    ns["write_clauderc"](vals, rc)   # an active backend selector next to a parked Bedrock: that backend is effective
    check(f"parked.both_active_{what}_means_not_parked", ns["bedrock_parked_state"]() is False)
ns["write_clauderc"]({"OPENAI_API_KEY": "o", "AWS_REGION": "x"}, rc)   # non-backend variables are no selector
check("parked.both_active_non_backend_still_parked", ns["bedrock_parked_state"]() is True)
# the effective order: an active CLAUDE_CODE_USE_BEDROCK=1 beats a key (Bedrock drops it), a base URL / Foundry flag beats Bedrock
ns["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "sk-ant-x"}, rc)
check("parked.native.bedrock_flag_plus_key_is_parked", ns["bedrock_parked_state"]() is True)
ns["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_BASE_URL": "https://my.proxy/v1"}, rc)
check("parked.native.base_url_beats_bedrock_flag", ns["bedrock_parked_state"]() is False)
ns["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_USE_FOUNDRY": "1"}, rc)
check("parked.native.foundry_flag_beats_bedrock_flag", ns["bedrock_parked_state"]() is False)
# sandbox: the wrapper has no plain-key or auth-token branch, so a key or token alone selects nothing
rc.unlink(); inactive.unlink()
nsl = load("linux")
rcl, inl = nsl["clauderc_path"](), nsl["clauderc_inactive_path"]()
nsl["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1"}, inl)
for what, vals, expect in (("key_only", {"ANTHROPIC_API_KEY": "sk-ant-x"}, True), ("token_only", {"ANTHROPIC_AUTH_TOKEN": "t"}, True),
                           ("bedrock_flag_plus_key", {"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "k"}, True),
                           ("base_url", {"ANTHROPIC_BASE_URL": "https://my.proxy/v1"}, False), ("foundry_flag", {"CLAUDE_CODE_USE_FOUNDRY": "1"}, False)):
    nsl["write_clauderc"](vals, rcl)
    check(f"parked.sandbox.{what}", nsl["bedrock_parked_state"]() is expect, vals)
rcl.unlink(); inl.unlink()
ns = load("win32")
rc, inactive = ns["clauderc_path"](), ns["clauderc_inactive_path"]()
ns["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2"}, inactive)
ns["write_clauderc"]({"AWS_REGION": "eu-west-1"}, rc)
ns["write_clauderc"]({"ANTHROPIC_BASE_URL": ""}, rc)                   # an empty value selects nothing
check("parked.empty_selector_value_ignored", ns["bedrock_parked_state"]() is True)
rc.unlink(); inactive.unlink()
# plat_claude_env natively: both files, active only has AWS_REGION -> Bedrock effective, the active vars still pass
(home / ".aws").mkdir(exist_ok=True); (home / ".aws" / "config").write_text("[profile bedrock]\nregion = us-west-2\n")
ns = load("win32")
ns["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2"}, ns["clauderc_inactive_path"]())
ns["write_clauderc"]({"AWS_REGION": "eu-west-1", "MY_VAR": "x"}, ns["clauderc_path"]())
e = ns["plat_claude_env"]()
check("parked.env.both_files_bedrock", e.get("CLAUDE_CODE_USE_BEDROCK") == "1" and e.get("AWS_REGION") == "eu-west-1" and e.get("MY_VAR") == "x", e)
ns["write_clauderc"]({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f", "ANTHROPIC_FOUNDRY_API_KEY": "fk"}, ns["clauderc_path"]())
e = ns["plat_claude_env"]()
check("parked.env.stale_inactive_next_to_active_foundry", e.get("ANTHROPIC_BASE_URL") == "https://f" and e.get("CLAUDE_CODE_USE_BEDROCK") == "0", e)
# active ANTHROPIC_API_KEY only next to a parked Bedrock: the direct key is what Claude gets (as on main), not Bedrock.
# have_claude_login is stubbed False by load() (default login=False): with a claude.ai login the wrapper rule would strip the key.
ns["write_clauderc"]({"ANTHROPIC_API_KEY": "sk-ant-direct"}, ns["clauderc_path"]())
e = ns["plat_claude_env"]()
check("parked.env.active_api_key_only_is_direct", e.get("ANTHROPIC_API_KEY") == "sk-ant-direct" and e.get("CLAUDE_CODE_USE_BEDROCK") != "1", e)
(home / ".aws" / "config").unlink()
reset()
# secrets are written atomically: no temp file is left behind
check("secret.no_tmp_left", not [q for q in (home / ".maude").iterdir() if q.name.startswith(".secret-")])
# ── re-parking drops only Maude's own copy of a selector, never one the user's environment had at startup ──
pd = ns["parked_env_to_drop"]
act = {"ANTHROPIC_BASE_URL": "https://p", "ANTHROPIC_API_KEY": "k1", "AWS_REGION": "r"}
check("drop.maude_copy_popped", sorted(pd(act, {"ANTHROPIC_BASE_URL": "https://p", "ANTHROPIC_API_KEY": "k1"}, {}))
      == ["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"])
check("drop.ambient_same_value_kept", pd(act, {"ANTHROPIC_API_KEY": "k1"}, {"ANTHROPIC_API_KEY": "k1"}) == [])
check("drop.different_value_kept", pd(act, {"ANTHROPIC_API_KEY": "mine"}, {}) == [])
check("drop.ambient_other_value_still_popped", pd(act, {"ANTHROPIC_API_KEY": "k1"}, {"ANTHROPIC_API_KEY": "old"}) == ["ANTHROPIC_API_KEY"])
check("drop.not_in_file_kept", pd({"AWS_REGION": "r"}, {"ANTHROPIC_API_KEY": "k1"}, {}) == [])
check("drop.snapshot_is_dict", isinstance(ns["_AMBIENT_AT_START"], dict))
# the snapshot survives a Reload (os.execv): the first process leaves it in MAUDE_AMBIENT_AT_START as JSON
ld = ns["_load_ambient_snapshot"]
ev = {"ANTHROPIC_BASE_URL": "https://maude-copy", "ANTHROPIC_API_KEY": "k1"}
check("snap.fresh", ld(dict(ev)) == ev)
e2 = {**ev, "MAUDE_AMBIENT_AT_START": json.dumps({"ANTHROPIC_API_KEY": "k1"})}
check("snap.carried_over", ld(e2) == {"ANTHROPIC_API_KEY": "k1"} and "MAUDE_AMBIENT_AT_START" not in e2, e2)
e3 = {**ev, "MAUDE_AMBIENT_AT_START": json.dumps({})}
check("snap.carried_empty", ld(e3) == {} and "MAUDE_AMBIENT_AT_START" not in e3, e3)
for bad in ("not json", "[1]", json.dumps({"PATH": "x"}), json.dumps({"ANTHROPIC_API_KEY": 5})):
    eb = {**ev, "MAUDE_AMBIENT_AT_START": bad}
    check("snap.invalid." + bad[:12], ld(eb) == ev and "MAUDE_AMBIENT_AT_START" not in eb, eb)
check("snap.module_env_clean", "MAUDE_AMBIENT_AT_START" not in os.environ)
# apply_anthropic_key pops Maude's copy of the key, never one that was ambient at startup
nsw = load("win32")
os.environ["ANTHROPIC_API_KEY"] = "sk-same"
nsw["apply_anthropic_key"]("sk-same", False)
check("ambient.key_popped_when_maudes", "ANTHROPIC_API_KEY" not in os.environ, os.environ.get("ANTHROPIC_API_KEY"))
reset()
nsw = load("win32")
os.environ["ANTHROPIC_API_KEY"] = "sk-same"
nsw["_AMBIENT_AT_START"] = {"ANTHROPIC_API_KEY": "sk-same"}
nsw["apply_anthropic_key"]("sk-same", False)
check("ambient.key_kept_when_users", os.environ.get("ANTHROPIC_API_KEY") == "sk-same", os.environ.get("ANTHROPIC_API_KEY"))
os.environ.pop("ANTHROPIC_API_KEY", None)
reset()
eb = {**ev, "MAUDE_AMBIENT_AT_START": "[" * 200000}
check("snap.invalid.recursion", ld(eb) == ev and "MAUDE_AMBIENT_AT_START" not in eb)
# the saved key's duplicate leaves clauderc.inactive on the Bedrock flip, nothing else does
nsd = load("win32")
dd, ip = nsd["drop_parked_key_dup"], nsd["clauderc_inactive_path"]()
nsd["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "sk-k"}, ip)
check("dup.removed", dd("sk-k") is True and nsd["read_clauderc"](ip) == {"CLAUDE_CODE_USE_BEDROCK": "1"}, nsd["read_clauderc"](ip))
nsd["write_clauderc"]({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "other"}, ip)
check("dup.different_key_kept", dd("sk-k") is False and nsd["read_clauderc"](ip).get("ANTHROPIC_API_KEY") == "other")
nsd["write_clauderc"]({"ANTHROPIC_API_KEY": "sk-k"}, ip)
check("dup.key_only_file_left", dd("sk-k") is False and nsd["read_clauderc"](ip) == {"ANTHROPIC_API_KEY": "sk-k"} and ip.exists())
ip.write_bytes(bytes([0xff, 0xfe, 0x00, 0x80, 0x81, 0xc3, 0x28]))
raw = ip.read_bytes()
check("dup.undecodable_skipped", dd("sk-k") is False and ip.read_bytes() == raw)
ip.unlink()
check("dup.missing_file", dd("sk-k") is False)
check("dup.empty_key", dd("") is False)
reset()
# ── OpenCode URL validation ──
e = ns["opencode_url_error"]
for url, ok in (("https://h.example/v1", True), ("https://h.example:8443/v1", True), ("http://localhost:11434/v1", True),
                ("http://127.0.0.1:8080/v1", True), ("http://[::1]:8080/v1", True),
                ("http://h.example/v1", False), ("ftp://h.example", False), ("https://", False), ("", False),
                ("https://u:p@h.example/v1", False), ("https://u@h.example/v1", False),
                ("https://h.example/{env:X}", False), ("https://h.example/v1 x", False), ("https://h.example:99999999/v1", False),
                ("javascript:alert(1)", False), ("https://h.example/'v1", False)):
    check(f"url.{url or 'empty'}", (e(url) == "") == ok, e(url))
# ── Settings > Work/Home: defaults, merge, corrupt values ──
reset()
ns = load("linux")
d = ns["load_usage"]()
ticked = lambda sec, mode: sorted(k for k, v in d[sec].items() if v[mode])
check("usage.agents.home", ticked("agents", "home") == ["Claude Code", "Codex", "Crush", "Grok CLI", "OpenCode"], ticked("agents", "home"))
check("usage.agents.work", ticked("agents", "work") == ["Claude Code", "Codex", "GitHub Copilot CLI", "Kiro CLI", "Perplexity CLI"], ticked("agents", "work"))
check("usage.platforms.home", ticked("platforms", "home") == ["anthropic", "custom", "fireworks", "openai", "openrouter", "xai"], ticked("platforms", "home"))
check("usage.platforms.work", ticked("platforms", "work") == ["bedrock", "foundry", "kiro", "perplexity"], ticked("platforms", "work"))
check("usage.rows_cover_agents", set(ns["AGENTS"]) == set(d["agents"]))
_d = ns["usage_defaults"]()
check("usage.defaults: Claude Code Home and Work", _d["agents"]["Claude Code"] == {"home": True, "work": True}, _d["agents"]["Claude Code"])
check("usage.defaults: Codex Home and Work", _d["agents"]["Codex"] == {"home": True, "work": True}, _d["agents"]["Codex"])
check("usage.defaults: Kiro, Copilot, Perplexity, Bedrock, AWS Kiro, Foundry Work only; others Home only",
      all(_d["agents"][k] == {"home": False, "work": True} for k in ("Kiro CLI", "GitHub Copilot CLI", "Perplexity CLI"))
      and all(_d["platforms"][k] == {"home": False, "work": True} for k in ("bedrock", "foundry", "kiro", "perplexity"))
      and _d["agents"]["Codex"] == {"home": True, "work": True} and _d["platforms"]["openai"] == {"home": True, "work": False})
check("usage.allowed_in", ns["agent_allowed_in"]("work", "Kiro CLI", d) and not ns["agent_allowed_in"]("home", "Kiro CLI", d)
      and ns["platform_allowed_in"]("home", "xai", d) and not ns["platform_allowed_in"]("work", "xai", d)
      and not ns["agent_allowed_in"]("home", "nope", d) and not ns["platform_allowed_in"]("play", "xai", d))
m = ns["load_usage"]({"usage": {"agents": {"Codex": {"work": True, "home": "no"}, "nope": {"home": True}, "Crush": 3},
                                "platforms": []}})
check("usage.merge", m["agents"]["Codex"] == {"home": True, "work": True} and "nope" not in m["agents"]
      and m["agents"]["Crush"] == {"home": True, "work": False} and m["platforms"] == ns["usage_defaults"]()["platforms"], m)
for i, bad in enumerate(('{"usage": 5}', "not json", "[1]", '{"usage": {"agents": null}}')):
    sj.parent.mkdir(exist_ok=True); sj.write_text(bad)
    check(f"usage.corrupt{i}", ns["load_usage"]() == ns["usage_defaults"]())
sj.write_text('{"custom": {"type": "x", "url": 5, "model": "m"}}')
check("custom.corrupt", ns["load_custom"]() == {"type": "openai", "url": "", "model": "m"}, ns["load_custom"]())
reset()
PY

out=$(HOME="$d/home" USERPROFILE="$d/home" python3 -I "$d/run.py" "$MAUDE_PY" 2>&1) || { echo "$out" | tail -20; assert_eq "harness ran" "ok" "crashed"; }
while IFS= read -r line; do
    [[ "$line" == *=* ]] || continue
    assert_eq "${line%%=*}" "ok" "${line#*=}"
done <<< "$out"
assert_contains "ran every section" "url.https://h.example/'v1=ok" "$out"
suite_summary
