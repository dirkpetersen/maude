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

_ud = maude.usage_defaults
maude.usage_defaults = lambda: {**_ud(), "split": True}  # these checks run with Home and Work separate (the real default is off)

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
    a, _ = maude.launch_spec(agent, [p for p in maude.AGENT_PROVIDERS[agent] if p not in ("kiro", "bedrock", "foundry")][0], "auto", "home", False, ctx0())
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
check("--trust-all-tools for Kiro only, and always in the sandbox",
      [a for a in maude.AGENTS if "--trust-all-tools" in maude.tool_command(a, "auto", False)] == ([] if maude.is_native() else ["Kiro CLI"]))

# D: review fixes. 2a/2b: Foundry user whose last agent was Kiro; never lower a tick; the notice names the raised ticks.
for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
    if f.exists():
        f.unlink()
maude.save_tool("Kiro CLI")
maude.save_settings({"usage": {"agents": {"Codex": {"home": True, "work": False}, "Claude Code": {"home": True, "work": False}}}})   # a user tick that must stay; Claude Code saved unticked for Work
projs2 = [home / "Maude" / "Projects" / n for n in ("k1", "k2")]
for p in projs2:
    p.mkdir(parents=True)
res2 = maude.migrate_workhome(lambda: projs2)
u = maude.load_usage()
check("2a: Claude Code and Foundry are ticked for Work", u["agents"]["Claude Code"]["work"] and u["platforms"]["foundry"]["work"], u["agents"]["Claude Code"])
check("2a: a user tick is never lowered", u["agents"]["Codex"] == {"home": True, "work": False} and u["agents"]["Claude Code"]["home"])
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

# E: OpenCode, Crush, Codex, Grok launch with exactly one provider (stage 2d)
import json
for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
    if f.exists():
        f.unlink()
rc.write_text("")
for n in ("openai", "xai", "fireworks", "openrouter", "perplexity"):
    (kd / n).write_text("key-" + n)
maude.write_secret(maude.anthropic_key_file(), "key-anthropic")
ALLKEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY", "FIREWORKS_API_KEY", "OPENROUTER_API_KEY", "MAUDE_CUSTOM_KEY")
os.environ.update({k: "AMBIENT" for k in ALLKEYS + ("PERPLEXITY_API_KEY", "AWS_ACCESS_KEY_ID")})
cm = lambda: maude.launch_context()
for agent, provs in (("OpenCode", ("anthropic", "openai", "openrouter", "fireworks", "xai")),
                     ("Crush", ("anthropic", "openai", "openrouter", "fireworks", "xai")),
                     ("Codex", ("openai",)), ("Grok CLI", ("xai",))):
    for prov in provs:
        a, e = maude.launch_spec(agent, prov, "auto", "home", False, cm())
        mine = maude.KEY_VAR[prov]
        tag_ = "%s/%s" % (agent, prov)
        check(tag_ + ": only the selected key, the saved one", e.get(mine) == "key-" + prov
              and not [k for k in ALLKEYS if k != mine and k in e], {k: e.get(k) for k in ALLKEYS})
        check(tag_ + ": no key in argv or config content", not any("key-" in x for x in a)
              and "key-" not in e.get("OPENCODE_CONFIG_CONTENT", ""), a)
        check(tag_ + ": no perplexity key in Home (Work only by default) and no AWS", "PERPLEXITY_API_KEY" not in e and "AWS_ACCESS_KEY_ID" not in e)
        if agent == "OpenCode":
            cfg = json.loads(e["OPENCODE_CONFIG_CONTENT"])
            pid = maude.OC_PROVIDER_ID[prov]
            check(tag_ + ": argv and enabled_providers", cfg["enabled_providers"] == [pid] and a[-1] == "--continue" and "--model" not in a, (a, cfg))
            m = maude.provider_models("OpenCode", prov)[0][1]
            a2, _ = maude.launch_spec(agent, prov, m, "home", False, cm())
            check(tag_ + ": --model provider/model", a2[1:3] == ["--model", "%s/%s" % (pid, m)], a2)
        elif agent == "Crush":
            m = maude.auto_model("Crush", prov)  # auto = the first model, but not gpt-6.3-astra
            maude.write_launch_files(agent, prov, "auto", cm())
            cd = maude.crush_dir(prov)
            cj = json.loads((cd / "crush.json").read_text())
            check(tag_ + ": crush.json one provider, first model, $VAR", list(cj["providers"]) == [prov]
                  and cj["models"]["large"]["model"] == m and cj["providers"][prov]["api_key"] == "$" + mine
                  and "key-" not in (cd / "crush.json").read_text(), cj)
            check(tag_ + ": env points at the Maude dir", e["CRUSH_GLOBAL_CONFIG"] == str(cd) and e["CRUSH_GLOBAL_DATA"] == str(cd / "data"))
            check(tag_ + ": argv has no --model", a[1:] == ["--continue"], a)
            if os.name == "posix":
                check(tag_ + ": modes 0600 file, 0700 dirs", ((cd / "crush.json").stat().st_mode & 0o777) == 0o600
                      and (cd.stat().st_mode & 0o777) == 0o700 and ((cd / "data").stat().st_mode & 0o777) == 0o700)
        elif agent == "Codex":
            check(tag_ + ": -c provider, -m kept", a[1:3] == ["-c", 'model_provider="maude-openai"'] and a[-2:] == ["resume", "--last"], a)
        else:
            check(tag_ + ": plain grok command", a == ["grok", "-c"], a)
        os.environ.update({k: "AMBIENT" for k in ALLKEYS})
    # key missing -> refusal that opens Settings on that platform
    for prov in provs[:1]:
        c = cm()
        c["keys"] = dict(c["keys"], **{prov: ""})
        msg, page = maude.launch_block(agent, prov, "home", c)
        if agent in ("Codex", "Grok CLI"):  # the platform entry without a key = the agent's own login, no Settings page
            la, le = maude.launch_spec(agent, "login", "auto", "home", False, c)
            check("%s/%s: no saved key starts the own login, not refused" % (agent, prov), (msg, page) == ("", ""), (msg, page))
            check("%s/%s: no key = same argv and env as the old login launch" % (agent, prov),
                  maude.launch_spec(agent, prov, "auto", "home", False, c) == (la, le))
        else:
            check("%s/%s: no saved key is refused, Settings page %s" % (agent, prov, prov), "no saved key" in msg and page == prov, (msg, page))
# login: scrubbed, no key of anyone, no provider config
for agent in ("Codex", "Grok CLI"):
    _c = cm(); _c["keys"] = dict(_c["keys"], openai="", xai="")
    a, e = maude.launch_spec(agent, "login", "auto", "home", False, _c)
    check(agent + " login: scrubbed env, no -c provider", not [k for k in ALLKEYS if k in e] and "model_provider" not in " ".join(a), a)
