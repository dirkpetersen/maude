"""Launch environment and Home/Work upgrade checks. Run by tests/test-launch-env.sh with HOME = a mktemp dir.
Imports light/maude.py for real (needs textual)."""
import os
import sys
from pathlib import Path

home = Path(os.environ["HOME"])
sys.path.insert(0, sys.argv[1])
for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_BEDROCK", "AWS_PROFILE"):
    os.environ.pop(v, None)
os.environ["MAUDE_MODELS_REFRESH"] = "0"
import maude

fails = []


def check(name, ok, extra=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("" if ok else "  " + str(extra)))
    if not ok:
        fails.append(name)


assert maude.SANDBOXED, "this check runs the sandbox rules"
ctx0 = lambda: maude.launch_context()

# A: Foundry upgrade. clauderc = Foundry, three projects, nothing tagged.
rc = maude.clauderc_path()
rc.parent.mkdir(parents=True, exist_ok=True)
rc.write_text("export CLAUDE_CODE_USE_FOUNDRY='1'\nexport ANTHROPIC_FOUNDRY_BASE_URL='https://f.example/anthropic'\n"
              "export ANTHROPIC_FOUNDRY_API_KEY='fk'\n")
projs = [home / "Maude" / "Projects" / n for n in ("a", "b", "c")]
for p in projs:
    p.mkdir(parents=True)
old_argv, old_env = maude.claude_launch(maude.claude_state(), "opus", "continue")   # what Maude launched before the update
res = maude.migrate_workhome(lambda: projs)
check("migration ran", bool(res) and res["tag"] == "work" and res["count"] == 3, res)
recs = maude.load_projects()
check("all three projects are Work with provider foundry",
      all(recs[maude._project_key(p)].get("tag") == "work" and recs[maude._project_key(p)].get("provider") == "foundry"
          for p in projs), recs)
usage, custom = maude.load_usage(), maude.load_custom()
tag, prov = "work", "foundry"
check("no question: the saved choice is valid",
      maude.valid_choice(tag, "Claude Code", prov, usage, custom) == ("Claude Code", "foundry"))
blk = maude.launch_block("Claude Code", prov, tag, ctx0())
check("no launch block", blk == ("", ""), blk)
argv, env = maude.launch_spec("Claude Code", prov, "opus", tag, False, ctx0(), "continue")
check("same argv as before the update", argv == old_argv, (argv, old_argv))
keys = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_FOUNDRY_API_KEY")
check("same backend env as before the update", all(env.get(k) == old_env.get(k) for k in keys),
      {k: (env.get(k), old_env.get(k)) for k in keys})
check("the migration is one-time", maude.migrate_workhome(lambda: projs) is None)

# B: keys of a platform that is not allowed never reach any agent.
os.environ.update(AWS_ACCESS_KEY_ID="AK", OPENAI_API_KEY="oa", ANTHROPIC_FOUNDRY_API_KEY="fk2", PERPLEXITY_API_KEY="pp",
                  XAI_API_KEY="xa", FIREWORKS_API_KEY="fw", OPENROUTER_API_KEY="or")
bad = ("AWS_ACCESS_KEY_ID", "OPENAI_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY", "XAI_API_KEY", "FIREWORKS_API_KEY",
       "OPENROUTER_API_KEY")
for agent, pv, tg in (("Kiro CLI", "login", "work"), ("GitHub Copilot CLI", "login", "work"),
                      ("Antigravity", "login", "home"), ("Crush", "anthropic", "home")):
    _, e = maude.launch_spec(agent, pv, "auto", tg, False, ctx0())
    leaked = [k for k in bad if k in e]
    check("%s: no platform key leaks" % agent, not leaked, leaked)
_, e = maude.launch_spec("Codex", "login", "auto", "home", False, ctx0())
check("Codex login: no AWS, no Foundry", "AWS_ACCESS_KEY_ID" not in e and "ANTHROPIC_FOUNDRY_API_KEY" not in e)
home_pp = maude.platform_allowed_in("home", "perplexity", maude.load_usage())
work_pp = maude.platform_allowed_in("work", "perplexity", maude.load_usage())
_, eh = maude.launch_spec("Codex", "login", "auto", "home", False, ctx0())
_, ew = maude.launch_spec("Kiro CLI", "login", "auto", "work", False, ctx0())
check("perplexity key only where the tag allows it",
      ("PERPLEXITY_API_KEY" in eh) == home_pp and ("PERPLEXITY_API_KEY" in ew) == work_pp, (home_pp, work_pp))
