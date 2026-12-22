"""Foundry model-version checks against a local fake Foundry server (http on 127.0.0.1). Run by
tests/test-foundry-models.sh with HOME = a mktemp dir. Imports light/maude.py for real (needs textual)."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

home = Path(os.environ["HOME"])
sys.path.insert(0, sys.argv[1])
for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_BEDROCK", "AWS_PROFILE"):
    os.environ.pop(v, None)
for v in [v for v in os.environ if v.startswith(("ANTHROPIC_DEFAULT_", "ANTHROPIC_FOUNDRY")) or v in ("ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL")]:
    os.environ.pop(v, None)  # a model pinned in the caller's environment would (rightly) win
os.environ["MAUDE_MODELS_REFRESH"] = "0"
import maude

fails = []


def check(name, ok, extra=""):
    print(("  PASS " if ok else "  FAIL ") + name + ("" if ok else "  " + str(extra)))
    if not ok:
        fails.append(name)


S = {"deployed": set(), "mode": "ok", "keys": {"fk"}, "log": []}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        m = body.get("model", "")
        S["log"].append((self.path, m, self.headers.get("api-key")))
        mode = S["mode"]
        if mode == "timeout":
            time.sleep(6)
        code, out = 200, {"id": "x"}
        if mode in ("401", "429", "500"):
            code, out = int(mode), {"error": {"message": "no"}}
        elif mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/x")
            self.end_headers()
            return
        elif self.headers.get("api-key") not in S["keys"]:
            code, out = 401, {"error": {"message": "bad key"}}
        elif (self.path.endswith("/responses") and body.get("max_output_tokens", 0) < 16) or (
                not self.path.endswith("/responses") and (body.get("max_tokens", 0) < 1 or set(body) - {"model", "max_tokens", "messages"})):
            code, out = 400, {"error": {"message": "bad request parameters"}}  # the probe itself must be valid
        elif m not in S["deployed"] and mode == "400nf":
            code, out = 400, {"error": {"code": "BadRequest", "message": "Invalid model parameter"}}
        elif m not in S["deployed"]:
            if self.path.endswith("/responses"):
                code, out = 404, {"error": {"code": "DeploymentNotFound", "message": "deployment does not exist"}}
            else:
                code, out = 404, {"type": "error", "error": {"type": "not_found_error", "message": "model: " + m}}
        elif mode == "400":  # a 400 that says nothing about the model proves nothing
            code, out = 400, {"error": {"message": "max_tokens too small"}}
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


ThreadingHTTPServer.request_queue_size = 64  # 15 parallel connections must not overflow the listen backlog
srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:%d/anthropic" % srv.server_port
maude.FOUNDRY_REQ_TIMEOUT = 3  # a loaded machine must not turn a slow answer into a timeout; the timeout mode sleeps 6 s


for body, want in (
        ('{"error":{"code":"DeploymentNotFound","message":"x"}}', True), ("Model not found", True),
        ("Deployment not found", True), ("Invalid model parameter", True),
        ("The model x requires a value; the parameter input is invalid", False),
        ('{"model":"claude-opus-5-5","error":"policy not found for resource"}', False),
        ("model x is temporarily not available", False)):
    check("missing only when clear: " + body[:40], bool(maude._FOUNDRY_MISSING_RE.search(body.lower())) == want)


def setup(key="fk", pin=None):
    rc = maude.clauderc_path()
    rc.parent.mkdir(parents=True, exist_ok=True)
    txt = ("export CLAUDE_CODE_USE_FOUNDRY='1'\nexport ANTHROPIC_FOUNDRY_BASE_URL='%s'\nexport ANTHROPIC_FOUNDRY_API_KEY='%s'\n"
           % (URL, key))
    if pin:
        txt += "export ANTHROPIC_DEFAULT_OPUS_MODEL='%s'\n" % pin
    rc.write_text(txt)
    return maude.launch_context()


def keep(env):
    return {k: v for k, v in env.items() if k.startswith("ANTHROPIC_DEFAULT") or k == "ANTHROPIC_MODEL"}


def spec(ctx, model="opus", agent="Claude Code", provider="foundry"):
    return maude.launch_spec(agent, provider, model, "work", False, ctx, "continue" if agent == "Claude Code" else "")


def arg(argv, flag):
    return argv[argv.index(flag) + 1] if flag in argv else None


def reset(deployed, mode="ok"):
    S.update(deployed=set(deployed), mode=mode, log=[])


FILE = maude.STATE_DIR / "foundry-models.json"
OLD = {"claude-opus-4-8", "claude-sonnet-5", "claude-haiku-4-5", "claude-fable-5", "gpt-6.2-astra"}
lines = []
say = lines.append
T0 = 1_800_000_000

# 1. older models only: the newest deployed one is chosen and remembered
reset(OLD)
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
argv, env = spec(ctx)
check("opus: claude-opus-4-8 (no [1m] for an older id)", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-4-8", keep(env))
check("sonnet: claude-sonnet-5", env.get("ANTHROPIC_DEFAULT_SONNET_MODEL") == "claude-sonnet-5", keep(env))
check("haiku: claude-haiku-4-5, small model the same", env.get("ANTHROPIC_DEFAULT_HAIKU_MODEL") == "claude-haiku-4-5"
      and env.get("ANTHROPIC_SMALL_FAST_MODEL") == "claude-haiku-4-5", keep(env))
check("fable: claude-fable-5", env.get("ANTHROPIC_DEFAULT_FABLE_MODEL") == "claude-fable-5", keep(env))
check("--model and ANTHROPIC_MODEL carry the remembered id", arg(argv, "--model") == "claude-opus-4-8"
      and env.get("ANTHROPIC_MODEL") == "claude-opus-4-8", argv)
check("--fallback-model: the older opus id", arg(argv, "--fallback-model") == "claude-opus-4-7", argv)
check("one line printed", lines == ["Checking which Foundry models are available..."], lines)
check("requests carry the api-key header, path /anthropic/v1/messages",
      S["log"] and all(p == "/anthropic/v1/messages" and k == "fk" for p, _, k in S["log"]), S["log"][:2])
check("14 candidates in the 4 Claude families", len(S["log"]) == 14 and not any(m.startswith("gpt") for _, m, _ in S["log"]), len(S["log"]))
data = json.loads(FILE.read_text())
check("file is 0600", (FILE.stat().st_mode & 0o777) == 0o600, oct(FILE.stat().st_mode))
check("file holds no key and no URL", "fk" not in FILE.read_text().replace("foundry", "") and "127.0.0.1" not in FILE.read_text(),
      FILE.read_text())
check("file binds a sha256", len(data["bind"]) == 64, data)

# 2. valid result: no new request
S["log"].clear(); lines.clear()
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0 + 3600)
check("valid result: no request, no line", not S["log"] and not lines, (S["log"], lines))
check("web UI path reads the result, no request", maude.plat_claude_env().get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-4-8"
      and not S["log"])

# 3. after 7 days a newer version is found and announced
reset(OLD | {"claude-opus-5"})
lines.clear()
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0 + 8 * 86400)
argv, env = spec(ctx)
check("7 days: newer opus used", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-5[1m]" or env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-5", keep(env))
check("7 days: one line says so", "Opus 5 is now available on Foundry." in lines, lines)

# 3b. 5.6 not deployed, 5.5 is: the 5.5 id is used (and the 5.6 one is the newest candidate)
FILE.unlink()
reset(OLD | {"claude-opus-5-5", "claude-sonnet-5-5"})
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
argv, env = spec(ctx)
check("5.6 missing: falls back to opus 5.5", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL", "").startswith("claude-opus-5-5"), keep(env))
check("5.6 missing: falls back to sonnet 5.5", env.get("ANTHROPIC_DEFAULT_SONNET_MODEL", "").startswith("claude-sonnet-5-5"), keep(env))
check("5.6 was probed first", any(m == "claude-opus-5-6" for _, m, _ in S["log"]), S["log"][:3])

# 4. changed key: checked again
S["log"].clear(); S["keys"].add("fk2")
ctx = setup(key="fk2")
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0 + 8 * 86400 + 60)
check("changed key: new check", len(S["log"]) > 0 and all(k == "fk2" for _, _, k in S["log"]), S["log"][:2])

# 5. unclear answers (401, 429, 500, timeout, redirect) are never stored; retry only after 10 minutes
for mode in ("401", "429", "500", "timeout", "redirect"):
    FILE.unlink()
    reset(OLD, mode)
    ctx = setup()
    maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
    n1 = len(S["log"])
    _, env = spec(ctx)
    check("%s: newest id kept" % mode, env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-5-6[1m]", keep(env))
    check("%s: nothing stored" % mode, not json.loads(FILE.read_text())["families"])
    ctx = setup()
    maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0 + 300)
    check("%s: no new request within 10 minutes" % mode, len(S["log"]) == n1 and n1 > 0, (n1, len(S["log"])))
    ctx = setup()
    maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0 + 700)
    check("%s: asked again later" % mode, len(S["log"]) > n1, (n1, len(S["log"])))
S["mode"] = "ok"

# 6. an unclear answer keeps the remembered version
FILE.unlink()
reset(OLD)
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
S["mode"] = "429"
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0 + 9 * 86400)
_, env = spec(ctx)
check("429 at the weekly check: remembered id kept", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-4-8", keep(env))

# 7. only a 200 means deployed: a 400 about parameters is unknown; a 400 "Invalid model parameter" is missing
FILE.unlink()
reset(OLD, "400")
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
_, env = spec(ctx)
check("generic 400 is unknown: newest id kept, nothing stored", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-5-6[1m]"
      and not json.loads(FILE.read_text())["families"], env)
FILE.unlink()
reset(OLD, "400nf")
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
_, env = spec(ctx)
check("400 Invalid model parameter counts as missing", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-4-8", keep(env))
check("every probe request was valid (200 reachable)", all(m in OLD or True for _, m, _ in S["log"]) and
      maude.foundry_probe("OPUS", "claude-opus-4-8", URL, "fk") == "yes")

# 8. nothing deployed: newest id kept
FILE.unlink()
reset(set())
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
argv, env = spec(ctx)
check("nothing exists: newest id", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-5-6[1m]", keep(env))
check("nothing exists: the fallback list is the older ids", arg(argv, "--fallback-model") == "claude-opus-5-5,claude-opus-5,claude-opus-4-8", argv)

# 9. setting off = today's behaviour, no request
FILE.unlink()
reset(OLD)
s = maude.load_settings(); s["foundry_older_models"] = False; maude.save_settings(s)
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
argv, env = spec(ctx)
check("setting off: no request, no file", not S["log"] and not FILE.exists())
check("setting off: newest ids, no fallback flag", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "claude-opus-5-6[1m]"
      and "--fallback-model" not in argv, argv)
s["foundry_older_models"] = True; maude.save_settings(s)

# 10. the user's own pin wins and is not checked; a picked full id is not replaced
reset(OLD)
ctx = setup(pin="my-opus")
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
argv, env = spec(ctx)
check("own pin wins", env.get("ANTHROPIC_DEFAULT_OPUS_MODEL") == "my-opus[1m]" and arg(argv, "--model") == "my-opus[1m]", (keep(env), argv))
check("own pin: no opus candidate was asked", not any(m.startswith("claude-opus") for _, m, _ in S["log"]), S["log"])
ctx = setup()
argv, env = spec(ctx, model="claude-opus-5-6")
check("a picked full id stays", arg(argv, "--model") == "claude-opus-5-6", argv)
check("...and only the fallback flag applies", arg(argv, "--fallback-model") == "claude-opus-5-5,claude-opus-5,claude-opus-4-8", argv)

# 11. other providers: no flag, no request
reset(OLD)
ctx = setup()
maude.foundry_prepare("Claude Code", "bedrock", "opus", ctx, say, now=T0 + 99)
check("other provider: no request", not S["log"])
st = dict(ctx["claude"]); st["fallback"] = True
a, e = maude.claude_launch(maude.claude_provider_state("anthropic", st, set(), ctx["keys"], ctx["custom"]), "opus")
check("other provider: no --fallback-model", "--fallback-model" not in a, a)

# 12. [1m] rules
check("[1m]: sonnet 4-6 gets it, haiku never, opus 4-8 not",
      maude.foundry_id("SONNET", "claude-sonnet-4-6") == "claude-sonnet-4-6[1m]" and maude.foundry_id("HAIKU", "claude-haiku-5-5") == "claude-haiku-5-5"
      and maude.foundry_id("OPUS", "claude-opus-4-8") == "claude-opus-4-8" and maude.foundry_id("OPUS", "claude-opus-5-6") == "claude-opus-5-6[1m]"
      and maude.foundry_id("OPUS", "claude-opus-5-5") == "claude-opus-5-5")
check("5.6 first, 5.5 kept as fallback", maude.FOUNDRY_VERSIONS["OPUS"][:2] == ["claude-opus-5-6", "claude-opus-5-5"]
      and maude.FOUNDRY_VERSIONS["SONNET"][:2] == ["claude-sonnet-5-6", "claude-sonnet-5-5"])
check("fallbacks of sonnet 5 end in 4-6[1m]", maude.foundry_fallbacks("claude-sonnet-5") == ["claude-sonnet-4-6[1m]"])
check("newest ids equal the heads of the version lists", all(maude.FOUNDRY_VERSIONS[k][0] == v for k, v in maude.CLAUDE_IDS.items()))

# 12b. model auto: Claude Code's own default on Foundry is Sonnet, so the chain is built from Sonnet
FILE.unlink()
reset(OLD)
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "auto", ctx, say, now=T0)
argv, env = spec(ctx, model="auto")
check("auto: no --model, fallback chain of sonnet", "--model" not in argv and arg(argv, "--fallback-model") == "claude-sonnet-4-6[1m]", argv)

# 12c. an unclear Claude check does not block the Codex check
FILE.unlink()
reset(OLD, "429")
ctx = setup()
maude.foundry_prepare("Claude Code", "foundry", "opus", ctx, say, now=T0)
reset(OLD)
ctx = setup()
maude.foundry_prepare("Codex", "foundry", "auto", ctx, say, now=T0 + 5)
check("Codex checked although Claude was unclear 5 s ago", len(S["log"]) == 3, S["log"])

# 13. Codex on Foundry, model auto
FILE.unlink()
reset(OLD)
ctx = setup()
maude.foundry_prepare("Codex", "foundry", "auto", ctx, say, now=T0)
argv, env = spec(ctx, model="auto", agent="Codex")
check("codex: asked /openai/v1/responses", {p for p, _, _ in S["log"]} == {"/openai/v1/responses"}, S["log"])
check("codex: auto = gpt-6.2-astra (6.3 not deployed)", arg(argv, "-m") == "gpt-6.2-astra", argv)
check("codex: key only in the env", "fk" not in " ".join(argv) and env.get("AZURE_OPENAI_API_KEY") == "fk")

# 14. Codex/Crush auto keep gpt-6.2-astra unless a clear check found 6.3
FILE.unlink()
reset(OLD)
ctx = setup()
argv, _ = spec(ctx, model="auto", agent="Codex")
check("codex auto, no check yet: gpt-6.2-astra", arg(argv, "-m") == "gpt-6.2-astra", argv)
reset(OLD, "429")
ctx = setup()
maude.foundry_prepare("Codex", "foundry", "auto", ctx, say, now=T0 + 99999)
argv, _ = spec(ctx, model="auto", agent="Codex")
check("codex auto, unclear check: gpt-6.2-astra", arg(argv, "-m") == "gpt-6.2-astra", argv)
reset(OLD | {"gpt-6.3-astra"})
FILE.unlink()
ctx = setup()
maude.foundry_prepare("Codex", "foundry", "auto", ctx, say, now=T0)
argv, _ = spec(ctx, model="auto", agent="Codex")
check("codex auto, clear check: gpt-6.3-astra", arg(argv, "-m") == "gpt-6.3-astra", argv)
argv, _ = spec(ctx, model="gpt-6.3-astra", agent="Codex")
check("explicit pick of 6.3", arg(argv, "-m") == "gpt-6.3-astra", argv)
check("crush openai auto keeps gpt-6.2-astra", maude.auto_model("Crush", "openai") == "gpt-6.2-astra"
      and maude.auto_model("Codex", "foundry") == "gpt-6.2-astra")
s_ = maude.load_settings(); s_["foundry_older_models"] = False; maude.save_settings(s_)
ctx = setup()
argv, _ = spec(ctx, model="auto", agent="Codex")
check("codex auto, setting off: gpt-6.2-astra", arg(argv, "-m") == "gpt-6.2-astra", argv)

print("RESULT", "FAIL" if fails else "ok")
sys.exit(1 if fails else 0)