# Work: perplexity only when ticked
_, e = maude.launch_spec("Grok CLI", "xai", "auto", "work", False, cm())
check("Grok xai in Work: perplexity follows the tick", ("PERPLEXITY_API_KEY" in e) == maude.platform_allowed_in("work", "perplexity", maude.load_usage()))
# custom endpoint
maude.save_settings({"custom": {"type": "openai", "url": "https://gw.example/v1", "model": "my-model"}})
maude.write_secret(maude.opencode_key_file(), "key-custom")
a, e = maude.launch_spec("OpenCode", "custom", "auto", "home", False, cm())
cfg = json.loads(e["OPENCODE_CONFIG_CONTENT"])
check("OpenCode custom: provider block, key by file reference only", a[1:3] == ["--model", "maude-custom/my-model"]
      and cfg["provider"]["maude-custom"]["options"]["apiKey"] == "{file:%s}" % maude.opencode_key_file().as_posix()
      and "key-custom" not in e["OPENCODE_CONFIG_CONTENT"] and not [k for k in ALLKEYS if k in e and k != "MAUDE_CUSTOM_KEY"], (a, e))
a, e = maude.launch_spec("Crush", "custom", "auto", "home", False, cm())
maude.write_launch_files("Crush", "custom", "auto", cm())
cj = json.loads((maude.crush_dir("custom") / "crush.json").read_text())
check("Crush custom: auto = the custom model, key via MAUDE_CUSTOM_KEY", cj["models"]["large"]["model"] == "my-model"
      and e.get("MAUDE_CUSTOM_KEY") == "key-custom" and cj["providers"]["maude-custom"]["api_key"] == "$MAUDE_CUSTOM_KEY"
      and "key-custom" not in (maude.crush_dir("custom") / "crush.json").read_text() and "OPENAI_API_KEY" not in e)
a, e = maude.launch_spec("Codex", "custom", "auto", "home", False, cm())
check("Codex custom: provider maude-custom, MAUDE_CUSTOM_KEY", e.get("MAUDE_CUSTOM_KEY") == "key-custom" and "OPENAI_API_KEY" not in e
      and 'model_providers.maude-custom.env_key="MAUDE_CUSTOM_KEY"' in a, a)
check("custom launches are allowed", all(maude.launch_block(x, "custom", "home", cm()) == ("", "") for x in ("OpenCode", "Crush", "Codex")))
c = cm()
c["keys"] = dict(c["keys"], custom="")
check("OpenCode custom without a key is refused", maude.launch_block("OpenCode", "custom", "home", c)[1] == "custom")
check("Crush custom without a key still starts", maude.launch_block("Crush", "custom", "home", c) == ("", ""))
maude.save_settings({"custom": {"type": "openai", "url": "https://gw.example/v1", "model": ""}})
check("OpenCode/Crush custom without a model is refused", all(maude.launch_block(x, "custom", "home", cm())[1] == "custom" for x in ("OpenCode", "Crush")))
maude.save_settings({"custom": {"type": "openai", "url": "ftp://bad", "model": "m"}})
check("a bad custom URL is refused, not launched", maude.launch_block("OpenCode", "custom", "home", cm())[1] == "custom")
maude.save_settings({"custom": {"type": "openai", "url": "https://gw.example/v1", "model": "my-model"}})
# Codex with Bedrock and Foundry: credentials from the Claude setup (clauderc, ~/.aws), secret only in the env, one platform
u = maude.usage_defaults()
maude.SETTINGS_FILE.unlink(missing_ok=True)  # section D saved Codex Work off on purpose; back to the default ticks
if maude.usage_share_file():
    maude.usage_share_file().unlink(missing_ok=True)
maude.save_settings({"usage": u, "custom": {"type": "openai", "url": "https://gw.example/v1", "model": "my-model"}})
rc.write_text("export CLAUDE_CODE_USE_FOUNDRY='1'\nexport ANTHROPIC_FOUNDRY_BASE_URL='https://res.services.ai.azure.com/anthropic'\n"
              "export ANTHROPIC_FOUNDRY_API_KEY='fk-secret'\n")
for v in ("ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_BASE_URL", "CLAUDE_CODE_USE_FOUNDRY", "AWS_REGION"):
    os.environ.pop(v, None)  # earlier sections copied credentials into os.environ
os.environ.update({k: "AMBIENT" for k in ALLKEYS + ("AWS_ACCESS_KEY_ID",)})
a, e = maude.launch_spec("Codex", "foundry", "auto", "work", False, cm())
cj = " ".join(a)
check("Codex foundry: provider on the derived /openai/v1 URL, wire responses", 'model_provider="maude-foundry"' in a
      and 'model_providers.maude-foundry.base_url="https://res.services.ai.azure.com/openai/v1"' in a
      and 'model_providers.maude-foundry.wire_api="responses"' in a
      and 'model_providers.maude-foundry.env_key="AZURE_OPENAI_API_KEY"' in a
      and 'model_providers.maude-foundry.env_http_headers={ api-key = "AZURE_OPENAI_API_KEY" }' in a, a)
check("Codex foundry: key only in AZURE_OPENAI_API_KEY, not in argv", e.get("AZURE_OPENAI_API_KEY") == "fk-secret"
      and "fk-secret" not in cj, a)
check("Codex foundry: every other platform scrubbed", not [k for k in ALLKEYS + ("AWS_ACCESS_KEY_ID",) if k in e], sorted(e))
check("Codex foundry: auto = first Foundry model as -m", "-m" in a and a[a.index("-m") + 1] == "gpt-6.2-astra", a)
a2, _ = maude.launch_spec("Codex", "foundry", "my-deployment", "work", False, cm())
check("Codex foundry: a chosen deployment name is passed", a2[a2.index("-m") + 1] == "my-deployment", a2)
check("Codex foundry in Work is allowed, in Home is refused with the Settings page of the ticks",
      maude.launch_block("Codex", "foundry", "work", cm()) == ("", "") and maude.launch_block("Codex", "foundry", "home", cm())[1] == "workhome")
check("foundry_openai_url forms", [maude.foundry_openai_url(x) for x in ("https://r.services.ai.azure.com/anthropic/", "https://r.openai.azure.com",
      "https://r.openai.azure.com/openai/v1/", "https://gw.example/x/anthropic")]
      == ["https://r.services.ai.azure.com/openai/v1", "https://r.openai.azure.com/openai/v1", "https://r.openai.azure.com/openai/v1", "https://gw.example/x/openai/v1"])
try:
    maude.foundry_openai_url("https://gw.example/other")
    check("foundry_openai_url refuses an unknown path", False)
except ValueError:
    check("foundry_openai_url refuses an unknown path", True)
