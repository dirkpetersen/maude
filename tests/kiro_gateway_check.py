"""AWS Kiro provider checks: fake gateway, no network, no kiro-cli, no login. Run by tests/test-kiro-gateway.sh with HOME =
a mktemp dir (every Maude path derives from it). Imports light/maude.py for real (needs textual)."""
import json
import os
import signal
import stat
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


assert maude.SANDBOXED
msgs = []
say = msgs.append
ctx = lambda: maude.launch_context()

# a fake gateway: same flags, /health, count_tokens that wants the Bearer token; writes what it saw
KG = maude.KG_DIR
(KG / ".venv" / "bin").mkdir(parents=True)
(KG / ".venv" / "bin" / "python").symlink_to(sys.executable)
(KG / "main.py").write_text('''
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
a = sys.argv[1:]
host, port = a[a.index("--host") + 1], int(a[a.index("--port") + 1])
json.dump({"argv": a, "env": dict(os.environ), "cwd": os.getcwd()}, open("seen.json", "w"))
class H(BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self._send(200, {"status": "ok"}) if self.path == "/health" else self._send(404, {})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        ok = self.headers.get("Authorization") == "Bearer " + os.environ["KIRO_GATEWAY_API_KEY"]
        self._send(200, {"input_tokens": 1}) if ok and self.path == "/v1/messages/count_tokens" else self._send(401, {})
HTTPServer((host, port), H).serve_forever()
''')

# 1. not installed: a clear refusal, nothing started
c = ctx()
check("not installed: gateway reported missing", not maude.kiro_gateway_installed())
ok = maude.kiro_prepare(c, ask=lambda _: "n", say=say)
check("not installed: refused with a clear message", ok is False and any("not installed" in m for m in msgs), msgs)
check("not installed: no state file", not maude.KG_STATE.exists())
try:
    maude.launch_spec("Claude Code", "kiro", "auto", "work", False, c)
    raised = False
except ValueError:
    raised = True
check("launch_spec raises when the gateway is not running", raised)
(KG / ".maude-ok").write_text("")
check("installed once the marker exists", maude.kiro_gateway_installed())

# 2. start (kiro-cli is a fake that is logged in)
kiro = home / "kiro-cli"
kiro.write_text("#!/bin/sh\nexit 0\n")
kiro.chmod(0o755)
maude._agent_exe = lambda tool, answer: str(kiro)
os.environ.update(AWS_ACCESS_KEY_ID="AK", OPENAI_API_KEY="oa", ANTHROPIC_FOUNDRY_API_KEY="fk", XAI_API_KEY="xa",
                  ACP_TRUST_TOOLS="true", MCP_DISCOVERY="all", SERVER_HOST="0.0.0.0", ANTHROPIC_API_KEY="amb")
