"""tests/backup_kill.py - SIGKILL the backup tool at random moments, then check nothing is lost.
Usage: python3 -I tests/backup_kill.py <path to maude-backup.py> [kills]
Everything lives in one mktemp folder (fake home, fake destination, fake state); it is removed by its own path.
Steps: kill `save` (and a `restore` into a new home) at random moments, then one normal save and one normal
restore. Then: every history file and login of the source is in the backup and comes back, the database is
whole, no spool or temp file is left."""
import hashlib
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL, N = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 30
STUB = ("import sys,importlib.util,os;from pathlib import Path;"
        "s=importlib.util.spec_from_file_location('mb',os.environ['MB_TOOL']);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
        "m.configure(os.environ['MB_HOME'],os.environ['MB_DEST'],os.environ['MB_STATE']);m.is_mount=lambda p:True;sys.exit(m.main(sys.argv[1:]))")
root = Path(tempfile.mkdtemp(prefix="mbk-kill-"))
dest = root / "dest"
dest.mkdir()
(dest / ".maude-backup-root").write_text("x")
FAILS = 0


def check(name, cond):
    global FAILS
    print("  %s %s" % ("PASS" if cond else "FAIL", name))
    FAILS += 0 if cond else 1


def tool(home, args, kill_after=None):
    env = dict(os.environ, MB_TOOL=TOOL, MB_HOME=str(home), MB_DEST=str(dest), MB_STATE=str(home) + "-state")
    p = subprocess.Popen([sys.executable, "-I", "-c", STUB] + args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if kill_after is None:
        return p.wait(timeout=120)
    try:
        return p.wait(timeout=kill_after)
    except subprocess.TimeoutExpired:
        p.send_signal(signal.SIGKILL)
        return p.wait()


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def files(home):
    return {str(p.relative_to(home)): p for p in Path(home).rglob("*") if p.is_file() and not p.name.endswith(("-wal", "-shm"))}


src = root / "src"
(src / ".codex/sessions").mkdir(parents=True)
(src / ".codex/auth.json").write_text('{"token": "t"}')
(src / ".claude.json").write_text('{"a": 1}')
for i in range(40):
    (src / (".codex/sessions/s%02d.jsonl" % i)).write_text(("line %d\n" % i) * 2000)
db = src / ".codex/state_5.sqlite"
c = sqlite3.connect(db)
c.execute("pragma journal_mode=wal")
c.execute("create table t(a)")
c.executemany("insert into t values(?)", [("x" * 500,)] * 500)
c.commit()
random.seed(7)
tool(src, ["save", "--quiet"])
for i in range(N):
    (src / (".codex/sessions/s%02d.jsonl" % (i % 40))).write_text(("changed %d\n" % i) * 3000)
    (src / (".codex/sessions/new%d.jsonl" % i)).write_text("new %d\n" % i)
    c.execute("update t set a = ? where rowid = ?", ("y" * (400 + i), i + 1))
    c.commit()
    tool(src, ["save", "--quiet"], random.random() * 0.35)
    if i % 3 == 0:                                  # restore into a new home, killed
        h = root / ("r%d" % (i % 5))
        h.mkdir(exist_ok=True)
        tool(h, ["restore", "--part", "archive", "--new-home"], random.random() * 0.2)
        tool(h, ["restore", "--part", "mirror"], random.random() * 0.2)
for f in (dest / ".tmp").glob("*"):         # temp files younger than 1 hour stay (another sandbox may use them)
    os.utime(f, (1, 1))
check("the last normal save works", tool(src, ["save", "--quiet"]) == 0)
check("no spool, snapshot or temp folder left", not list((Path(str(src) + "-state")).glob("maude-*")) and not list((dest / ".tmp").glob("*"))
      and not [p for p in dest.rglob("*") if "mbk-tmp-" in p.name])
want = {r: p for r, p in files(src).items() if not r.endswith(".sqlite")}
mir = {r: p for r, p in files(dest / "mirror").items()}
check("every history file is in the mirror, same content", all(r in mir and sha(mir[r]) == sha(p) for r, p in want.items() if r.startswith(".codex/sessions")))
home = root / "new"
home.mkdir()
tool(home, ["restore", "--part", "archive", "--new-home"])
tool(home, ["restore", "--part", "mirror"])
got = files(home)
check("every login and history file comes back", all(r in got and sha(got[r]) == sha(p) for r, p in want.items()))
ok = False
try:
    cc = sqlite3.connect(home / ".codex/state_5.sqlite")
    ok = cc.execute("pragma integrity_check").fetchone()[0] == "ok" and cc.execute("select count(*) from t").fetchone()[0] == 500
except sqlite3.Error:
    pass
check("the restored database is whole", ok)
shutil.rmtree(root, ignore_errors=True)
sys.exit(1 if FAILS else 0)