c = cm()
c["claude"] = dict(c["claude"], rc={})
check("Codex foundry without key/URL is refused, Settings page foundry", maude.launch_block("Codex", "foundry", "work", c)[1] == "foundry")
# Claude Code with Foundry is untouched
ca, ce = maude.launch_spec("Claude Code", "foundry", "opus", "work", False, cm())
check("Claude Code foundry unchanged", ce.get("ANTHROPIC_BASE_URL") == "https://res.services.ai.azure.com/anthropic" and "AZURE_OPENAI_API_KEY" not in ce, ce.get("ANTHROPIC_BASE_URL"))
# Bedrock: profile + region from Maude's AWS setup
rc.write_text("export CLAUDE_CODE_USE_BEDROCK='1'\nexport AWS_REGION='us-east-2'\n")
maude.AWS_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
maude.AWS_CONFIG_PATH.write_text("[profile bedrock]\nregion = us-east-2\n")
a, e = maude.launch_spec("Codex", "bedrock", "auto", "work", False, cm())
check("Codex bedrock: built-in amazon-bedrock-runtime, profile and region as -c, no key anywhere in argv",
      a[1:3] == ["-c", 'model_provider="amazon-bedrock-runtime"']
      and 'model_providers.amazon-bedrock-runtime.aws.profile="bedrock"' in a
      and 'model_providers.amazon-bedrock-runtime.aws.region="us-east-2"' in a
      and not [x for x in a if "base_url" in x or "AMBIENT" in x], a)
check("Codex bedrock: AWS_PROFILE/AWS_REGION in env, auto = first Bedrock model",
      e.get("AWS_PROFILE") == "bedrock" and e.get("AWS_REGION") == "us-east-2"
      and a[a.index("-m") + 1] == "global.openai.gpt-6.3-astra", (a, e.get("AWS_PROFILE")))
check("Codex bedrock: no Foundry/Azure/OpenAI/Anthropic variable", not [k for k in ALLKEYS + ("AZURE_OPENAI_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY") if k in e], sorted(e))
check("Codex bedrock in Work is allowed", maude.launch_block("Codex", "bedrock", "work", cm()) == ("", ""))
maude.AWS_CONFIG_PATH.write_text("")
rc.write_text("")
check("Codex bedrock without a profile or keys is refused, Settings page bedrock", maude.launch_block("Codex", "bedrock", "work", cm())[1] == "bedrock")
rc.write_text("export AWS_ACCESS_KEY_ID='AKIAX'\nexport AWS_SECRET_ACCESS_KEY='sk-aws'\nexport AWS_REGION='eu-west-1'\n")
a, e = maude.launch_spec("Codex", "bedrock", "auto", "work", False, cm())
check("Codex bedrock with keys in clauderc only (Windows/macOS style): keys in env, not in argv, no profile override",
      e.get("AWS_ACCESS_KEY_ID") == "AKIAX" and e.get("AWS_SECRET_ACCESS_KEY") == "sk-aws" and "AWS_PROFILE" not in e
      and "sk-aws" not in " ".join(a) and not [x for x in a if ".aws.profile" in x] and 'model_providers.amazon-bedrock-runtime.aws.region="eu-west-1"' in a, (a, sorted(e)))
rc.write_text("")
# Model column
ids = lambda ag, pv: [i for _, i in maude.agent_models(ag, None, pv, "my-model")]
check("Model column: auto first, then the provider's models", ids("Crush", "xai")[0] == "auto" and ids("Crush", "xai")[1:] == [i for _, i in maude.provider_models("Crush", "xai")]
      and ids("OpenCode", "openrouter")[1] == "anthropic/claude-opus-5.5" and ids("Codex", "openai")[0] == "auto" and ids("Grok CLI", "xai")[0] == "auto")
check("Model column: custom shows the custom model", ids("Crush", "custom") == ["auto", "my-model"] and ids("Codex", "custom") == ["auto", "my-model"], ids("Crush", "custom"))
check("Model column: login and other agents unchanged", ids("Codex", "login") == [i for _, i in maude.agent_models("Codex")] and ids("Kiro CLI", "login") == [i for _, i in maude.agent_models("Kiro CLI")])
check("resolve_model snaps a foreign model to auto", maude.resolve_model("Crush", "gpt-6.2-sol", provider="xai") == "auto")

# F: open_project end to end in the sandbox (regression: _timed used the Windows-only mx). Only the child is stubbed.
proj = home / "Maude" / "Projects" / "e2e"
proj.mkdir(parents=True, exist_ok=True)
fake = home / ".local" / "bin" / "claude"
fake.parent.mkdir(parents=True, exist_ok=True)
fake.write_text("#!/bin/sh\nexit 0\n")
fake.chmod(0o755)
spawned, real_spawn, real_run = [], maude._spawn, maude.subprocess.run
maude._spawn = lambda argv, env, cwd: spawned.append(argv) or 0
maude.subprocess.run = lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
try:
    os.environ["MAUDE_STEP_TIMING"] = "1"
    _cr = home / ".claude" / ".credentials.json"; _cr.parent.mkdir(parents=True, exist_ok=True)
    _cr.write_text('{"claudeAiOauth": {"accessToken": "t", "expiresAt": %d}}' % ((__import__("time").time() + 3600) * 1000))  # a login, no key
    page = maude.open_project(proj, "opus", tool="Claude Code", provider="login", tag="home")
    check("open_project runs in the sandbox (Claude Code, login, step timing on)", page == "" and len(spawned) == 1, (page, spawned))
except Exception as e:
    check("open_project runs in the sandbox (Claude Code, login, step timing on)", False, repr(e))
finally:
    maude._spawn, maude.subprocess.run = real_spawn, real_run
    os.environ.pop("MAUDE_STEP_TIMING", None)

# F2: the record holds what was last launched: saved when the launch starts, not when it is refused.
rec_of = lambda p: maude.load_projects().get(maude._project_key(p), {})
check("open_project stored agent, provider and model of the launch",
      (rec_of(proj).get("agent"), rec_of(proj).get("provider"), rec_of(proj).get("model")) == ("Claude Code", "anthropic", "opus"), rec_of(proj))
maude._spawn = lambda argv, env, cwd: spawned.append(argv) or 0
try:
    maude.open_project(proj, "", tool="Claude Code", provider="login", tag="home")
    check("an empty model is stored as auto", rec_of(proj).get("model") == "auto", rec_of(proj))
    refused = home / "Maude" / "Projects" / "refused"
    refused.mkdir(parents=True, exist_ok=True)
    real_pause, n = maude._pause, len(spawned)
    maude._pause = lambda *a, **k: None
    page = maude.open_project(refused, "auto", tool="Kiro CLI", provider="login", tag="home")  # Kiro CLI is Work only
    check("a refused launch (not allowed for Home) stores nothing", page and not rec_of(refused) and len(spawned) == n, (page, rec_of(refused)))
    page = maude.open_project(refused, "auto", tool="Claude Code", provider="login", tag=None)
    check("a launch without a tag stores nothing", page == "" and not rec_of(refused), (page, rec_of(refused)))
    maude._pause = real_pause
finally:
    maude._spawn = real_spawn


