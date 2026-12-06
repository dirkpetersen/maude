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
sys.exit(1 if fails else 0)