# the provider's own variables are added after the scrub (the saved OpenAI key, not the ambient one)
kd = home / ".maude" / "keys"
kd.mkdir(parents=True, exist_ok=True)
(kd / "openai").write_text("sk-own")
_, e = maude.launch_spec("Codex", "openai", "auto", "home", False, ctx0())
check("provider key added after the scrub", e.get("OPENAI_API_KEY") == "sk-own", e.get("OPENAI_API_KEY"))
for agent in maude.AGENTS:
    a, _ = maude.launch_spec(agent, maude.AGENT_PROVIDERS[agent][0], "auto", "home", False, ctx0())
    check("%s: no effort flag" % agent, not any("effort" in x for x in a), a)
check("Kiro in Home is blocked", maude.launch_block("Kiro CLI", "login", "home", ctx0())[1] == "workhome")

# C: Kiro permissions.yaml (marker file, user file never touched)
kp = maude.kiro_permissions_path()
check("kiro path is under the home", kp == home / ".kiro" / "settings" / "permissions.yaml", kp)
check("create on", maude.apply_kiro_allow_all(True) == "" and kp.read_text() == maude.KIRO_RULES
      and kp.read_text().startswith("# managed by maude\n") and "capability: all" in kp.read_text() and "effect: allow" in kp.read_text())
if os.name == "posix":
    check("modes 0600 file, 0700 folders", (kp.stat().st_mode & 0o777) == 0o600 and (kp.parent.stat().st_mode & 0o777) == 0o700
          and (kp.parent.parent.stat().st_mode & 0o777) == 0o700)
kp.write_text("# managed by maude\nrules: []\n")
maude.apply_kiro_allow_all(True)
check("rewrite of a managed file", kp.read_text() == maude.KIRO_RULES)
check("off removes a managed file", maude.apply_kiro_allow_all(False) == "" and not kp.exists())
check("off with no file is fine", maude.apply_kiro_allow_all(False) == "")
kp.write_text("rules:\n  - capability: read\n    effect: allow\n")
mine = kp.read_text()
note = maude.apply_kiro_allow_all(True)
check("user file: on leaves it and gives a note", kp.read_text() == mine and "your own file" in note, note)
check("user file: off leaves it", maude.apply_kiro_allow_all(False) == "" and kp.read_text() == mine)
kp.unlink()
check("Claude bypass never native", not maude.claude_bypass_on({"claude_bypass": True}, "windows") and not maude.claude_bypass_on({"claude_bypass": True}, "macos")
      and maude.claude_bypass_on({"claude_bypass": True}, "linux-sandbox"))
check("kiro box does not turn Claude bypass on", not maude.claude_bypass_on({"kiro_allow_all": True}, "linux-sandbox"))
check("no --trust-all-tools anywhere", not any("trust" in x for a in maude.AGENTS for x in maude.tool_command(a, "auto", False)))

# D: review fixes. 2a/2b: Foundry user whose last agent was Kiro; never lower a tick; the notice names the raised ticks.
for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
    if f.exists():
        f.unlink()
maude.save_tool("Kiro CLI")
maude.save_settings({"usage": {"agents": {"Codex": {"home": True, "work": True}, "Claude Code": {"home": True, "work": False}}}})   # a user tick that must stay; Claude Code saved unticked for Work
projs2 = [home / "Maude" / "Projects" / n for n in ("k1", "k2")]
for p in projs2:
    p.mkdir(parents=True)
res2 = maude.migrate_workhome(lambda: projs2)
u = maude.load_usage()
check("2a: Claude Code and Foundry are ticked for Work", u["agents"]["Claude Code"]["work"] and u["platforms"]["foundry"]["work"], u["agents"]["Claude Code"])
check("2a: a user tick is never lowered", u["agents"]["Codex"] == {"home": True, "work": True} and u["agents"]["Claude Code"]["home"])
check("2a: the saved choice is allowed", maude.launch_block("Claude Code", "foundry", "work", ctx0()) == ("", ""))
check("2b: the result lists the raised ticks", ["agents", "Claude Code", "work"] in res2["raised"], res2)
txt = maude.workhome_notice_text(res2)
check("2b: the notice names them", "In Settings > Work/Home, Claude Code is now ticked for Work so your projects keep working." in txt, txt)
check("2b: several raised ticks read as a list", "Claude Code and Azure Foundry are now ticked for Work so your projects keep working."
      in maude.workhome_notice_text({"count": 1, "tag": "work", "backend": "foundry", "raised": [["agents", "Claude Code", "work"], ["platforms", "foundry", "work"]]}))