_cr.unlink(missing_ok=True)
# F3: a project without a stored agent gets the first agent of the Agent column that the ticks of the tag allow and the first
# allowed provider of the Provider column: no detected backend, no saved key test, never the global last agent.
maude.save_tool("Kiro CLI")  # the global last agent must not leak
us, cu = maude.load_usage(), maude.load_custom()
def dctx(rc=None, keys=None):
    c = maude.launch_context()
    c["claude"] = {**c["claude"], "rc": rc or {}, "aws": "", "parked": False, "logged_in": False}
    c["keys"] = keys or {}
    return c
FRC = {"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic", "ANTHROPIC_FOUNDRY_API_KEY": "k"}
BRC = {"CLAUDE_CODE_USE_BEDROCK": "1"}
for be, brc in (("foundry", FRC), ("bedrock", BRC)):
    rp = home / "Maude" / "Projects" / ("rec-" + be)
    rp.mkdir(parents=True, exist_ok=True)
    maude.save_project(rp, tag="work", agent="Claude Code", provider=be, model="opus")
    check("%s: a stored Claude Code record stays" % be,
          maude.valid_choice("work", "Claude Code", be, us, cu, prefer=be) == ("Claude Code", be)
          and maude.load_projects()[maude._project_key(rp)]["provider"] == be)
check("default ticks, Work: Claude Code + Foundry (no keys needed)", maude.default_choice("work", us, cu) == ("Claude Code", "foundry"))
check("default ticks, untagged: Claude Code + Foundry", maude.default_choice(None, us, cu) == ("Claude Code", "foundry"))
check("default ticks, Home: Claude Code + Anthropic (Foundry is not ticked for Home)", maude.default_choice("home", us, cu) == ("Claude Code", "anthropic"))
_ch = maude.load_usage(); _ch["agents"]["Crush"]["home"] = not _ch["agents"]["Crush"]["home"]   # any one tick changed
check("one tick changed, Work: first allowed provider = Claude Code + Bedrock", maude.default_choice("work", _ch, cu) == ("Claude Code", "bedrock"))
_ca = maude.load_usage()
for _m in ("home", "work"):
    _ca["agents"]["Claude Code"][_m] = True; _ca["platforms"]["anthropic"][_m] = True
check("Anthropic also ticked for Work: Claude Code + Anthropic for both tags",
      all(maude.default_choice(t, _ca, cu) == ("Claude Code", "anthropic") for t in ("home", "work")))
check("default ticks: Antigravity is off for Home and Work", maude.usage_defaults()["agents"]["Antigravity"] == {"home": False, "work": False})
check("default ticks give no tick warning", not maude.tick_warnings(maude.usage_defaults(), None))
maude.save_tool("Codex")  # the global last agent must not leak
_ag = maude.load_usage(); _ag["agents"]["Antigravity"]["home"] = True; _ag["platforms"]["google"]["home"] = True
check("strict order: Antigravity ticked for Home is the Home default, not Claude Code", maude.default_choice("home", _ag, cu)[0] == "Antigravity")
_kw = maude.load_usage()  # Work with AWS Kiro as the only Claude Code platform: it is the sandbox default, never native
for _k in ("bedrock", "foundry", "perplexity"):
    _kw["platforms"][_k]["work"] = False
_kw["agents"]["Crush"]["work"] = not _kw["agents"]["Crush"]["work"]  # not the default ticks any more
check("only AWS Kiro ticked for Work: AWS Kiro in the sandbox", maude.default_choice("work", _kw, cu, "linux-sandbox") == ("Claude Code", "kiro"))
check("only AWS Kiro ticked for Work: never AWS Kiro natively", maude.default_choice("work", _kw, cu, "macos")[1] != "kiro")
# --open with a record that has a tag but no agent (a tag synced from the share): the same rule, whatever backend is in use
_oo, _launched = maude.open_project, []
maude.open_project = lambda path, model, **k: _launched.append((k.get("tool"), k.get("provider"), k.get("tag"))) or ""
maude.save_settings({"workhome_notice": 1, "projects_migrated": 1})
_olb, _oapp, _tui = maude.launch_block, maude.MaudeApp, []
class _FakeApp:
    def __init__(self, select=None, **k): _tui.append(select)
    def run(self): pass
try:
    for _t, _want in (("work", "foundry"), ("home", "anthropic")):
        _hp = home / "Maude" / "Projects" / ("open-" + _t); _hp.mkdir(parents=True, exist_ok=True)
        maude.save_project(_hp, tag=_t)
        maude.launch_block = lambda *a, **k: ("", "")   # keys present
        _launched.clear(); _rc = maude.headless_open([str(_hp)])
        check("--open, tag %s and no agent: Claude Code + %s" % (_t, _want), _rc == 0 and _launched == [("Claude Code", _want, _t)], (_rc, _launched))
        if _t == "work":  # no Foundry credentials here: the TUI opens on the folder, nothing is launched
            maude.launch_block = _olb; maude.MaudeApp = _FakeApp
            _launched.clear(); _tui.clear(); _rc = maude.headless_open([str(_hp)])
            check("--open, tag work, no agent and no key: the TUI opens, no launch", _rc == 0 and not _launched and _tui == [str(_hp.resolve())], (_rc, _launched, _tui))
            maude.MaudeApp = _oapp
finally:
    maude.open_project, maude.launch_block, maude.MaudeApp = _oo, _olb, _oapp
# Own login is gone for Claude Code: the platform entry means "saved key first, else the own login".
import time
_cred = home / ".claude" / ".credentials.json"; _kf = maude.anthropic_key_file()
_cred.parent.mkdir(parents=True, exist_ok=True); _kf.parent.mkdir(parents=True, exist_ok=True)
check("default_choice never gives login", all(maude.default_choice(t, us, cu)[1] != "login" for t in ("home", "work", None)))
_oo2, _l2 = maude.open_project, []
maude.open_project = lambda path, model, **k: _l2.append((k.get("tool"), k.get("provider"), k.get("tag"))) or ""
try:
    _lp = home / "Maude" / "Projects" / "open-login"; _lp.mkdir(parents=True, exist_ok=True)
    maude.save_project(_lp, tag="home")
    _cred.write_text('{"claudeAiOauth": {"accessToken": "t", "expiresAt": %d}}' % ((time.time() + 3600) * 1000))
    _rc2 = maude.headless_open([str(_lp)])
    check("--open, tag home, login only: launches directly with Anthropic (the login)", _rc2 == 0 and _l2 == [("Claude Code", "anthropic", "home")], (_rc2, _l2))
finally:
    maude.open_project = _oo2; _cred.unlink(missing_ok=True); _kf.unlink(missing_ok=True)

maude.save_tool("Claude Code")

# G: the crash screen never prints local variables (they hold API keys and the agent's environment).
import subprocess as _sp
crash = ("import sys; sys.path.insert(0, sys.argv[1]); import maude\n"
         "class A(maude.MaudeApp):\n    CSS = ''\n    def compose(self): return []\n"
         "    def on_mount(self):\n        leak = 'sk-' + 'LEAKCHECK'\n        raise RuntimeError('boom')\n"
         "A().run(headless=True)\n")
