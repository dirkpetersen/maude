#!/usr/bin/env bash
# tests/test-ctrlc.sh - console_sigint(): Ctrl+C in a suspended TUI raises KeyboardInterrupt, the TUI lives on
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "console_sigint (Ctrl+C while suspended)"
MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT

cat > "$d/t.py" <<'PY'
import ast, contextlib, os, pty, select, signal, sys, time
src_path, d = sys.argv[1:3]
ns = {"contextlib": contextlib, "signal": signal}
for n in ast.parse(open(src_path, "rb").read()).body:
    if getattr(n, "name", "") == "console_sigint":
        exec(compile(ast.Module([n], []), "maude.py", "exec"), ns)
cs = ns["console_sigint"]
# 1. old handler restored, nested use works
old = signal.getsignal(signal.SIGINT)
marker = lambda *a: None
signal.signal(signal.SIGINT, marker)
with cs():
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    try:
        os.kill(os.getpid(), signal.SIGINT); time.sleep(1); print("no raise"); sys.exit(1)
    except KeyboardInterrupt:
        pass
assert signal.getsignal(signal.SIGINT) is marker
signal.signal(signal.SIGINT, old)
print("unit ok")
# 2. real Textual app on a pty: first SIGINT in the suspended block, TUI must live on
try:
    import textual
except ImportError:
    print("skip textual"); sys.exit(0)
child_code = r'''
import ast, contextlib, os, signal, sys, time
from textual.app import App
ns = {"contextlib": contextlib, "signal": signal}
for n in ast.parse(open(sys.argv[1], "rb").read()).body:
    if getattr(n, "name", "") == "console_sigint":
        exec(compile(ast.Module([n], []), "maude.py", "exec"), ns)
d = sys.argv[2]
class A(App):
    def on_key(self, e):
        if e.key == "x":
            with self.suspend(), ns["console_sigint"]():
                try:
                    open(d + "/ready", "w").close()
                    time.sleep(10)
                except KeyboardInterrupt:
                    open(d + "/caught", "w").close()
            self.set_timer(0.3, lambda: open(d + "/alive", "w").close())
        elif e.key == "q":
            self.exit(7)
rv = A().run()
open(d + "/rv", "w").write(str(rv))
'''
pid, fd = pty.fork()
if pid == 0:
    os.execv(sys.executable, [sys.executable, "-c", child_code, src_path, d])
def wait(name, t=15):
    end = time.time() + t
    while time.time() < end:
        if os.path.exists(f"{d}/{name}"): return True
        if select.select([fd], [], [], 0.1)[0]:
            try: os.read(fd, 65536)
            except OSError: pass
    return False
time.sleep(2); os.write(fd, b"x")
assert wait("ready"), "suspend did not start"
os.kill(pid, signal.SIGINT)  # the child is ours
assert wait("caught"), "first SIGINT not raised as KeyboardInterrupt"
assert wait("alive"), "TUI not alive after resume"
os.write(fd, b"q")
assert wait("rv"), "no exit value"
assert open(f"{d}/rv").read() == "7", "app.run() returned early"
os.waitpid(pid, 0)
print("tui ok")
PY
out=$(timeout 60 python3 "$d/t.py" "$MAUDE_PY" "$d" 2>&1) && rc=0 || rc=$?
assert_eq "exit code" "0" "$rc"
assert_contains "handler restored" "unit ok" "$out"
if grep -q "skip textual" <<<"$out"; then skip "textual not installed"; else assert_contains "first Ctrl+C returns to a live TUI" "tui ok" "$out"; fi
[ "$rc" = 0 ] || echo "$out"

# run_child: Ctrl+C meant for the agent does not reach Maude (no KeyboardInterrupt, the child's exit code is kept)
cat > "$d/c.py" <<'PY'
import ast, os, signal, subprocess, sys
ns = {"signal": signal, "subprocess": subprocess}
for n in ast.parse(open(sys.argv[1], "rb").read()).body:
    if getattr(n, "name", "") == "run_child":
        exec(compile(ast.Module([n], []), "maude.py", "exec"), ns)
signal.signal(signal.SIGINT, signal.default_int_handler)  # as inside console_sigint()
r = ns["run_child"](["sh", "-c", "kill -INT $PPID; sleep 0.5; exit 3"])
assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
print("child rc", r.returncode)
PY
out=$(timeout 30 python3 "$d/c.py" "$MAUDE_PY" 2>&1) || true
assert_eq "Ctrl+C during an agent: Maude keeps waiting, exit code kept" "child rc 3" "$out"
suite_summary