c = ctx()
msgs.clear()
try:
    ok = maude.kiro_prepare(c, ask=lambda _: "n", say=say, ensure=lambda env, exe, say=say: maude.kiro_gateway_ensure(env, exe, say=say, timeout=20))
    check("prepare: gateway up, ctx filled", ok is True and c.get("kiro", {}).get("url", "").startswith("http://127.0.0.1:"), (ok, msgs))
    st = json.loads(maude.KG_STATE.read_text())
    check("state file: 0600", stat.S_IMODE(os.stat(maude.KG_STATE).st_mode) == 0o600, oct(os.stat(maude.KG_STATE).st_mode))
    check("state file: pid, port, 32-byte token", isinstance(st["pid"], int) and st["port"] > 0 and len(st["token"]) >= 43, st)
    check("log file: 0600", stat.S_IMODE(os.stat(maude.KG_LOG).st_mode) == 0o600)
    seen = json.loads((KG / "seen.json").read_text())
    senv = seen["env"]
    check("gateway argv: 127.0.0.1 and the port", seen["argv"] == ["--host", "127.0.0.1", "--port", str(st["port"])], seen["argv"])
    check("gateway env: token, trust off, MCP off, tiktoken cache seeded dir",
          senv.get("KIRO_GATEWAY_API_KEY") == st["token"] and senv.get("ACP_TRUST_TOOLS") == "false"
          and senv.get("MCP_DISCOVERY") == "off" and senv.get("TIKTOKEN_CACHE_DIR") == str(KG / "tiktoken-cache"),
          {k: senv.get(k) for k in ("ACP_TRUST_TOOLS", "MCP_DISCOVERY", "TIKTOKEN_CACHE_DIR")})
    check("gateway env: no other platform key, no user gateway setting",
          not any(k in senv for k in ("AWS_ACCESS_KEY_ID", "OPENAI_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY", "XAI_API_KEY",
                                      "ANTHROPIC_API_KEY", "SERVER_HOST")), [k for k in senv if "KEY" in k or "AWS" in k])
    check("gateway runs in its own folder, ACP workspace is an empty Maude folder",
          seen["cwd"] == str(KG) and senv.get("ACP_WORKSPACE_DIR") == str(maude.KG_WORKDIR))

    # 3. reuse
    msgs.clear()
    c2 = ctx()
    gw2 = maude.kiro_gateway_ensure(c2["environ"], str(kiro), say=say)
    st2 = json.loads(maude.KG_STATE.read_text())
    check("running gateway is reused (same pid, port, token, nothing said)", gw2 == c["kiro"] and st2 == st and not msgs, (gw2, msgs))
    check("probe: a wrong token is refused", not maude.kiro_probe(st["port"], "wrong"))
    envf = KG / ".env"
    check("empty 0600 .env in the gateway dir (stops load_dotenv)", envf.is_file() and envf.stat().st_size == 0
          and stat.S_IMODE(envf.stat().st_mode) == 0o600)

    # a recycled pid: the state names a live process that is not our gateway; the token must never be probed with
    real_state = maude.KG_STATE.read_text()
    maude.KG_STATE.write_text(json.dumps({"pid": os.getpid(), "port": st["port"], "token": "SECRET-OLD-TOKEN"}))
    probed = []
    gw3 = maude.kiro_gateway_ensure(c["environ"], str(kiro), say=say,
                                    probe=lambda p, t: (probed.append(t), maude.kiro_probe(p, t))[1], timeout=20)
    st3 = json.loads(maude.KG_STATE.read_text())
    check("recycled pid: old token never sent, a new gateway started", "SECRET-OLD-TOKEN" not in probed and gw3
          and st3["pid"] != os.getpid() and st3["token"] != "SECRET-OLD-TOKEN", (probed, st3))
    os.kill(st["pid"], signal.SIGTERM)  # the first fake gateway
    st = st3
    c["kiro"] = gw3

    # 4. what Claude Code gets
    argv, env = maude.launch_spec("Claude Code", "kiro", "opus", "work", False, c, "continue")
    check("claude env: base URL and auth token", env.get("ANTHROPIC_BASE_URL") == c["kiro"]["url"]
          and env.get("ANTHROPIC_AUTH_TOKEN") == st["token"])
    check("claude env: never ANTHROPIC_API_KEY (not even the ambient one)", "ANTHROPIC_API_KEY" not in env)
    check("claude env: no other platform variable", not any((k.startswith(("AWS_", "OPENAI_", "ANTHROPIC_FOUNDRY_")) and k not in ("AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE")) or k in ("XAI_API_KEY",
          "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY") for k in env), [k for k in env if "KEY" in k])
    check("claude argv: gateway auto model, no [1m] anywhere",
          "--model" in argv and argv[argv.index("--model") + 1] == "claude-auto" and "--continue" in argv
          and not any("[1m]" in str(v) for v in env.values()) and env.get("ANTHROPIC_MODEL") == "claude-auto", argv)
    argv, _ = maude.launch_spec("Claude Code", "kiro", "claude-opus-4-8", "work", False, c)
    check("claude argv: an explicit claude-* id is passed through", argv[argv.index("--model") + 1] == "claude-opus-4-8", argv)
    argv, _ = maude.launch_spec("Claude Code", "kiro", "auto", "work", False, c)
    check("claude argv: permission mode auto", argv[argv.index("--permission-mode") + 1] == "auto")