r = _sp.run([sys.executable, "-c", crash, sys.argv[1]], capture_output=True, text=True, timeout=120)
outp = r.stdout + r.stderr
check("crash screen shows the error but no local values", "boom" in outp and "sk-LEAKCHECK" not in outp, outp[-400:])

# H: migration: the global last-used agent (maude-tool) says nothing about a project. Every untagged project gets
# Claude Code, the tag and provider of the Claude backend; a Home tick is never raised for Kiro / GH Copilot.
def run_h(backend_state, names):
    for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
        if f.exists():
            f.unlink()
    maude.save_tool("Kiro CLI")
    ph = [home / "Maude" / "Projects" / n for n in names]
    for p in ph:
        p.mkdir(parents=True, exist_ok=True)
    res = maude.migrate_workhome(lambda: ph, backend_state)
    recs = maude.load_projects()
    return res, [recs[maude._project_key(p)] for p in ph], maude.load_usage()


stf = dict(maude.claude_state(), logged_in=False, rc={"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic",
                                                     "ANTHROPIC_FOUNDRY_API_KEY": "fk"}, key="", parked=False)
res_h, recs_h, uh = run_h(stf, ["h1", "h2", "h3"])
check("H: global Kiro + Foundry: all Work, Claude Code, provider foundry",
      all(r.get("tag") == "work" and r.get("agent") == "Claude Code" and r.get("provider") == "foundry" for r in recs_h), recs_h)
check("H: Kiro Home tick not raised", not uh["agents"]["Kiro CLI"]["home"] and not uh["agents"]["GitHub Copilot CLI"]["home"], uh["agents"]["Kiro CLI"])
check("H: result has no forced count and the notice names Foundry", res_h["count"] == 3 and "forced" not in res_h
      and "tag Work because you use Azure Foundry" in maude.workhome_notice_text(res_h))
stl = dict(maude.claude_state(), logged_in=True, rc={}, key="", parked=False)
res_h, recs_h, uh = run_h(stl, ["l1", "l2"])
check("H: global Kiro + login: all Home, Claude Code, provider login",
      all(r.get("tag") == "home" and r.get("agent") == "Claude Code" and r.get("provider") == "anthropic" for r in recs_h), recs_h)
check("H: Kiro / Copilot Home ticks stay off", not uh["agents"]["Kiro CLI"]["home"] and not uh["agents"]["GitHub Copilot CLI"]["home"])
old_forced = maude.workhome_notice_text({"count": 3, "forced": 1, "tag": "home", "backend": "login", "raised": []})
check("H: an old stored record with forced still gives a notice", "Your 3 existing projects got the tag Home" in old_forced, old_forced)
# a record that already has an agent keeps it
for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
    if f.exists():
        f.unlink()
pk = home / "Maude" / "Projects" / "keep"
pk.mkdir(parents=True, exist_ok=True)
maude.save_project(str(pk), agent="Codex")
maude.migrate_workhome(lambda: [pk], stl)
check("H: a record with an agent keeps it", maude.load_projects()[maude._project_key(pk)].get("agent") == "Codex")
maude.save_tool("Claude Code")


# H2: global maude-tool = Kiro, Foundry in clauderc, a new Work project without a saved agent: the TUI shows Claude Code
# with Foundry (default ticks), whatever backend is detected.
import asyncio
rc.write_text("export CLAUDE_CODE_USE_FOUNDRY='1'\nexport ANTHROPIC_FOUNDRY_BASE_URL='https://f.example/anthropic'\n"
              "export ANTHROPIC_FOUNDRY_API_KEY='fk'\n")
for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
    if f.exists():
        f.unlink()
maude.save_tool("Kiro CLI")
pw = home / "Maude" / "Projects" / "newwork"
pw.mkdir(parents=True, exist_ok=True)
maude.save_project(str(pw), tag="work")


async def _h2():
    async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        app = pilot.app
        snapped = app._apply_project(str(pw))
        return app._tool, app._provider, snapped


got_h2 = asyncio.run(_h2())
check("H2: new Work project with global Kiro shows Claude Code with Foundry (default ticks), not snapped", got_h2 == ("Claude Code", "foundry", False), got_h2)
check("H2: nothing wrong was stored for it", maude.load_projects()[maude._project_key(pw)].get("provider") in (None, "foundry"))
maude.save_tool("Claude Code")

# I: Google. The key goes to OpenCode/Crush only as the selected provider; Antigravity's login never gets it.
os.environ.update(GEMINI_API_KEY="amb", GOOGLE_API_KEY="amb", GOOGLE_GENERATIVE_AI_API_KEY="amb")
cg = dict(ctx0(), keys=dict(ctx0()["keys"], google="gk"))
_, e = maude.launch_spec("OpenCode", "google", "auto", "home", False, cg)
check("I: OpenCode google gets the saved key, not the ambient ones", e.get("GEMINI_API_KEY") == "gk"
      and "GOOGLE_API_KEY" not in e and "GOOGLE_GENERATIVE_AI_API_KEY" not in e, {k: v for k, v in e.items() if "KEY" in k})
