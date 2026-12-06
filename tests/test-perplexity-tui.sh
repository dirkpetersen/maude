#!/usr/bin/env bash
# tests/test-perplexity-tui.sh - light/perplexity-tui.py: request body, answer parsing, history file modes,
# the key never in output, the /search argv. No network (fake post and fake pplx), no textual needed.
# The scratch HOME is a mktemp dir, removed by that path.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TUI="$REPO_ROOT/light/perplexity-tui.py"
suite_header "perplexity-tui.py"

d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"

assert_exit_zero "py_compile" python3 -c "import py_compile,sys; py_compile.compile(sys.argv[1], doraise=True, cfile=sys.argv[2])" "$TUI" "$d/x.pyc"

cat > "$d/t.py" <<'PY'
import importlib.util, json, os, stat, sys, urllib.error, io
spec = importlib.util.spec_from_file_location("ptui", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
from pathlib import Path
base = Path(sys.argv[2])
KEY = "pplx-SECRET-123"
def r(name, val): print("%s=%s" % (name, val))

seen = {}
def post_ok(body, key):
    seen["body"], seen["key"] = json.loads(json.dumps(body)), key
    return {"choices": [{"message": {"role": "assistant", "content": "Hi [1]"}}],
            "search_results": [{"title": "A [x]", "url": "https://a.example"}], "citations": ["https://c.example"]}
hp = m.history_file("/some/dir", base / "perplexity")
s = m.Session("sonar-pro", KEY, hp, post=post_ok)
md = s.handle("hello")
r("body", json.dumps(seen["body"], sort_keys=True))
r("key_passed", seen["key"] == KEY)
r("md", md.replace("\n", "|"))
s.handle("again")
r("body2_msgs", len(seen["body"]["messages"]))
r("dir_mode", oct(stat.S_IMODE(os.stat(hp.parent).st_mode)))
r("file_mode", oct(stat.S_IMODE(os.stat(hp).st_mode)))
r("hist_roundtrip", [x["role"] for x in m.load_history(hp)])
r("hist_has_key", KEY in hp.read_text())
r("hist_other_cwd_differs", m.history_file("/other", base / "perplexity") != hp)
(base / "bad.json").write_text("{not json")
r("hist_corrupt", m.load_history(base / "bad.json"))
r("hist_missing", m.load_history(base / "none.json"))
r("model_cmd", s.handle("/model sonar") + "|" + s.model)
r("model_bad", s.handle("/model a b;rm").startswith("Model now"))
r("clear", s.handle("/clear") + "|" + str(m.load_history(hp)))
r("unknown", s.handle("/nope").startswith("Unknown command"))

r("annot", m.parse_answer({"choices": [{"message": {"content": "x", "annotations": [{"type": "url_citation", "url": "https://z", "title": "Z"}]}}]})[1])
r("citations_only", m.parse_answer({"choices": [{"message": {"content": "x"}}], "citations": ["https://c"]})[1])

def post_http(body, key):
    raise urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(json.dumps({"error": {"message": "bad key " + key + "\nsecond line"}}).encode()))