finally:
    try:
        os.kill(json.loads(maude.KG_STATE.read_text())["pid"], signal.SIGTERM)  # the fake gateway, by its own pid
    except (OSError, ValueError, KeyError):
        pass

# 4b. Kiro's "allow all actions" box makes AWS Kiro for Claude Code refuse
cb = dict(ctx(), kiro_allow_all=True)
blk = maude.launch_block("Claude Code", "kiro", "work", cb)
check("kiro_allow_all on: launch refused with the Settings message",
      blk == ("AWS Kiro for Claude Code needs 'Kiro: allow all actions' off in Settings.", "workhome"), blk)
check("kiro_allow_all off: launch allowed", maude.launch_block("Claude Code", "kiro", "work", dict(cb, kiro_allow_all=False)) == ("", ""))

# 4c. a Foundry/Bedrock user never snaps to AWS Kiro (prefer = the detected backend)
U, CU = maude.load_usage(), maude.load_custom()
for be in ("foundry", "bedrock"):
    check("snap back to Claude Code with hint %s (Work) -> %s" % (be, be),
          maude.valid_choice("work", "Claude Code", "xai", U, CU, prefer=be) == ("Claude Code", be))
    check("snap from Crush to Claude Code with hint %s (Work) -> %s" % (be, be),
          maude.valid_choice("work", "Crush", "anthropic", U, CU, prefer=be)[1] == be)
check("no hint, Work: a snap takes the first allowed provider (Bedrock, alphabetical)", maude.valid_choice("work", "Claude Code", "xai", U, CU) == ("Claude Code", "bedrock"))
check("hint that Work does not allow falls back to the first allowed", maude.valid_choice("work", "Claude Code", "xai", U, CU, prefer="anthropic")[1] == "bedrock")
check("Home never gets kiro", maude.valid_choice("home", "Claude Code", "kiro", U, CU, prefer="kiro")[1] == "anthropic")

# 5. Windows/macOS: a clear refusal
maude.IS_WIN = True
msgs.clear()
check("native: refused with a clear message", maude.kiro_prepare({"environ": {}}, say=say) is False and any("not supported" in m for m in msgs), msgs)
maude.IS_WIN = False

# 6. a gateway that never answers: clear message, no hang
for f in (maude.KG_STATE,):
    f.unlink()
msgs.clear()
(KG / "main.py").write_text("import time\ntime.sleep(30)\n")
gw = maude.kiro_gateway_ensure(os.environ.copy(), str(kiro), say=say, probe=lambda p, t: False, sleep=lambda s: None, timeout=1)
check("gateway never ready: None and a message with the log path", gw is None and any(str(maude.KG_LOG) in m for m in msgs), (gw, msgs))
try:
    os.kill(json.loads(maude.KG_STATE.read_text())["pid"], signal.SIGTERM)
except (OSError, ValueError, KeyError):
    pass

# 7. platform table
check("platform AWS Kiro: label, Work only by default, no key file", dict(maude.USAGE_PLATFORMS)["kiro"] == "AWS Kiro"
      and maude.usage_defaults()["platforms"]["kiro"] == {"home": False, "work": True} and "kiro" not in maude.KEY_ONLY_PLATFORMS)
check("provider label AWS Kiro, Claude Code only, after Bedrock", maude.PROVIDER_LABELS["kiro"] == "AWS Kiro"
      and maude.AGENT_PROVIDERS["Claude Code"][:3] == ("anthropic", "bedrock", "kiro") and not any("kiro" in v for k, v in maude.AGENT_PROVIDERS.items() if k != "Claude Code"))

sys.exit(1 if fails else 0)