cg["keys"]["openai"] = "ok"
_, e = maude.launch_spec("OpenCode", "openai", "auto", "home", False, cg)
check("I: another provider gets no Google variable", not any(k in e for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY")))
_, e = maude.launch_spec("Antigravity", "login", "auto", "home", False, cg)
check("I: Antigravity own login gets no Google key", not any(k in e for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY")))
a, _ = maude.launch_spec("Crush", "google", "auto", "home", False, cg)
check("I: Crush google starts crush", a[0] == "crush")
for v in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY"):
    os.environ.pop(v, None)


# J: Perplexity CLI gets PERPLEXITY_API_KEY (the saved key) and no other platform variable, only where the tag allows it.
os.environ.update(AWS_ACCESS_KEY_ID="AK", OPENAI_API_KEY="oa", XAI_API_KEY="xa", PERPLEXITY_API_KEY="ambient")
(kd / "perplexity").write_text("pplx-saved")
usage = maude.usage_defaults()
cj = ctx0()
cj["usage"] = usage
cj["keys"]["perplexity"] = "pplx-saved"
a, e = maude.launch_spec("Perplexity CLI", "perplexity", "sonar-pro", "work", False, cj)
check("J: argv", a == ["perplexity-tui.py", "--model", "sonar-pro", "--continue"], a)
check("J: only the saved Perplexity key", e.get("PERPLEXITY_API_KEY") == "pplx-saved", e.get("PERPLEXITY_API_KEY"))
check("J: no other platform variable", not any(k in e for k in ("AWS_ACCESS_KEY_ID", "OPENAI_API_KEY", "XAI_API_KEY")), sorted(e))
check("J: allowed for Work", maude.launch_block("Perplexity CLI", "perplexity", "work", cj, "sonar") == ("", ""))
check("J: Home refuses (agent and platform not ticked)", maude.launch_block("Perplexity CLI", "perplexity", "home", cj)[1] == "workhome")
cj["usage"] = maude.usage_defaults()
cj["usage"]["platforms"]["perplexity"]["work"] = False
check("J: Work refuses while the platform is not ticked for Work", maude.launch_block("Perplexity CLI", "perplexity", "work", cj)[1] == "workhome")
cj["usage"] = usage
cj["keys"]["perplexity"] = ""
check("J: no saved key opens Settings on Perplexity", maude.launch_block("Perplexity CLI", "perplexity", "work", cj)[1] == "perplexity")


# K: native fixes (item numbers of the native-mode review). Platform flags are forced for the block and restored.
def native_ctx(plat="macos", rc=None, environ=None, aws="", parked=False):
    c = ctx0()
    c["platform"] = plat
    c["claude"] = dict(c["claude"], platform=plat, rc=rc or {}, environ=environ or {}, aws=aws, parked=parked, logged_in=False)
    return c
kn = native_ctx()
check("K1: AWS Kiro refused natively, Settings page workhome",
      maude.launch_block("Claude Code", "kiro", "work", kn) == ("AWS Kiro works only in the Maude sandbox.", "workhome"), maude.launch_block("Claude Code", "kiro", "work", kn))
check("K1: default_choice never picks AWS Kiro natively", maude.default_choice("work", maude.load_usage(), maude.load_custom(), "macos")[1] != "kiro")
check("K3: an ambient bedrock profile alone is not Bedrock natively",
      maude.provider_missing("Claude Code", "bedrock", native_ctx(aws="[profile bedrock]\nregion=x\n")) == "bedrock")
check("K3: the sandbox still accepts the ambient profile",
      maude.provider_missing("Claude Code", "bedrock", native_ctx("linux-sandbox", aws="[profile bedrock]\n")) == "")
check("K3/K6: Bedrock flag in the Windows environment counts natively",
      maude.provider_missing("Claude Code", "bedrock", native_ctx("windows", environ={"CLAUDE_CODE_USE_BEDROCK": "1"})) == "")
fenv = {"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic", "ANTHROPIC_FOUNDRY_API_KEY": "fk6"}
check("K6: Foundry from Windows environment variables is accepted", maude.provider_missing("Claude Code", "foundry", native_ctx("windows", environ=fenv)) == "")
kf = native_ctx("windows", environ={**fenv, "PATH": "x"})
kf["claude"].update(exe="claude", bypass=False, key="")
_, fe = maude.launch_spec("Claude Code", "foundry", "opus", "work", False, kf)[0:2]
check("K6: launch_spec passes the Foundry variables to Claude", fe.get("CLAUDE_CODE_USE_FOUNDRY") == "1" and fe.get("ANTHROPIC_FOUNDRY_API_KEY") == "fk6", {k: v for k, v in fe.items() if "FOUNDRY" in k})
_, ce = maude.claude_env_extra({"platform": "macos", "custom": {"url": "https://c.example", "key": "", "model": ""}, "bypass": False})
check("K4: a keyless custom Anthropic endpoint gets the dummy key", ce.get("ANTHROPIC_API_KEY") == maude._DUMMY_API_KEY and "ANTHROPIC_AUTH_TOKEN" not in ce, ce)
_, ce = maude.claude_env_extra({"platform": "macos", "custom": {"url": "https://c.example", "key": "tok", "model": ""}, "bypass": False})
check("K4: a custom key stays the Bearer token", ce.get("ANTHROPIC_AUTH_TOKEN") == "tok" and ce.get("ANTHROPIC_API_KEY") is None, ce)
real_mac = maude.IS_MAC
_st = maude.load_settings(); _st.pop("projects_migrated", None); maude.save_settings(_st)  # earlier sections ran the migration
maude.IS_MAC = True
try:
    kp.parent.mkdir(parents=True, exist_ok=True)
    check("K5: native on writes the managed file", maude.apply_kiro_allow_all(True) == "" and kp.read_text() == maude.KIRO_RULES)
    check("K5: native off removes the managed file", maude.apply_kiro_allow_all(False) == "" and not kp.exists())
    kp.write_text("rules: []\n")
    check("K5: native user file untouched", "your own file" in maude.apply_kiro_allow_all(True) and maude.apply_kiro_allow_all(False) == "" and kp.read_text() == "rules: []\n")
    kp.unlink()
    check("K5: native argv has --trust-all-tools only with the box",
          "--trust-all-tools" not in maude.tool_command("Kiro CLI", "auto", False)
          and "--trust-all-tools" in maude.tool_command("Kiro CLI", "auto", False, True)
          and "--trust-all-tools" in maude.launch_spec("Kiro CLI", "login", "auto", "work", False, dict(ctx0(), kiro_allow_all=True))[0]
          and "--trust-all-tools" not in maude.launch_spec("Kiro CLI", "login", "auto", "work", False, ctx0())[0])
    check("K9: native with no detected backend does not mark the migration done",
          maude.migrate_workhome([], {"rc": {}, "logged_in": False, "environ": {}, "parked": False, "key": "", "aws": ""}) is None
          and maude.load_settings().get("projects_migrated") != 1)
    check("Kd: macOS keys treat NFC and NFD names as one", maude._pkey("/p/\u00e9A") == maude._pkey("/p/e\u0301a"))
    check("Ka: natively only the Perplexity CLI keeps the Perplexity key",
          "perplexity" not in maude.launch_keep("login", "work", usage, "Codex") and "perplexity" in maude.launch_keep("perplexity", "work", usage, "Perplexity CLI"))
finally:
    maude.IS_MAC = real_mac
check("Ka: in the sandbox every agent still gets it (pplx is a tool)", "perplexity" in maude.launch_keep("login", "work", usage, "Codex"))
check("K9: the sandbox migration still marks itself done",
      maude.migrate_workhome([], {"rc": {}, "logged_in": False, "environ": {}, "parked": False, "key": "", "aws": ""}) is not None
      and maude.load_settings().get("projects_migrated") == 1)
# K7: project names
vp = home / "vp"
vp.mkdir(exist_ok=True)
for bad in ("..", ".", ".git", "foo.", "nul", "CON", "com1.txt", "LPT9", "a/b"):
    check("K7: bad name %r refused" % bad, maude.valid_project_name(bad, vp)[1] != "", maude.valid_project_name(bad, vp))
check("K7: ordinary names stay valid", all(maude.valid_project_name(n, vp)[0] == n for n in ("console", "my-app", "a.b", "com10")))
# K8/Kf: Ctrl+C is a quit, a failure is shown and not repainted
_cr.parent.mkdir(parents=True, exist_ok=True)
_cr.write_text('{"claudeAiOauth": {"accessToken": "t", "expiresAt": %d}}' % ((__import__("time").time() + 3600) * 1000))
spawned2, pauses = [], []
real_spawn, real_pause = maude._spawn, maude._pause
maude._pause = lambda m="": pauses.append(m)
try:
    for code, n_spawn, n_pause in ((130, 1, 0), (3, 2, 1)):
        spawned2.clear(); pauses.clear()
        maude._spawn = lambda argv, env, cwd, c=code: spawned2.append(argv) or c
        maude.open_project(proj, "opus", tool="Claude Code", provider="login", tag="home")
        check("K8/Kf: exit code %d -> %d run(s), %d pause(s)" % (code, n_spawn, n_pause), len(spawned2) == n_spawn and len(pauses) == n_pause, (len(spawned2), pauses))
finally:
    maude._spawn, maude._pause = real_spawn, real_pause
    _cr.unlink(missing_ok=True)


# M: a fresh sandbox (no ~/.maude settings or records) on a share that already holds .maude/usage.json and tags.json
# (made by maude.exe without a sandbox): ticks and tags are read as they are, and the migration changes neither file.
import json
for f in (maude.SETTINGS_FILE, maude.PROJECTS_FILE):
    if f.exists():
        f.unlink()
sh = home / "Maude" / ".maude"
import shutil
shutil.rmtree(sh, ignore_errors=True)
sh.mkdir()
pm = [home / "Maude" / "Projects" / n for n in ("m1", "m2")]
for q in pm:
    q.mkdir(parents=True, exist_ok=True)
um = maude.usage_defaults()
um["agents"]["Codex"]["work"] = False
(sh / "usage.json").write_text(json.dumps(um))
(sh / "tags.json").write_text(json.dumps({"m1": "work", "m2": "home"}))
before = ((sh / "usage.json").read_bytes(), (sh / "tags.json").read_bytes())
maude.seed_share(maude.load_settings())
check("M: shared ticks and tags are read by a fresh sandbox",
      maude.load_usage()["agents"]["Codex"]["work"] is False and [maude.project_tag(str(q)) for q in pm] == ["work", "home"])
maude.migrate_workhome(lambda: pm, stl)
check("M: migration leaves the tags and ticks unchanged",
      maude.load_usage() == um and [maude.project_tag(str(q)) for q in pm] == ["work", "home"]
      and ((sh / "usage.json").read_bytes(), (sh / "tags.json").read_bytes()) == before)


# N: Claude Code + anthropic, no usable key, a claude.ai login = start with the login
def anth_ctx(login, key="", rc=None):
    c = ctx0()
    c["keys"] = dict(c["keys"], anthropic=key)
    c["claude"] = dict(c["claude"], rc=rc or {}, logged_in=login, key="")
    c["claude_login"] = login
    c["environ"] = {k: v for k, v in c["environ"].items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE"))}
    c["claude"]["environ"] = dict(c["environ"])
    return c
cn, cl = anth_ctx(True), anth_ctx(True)
check("N1: no key + login: not missing", maude.provider_missing("Claude Code", "anthropic", cn) == "")
a1, e1 = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, cn, "continue")
a2, e2 = maude.launch_spec("Claude Code", "login", "opus", "home", False, cl, "continue")
check("N2: argv and env equal provider login", a1 == a2 and e1 == e2 and "ANTHROPIC_API_KEY" not in e1)
ck = anth_ctx(True, key="sk-test")
_, e3 = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, ck)
ck["claude_key"] = "sk-test"
_, e3 = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, ck)
check("N3: a usable key still wins", e3.get("ANTHROPIC_API_KEY") == "sk-test")
check("N4: no key, no visible login: starts with the login, no Settings page", maude.provider_missing("Claude Code", "anthropic", anth_ctx(False)) == "")
check("N5: OpenCode + anthropic needs the key even with a login",
      maude.provider_missing("OpenCode", "anthropic", anth_ctx(True)) == "anthropic")
check("N6: key helper", maude.anthropic_key_ok({"anthropic": "k"}, {}) and not maude.anthropic_key_ok({}, {})
      and maude.anthropic_key_ok({}, {"ANTHROPIC_BASE_URL": "u"}))


# O: no Own login for the three agents with several backends; the platform entry = saved key, else the own login
for _ag, _pv in (("Claude Code", "anthropic"), ("Codex", "openai"), ("Grok CLI", "xai")):
    check("O1: %s has no Own login entry" % _ag, "login" not in maude.AGENT_PROVIDERS[_ag])
for _ag in ("Antigravity", "Kiro CLI", "GitHub Copilot CLI"):
    check("O1: %s keeps Own login" % _ag, "login" in maude.AGENT_PROVIDERS[_ag])
for _ag, _pv in (("Codex", "openai"), ("Grok CLI", "xai")):
    _k = anth_ctx(False); _k["keys"] = dict(_k["keys"], **{_pv: "key-1"})
    _n = anth_ctx(False); _n["keys"] = dict(_n["keys"], **{_pv: ""})
    _, ek = maude.launch_spec(_ag, _pv, "auto", "home", False, _k)
    ak, _ = maude.launch_spec(_ag, _pv, "auto", "home", False, _k)
    check("O2: %s with a saved key uses it" % _ag, "key-1" in ek.values())
    check("O3: %s old record login = platform, no key: same argv and env as the login launch" % _ag,
          maude.launch_spec(_ag, _pv, "auto", "home", False, _n) == maude.launch_spec(_ag, "login", "auto", "home", False, _n)
          and "key-1" not in maude.launch_spec(_ag, "login", "auto", "home", False, _n)[1].values())
    check("O4: %s no key, no Settings page" % _ag, maude.provider_missing(_ag, _pv, _n) == "")
    check("O5: %s Home/Work ticks still apply to the platform" % _ag,
          maude.provider_block(_ag, "login", "home", maude.load_usage(), {}) == maude.provider_block(_ag, _pv, "home", maude.load_usage(), {}))
check("O6: old record login is read as the platform", maude.norm_provider("Codex", "login") == "openai" and maude.norm_provider("Kiro CLI", "login") == "login"
      and maude._project_record({"agent": "Grok CLI", "provider": "login", "tag": "home"})["provider"] == "xai")
check("O7: valid_choice maps login to the platform", maude.valid_choice("home", "Codex", "login", maude.load_usage(), {}) == ("Codex", "openai"))
# Claude Code: sandbox without key and login = Settings; native without a visible login starts; unticked key = login
_s = anth_ctx(False)
check("O8: sandbox, no key, no visible login: starts (Claude asks for /login itself)", maude.provider_missing("Claude Code", "anthropic", _s) == "")
_nat = anth_ctx(False); _nat["platform"] = "macos"; _nat["claude"] = dict(_nat["claude"], platform="macos")
check("O9: native, no visible login: starts", maude.provider_missing("Claude Code", "anthropic", _nat) == "")
_u = anth_ctx(True); _u["keys"] = dict(_u["keys"], anthropic="sk-unticked"); _u["claude_key"] = ""
_ua, _ue = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, _u)
check("O10: an unticked saved key gives the login, no key in the env", "sk-unticked" not in _ue.values() and "ANTHROPIC_API_KEY" not in _ue
      and (_ua, _ue) == maude.launch_spec("Claude Code", "login", "opus", "home", False, _u))
_e = anth_ctx(True)
for _v in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
    _e["environ"][_v] = "shell-" + _v; _e["claude"]["environ"][_v] = "shell-" + _v
_ea, _ee = maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, _e)
check("O11: shell variables never reach a login launch, no dummy key", not any(v.startswith("shell-") or v == maude._DUMMY_API_KEY for v in _ee.values()), _ee)
check("O12: a shell key alone does not count as a key (login mode)", maude.effective_provider("Claude Code", "anthropic", _e) == "login")
_t = anth_ctx(True); _t["claude_key"] = "sk-ticked"; _t["keys"] = dict(_t["keys"], anthropic="sk-ticked")
check("O13: ticked key and login: the key wins", maude.launch_spec("Claude Code", "anthropic", "opus", "home", False, _t)[1].get("ANTHROPIC_API_KEY") == "sk-ticked")
check("O14: OpenCode + anthropic still uses the saved key without a tick",
      maude.provider_missing("OpenCode", "anthropic", dict(anth_ctx(False), keys=dict(anth_ctx(False)["keys"], anthropic="k"))) == "")