s2 = m.Session("sonar", KEY, None, post=post_http)
e = s2.handle("q")
r("http_err", e)
r("http_err_oneline", "\n" not in e)
r("http_err_no_key", KEY not in e)
r("http_err_history", s2.history)
def post_net(body, key): raise OSError("connection refused " + key)
e = m.Session("sonar", KEY, None, post=post_net).handle("q")
r("net_err_no_key", KEY not in e and e.startswith("Error: request failed"))
def post_bad(body, key): return {"nope": 1}
agent = {"output_text": "Agent **answer**", "output": [{"type": "search_results", "results": [{"id": 1, "title": "S", "url": "https://s.example"}]}]}
r("agent_shape", m.parse_answer(agent))
agent2 = {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Part A "}, {"type": "output_text", "text": "B"}]}]}
r("agent_shape_parts", m.parse_answer(agent2))
r("agent_empty", m.Session("sonar", KEY, None, post=lambda b, k: {"output": []}).handle("q"))
r("bad_shape", m.Session("sonar", KEY, None, post=post_bad).handle("q"))

calls = []
class P:
    returncode = 0
    stdout = json.dumps({"hits": [{"title": "T", "url": "https://u", "snippet": "S"}], "total": 1})
    stderr = ""
def fake_run(argv, **kw): calls.append(argv); return P()
res = m.run_search("python  textual", which=lambda n: "/x/pplx", run=fake_run)
r("search_argv", calls[0])
r("search_md", res.replace("\n", "|"))
for q, w in (("-bad", lambda n: "/x/pplx"), ("q", lambda n: None)):
    try:
        m.run_search(q, which=w, run=fake_run); r("search_err", "none")
    except m.ChatError as err:
        r("search_err", err)
ss = m.Session("sonar", KEY, None, search=lambda q: m.run_search(q, which=lambda n: "/x/pplx", run=fake_run))
r("slash_search", ss.handle("/search cats")[:5])
r("one_line_key", m.one_line("a\nb " + KEY, KEY))
PY
out=$(HOME="$d/home" python3 -I "$d/t.py" "$TUI" "$d/home" 2>&1)
get() { printf '%s\n' "$out" | grep "^$1=" | head -1 | cut -d= -f2-; }

assert_eq "request body"          '{"messages": [{"content": "hello", "role": "user"}], "model": "sonar-pro"}' "$(get body)"
assert_eq "key sent to the post"  "True" "$(get key_passed)"
assert_eq "answer + sources"      'Hi [1]||**Sources**||1. [A  x](https://a.example)' "$(get md)"
assert_eq "history grows"         "3" "$(get body2_msgs)"
assert_eq "history dir 0700"      "0o700" "$(get dir_mode)"
assert_eq "history file 0600"     "0o600" "$(get file_mode)"
assert_eq "history round trip"    "['user', 'assistant', 'user', 'assistant']" "$(get hist_roundtrip)"
assert_eq "key not in history"    "False" "$(get hist_has_key)"
assert_eq "history per folder"    "True" "$(get hist_other_cwd_differs)"
assert_eq "corrupt history -> []" "[]" "$(get hist_corrupt)"
assert_eq "missing history -> []" "[]" "$(get hist_missing)"
assert_eq "/model"                "Model: sonar|sonar" "$(get model_cmd)"
assert_eq "/model rejects junk"   "True" "$(get model_bad)"
assert_eq "/clear"                "Conversation cleared.|[]" "$(get clear)"
assert_eq "unknown command"       "True" "$(get unknown)"
assert_eq "annotations fallback"  "[('Z', 'https://z')]" "$(get annot)"
assert_eq "citations fallback"    "[('https://c', 'https://c')]" "$(get citations_only)"
assert_eq "HTTP error: one line, key removed" "Error: HTTP 401 bad key *** second line" "$(get http_err)"
assert_eq "HTTP error: no newline" "True" "$(get http_err_oneline)"
assert_eq "HTTP error: no key"    "True" "$(get http_err_no_key)"
assert_eq "failed turn leaves the history unchanged" "[]" "$(get http_err_history)"
assert_eq "network error: no key" "True" "$(get net_err_no_key)"
assert_eq "Agent API shape: output_text + search_results" "('Agent **answer**', [('S', 'https://s.example')])" "$(get agent_shape)"
assert_eq "Agent API shape: text from message parts" "('Part A B', [])" "$(get agent_shape_parts)"
assert_eq "Agent API shape without text is an error" "Error: unexpected answer from the API" "$(get agent_empty)"
assert_eq "bad answer shape"      "Error: unexpected answer from the API" "$(get bad_shape)"
assert_eq "/search argv, no shell" "['/x/pplx', 'search', 'web', 'python  textual']" "$(get search_argv)"
assert_eq "/search result"        "**T**  |https://u  |S" "$(get search_md)"
assert_contains "/search rejects a leading dash" "usage: /search" "$(printf '%s\n' "$out" | grep '^search_err=' | sed -n 1p)"
assert_contains "/search without pplx" "pplx is not installed" "$(printf '%s\n' "$out" | grep '^search_err=' | sed -n 2p)"
assert_eq "/search via the session" "**T**" "$(get slash_search)"
assert_eq "one_line removes the key" "a b ***" "$(get one_line_key)"
assert_eq "the key is in no output line" "0" "$(printf '%s\n' "$out" | grep -c 'pplx-SECRET')"

# main(): no key -> exit 2 (the key is read only from the environment); a bad model never echoes the key
rc=0; msg=$(env -u PERPLEXITY_API_KEY HOME="$d/home" python3 -I "$TUI" 2>&1) || rc=$?
assert_eq "no key: exit 2" "2" "$rc"
assert_contains "no key: says where to add it" "Settings > Keys/Auth > Perplexity" "$msg"
rc=0; msg=$(PERPLEXITY_API_KEY=pplx-SECRET-123 HOME="$d/home" python3 -I "$TUI" --model 'bad model' 2>&1) || rc=$?
assert_eq "bad model id: exit 2" "2" "$rc"
assert_eq "bad model id: key not printed" "0" "$(printf '%s' "$msg" | grep -c 'pplx-SECRET')"

# Delivery: maude.py fetches the file with the validate-then-move rules (fake download, no network)
px() { HOME="$d/home" python3 -I "$REPO_ROOT/tests/maude-extract.py" "$REPO_ROOT/light/maude.py" "$1"; }
assert_eq "fetch URL" "https://raw.githubusercontent.com/dirkpetersen/maude/main/light/perplexity-tui.py" "$(px 'PPLX_URL')"
assert_eq "valid file accepted" "True" "$(px "valid_pplx_tui(open(r'$TUI','rb').read(), 'x')")"
assert_eq "html page rejected" "False" "$(px "valid_pplx_tui(b'<html>' + b'x' * 5000, 'x')")"
assert_eq "no main rejected" "False" "$(px "valid_pplx_tui(b'#!/usr/bin/env python3\n' + b'x = 1\n' * 1000, 'x')")"
cat > "$d/f.py" <<'PY'
import io
class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False
good = open(TUI, "rb").read()
t = Path(D) / "bin"; t.mkdir()
tgt = t / "perplexity-tui.py"
msgs = []
ok = fetch_pplx_tui(tgt, msgs.append, urlopen=lambda u, timeout: R(good), validate=lambda p: "")
print("fetched=%s same=%s left=%s" % (ok, tgt.read_bytes() == good, sorted(x.name for x in t.iterdir())))
tgt.write_bytes(b"old")
ok = fetch_pplx_tui(tgt, msgs.append, urlopen=lambda u, timeout: R(b"<html>" * 900), validate=lambda p: "")
print("badpage=%s kept=%s" % (ok, tgt.read_bytes()))
ok = fetch_pplx_tui(tgt, msgs.append, urlopen=lambda u, timeout: R(good), validate=lambda p: "boom")
print("badimport=%s kept=%s left=%s" % (ok, tgt.read_bytes(), sorted(x.name for x in t.iterdir())))
def dead(u, timeout): raise OSError("offline")
print("offline=%s kept=%s" % (fetch_pplx_tui(tgt, msgs.append, urlopen=dead, validate=lambda p: ""), tgt.read_bytes()))
PY
res=$(HOME="$d/home" python3 -I "$REPO_ROOT/tests/maude-extract.py" "$REPO_ROOT/light/maude.py" "TUI = r'$TUI'; D = r'$d'
exec(open(r'$d/f.py').read())")
assert_contains "fetch: good file installed, no temp left" "fetched=True same=True left=['perplexity-tui.py']" "$res"
assert_contains "fetch: bad page keeps the old file" "badpage=False kept=b'old'" "$res"
assert_contains "fetch: failed import keeps the old file, temp removed" "badimport=False kept=b'old' left=['perplexity-tui.py']" "$res"
assert_contains "fetch: offline keeps the old file" "offline=False kept=b'old'" "$res"

suite_summary