check("2e: the result is stored for a later TUI start", maude.load_settings().get("workhome_migration", {}).get("count") == 2
      and maude.workhome_notice_text(maude.load_settings()["workhome_migration"]) == txt)
check("2b: nothing raised, no extra sentence", "now ticked" not in maude.workhome_notice_text({"count": 1, "tag": "home", "backend": "login", "raised": []}))

# 2c: a custom endpoint in clauderc without a key is configured; header auth survives
rc.write_text("export ANTHROPIC_BASE_URL='https://proxy.example/v1'\nexport ANTHROPIC_CUSTOM_HEADERS='X-Auth: t'\n")
c = ctx0()
check("2c: base URL only counts as configured", maude.provider_missing("Claude Code", "anthropic", c) == "", maude.provider_missing("Claude Code", "anthropic", c))
_, e = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, c)
check("2c: the custom endpoint env reaches Claude", e.get("ANTHROPIC_BASE_URL") == "https://proxy.example/v1", e.get("ANTHROPIC_BASE_URL"))
os.environ["ANTHROPIC_CUSTOM_HEADERS"] = "X-Auth: env"
_, e = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, ctx0())
check("2c: header auth is kept for the anthropic provider", e.get("ANTHROPIC_CUSTOM_HEADERS") in ("X-Auth: env", "X-Auth: t"), e.get("ANTHROPIC_CUSTOM_HEADERS"))
_, e = maude.launch_spec("Codex", "login", "auto", "home", False, ctx0())
check("2c: headers do not reach other agents", "ANTHROPIC_CUSTOM_HEADERS" not in e)
os.environ.pop("ANTHROPIC_CUSTOM_HEADERS")

# 2d: native user with a login and a saved Foundry clauderc keeps the pinned model ids of before (claude_launch on the full state)
rc.write_text("export CLAUDE_CODE_USE_FOUNDRY='1'\nexport ANTHROPIC_FOUNDRY_BASE_URL='https://f.example/anthropic'\n"
              "export ANTHROPIC_FOUNDRY_API_KEY='fk'\n")
cn = ctx0()
cn["platform"] = "windows"
cn["claude"] = dict(cn["claude"], platform="windows", logged_in=True, exe="claude", bypass=False,
                    environ={k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "AWS_"))})
old_argv2, old_env2 = maude.claude_launch(cn["claude"], "opus", "continue")      # unchanged claude_launch = what eb1ffb9 did
new_argv2, new_env2 = maude.launch_spec("Claude Code", "login", "opus", "home", False, cn, "continue")
check("2d: pinned --model as before", new_argv2 == old_argv2 and "claude-opus" in " ".join(new_argv2) and "[1m]" in " ".join(new_argv2), (new_argv2, old_argv2))
pins = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL")
check("2d: pinned ids as before", all(new_env2.get(k) == old_env2.get(k) and new_env2.get(k) for k in pins), {k: (new_env2.get(k), old_env2.get(k)) for k in pins})
check("2d: no Foundry key reaches the login launch", "ANTHROPIC_FOUNDRY_API_KEY" not in new_env2 and "ANTHROPIC_FOUNDRY_BASE_URL" not in new_env2)

# 3: `claude mcp` gets a scrubbed environment
os.environ.update(ANTHROPIC_FOUNDRY_API_KEY="fk3", AWS_ACCESS_KEY_ID="AK3", OPENAI_API_KEY="oa3")
seen_env = []
real_run, real_exe = maude.subprocess.run, maude.plat_real_claude
maude.subprocess.run = lambda cmd, **kw: seen_env.append(kw.get("env")) or maude.subprocess.CompletedProcess(cmd, 0, "", "")
maude.plat_real_claude = lambda: "claude"
try:
    maude._claude_mcp("get", "x", capture=True)
    maude._claude_mcp("login", "x")
finally:
    maude.subprocess.run, maude.plat_real_claude = real_run, real_exe
check("3: claude mcp env has no platform keys", len(seen_env) == 2 and all(isinstance(e, dict) and not [k for k in ("ANTHROPIC_FOUNDRY_API_KEY", "AWS_ACCESS_KEY_ID", "OPENAI_API_KEY") if k in e] for e in seen_env), seen_env)
sys.exit(1 if fails else 0)
