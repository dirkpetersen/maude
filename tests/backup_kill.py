"""tests/backup_kill.py - SIGKILL the backup tool at random moments, then check nothing is lost.
Usage: python3 -I tests/backup_kill.py <path to maude-backup.py> [kills]
Everything lives in one mktemp folder (fake home, fake destination, fake state); it is removed by its own path.
Part 2 (A6): kill `migrate` and `migrate --undo` at every step and at random moments, with and without renameat2.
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

# ---- A6: SIGKILL the migration of ~/.claude. After each kill: the link or the complete folder, the share unchanged, a new run works. ----
STUB_M = r"""
import sys, importlib.util, os, signal
from pathlib import Path
s = importlib.util.spec_from_file_location('mb', os.environ['MB_TOOL']); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
m.configure(os.environ['MB_HOME'], os.environ['MB_DEST'], os.environ['MB_STATE'])
m.is_mount = lambda p: True
m.PROC = Path(os.environ['MB_PROC'])
if os.environ.get('MB_NOEX'):
    m.exchange = lambda a, b: False
n = int(os.environ.get('MB_DIE_AT', '0')); c = [0]
def hook(x):
    c[0] += 1
    if n and c[0] == n:
        os.kill(os.getpid(), signal.SIGKILL)
m.STEP_HOOK = hook
rc = m.main(sys.argv[1:])
print('STEPS', c[0], file=sys.stderr)
sys.exit(rc)
"""
(root / "stub_m.py").write_text(STUB_M)
(root / "proc").mkdir()
SCEN = [0]


def mtool(h, d, args, die_at=0, noex=False, kill_after=None):
    env = dict(os.environ, MB_TOOL=TOOL, MB_HOME=str(h), MB_DEST=str(d), MB_STATE=str(h) + "-state", MB_PROC=str(root / "proc"),
               MB_DIE_AT=str(die_at), MB_NOEX="1" if noex else "")
    p = subprocess.Popen([sys.executable, "-I", str(root / "stub_m.py")] + args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = p.communicate(timeout=kill_after if kill_after else 120)
    except subprocess.TimeoutExpired:
        p.send_signal(signal.SIGKILL)
        out, err = p.communicate()
    return p.returncode, out, err


def drop(h, d):
    """Remove a finished scenario (both are children of the mktemp folder `root`)."""
    for x in (h, d, Path(str(h) + "-state")):
        if x.parent == root:
            shutil.rmtree(x, ignore_errors=True)


def scenario(files=12, size=3000):
    SCEN[0] += 1
    h, d = root / ("mh%d" % SCEN[0]), root / ("md%d" % SCEN[0])
    sh = h / "Maude/.claude"
    for n in range(files):
        f = sh / ("projects/-p%d/s%d.jsonl" % (n % 3, n))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(os.urandom(size))
    (sh / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "t"}}')
    (sh / "skills/x").mkdir(parents=True)
    (sh / "skills/x/run.sh").write_text("#!/bin/sh\n")
    os.symlink("run.sh", sh / "skills/x/l")
    os.symlink(sh, h / ".claude")
    d.mkdir()
    (d / ".maude-backup-root").write_text("x")
    return h, d, sh


def lsh(p):
    out = []
    for q in sorted(Path(p).rglob("*")) + [Path(p)]:
        st = q.lstat()
        out.append((str(q.relative_to(p)), st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino, sha(q) if q.is_file() and not q.is_symlink() else ""))
    return out


def tree_of(c):
    return {str(q.relative_to(c)): sha(q) for q in Path(c).rglob("*") if q.is_file() and not q.is_symlink() and q.name != ".maude-local"}


def good_state(h, d, sh, before):
    """The link, or the complete local folder (a half swap is finished first). The share never changes."""
    c = h / ".claude"
    if not os.path.lexists(c):
        mtool(h, d, ["finish-swap"])
    if lsh(sh) != before:
        return "share changed"
    if os.path.islink(c):
        return "" if os.path.realpath(c) == os.path.realpath(sh) else "link points elsewhere"
    if c.is_dir() and (c / ".maude-local").is_file() and tree_of(c) == tree_of(sh):
        return ""
    return "neither the link nor the complete folder"


for noex in (False, True):
    tag = "without renameat2" if noex else "renameat2"
    h, d, sh = scenario()
    rc, out, err = mtool(h, d, ["migrate"], noex=noex)
    total = int(err.rsplit("STEPS", 1)[1].split()[0]) if rc == 0 and "STEPS" in err else 0
    check("%s: a clean migration works (%d steps)" % (tag, total), rc == 0 and total > 10)
    bad = []
    for n in range(1, total + 1):
        h, d, sh = scenario()
        before = lsh(sh)
        rc, out, err = mtool(h, d, ["migrate"], die_at=n, noex=noex)
        why = good_state(h, d, sh, before)
        rc2, out2, err2 = mtool(h, d, ["migrate"], noex=noex)
        why2 = good_state(h, d, sh, before)
        if rc != -9 or why or rc2 != 0 or why2 or not (h / ".claude/.maude-local").is_file() or os.path.lexists(h / ".claude.maude-new"):
            bad.append((n, rc, why, rc2, why2, out2[-200:]))
        drop(h, d)
    check("%s: kill at each of the %d steps: link or complete folder, share unchanged, a new run succeeds" % (tag, total), not bad)
    for b in bad[:3]:
        print("    detail:", b)
    bad = []
    steps_undo = 0
    for n in range(1, 9):
        h, d, sh = scenario()
        mtool(h, d, ["migrate"], noex=noex)
        (h / ".claude/projects/-p9").mkdir()
        (h / ".claude/projects/-p9/new.jsonl").write_text("new chat")
        before = lsh(sh)
        rc, out, err = mtool(h, d, ["migrate", "--undo"], die_at=n, noex=noex)
        if rc == 0:
            steps_undo = n - 1
            break
        c = h / ".claude"
        if not os.path.lexists(c):
            mtool(h, d, ["finish-swap"])
        kept = list(h.glob(".claude.local-*")) + ([c] if c.is_dir() and not c.is_symlink() else [])
        lost = not any((k / "projects/-p9/new.jsonl").is_file() for k in kept + list(h.glob(".claude.link-old")))
        rc2, out2, err2 = mtool(h, d, ["migrate", "--undo"], noex=noex)
        if lost or lsh(sh) != before or (rc2 != 0 and "nothing to undo" not in out2) or os.path.lexists(h / ".claude.maude-new"):
            bad.append((n, rc, lost, rc2, out2[-200:]))
        elif not os.path.lexists(c):
            bad.append((n, "no .claude"))
        drop(h, d)
    check("%s: kill at each step of the undo: no chat lost, share unchanged, a new run works" % tag, not bad and steps_undo >= 2)
    for b in bad[:3]:
        print("    detail:", b)
    bad = []
    for i in range(50 if not noex else 25):
        h, d, sh = scenario(files=300, size=40000)
        before = lsh(sh)
        mtool(h, d, ["migrate"], noex=noex, kill_after=random.random() * 0.6)
        why = good_state(h, d, sh, before)
        rc2, out2, err2 = mtool(h, d, ["migrate"], noex=noex)
        why2 = good_state(h, d, sh, before)
        if why or rc2 != 0 or why2 or not (h / ".claude/.maude-local").is_file():
            bad.append((i, why, rc2, why2, out2[-200:]))
        drop(h, d)
    check("%s: %d kills at random moments of a bigger migration: same result" % (tag, 50 if not noex else 25), not bad)
    for b in bad[:3]:
        print("    detail:", b)

shutil.rmtree(root, ignore_errors=True)
sys.exit(1 if FAILS else 0)