maude.platform_key_file("openai").unlink(missing_ok=True)
check("O15: a Codex keyless model list is the agent's own", [i for _, i in maude.agent_models("Codex", None, "openai")] == [i for _, i in maude.agent_models("Codex")])


# P: the sandbox gate asks `claude auth status` (scrubbed env) when no login file shows one
_cl = home / ".claude"; _cl.mkdir(parents=True, exist_ok=True)
maude.clauderc_path().unlink(missing_ok=True); (home / ".aws" / "credentials").unlink(missing_ok=True)  # nothing configured
for _v in ("ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ.pop(_v, None)
maude.anthropic_key_file().unlink(missing_ok=True)
for _f in (_cl / ".credentials.json",):
    _f.unlink(missing_ok=True)
(_cl / ".credentials.json.sealed").write_text("sealed")  # a store Maude cannot read
_fc = home / ".local" / "bin" / "claude"; _fc.parent.mkdir(parents=True, exist_ok=True)
def _fake(body):
    _fc.write_text("#!/bin/sh\n" + body + "\n"); _fc.chmod(0o755); maude._LOGIN_OK[0] = False
_fake('if [ -n "$ANTHROPIC_API_KEY" ] || [ -n "$ANTHROPIC_BASE_URL" ] || [ -n "$CLAUDE_CODE_USE_BEDROCK" ]; then echo \'{"loggedIn": false}\'; else echo \'{"loggedIn": true}\'; fi')
check("P1: sealed file only: have_claude_login is false, the gate asks claude", not maude.have_claude_login() and maude.creds_gate_precheck() is None)
os.environ["ANTHROPIC_API_KEY"] = "shell-key"
_st = maude.claude_login_status(); os.environ.pop("ANTHROPIC_API_KEY"); maude._LOGIN_OK[0] = False
check("P2: status true (asked with a scrubbed env, a shell key does not decide): no gate", _st is True and maude.creds_gate_blocks() is False)
_fake("echo '{\"loggedIn\": false}'")
check("P3: status false: gate shows", maude.claude_login_status() is False and maude.creds_gate_blocks() is True)
_fake("echo not-json")
check("P4: status unknown: no gate", maude.claude_login_status() is None and maude.creds_gate_blocks() is False)
_fake("echo '{\"loggedIn\": true}'")
maude.claude_login_status()
check("P5: a true answer is cached for the session", maude._LOGIN_OK[0] and maude.creds_gate_precheck() is False)
maude._LOGIN_OK[0] = False; os.environ.pop("ANTHROPIC_API_KEY", None); (_cl / ".credentials.json.sealed").unlink()

# S: split off (the real default). No tag is made, nothing is asked, --open opens an untagged folder directly.
maude.save_settings({"usage": {"split": False}, "projects_migrated": 0})
if maude.usage_share_file():
    maude.usage_share_file().unlink(missing_ok=True)
check("S1: split reads off from the saved ticks", maude.load_usage()["split"] is False)
sf = home / "Maude" / "Projects" / "splitfolder"; sf.mkdir(parents=True, exist_ok=True)
maude.forget_project(sf)
maude.clauderc_path().parent.mkdir(parents=True, exist_ok=True)
maude.clauderc_path().write_text("export CLAUDE_CODE_USE_FOUNDRY='1'\nexport ANTHROPIC_FOUNDRY_BASE_URL='https://f.example/anthropic'\nexport ANTHROPIC_FOUNDRY_API_KEY='fk'\n")
check("S2: migration with split off tags nothing and is not marked done",
      maude.migrate_workhome(lambda: [sf]) is None and maude.project_tag(sf) is None and maude.load_settings().get("projects_migrated") != 1)
opened, real_open, real_app = [], maude.open_project, maude.MaudeApp
maude.open_project = lambda *a, **k: opened.append((a, k)) or ""
def _no_tui(*a, **k):
    raise AssertionError("the TUI must not start")
maude.MaudeApp = _no_tui
try:
    rv = maude.headless_open([str(sf)])
finally:
    maude.open_project, maude.MaudeApp = real_open, real_app
check("S3: --open on an untagged folder opens directly with the default choice",
      rv == 0 and len(opened) == 1 and opened[0][1].get("tool") == "Claude Code" and opened[0][1].get("provider") == "foundry" and opened[0][1].get("tag") is None, opened)
check("S4: open_project itself does not ask for a tag",
      maude.launch_block("Claude Code", "foundry", None, ctx0()) == ("", ""))
maude.save_project(sf, tag="work")
check("S5: a stored tag stays and decides nothing while split is off",
      maude.project_tag(sf) == "work" and maude.eff_tag("work", maude.load_usage()) is None
      and maude.valid_choice("work", "Claude Code", "anthropic", maude.load_usage(), maude.load_custom()) == ("Claude Code", "anthropic"))
maude.save_settings({"usage": {"split": True}, "projects_migrated": 1})
if maude.usage_share_file():
    maude.usage_share_file().unlink(missing_ok=True)  # headless_open seeded it from the split-off settings
check("S6: split on again: the stored tag decides again",
      maude.eff_tag("work", maude.load_usage()) == "work" and maude.project_tag(sf) == "work"
      and maude.valid_choice("work", "Claude Code", "anthropic", maude.load_usage(), maude.load_custom())[1] != "anthropic",
      (maude.load_usage()["split"], maude.eff_tag("work", maude.load_usage()), maude.valid_choice("work", "Claude Code", "anthropic", maude.load_usage(), maude.load_custom())))
maude.clauderc_path().unlink(missing_ok=True)

sys.exit(1 if fails else 0)
