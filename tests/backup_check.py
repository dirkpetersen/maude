"""tests/backup_check.py - cases for light/maude-backup.py. Run by tests/test-backup.sh.
Usage: python3 -I tests/backup_check.py <path to maude-backup.py>
Every case builds a fake home, a fake destination and a fake state folder under one mktemp-style root and
configures the module with them. The root is removed by its own path. The real home is never read."""
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("mb", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
REAL_HOME = str(Path.home())
FAILS = 0
ROOTS = []


def check(name, cond):
    global FAILS
    print("  %s %s" % ("PASS" if cond else "FAIL", name))
    FAILS += 0 if cond else 1


def env(marker=True):
    """Fresh fake home, destination and state. The module is pointed at them."""
    root = Path(tempfile.mkdtemp(prefix="mbk-"))
    ROOTS.append(root)
    home, dest, st = root / "home", root / "dest", root / "state"
    for p in (home, dest, st):
        p.mkdir()
    m.configure(home, dest, st)
    assert str(m.HOME).startswith(str(root)) and str(m.DEST).startswith(str(root)) and str(m.STATE).startswith(str(root))
    assert not str(root).startswith(REAL_HOME + "/.") and m.HOME != Path(REAL_HOME)
    m.is_mount = lambda p: True
    if marker:
        (dest / m.MARKER).write_text("maude-backup 1\n")
    t = [datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)]
    m.now = lambda: t[0]
    m._clock = t
    return root


def tick(minutes=0, days=0):
    m._clock[0] += datetime.timedelta(minutes=minutes, days=days)


def w(rel, text="x", mode=None):
    p = m.HOME / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text if isinstance(text, bytes) else text.encode())
    if mode is not None:
        p.chmod(mode)
    return p


def run(*args):
    """main() with captured stderr/stdout. Returns (rc, out, err)."""
    o, e = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
        rc = m.main(list(args))
    return rc, o.getvalue(), e.getvalue()


def listing(d):
    return sorted((str(p.relative_to(d)), p.stat().st_mtime_ns) for p in Path(d).rglob("*") if p.is_file())


def seed(n=6):
    w(".claude.json", '{"a": 1}')
    w(".claude/.credentials.json", "tok", 0o600)
    w(".claude/settings.json", "{}")
    w(".gitconfig", "[user]\n")
    w(".ssh/id_ed25519", "PRIVATE", 0o600)
    w(".ssh/config", "Host x\n", 0o644)
    for i in range(n - 6):
        w(".maude/keys/k%d" % i, "k")


def new_home_same_dest(root, name):
    home = root / name
    home.mkdir()
    st = root / (name + "-state")
    st.mkdir()
    m.configure(home, m.DEST, st)


def forge(members, tweak_manifest=None):
    """Write a valid-looking archive (correct checksums) with the given TarInfo+data members into DEST."""
    d = m.DEST / "archive"
    d.mkdir(parents=True, exist_ok=True)
    base = "settings-20260101T000000Z"
    tp = d / (base + ".tar.gz")
    man = {}
    with tarfile.open(tp, "w:gz") as t:
        for ti, data in members:
            if data is not None:
                ti.size = len(data)
                t.addfile(ti, io.BytesIO(data))
                man[ti.name] = {"t": "f", "mode": ti.mode, "size": len(data), "sha": hashlib.sha256(data).hexdigest()}
            else:
                t.addfile(ti)
                man[ti.name] = {"t": "d" if ti.isdir() else "l", "mode": ti.mode}
    j = {"v": 1, "created": m.now().isoformat(), "tar": tp.name, "tar_sha256": hashlib.sha256(tp.read_bytes()).hexdigest(), "members": man}
    (d / (base + ".json")).write_text(json.dumps(j))


def tinfo(name, kind="f", link=None, mode=0o644):
    ti = tarfile.TarInfo(name)
    ti.mode = mode
    if kind == "d":
        ti.type = tarfile.DIRTYPE
    elif kind == "s":
        ti.type, ti.linkname = tarfile.SYMTYPE, link
    elif kind == "h":
        ti.type, ti.linkname = tarfile.LNKTYPE, link
    return ti


def tree(p):
    return sorted(str(x.relative_to(p)) for x in Path(p).rglob("*")) if Path(p).exists() else []


# 1. round trip, modes, links
root = env()
seed()
os.symlink("id_ed25519", m.HOME / ".ssh/alias")
w(".bashrc", "# top\n%s\nstuff\n%s\n" % (m.KEYCHAIN_BEGIN, m.KEYCHAIN_END))
rc, out, err = run("save")
check("save works", rc == 0 and len(m.archives()) == 1)
new_home_same_dest(root, "home2")
w(".bashrc", "# fresh\n")
rc, out, err = run("restore", "--part", "archive")
check("restore ok", rc == 0 and m.state().get("restore") == "done")
check("round trip keeps 0600", oct((m.HOME / ".ssh/id_ed25519").stat().st_mode & 0o777) == "0o600")
check("round trip keeps symlink", os.path.islink(m.HOME / ".ssh/alias") and os.readlink(m.HOME / ".ssh/alias") == "id_ed25519")
check("round trip content", (m.HOME / ".claude.json").read_text() == '{"a": 1}')
check("bashrc block added once", (m.HOME / ".bashrc").read_text().count(m.KEYCHAIN_BEGIN) == 1)
run("restore", "--part", "archive", "--force")
check("bashrc block not added twice", (m.HOME / ".bashrc").read_text().count(m.KEYCHAIN_BEGIN) == 1)
check("no secret in output", "PRIVATE" not in out + err and "tok" not in out.split())

# 2. WAL database written by a second connection while saving; restored and opened
root = env()
seed()
db = m.HOME / ".local/share/kiro-cli/data.sqlite3"
db.parent.mkdir(parents=True)
c1 = sqlite3.connect(db)
c1.execute("pragma journal_mode=wal")
c1.execute("create table t(a)")
c1.executemany("insert into t values (?)", [(i,) for i in range(100)])
c1.commit()
c2 = sqlite3.connect(db)
c2.execute("begin")
c2.execute("insert into t values (999)")      # open, uncommitted write
w(".codex/state_5.sqlite", b"")
(m.HOME / ".codex/state_5.sqlite").unlink()
c3 = sqlite3.connect(m.HOME / ".codex/state_5.sqlite")
c3.execute("pragma journal_mode=wal")
c3.execute("create table h(a)")
c3.execute("insert into h values (1)")
c3.commit()
rc, out, err = run("save")
check("save with a busy WAL database", rc == 0)
check("no -wal or -shm in the copies", not any(n.endswith(("-wal", "-shm")) for n in tree(m.DEST)))
c2.rollback()
new_home_same_dest(root, "home2")
run("restore")
r = sqlite3.connect(m.HOME / ".local/share/kiro-cli/data.sqlite3")
check("restored archive database integrity", r.execute("pragma integrity_check").fetchone()[0] == "ok" and r.execute("select count(*) from t").fetchone()[0] == 100)
r2 = sqlite3.connect(m.HOME / ".codex/state_5.sqlite")
check("restored mirror database integrity", r2.execute("pragma integrity_check").fetchone()[0] == "ok" and r2.execute("select count(*) from h").fetchone()[0] == 1)
for c in (c1, c2, c3, r, r2):
    c.close()

# 3. interrupted write: old copies untouched, no final file, no temp file
root = env()
seed()
run("save")
before = listing(m.DEST)
tick(minutes=10)
w(".gitconfig", "[user]\nchanged\n")
real = os.replace
def boom(a, b, *x):
    if str(b).endswith(".tar.gz"):
        raise OSError("interrupted")
    return real(a, b, *x)
m.os.replace = boom
try:
    rc, out, err = run("save")
finally:
    m.os.replace = real
check("interrupted save reports failure", rc == 1)
check("interrupted save leaves old copies and no temp file", listing(m.DEST) == before)

# 4. damaged newest archive: restore uses the next one and says so
root = env()
seed()
run("save")
tick(days=1)   # retention keeps the newest and one of an earlier day
w(".gitconfig", "[user]\nsecond\n")
run("save")
newest = sorted((m.DEST / "archive").glob("settings-*.tar.gz"))[-1]
b = bytearray(newest.read_bytes())
b[len(b) // 2] ^= 0xFF
newest.write_bytes(bytes(b))
new_home_same_dest(root, "home2")
rc, out, err = run("restore", "--part", "archive")
check("damaged newest: restore uses the older copy", rc == 0 and (m.HOME / ".gitconfig").read_text() == "[user]\n")
check("damaged newest: message names it", "not usable" in err)

# 5. restore gate and --skip
root = env()
seed()
run("save")
old = listing(m.DEST)
new_home_same_dest(root, "home2")
w(".gitconfig", "[user]\nnew empty sandbox\n")
rc, out, err = run("save")
check("empty new home does not overwrite the backup (gate)", rc == 1 and listing(m.DEST) == old and "restore" in err)
rc, out, err = run("save", "--skip")
kept = list((m.DEST / "archive").glob("kept-*/settings-*"))
check("--skip keeps the old generations aside", rc == 0 and len(kept) == 2 and m.state()["restore"] == "declined")
check("--skip never rotates kept copies", all(p.exists() for p in kept) and len(m.archives()) == 1)

# 6. vanish check
root = env()
seed(16)
run("save")
for i in range(10):
    (m.HOME / (".maude/keys/k%d" % i)).unlink()
tick(minutes=10)
n = len(m.archives())
rc, out, err = run("save")
check("vanish check blocks a save with 40 percent of the files", rc == 1 and "warning" in m.state() and len(m.archives()) == n)
check("status shows the warning", "WARNING" in run("status")[1])
rc, out, err = run("save", "--force")
check("--force accepts it", rc == 0 and m.counts(m.archives()[0][1]["members"])[0] == 6 and "warning" not in m.state())
root = env()
seed(16)
run("save")
(m.HOME / ".maude/keys/k0").unlink()
rc, out, err = run("save")
check("one deleted login file does not trigger it", rc == 0)

# 7. unchanged run writes nothing
root = env()
seed()
run("save")
before = listing(m.DEST)
tick(minutes=10)
rc, out, err = run("save")
check("unchanged run writes nothing", rc == 0 and listing(m.DEST) == before)

# 8. retention with a fake clock, 10 minute steps over 9 days
root = env()
seed()
for i in range(9 * 144):
    w(".gitconfig", "[user]\nv%d\n" % i)
    run("save", "--quiet")
    tick(minutes=10)
ages = [(m.now() - datetime.datetime.fromisoformat(x[1]["created"])).total_seconds() / 3600 for x in m.archives()]
check("retention: bounded (newest 3 + 24 hours + 7 days + 4 weeks)", 20 <= len(ages) <= 38)
check("retention: newest 3 are the last 3 saves", all(a < 0.6 for a in ages[:3]))
check("retention: hourly copies for the last day", sum(1 for a in ages if a < 24) >= 22)
check("retention: a daily copy from about 7 days ago", any(6 * 24 < a < 8 * 24 for a in ages))
check("retention: no stray files", len(list((m.DEST / "archive").iterdir())) == 2 * len(ages))
# the same-day damage case: a file deleted or damaged is still in a copy that is 10-30 minutes old
root = env()
seed()
for i in range(5):
    w(".gitconfig", "[user]\nv%d\n" % i)
    run("save", "--quiet")
    tick(minutes=10)
(m.HOME / ".gitconfig").write_text("")
run("save", "--quiet")
tick(minutes=10)
run("save", "--quiet")
check("same-day damage: an older copy still has the good file", any(
    tarfile.open(m.DEST / "archive" / j["tar"]).extractfile(".gitconfig").read().startswith(b"[user]") for _, j in m.archives()))

# 8b. a clock that goes back does not make an old archive the newest
root = env()
seed()
run("save", "--quiet")
tick(days=2)
w(".gitconfig", "[user]\nlater\n")
run("save", "--quiet")
tick(days=-3)
w(".gitconfig", "[user]\nclock went back\n")
run("save", "--quiet")
check("clock back: the last save is still the newest", tarfile.open(m.DEST / "archive" / m.archives()[0][1]["tar"]).extractfile(".gitconfig").read().endswith(b"back\n"))
new_home_same_dest(root, "home2")
run("restore", "--part", "archive")
check("clock back: restore uses it", (m.HOME / ".gitconfig").read_text().endswith("back\n"))

# 9. mirror: copy, and deletion only after 7 days
root = env()
seed()
w(".claude/projects/p1/chat.jsonl", "line\n")
w(".codex/history.jsonl", "h\n")
run("save")
check("mirror copies history", (m.DEST / "mirror/.claude/projects/p1/chat.jsonl").read_text() == "line\n")
(m.HOME / ".claude/projects/p1/chat.jsonl").unlink()
tick(minutes=10)
run("save")                       # day 0: the file is marked gone
tick(days=6)
run("save")
check("mirror keeps a vanished file for 7 days", (m.DEST / "mirror/.claude/projects/p1/chat.jsonl").exists())
tick(days=2)
run("save")
check("mirror deletes it after 7 days", not (m.DEST / "mirror/.claude/projects/p1/chat.jsonl").exists())
tick(minutes=10)
check("mirror: other files stay", (m.DEST / "mirror/.codex/history.jsonl").exists())
# no deletion while a warning is open (here: the archive vanish check fires on every run)
root = env()
seed(16)
w(".claude/projects/p2/c.jsonl", "z")
run("save")
(m.HOME / ".claude/projects/p2/c.jsonl").unlink()
for i in range(10):
    (m.HOME / (".maude/keys/k%d" % i)).unlink()
tick(days=1)
run("save")
tick(days=9)
rc, out, err = run("save")
check("mirror deletion waits while a warning is open", rc == 1 and (m.DEST / "mirror/.claude/projects/p2/c.jsonl").exists())

# 9b. mirror vanish check
root = env()
seed()
for i in range(30):
    w(".claude/projects/p/f%d.jsonl" % i, "d%d" % i)
run("save")
for i in range(20):
    (m.HOME / (".claude/projects/p/f%d.jsonl" % i)).unlink()
tick(minutes=10)
rc, out, err = run("save")
check("mirror vanish check blocks and warns", rc == 1 and "mirror" in m.state().get("warning", ""))
files = json_files = json.loads((m.DEST / "mirror.json").read_text())["files"]
check("mirror vanish check marks nothing gone", not any(v.get("gone") for v in files.values()))

# 10. mount or marker missing: exit 0, no write
root = env()
seed()
m.is_mount = lambda p: False
rc, out, err = run("save")
check("no mount: exit 0 and no write", rc == 0 and tree(m.DEST) == [m.MARKER] and not (m.STATE / "backup-state.json").exists())
m.is_mount = lambda p: True
(m.DEST / m.MARKER).unlink()
rc, out, err = run("save")
check("no marker: exit 0 and no write", rc == 0 and tree(m.DEST) == [])
check("restore without marker does nothing", run("restore")[0] == 0 and tree(m.HOME).count(".ssh") == 1 and not (m.HOME / ".ssh/new").exists())
# hint at most once a day
rc, out, err = run("save", "--hint")
rc2, out2, _ = run("save", "--hint")
check("hint once a day", "enable-backup.ps1" in out and out2 == "")
tick(days=1)
check("hint again next day", "enable-backup.ps1" in run("save", "--hint")[1])
check("save without --hint is silent", run("save")[1] == "")

# 11. ~/.claude still a link to the share: history mirror skipped, logins archived
root = env()
(m.HOME / "Maude/.claude/projects/p").mkdir(parents=True)
(m.HOME / "Maude/.claude/projects/p/c.jsonl").write_text("big history")
(m.HOME / "Maude/.claude/.credentials.json").write_text("tok")
(m.HOME / "Maude/.claude/settings.json").write_text("{}")
os.symlink(m.HOME / "Maude/.claude", m.HOME / ".claude")
seed_files = [".gitconfig", ".ssh/id_ed25519", ".ssh/config", ".claude.json"]
w(".gitconfig", "x")
w(".ssh/id_ed25519", "k", 0o600)
w(".ssh/config", "c")
w(".claude.json", "{}")
rc, out, err = run("save")
tar = tarfile.open(m.DEST / "archive" / m.archives()[0][1]["tar"])
check("link: login and settings are archived", ".claude/.credentials.json" in tar.getnames() and ".claude/settings.json" in tar.getnames())
check("link: history is not mirrored", not (m.DEST / "mirror/.claude").exists())
check("link: status says so", "Claude history is on the share" in run("status")[1])

# 12. file in the last archive that is now unreadable: carried over, warned
root = env()
seed()
run("save")
tick(minutes=10)
w(".gitconfig", "[user]\nnew\n")
orig = m.snapshot
@m.contextlib.contextmanager
def bad(p):
    if p.name == ".gitconfig":
        raise OSError("denied")
    with orig(p) as x:
        yield x
m.snapshot = bad
rc, out, err = run("save")
m.snapshot = orig
newt = tarfile.open(m.DEST / "archive" / m.archives()[0][1]["tar"])
check("unreadable file is carried from the last archive", newt.extractfile(".gitconfig").read() == b"[user]\n")
check("unreadable file warns, without the name", rc == 0 and "problem" in err and ".gitconfig" not in err)
check("status --verbose lists the name, plain status does not", ".gitconfig" in run("status", "--verbose")[1] and ".gitconfig" not in run("status")[1].split("saved:")[0])
# invalid .claude.json is not saved over a good one
w(".claude.json", "{broken")
tick(minutes=10)
run("save")
t2 = tarfile.open(m.DEST / "archive" / m.archives()[0][1]["tar"])
check("invalid .claude.json keeps the last good copy", t2.extractfile(".claude.json").read() == b'{"a": 1}')

# 13. hostile archives: each refused, nothing written
bad_cases = {
    "path ../x": [(tinfo("../x"), b"evil")],
    "path with dotdot inside": [(tinfo(".ssh/../../x"), b"evil")],
    "absolute path": [(tinfo("/tmp/mbk-abs-x"), b"evil")],
    "member outside the list": [(tinfo(".bashrc"), b"evil")],
    "hard link": [(tinfo(".ssh/h", "h", link="/etc/passwd"), None)],
    "symlink to /etc": [(tinfo(".ssh/l", "s", link="/etc"), None)],
    "symlink with ..": [(tinfo(".ssh/l", "s", link="../../etc"), None)],
    "symlink out of the list": [(tinfo(".ssh/l", "s", link="../.bashrc"), None)],
    "fifo": [(tinfo(".ssh/f"), None)],
}
bad_cases["fifo"][0][0].type = tarfile.FIFOTYPE
for label, mem in bad_cases.items():
    root = env()
    w(".gitconfig", "mine")
    forge([(tinfo(".gitconfig"), b"from backup")] + mem)
    before = tree(m.HOME)
    rc, out, err = run("restore", "--part", "archive", "--force")
    check("hostile archive refused: " + label, rc == 1 and tree(m.HOME) == before and (m.HOME / ".gitconfig").read_text() == "mine"
          and not os.path.exists("/tmp/mbk-abs-x") and not (root / "x").exists())
# parent that resolves through a symlink to outside the home
root = env()
outside = root / "outside"
outside.mkdir()
os.symlink(outside, m.HOME / ".ssh")
forge([(tinfo(".ssh/id_ed25519", mode=0o600), b"key")])
run("restore", "--part", "archive")
check("parent symlink leaving the home: nothing written outside", tree(outside) == [])
# mirror manifest hostile
root = env()
(m.DEST / "mirror/.claude/projects").mkdir(parents=True)
(m.DEST / "mirror/.claude/projects/ok.jsonl").write_text("ok")
(m.DEST / "mirror/.claude/projects/tamper.jsonl").write_text("tampered")
(root / "secret").write_text("s")
os.symlink(root / "secret", m.DEST / "mirror/.claude/projects/link.jsonl")
sha = lambda b: hashlib.sha256(b).hexdigest()
man = {"v": 1, "files": {
    ".claude/projects/ok.jsonl": {"sha": sha(b"ok"), "mode": 0o644, "size": 2, "sig": [0, 0]},
    ".claude/projects/tamper.jsonl": {"sha": sha(b"original"), "mode": 0o644, "size": 8, "sig": [0, 0]},
    ".claude/projects/link.jsonl": {"sha": sha(b"s"), "mode": 0o644, "size": 1, "sig": [0, 0]},
    "../escape": {"sha": sha(b"ok"), "mode": 0o644, "size": 2, "sig": [0, 0]},
    "/tmp/mbk-abs-y": {"sha": sha(b"ok"), "mode": 0o644, "size": 2, "sig": [0, 0]},
    ".bashrc": {"sha": sha(b"ok"), "mode": 0o644, "size": 2, "sig": [0, 0]}}}
(m.DEST / "mirror.json").write_text(json.dumps(man))
run("restore", "--part", "mirror")
got = tree(m.HOME)
check("mirror restore takes the good files (a changed one too, with a warning)", ".claude/projects/ok.jsonl" in got and ".claude/projects/tamper.jsonl" in got
      and ".claude/projects/link.jsonl" not in got and ".bashrc" not in got and not (root / "escape").exists() and not os.path.exists("/tmp/mbk-abs-y"))

# 14. modes fixed on restore
root = env()
forge([(tinfo(".ssh", "d", mode=0o755), None), (tinfo(".ssh/id_ed25519", mode=0o644), b"k"), (tinfo(".gnupg", "d", mode=0o777), None),
       (tinfo(".gnupg/secring", mode=0o666), b"g"), (tinfo(".gnupg/pubring", mode=0o666), b"g")])
run("restore", "--part", "archive")
mode = lambda r: oct((m.HOME / r).stat().st_mode & 0o777)
check("mode fix-up on .ssh and .gnupg", (mode(".ssh"), mode(".ssh/id_ed25519"), mode(".gnupg"), mode(".gnupg/secring")) == ("0o700", "0o600", "0o700", "0o600"))

# 15. existing file kept without --force
root = env()
forge([(tinfo(".gitconfig"), b"from backup")])
w(".gitconfig", "mine")
run("restore", "--part", "archive")
check("existing file is kept without --force", (m.HOME / ".gitconfig").read_text() == "mine")
run("restore", "--part", "archive", "--force")
check("--force replaces it", (m.HOME / ".gitconfig").read_text() == "from backup")
check("restore --list works", "files" in run("restore", "--list")[1])

# 16. history restore round trip
root = env()
seed()
w(".claude/projects/p/c.jsonl", "chat", 0o600)
run("save")
new_home_same_dest(root, "home3")
rc, out, err = run("restore")
check("restore all: history back", (m.HOME / ".claude/projects/p/c.jsonl").read_text() == "chat")
check("restore says what it did", "Restored" in out)

# 17. nothing saved yet: restore says so, state becomes fresh
root = env()
rc, out, err = run("restore")
check("empty backup: restore is fine and state is fresh", rc == 0 and m.state().get("restore") == "fresh")

# 18. budget: partial copy resumes next time
root = env()
for i in range(5):
    w(".claude/projects/p/f%d.jsonl" % i, "d")
rc, out, err = run("save", "--budget", "-1")
check("budget 0 copies nothing and says partial", "partial" in out)
rc, out, err = run("save")
check("next run finishes the rest", len(json.loads((m.DEST / "mirror.json").read_text())["files"]) == 5)

# 19. a crash (any exception) prints one line, no traceback
root = env()
seed()
orig_collect = m.collect
m.collect = lambda *a: 1 / 0
rc, out, err = run("save")
m.collect = orig_collect
check("crash: one short line, no traceback", rc == 1 and "Traceback" not in err and len(err.strip().splitlines()) == 1)

# 20. remove and create again with ~/.claude as a link: history stays visible, logins come back
root = env()
(m.HOME / "Maude/.claude/projects/p").mkdir(parents=True)
(m.HOME / "Maude/.claude/projects/p/c.jsonl").write_text("history")
(m.HOME / "Maude/.claude/.credentials.json").write_text("tok")
os.symlink(m.HOME / "Maude/.claude", m.HOME / ".claude")
seed()
run("save")
home1 = m.HOME
home2 = root / "home2"
home2.mkdir()
shutil.move(str(home1 / "Maude"), str(home2 / "Maude"))      # the share survives, the distro is new
st2 = root / "state2"
st2.mkdir()
m.configure(home2, m.DEST, st2)
(m.HOME / ".claude").mkdir()                                  # an installer made an empty folder
w(".claude.json", "{}")
(m.HOME / ".claude.json").unlink()
rc, out, err = run("restore")
check("again: ~/.claude is the link", (m.HOME / ".claude").is_symlink())
check("again: history is visible", (m.HOME / ".claude/projects/p/c.jsonl").read_text() == "history")
(m.HOME / "Maude/.claude/.credentials.json").write_text("newer")
check("again: share file not overwritten even with --force", (run("restore", "--force")[0] == 0) and (m.HOME / "Maude/.claude/.credentials.json").read_text() == "newer")
check("again: other settings restored", (m.HOME / ".ssh/id_ed25519").read_text() == "PRIVATE" and (m.HOME / ".claude.json").exists())

# 21. share empty (new or deleted) + archive present: logins come back through the link
root = env()
(m.HOME / "Maude/.claude").mkdir(parents=True)
w("Maude/.claude/.credentials.json", "tok", 0o600)
w("Maude/.claude/settings.json", "{}")
os.symlink(m.HOME / "Maude/.claude", m.HOME / ".claude")
seed()
run("save")
home2 = root / "home2"
(home2 / "Maude/.claude").mkdir(parents=True)                # new empty share
st2 = root / "state2"
st2.mkdir()
m.configure(home2, m.DEST, st2)
run("restore", "--part", "archive")
check("empty share: link made, login restored through it", (m.HOME / ".claude").is_symlink()
      and (m.HOME / "Maude/.claude/.credentials.json").read_text() == "tok" and (m.HOME / ".claude/settings.json").exists())

# 22. a real ~/.claude with content: the migration marker keeps it, anything else is moved aside and the link made
root = env()
forge([(tinfo(".claude/settings.json"), b"saved")])
(m.HOME / "Maude/.claude").mkdir(parents=True)
w(".claude/mine", "keep")
w(".claude/.maude-local", "")
run("restore", "--part", "archive")
check("real folder with the .maude-local marker: kept, no link", not (m.HOME / ".claude").is_symlink() and (m.HOME / ".claude/mine").read_text() == "keep")
root = env()
forge([(tinfo(".claude/settings.json"), b"saved")])
(m.HOME / "Maude/.claude").mkdir(parents=True)
w(".claude/installer-made", "x")
run("restore", "--part", "archive")
aside = list(m.HOME.glob(".claude.pre-link-*"))
check("installer-made folder with content: moved aside, link made, logins in the share",
      (m.HOME / ".claude").is_symlink() and len(aside) == 1 and (aside[0] / "installer-made").exists()
      and (m.HOME / "Maude/.claude/settings.json").read_text() == "saved")

# 23. restore keeps a differing file and the saved generation survives later rotation (never rotated)
root = env()
seed()
run("save", "--quiet")
new_home_same_dest(root, "home2")
w(".gitconfig", "[user]\ninstaller\n")
rc, out, err = run("restore", "--part", "archive")
kept = list((m.DEST / "archive").glob("kept-*"))
check("kept file: restore says which and where", ".gitconfig" in out and "kept-" in out)
check("kept file: the saved generation is in a kept folder", len(kept) == 1 and list(kept[0].glob("settings-*.tar.gz")) and list(kept[0].glob("settings-*.json")))
check("kept file: your file stays", (m.HOME / ".gitconfig").read_text() == "[user]\ninstaller\n")
for i in range(40):
    tick(days=1)
    w(".gitconfig", "[user]\nday%d\n" % i)
    run("save", "--quiet")
check("kept file: later rotation does not touch the kept folder", len(list(kept[0].glob("settings-*.tar.gz"))) == 1 and len(m.archives()) <= 38)
# the first restore: the saved ~/.claude.json wins over one an installer made
root = env()
seed()
run("save", "--quiet")
new_home_same_dest(root, "home2")
w(".claude.json", '{"installer": 1}')
rc, out, err = run("restore", "--part", "archive")
check("no --new-home: the existing .claude.json stays", json.loads((m.HOME / ".claude.json").read_text()) == {"installer": 1})
(m.HOME / ".claude.json").unlink()
w(".claude.json", '{"installer": 1}')
run("restore", "--part", "archive", "--new-home")
check("first restore: saved .claude.json wins", json.loads((m.HOME / ".claude.json").read_text()) == {"a": 1})
check("first restore: the installer's file is moved aside, not deleted", json.loads((m.HOME / ".claude.json.pre-restore").read_text()) == {"installer": 1})
w(".claude.json", '{"mine": 1}')
run("restore", "--part", "archive", "--new-home")
check("--new-home never overwrites an earlier .pre-restore file", json.loads((m.HOME / ".claude.json.pre-restore").read_text()) == {"installer": 1}
      and len(list(m.HOME.glob(".claude.json.pre-restore-*"))) == 1)

# 24. mirror: differing history kept aside; a smaller or empty source never loses the saved copy
root = env()
w(".codex/history.jsonl", "line1\nline2\nline3\n")
run("save", "--quiet")
new_home_same_dest(root, "home2")
w(".codex/history.jsonl", "other\n")
rc, out, err = run("restore", "--part", "mirror")
check("mirror restore: differing file kept, saved copy aside", (m.HOME / ".codex/history.jsonl").read_text() == "other\n"
      and list((m.DEST / "archive").glob("kept-*/mirror/.codex/history.jsonl"))[0].read_text() == "line1\nline2\nline3\n")
root = env()
w(".codex/history.jsonl", "line1\nline2\nline3\n")
run("save", "--quiet")
(m.HOME / ".codex/history.jsonl").write_text("")
tick(minutes=10)
run("save", "--quiet")
check("empty source: the saved copy is kept aside", any(p.read_text() == "line1\nline2\nline3\n" for p in (m.DEST / "aside").glob("*/.codex/history.jsonl")))
w(".codex/history.jsonl", "line1\nline2\nline3\nline4\n")
tick(minutes=10)
run("save", "--quiet")
check("growing file: no extra kept copy", len(list((m.DEST / "aside").glob("*/.codex/history.jsonl"))) == 1)

# 25. snapshot: a database that cannot be opened is an OSError, not a crash; one bad .db does not stop the save
root = env()
seed()
try:
    with m.snapshot(m.HOME / "nothing-here.sqlite3"):
        pass
    ok = False
except OSError:
    ok = True
check("snapshot: unopenable database raises OSError", ok)
w(".local/share/kiro-cli/data.sqlite3", b"SQLite format 3\0" + b"damaged" * 40)
rc, out, err = run("save")
check("one unreadable .db does not stop the save", rc == 0 and len(m.archives()) == 1 and "problem" in err)

# 26. restore ignores gone marks
root = env()
w(".codex/history.jsonl", "h\n")
w(".codex/session_index.jsonl", "i\n")
run("save", "--quiet")
(m.HOME / ".codex/history.jsonl").unlink()
tick(minutes=10)
run("save", "--quiet")
check("gone mark is set", json.loads((m.DEST / "mirror.json").read_text())["files"][".codex/history.jsonl"]["gone"])
new_home_same_dest(root, "home2")
rc, out, err = run("restore", "--part", "mirror")
check("gone-marked file is restored", (m.HOME / ".codex/history.jsonl").read_text() == "h\n" and "0 errors" in out)

# 27. the mirror has its own time, even when the archive step is slow
root = env()
seed()
for i in range(5):
    w(".claude/projects/p/f%d.jsonl" % i, "d")
import time as _t
orig_write = m.write_archive
def slow(*a, **k):
    _t.sleep(1.3)
    return orig_write(*a, **k)
m.write_archive = slow
rc, out, err = run("save", "--budget", "1")
m.write_archive = orig_write
check("mirror advances although the archive used the whole budget", len(json.loads((m.DEST / "mirror.json").read_text())["files"]) == 5)

# 28. big class A files: stream, cap at 20 MB, list the skipped one
root = env()
seed()
w(".grok/big.bin", b"x" * (21 << 20))
w(".grok/ok.bin", b"y" * (5 << 20))
rc, out, err = run("save")
t3 = tarfile.open(m.DEST / "archive" / m.archives()[0][1]["tar"])
check("over 20 MB: skipped and warned, 5 MB kept", ".grok/big.bin" not in t3.getnames() and ".grok/ok.bin" in t3.getnames() and "problem" in err)
check("over 20 MB: named in status --verbose", ".grok/big.bin" in run("status", "--verbose")[1])
new_home_same_dest(root, "home2")
run("restore", "--part", "archive")
check("5 MB file restored", (m.HOME / ".grok/ok.bin").stat().st_size == 5 << 20)

# 29. .bashrc: binary safe, mode kept, no temp file left
root = env()
seed()
w(".bashrc", "# top\n%s\nx\n%s\n" % (m.KEYCHAIN_BEGIN, m.KEYCHAIN_END))
run("save", "--quiet")
new_home_same_dest(root, "home2")
w(".bashrc", b"# latin1 \xe9\xff line\n", 0o640)
run("restore", "--part", "archive")
data_rc = (m.HOME / ".bashrc").read_bytes()
check("bashrc: bytes kept, block appended once", data_rc.startswith(b"# latin1 \xe9\xff line\n") and data_rc.count(m.KEYCHAIN_BEGIN.encode()) == 1)
check("bashrc: mode kept, no temp file", oct((m.HOME / ".bashrc").stat().st_mode & 0o777) == "0o640" and not list(m.HOME.glob(".bashrc.tmp*")))

# 30. (second review 1) a kill in the middle of a mirror save, the manifest is written in steps
root = env()
for i in range(60):
    w(".codex/sessions/s%02d.jsonl" % i, "line %d\n" % i)
_put, cnt = m.put_file, [0]
def killer(*a, **k):
    cnt[0] += 1
    if cnt[0] == 57:
        raise KeyboardInterrupt
    return _put(*a, **k)
m.put_file = killer
run("save", "--quiet")
m.put_file = _put
check("kill in the middle: the manifest already holds the files done so far", len(json.loads((m.DEST / "mirror.json").read_text())["files"]) >= 50)
# a newer file than its entry (kill after the copy, before the manifest) and a file without an entry
(m.DEST / "mirror/.codex/sessions/s00.jsonl").write_text("newer line\n")
(m.DEST / "mirror/.codex/sessions/orphan.jsonl").write_text("no entry\n")
new_home_same_dest(root, "home2")
rc, out, err = run("restore", "--part", "mirror")
check("restore: a file newer than its entry is restored, with a warning", (m.HOME / ".codex/sessions/s00.jsonl").read_text() == "newer line\n" and "did not match" in out)
check("restore: a file without an entry is restored", (m.HOME / ".codex/sessions/orphan.jsonl").read_text() == "no entry\n")
check("restore: nothing is dropped", len(list((m.HOME / ".codex/sessions").glob("*.jsonl"))) >= 55)
# unmanifested files are never deleted by a save
for q in (m.HOME / ".codex/sessions").glob("s*.jsonl"):
    q.unlink()
(m.HOME / ".codex/sessions/orphan.jsonl").unlink()
tick(days=9)
run("save", "--quiet", "--force")
check("save never deletes a mirror file without an entry", (m.DEST / "mirror/.codex/sessions/orphan.jsonl").exists())

# 31. (second review 1) interrupted history restore: pending, no gone marks, no deletion, a save continues it
root = env()
seed()
for i in range(8):
    w(".codex/sessions/s%d.jsonl" % i, "line %d\n" % i)
run("save", "--quiet")
mj = json.loads((m.DEST / "mirror.json").read_text())
for v in mj["files"].values():
    v["gone"] = m.now().timestamp() - 30 * 86400   # old gone marks: would be deleted by the next save
(m.DEST / "mirror.json").write_text(json.dumps(mj))
new_home_same_dest(root, "home2")
run("restore", "--part", "archive")
check("archive restore leaves the history part pending", m.state().get("history") == "pending")
_rm = m.restore_mirror
m.restore_mirror = lambda *a, **k: False       # the restore keeps being interrupted
run("save", "--quiet")
m.restore_mirror = _rm
check("pending: no mirror file is deleted", len(list((m.DEST / "mirror/.codex/sessions").glob("*.jsonl"))) == 8)
check("pending: state stays pending", m.state().get("history") == "pending")
run("save", "--quiet")
check("the next save continues the restore", m.state().get("history") == "done" and len(list((m.HOME / ".codex/sessions").glob("*.jsonl"))) == 8)

# 32. (second review 2) no aside by size for a database, one aside per file per day, 30 days
root = env()
def mkdb(rows, size):
    p = m.HOME / ".codex/state_5.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.unlink(missing_ok=True)
    c = sqlite3.connect(p)
    c.execute("create table t(a)")
    c.executemany("insert into t values(?)", [("x" * size,)] * rows)
    c.commit()
    c.close()
mkdb(200, 2000)
run("save", "--quiet")
for i in range(15):
    tick(minutes=1)
    c = sqlite3.connect(m.HOME / ".codex/state_5.sqlite")
    c.execute("pragma journal_mode=wal")
    c.execute("update t set a = ? where rowid = 1", ("y" * (1990 + i),))
    c.commit()
    (m.HOME / ".codex/state_5.sqlite-wal").exists()
    run("save", "--quiet")
    c.close()
check("database: many saves, no aside folder", not (m.DEST / "aside").exists() and not list((m.DEST / "archive").glob("kept-*")))
mkdb(5, 100)                                    # reset: much smaller
run("save", "--quiet")
run("save", "--quiet")
check("database reset: the old copy is kept once", len(list((m.DEST / "aside").rglob("state_5.sqlite"))) == 1)
w(".codex/history.jsonl", "a" * 1000)
run("save", "--quiet")
for n in (500, 100, 50):
    tick(minutes=5)
    w(".codex/history.jsonl", "b" * n)
    run("save", "--quiet")
check("a smaller file: one aside per file per day", len(list((m.DEST / "aside").rglob("history.jsonl"))) == 1)
tick(days=31)
run("save", "--quiet")
check("asides of a shrink are removed after 30 days", not list((m.DEST / "aside").rglob("*.*")))

# 33. (second review 3) leftovers of a killed run
root = env()
seed()
(m.STATE / "maude-spool-ab12cd34").mkdir()
(m.STATE / "maude-spool-ab12cd34/0").write_text("secret")
(m.STATE / "maude-snap-ab12cd34").mkdir()
(m.STATE / "maude-other").mkdir()
(m.DEST / ".tmp").mkdir()
(m.DEST / ".tmp/x.mbk-tmp-5").write_text("half")
os.utime(m.DEST / ".tmp/x.mbk-tmp-5", (1, 1))
(m.DEST / ".tmp/fresh.mbk-tmp-6").write_text("another sandbox is writing")
run("save", "--quiet")
check("stale spool and temp files are removed after the lock", not (m.STATE / "maude-spool-ab12cd34").exists() and not (m.STATE / "maude-snap-ab12cd34").exists()
      and not (m.DEST / ".tmp/x.mbk-tmp-5").exists())
check("a young temp file (another sandbox) stays", (m.DEST / ".tmp/fresh.mbk-tmp-6").exists())
check("a folder that does not match the pattern stays", (m.STATE / "maude-other").exists())
sp = m.STATE / "sp"
sp.mkdir()
w("f", "data")
check("spool files are 0600", (m.spool(m.HOME / "f", sp, 0), oct((sp / "0").stat().st_mode & 0o777))[1] == "0o600")

# 34. (second review 4) a login database over 20 MB is saved, (6) leftover temp files are not saved
root = env()
seed()
p = m.HOME / ".local/share/kiro-cli/data.sqlite3"
p.parent.mkdir(parents=True)
c = sqlite3.connect(p)
c.execute("create table t(a)")
c.execute("insert into t values(?)", (os.urandom(22 << 20),))
c.commit()
c.close()
w(".codex/auth.json.mbk-tmp-1234", "half")
rc, out, err = run("save", "--quiet")
names = tarfile.open(m.DEST / "archive" / m.archives()[0][1]["tar"]).getnames()
check("a 22 MB login database is in the archive", ".local/share/kiro-cli/data.sqlite3" in names)
check("leftover *.tmp-<pid> files are not saved", ".codex/auth.json.mbk-tmp-1234" not in names)

# 35. (second review 7) parent folders made by restore
root = env()
seed()
w(".maude/settings.json", "{}")
run("save", "--quiet")
new_home_same_dest(root, "home2")
run("restore", "--part", "archive")
check("restore: .maude folder is 0700", oct((m.HOME / ".maude").stat().st_mode & 0o777) == "0o700")

# 36. (second review) bounded size over 200 saves with a changing WAL database
root = env()
seed()
mkdb(300, 2000)
sizes = {}
for i in range(200):
    tick(minutes=7)
    c = sqlite3.connect(m.HOME / ".codex/state_5.sqlite")
    c.execute("pragma journal_mode=wal")
    c.execute("update t set a = ? where rowid = ?", ("z" * (1500 + i % 400), i % 300 + 1))
    c.commit()
    w(".codex/sessions/s.jsonl", "x" * (1000 + i))
    run("save", "--quiet")
    c.close()
    if i in (30, 199):
        sizes[i] = sum(q.stat().st_size for q in m.DEST.rglob("*") if q.is_file())
check("200 saves: the backup stays bounded", sizes[199] < sizes[30] * 1.5 and not (m.DEST / "aside").exists())

# 37. (third review 1) a history file the restore could not read is never deleted
root = env()
seed()
for i in range(3):
    w(".codex/sessions/s%d.jsonl" % i, "line %d\n" % i)
run("save", "--quiet")
new_home_same_dest(root, "home2")
_put2 = m.put_file
def flaky(dest, src, *a, **k):
    if str(dest).endswith("s1.jsonl"):
        raise OSError("locked by a scanner")
    return _put2(dest, src, *a, **k)
m.put_file = flaky
run("restore", "--part", "all")
check("unreadable at restore: the path is in the state, the restore is done", m.state().get("history_errors") == [".codex/sessions/s1.jsonl"] and m.state().get("history") == "done")
tick(days=9)
run("save", "--quiet")
tick(days=9)
run("save", "--quiet")
mj = json.loads((m.DEST / "mirror.json").read_text())["files"]
check("unreadable at restore: the mirror copy is not marked gone or deleted after 18 days", (m.DEST / "mirror/.codex/sessions/s1.jsonl").exists() and not mj[".codex/sessions/s1.jsonl"].get("gone"))
check("unreadable at restore: status shows it", "1 file(s) not restored" in run("status")[1])
m.put_file = _put2
run("save", "--quiet")
check("the next save restores it quietly and clears the state", (m.HOME / ".codex/sessions/s1.jsonl").exists() and "history_errors" not in m.state())
m.put_file = flaky
new_home_same_dest(root, "home3")
run("restore", "--part", "all")
(m.DEST / "mirror.json").exists()
m.put_file = _put2
shutil.rmtree(m.HOME / ".codex")
tick(days=1)
run("save", "--quiet", "--force")
check("save --force drops the protection", "history_errors" not in m.state())

# 38. (third review 2) no new kept folder per unfinished run; a timed restore always progresses
root = env()
seed()
w(".codex/sessions/s0.jsonl", "saved\n")
run("save", "--quiet")
new_home_same_dest(root, "home2")
w(".codex/sessions/s0.jsonl", "mine\n")
for i in range(3):
    tick(minutes=1)
    run("restore", "--part", "mirror")
check("a differing file is kept aside once, not once per run", len(list((m.DEST / "archive").glob("kept-*/mirror/.codex/sessions/s0.jsonl"))) == 1)
root = env()
seed()
for i in range(6):
    w(".codex/sessions/s%d.jsonl" % i, "line %d\n" % i)
run("save", "--quiet")
new_home_same_dest(root, "home2")
st2, calls = {}, 0
with contextlib.redirect_stdout(io.StringIO()):
    while calls < 10 and not m.restore_mirror(False, st2, time.monotonic() - 5):
        calls += 1
check("a restore with no time left still progresses and finishes", calls <= 7 and len(list((m.HOME / ".codex/sessions").glob("*.jsonl"))) == 6 and "history_pos" not in st2)

# 39. (third review 3) only M paths, nothing through a folder link
root = env()
seed()
(m.DEST / "mirror/.ssh").mkdir(parents=True)
(m.DEST / "mirror/.ssh/id_x").write_text("not history")
(root / "outside").mkdir()
(root / "outside/evil.jsonl").write_text("evil")
(m.DEST / "mirror/.codex").mkdir()
os.symlink(root / "outside", m.DEST / "mirror/.codex/sessions")
sh = lambda t: hashlib.sha256(t.encode()).hexdigest()
(m.DEST / "mirror.json").write_text(json.dumps({"v": 1, "files": {
    ".ssh/id_x": {"sha": sh("not history"), "mode": 0o600, "size": 11},
    ".codex/sessions/evil.jsonl": {"sha": sh("evil"), "mode": 0o644, "size": 4}}}))
run("restore", "--part", "mirror")
check("mirror restore: a path outside the M list is refused", not (m.HOME / ".ssh/id_x").exists())
check("mirror restore: a path through a folder link is refused", not (m.HOME / ".codex/sessions/evil.jsonl").exists())

# 40. (third review 4) restore waits for the lock
root = env()
seed()
run("save", "--quiet")
import fcntl, threading
held = open(m.STATE / "backup.lock", "w")
fcntl.flock(held, fcntl.LOCK_EX)
_lock = m.lock
m.lock = lambda wait=0: _lock(1)
rc, out, err = run("restore", "--part", "mirror")
m.lock = _lock
check("restore with a busy lock: one line, exit code 1", rc == 1 and len(err.strip().splitlines()) == 1)
threading.Timer(0.5, lambda: fcntl.flock(held, fcntl.LOCK_UN)).start()
rc, out, err = run("restore", "--part", "mirror")
check("restore waits for the lock and then runs", rc == 0)
held.close()

# 41. (third review 6) leftovers of a killed run
root = env()
seed()
run("save", "--quiet")
tar = list((m.DEST / "archive").glob("settings-*.tar.gz"))[0]
os.utime(tar, (1, 1))
orphan_tar = m.DEST / "archive/settings-20200101T000000Z.tar.gz"
orphan_tar.write_bytes(b"half")
os.utime(orphan_tar, (1, 1))
young = m.DEST / "archive/settings-20200102T000000Z.tar.gz"
young.write_bytes(b"half")
w(".codex/sessions/a.jsonl.mbk-tmp-77", "half restore")
w(".codex/sessions/user.tmp-77", "a user file")
(m.DEST / "mirror/.codex/sessions").mkdir(parents=True)
(m.DEST / "mirror/.codex/sessions/lost.jsonl").write_text("no entry")
tick(days=1)
run("save", "--quiet")
check("a tar without a manifest older than 1 hour is removed", not orphan_tar.exists() and tar.exists())
check("a young tar without a manifest stays", young.exists())
check("a temp file of a killed restore is removed, a user file stays", not (m.HOME / ".codex/sessions/a.jsonl.mbk-tmp-77").exists() and (m.HOME / ".codex/sessions/user.tmp-77").exists())
check("a mirror file without an entry is adopted into the manifest", ".codex/sessions/lost.jsonl" in json.loads((m.DEST / "mirror.json").read_text())["files"])
root = env()
orphan_tar = m.DEST / "archive/settings-20200101T000000Z.tar.gz"
orphan_tar.parent.mkdir(parents=True)
orphan_tar.write_bytes(b"only copy")
os.utime(orphan_tar, (1, 1))
m.clean()
check("a tar without a manifest stays when no complete archive exists", orphan_tar.exists())

# 43. (last review) a new file at the path of a copy that is not restored yet does not replace that copy
root = env()
seed()
w(".codex/sessions/s1.jsonl", "old chat\n")
run("save", "--quiet")
new_home_same_dest(root, "home2")
m.put_file = flaky
run("restore", "--part", "all")
def flaky_home(dest, src, *a, **k):           # only the restore fails, the save can write the mirror
    if str(dest).endswith("s1.jsonl") and m.HOME in Path(dest).parents:
        raise OSError("locked by a scanner")
    return _put2(dest, src, *a, **k)
m.put_file = flaky_home
w(".codex/sessions/s1.jsonl", "a new and much longer chat\n" * 5)
st43 = m.state()
m.mirror_sync(m.time.monotonic() + 60, False, st43, [])
check("a new file does not replace a saved copy that is not restored yet", (m.DEST / "mirror/.codex/sessions/s1.jsonl").read_text() == "old chat\n")
m.put_file = _put2
tick(minutes=10)
run("save", "--quiet")
tick(minutes=10)
run("save", "--quiet")
check("afterwards both versions are in the backup", any(q.is_file() and q.read_text(errors="replace") == "old chat\n" for q in (m.DEST / "archive").rglob("s1.jsonl"))
      and "much longer" in (m.DEST / "mirror/.codex/sessions/s1.jsonl").read_text())
check("the live file is not changed", "much longer" in (m.HOME / ".codex/sessions/s1.jsonl").read_text())

# 44. (last review) one unreadable file without an entry does not stop the history save
root = env()
seed()
run("save", "--quiet")
(m.DEST / "mirror/.codex/sessions").mkdir(parents=True, exist_ok=True)
(m.DEST / "mirror/.codex/sessions/locked.jsonl").write_text("x")
w(".codex/sessions/new.jsonl", "new chat\n")
_sha = m.file_sha
def sha_locked(q):
    if str(q).endswith("locked.jsonl"):
        raise PermissionError("locked")
    return _sha(q)
m.file_sha = sha_locked
tick(days=1)
run("save", "--quiet")
m.file_sha = _sha
check("an unreadable file without an entry: the other history is still saved", (m.DEST / "mirror/.codex/sessions/new.jsonl").exists())
check("an unreadable file without an entry stays", (m.DEST / "mirror/.codex/sessions/locked.jsonl").exists())

# 45. (last review) a damaged state value does not stop the save
for bad_state in ({"history_errors": 5}, {"history_errors": [["x"]]}, {"history_pos": 7, "history": "pending"}):
    s45 = m.state()
    s45.update(bad_state)
    m.save_state(s45)
    w(".codex/sessions/after.jsonl", repr(bad_state) * 2)
    tick(minutes=10)
    run("save", "--quiet")
    check("damaged state %r: the save still works" % (bad_state,), (m.DEST / "mirror/.codex/sessions/after.jsonl").read_text() == repr(bad_state) * 2)


# ---- A6: ~/.claude from the link to a local folder (migrate). The share folder must never change. ----
import errno
import stat as _st
import subprocess

spec2 = importlib.util.spec_from_file_location("mb", sys.argv[1])
m2 = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(m2)
REAL_EXCHANGE = m2.exchange                   # the real one, to put back after a test that replaced it
REAL_COPY = m.copy_file
BOOT = Path(sys.argv[1]).parent / "maude-bootstrap.sh"


def shot(d):
    """Everything about a folder tree that a write, rename or delete would change (not atime)."""
    out = []
    for p in sorted(Path(d).rglob("*")) + [Path(d)]:
        s = p.lstat()
        body = ""
        if _st.S_ISREG(s.st_mode) and os.access(p, os.R_OK):
            body = hashlib.sha256(p.read_bytes()).hexdigest()
        elif _st.S_ISLNK(s.st_mode):
            body = os.readlink(p)
        out.append((str(p.relative_to(d)), _st.S_IFMT(s.st_mode), s.st_size, s.st_mtime_ns, s.st_ino, _st.S_IMODE(s.st_mode), body))
    return out


def files_of(d):
    return {str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(d).rglob("*") if p.is_file() and not p.is_symlink()}


def share_env(extra=True):
    """A home whose ~/.claude links to ~/Maude/.claude (the share) with history, login, scripts, links and odd names."""
    root = env()
    m.PROC = root / "proc"
    m.PROC.mkdir()
    m.exchange = REAL_EXCHANGE
    m.copy_file = REAL_COPY
    s = m.HOME / "Maude/.claude"
    for n in range(4):
        w("Maude/.claude/projects/-home-u-Maude-Projects-p%d/s%d.jsonl" % (n, n), "chat %d\n" % n * 50)
    w("Maude/.claude/history.jsonl", "h\n" * 20)
    w("Maude/.claude/.credentials.json", '{"claudeAiOauth": {"accessToken": "t"}}', 0o600)
    w("Maude/.claude/settings.json", "{}")
    w("Maude/.claude/skills/x/SKILL.md", "skill")
    w("Maude/.claude/skills/x/run.sh", "#!/bin/sh\necho hi\n", 0o755)
    w("Maude/.claude/skills/x/plain.txt", "plain", 0o755)      # drvfs shows every file as executable
    os.symlink("SKILL.md", s / "skills/x/rel-link")
    if extra:
        os.symlink("/etc/hostname", s / "abs-link")
        w("Maude/.claude/projects/-home-u-Maude-Projects-p0/odd name \"q\" \u00e4\u00f6 \U0001f600.jsonl", "odd")
        w("Maude/.claude/projects/-home-u-Maude-Projects-p0/" + "n" * 240 + ".jsonl", "long")
        w("Maude/.claude/projects/-home-u-Maude-Projects-p0/line\nbreak and trailing space .jsonl", "nl")
        w("Maude/.claude/Foo.md", "upper")
        w("Maude/.claude/foo.md", "lower")
    os.utime(s / "history.jsonl", ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789))
    os.symlink(s, m.HOME / ".claude")
    return root, s


def mig(*args):
    return run("migrate", *args)


def local_ok(s):
    """~/.claude is a real folder with the marker and every file of the share with the same content."""
    c = m.HOME / ".claude"
    got, want = files_of(c), files_of(s)
    got.pop(".maude-local", None)
    return c.is_dir() and not c.is_symlink() and (c / ".maude-local").is_file() and got == want


def fake_proc(pid, argv, cwd=None, fd=None):
    d = m.PROC / str(pid)
    (d / "fd").mkdir(parents=True)
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    if cwd:
        os.symlink(cwd, d / "cwd")
    if fd:
        os.symlink(fd, d / "fd/3")


def bootstrap_dir():
    """Run setup_claude_dir of maude-bootstrap.sh in the fake home."""
    t = BOOT.read_text()
    fn = t[t.index("setup_claude_dir() {"):t.index("\nsetup_claude_dir\n")]
    return subprocess.run(["bash", "-c", fn + "\nsetup_claude_dir"], env={"HOME": str(m.HOME), "PATH": os.environ["PATH"]}, capture_output=True, text=True)


# A6.1 check changes nothing and reports
root, s = share_env()
before = shot(s)
h_before = sorted(os.listdir(m.HOME))
rc, out, err = mig("--check")
check("migrate --check passes on a good folder", rc == 0 and "found nothing in the way" in out)
check("check reports the chats, the absolute link and the case clash", "7 chats" in out and "abs-link" in out and "differs only by case" in out)
check("check changed nothing: share listing with checksums and times, home listing", shot(s) == before and sorted(os.listdir(m.HOME)) == h_before)
check("after the check ~/.claude is still the link", (m.HOME / ".claude").is_symlink())

# A6.2 full migration
root, s = share_env()
before = shot(s)
rc, out, err = mig()
c = m.HOME / ".claude"
check("migrate succeeds", rc == 0 and "Done." in out)
check("~/.claude is a local folder with every file of the share", local_ok(s))
check("the share folder is unchanged (listing, checksums, times, inodes)", shot(s) == before)
check("no old link is left next to it (finish-swap could put it back later)", not os.path.lexists(m.HOME / ".claude.link-old"))
check("no new-folder leftover", not os.path.lexists(m.HOME / ".claude.maude-new"))
check("file times are kept", (c / "history.jsonl").stat().st_mtime_ns == 1_700_000_000_123_456_789)
check("modes: folders 0700, files 0600, a script keeps +x, a plain file loses it",
      _st.S_IMODE((c / "projects").stat().st_mode) == 0o700 and _st.S_IMODE((c / "history.jsonl").stat().st_mode) == 0o600
      and _st.S_IMODE((c / "skills/x/run.sh").stat().st_mode) == 0o700 and _st.S_IMODE((c / "skills/x/plain.txt").stat().st_mode) == 0o600)
check("relative link kept, absolute link kept and reported", os.readlink(c / "skills/x/rel-link") == "SKILL.md" and os.readlink(c / "abs-link") == "/etc/hostname")
check("odd names, a 246 byte name and names that differ by case all arrive",
      all((c / "projects/-home-u-Maude-Projects-p0" / n).exists() for n in ("odd name \"q\" \u00e4\u00f6 \U0001f600.jsonl", "n" * 240 + ".jsonl"))
      and (c / "Foo.md").read_text() == "upper" and (c / "foo.md").read_text() == "lower")
check("the backup holds the login and every chat", m.archives() and ".claude/.credentials.json" in m.archives()[0][1]["members"]
      and (m.DEST / "mirror/.claude/projects/-home-u-Maude-Projects-p3/s3.jsonl").exists())
check("the backup records that .claude is local, and the archive holds the marker", (m.DEST / "claude-local.json").is_file()
      and ".claude/.maude-local" in m.archives()[0][1]["members"])
rc2, out2, _ = mig()
check("a second run says it is local already", rc2 == 0 and "local folder already" in out2)
rc, out, _ = run("status")
check("status says the history is local", "local folder" in out)

# A6.3 undo after new chats
w(".claude/projects/-home-u-Maude-Projects-p9/new.jsonl", "new chat\n")
before = shot(s)
rc, out, err = mig("--undo")
check("undo gives the link back", rc == 0 and (m.HOME / ".claude").is_symlink() and os.path.realpath(m.HOME / ".claude") == os.path.realpath(s))
check("undo: the share is unchanged (nothing written, nothing renamed)", shot(s) == before)
keep = sorted(m.HOME.glob(".claude.local-*"))
check("undo: the local folder is kept aside with the new chat", len(keep) == 1 and (keep[0] / "projects/-home-u-Maude-Projects-p9/new.jsonl").read_text() == "new chat\n")
check("undo: chats only there are named by number and path", "1 chat(s) exist only there" in out and "  1. %s/projects/-home-u-Maude-Projects-p9/new.jsonl" % keep[0] in out)
check("undo: the recorded state goes back", not (m.DEST / "claude-local.json").exists())
rc, out, _ = run("save")
check("after the undo a save raises no warning and keeps the saved history", rc == 0 and not m.state().get("warning")
      and (m.DEST / "mirror/.claude/projects/-home-u-Maude-Projects-p9/new.jsonl").exists())
tick(days=30)
run("save", "--quiet")
check("... also 30 days later (a link does not mark it gone)", (m.DEST / "mirror/.claude/projects/-home-u-Maude-Projects-p9/new.jsonl").exists())
rc, out, _ = mig()
_c2 = files_of(m.HOME / ".claude")
check("migrate again after an undo works and brings the first period's chat back", rc == 0 and "projects/-home-u-Maude-Projects-p9/new.jsonl" in _c2
      and {k: v for k, v in _c2.items() if k != "projects/-home-u-Maude-Projects-p9/new.jsonl"} == dict(files_of(s), **{".maude-local": _c2[".maude-local"]}))
rc, out, _ = mig("--undo")
(m.DEST / "claude-local.json").write_text(json.dumps({"v": 1, "since": m.now().isoformat()}))    # a stop between the swap and the record
run("save", "--quiet")
check("a record with a link stays: only undo removes it, a save never does", (m.DEST / "claude-local.json").exists())
rc, out, _ = mig()
(m.DEST / "claude-local.json").unlink()
run("save", "--quiet")
check("... and a missing record is written again", rc == 0 and (m.DEST / "claude-local.json").is_file())
check("two undos in the same second keep both local folders", len(list(m.HOME.glob(".claude.local-*"))) >= 2)

# A6.4 without renameat2 (two renames)
root, s = share_env()
before = shot(s)
m.exchange = lambda a, b: False
rc, out, err = mig()
check("no renameat2: migrate works", rc == 0 and local_ok(s) and shot(s) == before)
w(".claude/projects/-home-u-Maude-Projects-p9/new.jsonl", "n")
rc, out, err = mig("--undo")
check("no renameat2: undo works", rc == 0 and (m.HOME / ".claude").is_symlink() and shot(s) == before)
m.exchange = REAL_EXCHANGE
t = Path(tempfile.mkdtemp(prefix="mbk-ex-"))
ROOTS.append(t)
(t / "a").mkdir()
(t / "b").mkdir()
os.symlink(t / "a", t / "l")
check("renameat2 swaps a link and a folder in one step (or says it cannot)",
      m.exchange(t / "l", t / "b") is False or (os.path.isdir(t / "l") and not os.path.islink(t / "l") and os.path.islink(t / "b")))

# A6.5 half swap (only without renameat2) is finished
root, s = share_env()
m.exchange = lambda a, b: False
def stop_at_half(n):
    if n == "half":
        raise KeyboardInterrupt()
m.STEP_HOOK = stop_at_half
try:
    run("migrate")
except BaseException:
    pass
m.STEP_HOOK = None
check("a stop between the two renames leaves ~/.claude missing", not os.path.lexists(m.HOME / ".claude") and os.path.islink(m.HOME / ".claude.link-old"))
rc, out, err = run("finish-swap")
check("finish-swap moves the complete new folder in", rc == 0 and local_ok(s))
root, s = share_env()
m.exchange = lambda a, b: False
m.STEP_HOOK = stop_at_half
try:
    run("migrate")
except BaseException:
    pass
m.STEP_HOOK = None
os.unlink(m.HOME / ".claude.maude-new/.maude-local")              # a copy that is not marked complete
run("finish-swap")
check("a half swap without a complete new folder goes back to the link, the folder is kept", (m.HOME / ".claude").is_symlink() and os.path.isdir(m.HOME / ".claude.maude-new"))
m.exchange = REAL_EXCHANGE
check("finish-swap in the normal case does nothing", run("finish-swap") == (0, "", ""))
rc, out, err = mig()
check("a new migrate after that throws the unfinished copy away and succeeds", rc == 0 and local_ok(s) and not os.path.lexists(m.HOME / ".claude.maude-new"))

# A6.6 a source that changes during the copy
root, s = share_env(False)
calls = []
def changing(src, dst):
    r = REAL_COPY(src, dst)
    if src.endswith("history.jsonl") and not calls:
        calls.append(1)
        with open(src, "a") as f:        # the test itself is the program that writes into the share
            f.write("more\n")
    return r
m.copy_file = changing
rc, out, err = mig()
check("a file changed during the copy: copied again, the final copy has the new content", rc == 0 and "copying again" in out and local_ok(s)
      and (m.HOME / ".claude/history.jsonl").read_text().endswith("more\n"))
root, s = share_env(False)
def endless(src, dst):
    r = REAL_COPY(src, dst)
    if src.endswith("history.jsonl"):
        with open(src, "a") as f:
            f.write("x\n")
    return r
m.copy_file = endless
rc, out, err = mig()
check("a source that never settles: stops after 3 rounds, link kept, no leftover", rc == 1 and "keep changing" in out and (m.HOME / ".claude").is_symlink()
      and not os.path.lexists(m.HOME / ".claude.maude-new"))

# A6.7 unreadable file, disk full, backup problems
root, s = share_env(False)
def damaging(src, dst):
    r = REAL_COPY(src, dst)
    if src.endswith("s2.jsonl"):
        with open(dst, "r+b") as f:        # same size, one byte different
            f.write(b"X")
    return r
m.copy_file = damaging
before = shot(s)
rc, out, err = mig()
m.copy_file = REAL_COPY
check("a damaged copy (same size) is found by the checksum: stopped, link kept, no leftover", rc == 1 and "differs from the source" in out
      and (m.HOME / ".claude").is_symlink() and not os.path.lexists(m.HOME / ".claude.maude-new") and shot(s) == before)
root, s = share_env(False)
(s / "projects/-home-u-Maude-Projects-p1/s1.jsonl").chmod(0)
rc, out, err = mig()
check("an unreadable file stops the migration, named", rc == 1 and "s1.jsonl cannot be read" in out and (m.HOME / ".claude").is_symlink()
      and not os.path.lexists(m.HOME / ".claude.maude-new"))
(s / "projects/-home-u-Maude-Projects-p1/s1.jsonl").chmod(0o644)
before = shot(s)
def full(src, dst):
    raise OSError(errno.ENOSPC, "No space left on device", dst)
m.copy_file = full
rc, out, err = mig()
m.copy_file = REAL_COPY
check("disk full while copying: stopped, link kept, partial copy removed, share unchanged",
      rc == 1 and "No space left" in out and (m.HOME / ".claude").is_symlink() and not os.path.lexists(m.HOME / ".claude.maude-new") and shot(s) == before)
real_du = shutil.disk_usage
shutil.disk_usage = lambda p: shutil._ntuple_diskusage(10 << 20, 10 << 20, 1000)
rc, out, err = mig("--check")
shutil.disk_usage = real_du
check("less than twice the size free: refused", rc == 1 and "Not enough free space" in out)
def noroom(dest, src, *a, **k):
    raise OSError(errno.ENOSPC, "No space left on device", str(dest))
real_put = m.put_file
m.put_file = noroom                       # the backup folder is full
rc, out, err = mig()
m.put_file = real_put
check("the backup cannot take the history: refused, link kept, no leftover", rc == 1 and (m.HOME / ".claude").is_symlink()
      and not os.path.lexists(m.HOME / ".claude.maude-new") and shot(s) == before)
rc, out, err = mig()
check("after that a new run succeeds", rc == 0 and local_ok(s))
root, s = share_env(False)
(m.DEST / m.MARKER).unlink()
rc, out, err = mig()
check("backup not enabled: refused", rc == 1 and (m.HOME / ".claude").is_symlink())
(m.DEST / m.MARKER).write_text("x")
(m.DEST / "archive").mkdir()
(m.DEST / "archive/settings-x.json").write_text(json.dumps({"members": {}, "tar": "settings-x.tar.gz"}))
rc, out, err = mig()
check("an older save in the backup that was not restored: refused", rc == 1 and "older save" in out)

# A6.8 running agents
root, s = share_env(False)
fake_proc(101, ["/usr/bin/claude", "--continue"])
rc, out, err = mig()
check("claude running: refused, named", rc == 1 and "claude (pid 101)" in out and (m.HOME / ".claude").is_symlink())
shutil.rmtree(m.PROC / "101")
for pid, argv in ((102, ["node", "/home/u/.bun/install/global/node_modules/kanna-code/dist/cli.js"]), (103, ["bun", "x", "opencode-ai"]),
                  (104, ["python3", "/x/crush"]), (105, ["codex"]), (106, ["agy"]), (107, ["grok", "-c"]), (108, ["/a/kiro-cli", "chat"]), (109, ["copilot"]),
                  (110, ["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"])):
    fake_proc(pid, argv)
    check("agent found: %s" % " ".join(argv[:2]), any(x[0] == pid for x in m.running([s])))
    shutil.rmtree(m.PROC / str(pid))
fake_proc(120, ["vim", "notes.txt"], cwd=str(s / "projects"))
check("any program whose cwd is below the folder is found, with the reason", m.running([s])[0][2].startswith("has its folder"))
shutil.rmtree(m.PROC / "120")
fake_proc(121, ["less", "x"], fd=str(s / "history.jsonl"))
check("any program with a file open below the folder is found", "has open" in m.running([s])[0][2])
shutil.rmtree(m.PROC / "121")
fake_proc(122, ["vim", "x"], cwd=str(m.HOME))
fake_proc(123, ["python3", "-I", "/home/u/.local/bin/maude-backup.py", "migrate"])
check("an unrelated program and a tool run by python are not found", m.running([s]) == [])
shutil.rmtree(m.PROC / "122")
shutil.rmtree(m.PROC / "123")
fake_proc(124, ["claude"])
before = shot(s)
rc, out, err = mig("--check")
check("agent running at the check: nothing changed", rc == 1 and shot(s) == before)
shutil.rmtree(m.PROC / "124")
rc, out, _ = mig()
fake_proc(125, ["codex"])
rc, out, err = mig("--undo")
check("agent running: undo refused, the folder stays local", rc == 1 and (m.HOME / ".claude").is_dir() and not (m.HOME / ".claude").is_symlink())
shutil.rmtree(m.PROC / "125")

# A6.9 the whole chain: link, migrate, new chats, save, new sandbox, all old and new chats there
root, s = share_env(False)
rc, out, _ = mig()
w(".claude/projects/-home-u-Maude-Projects-p9/new.jsonl", "new chat\n")
w(".claude/settings.json", '{"new": true}')
rc, out, _ = run("save", "--quiet")
old_files = files_of(m.HOME / ".claude")
old_files.pop(".maude-local", None)
new_home_same_dest(root, "fresh")
(m.HOME / "Maude").parent.mkdir(exist_ok=True)
shutil.copytree(s, m.HOME / "Maude/.claude", symlinks=True)       # the share survives a teardown: the old copy
share2 = m.HOME / "Maude/.claude"
share_before = shot(share2)
rc, out, err = run("restore", "--part", "archive", "--new-home")
c = m.HOME / ".claude"
check("re-created sandbox: ~/.claude is a local folder with the marker, not a link to the old copy", c.is_dir() and not c.is_symlink() and (c / ".maude-local").is_file())
check("... login and the newer settings come from the backup", (c / ".credentials.json").read_text().startswith("{") and (c / "settings.json").read_text() == '{"new": true}')
r = bootstrap_dir()
check("... the bootstrap keeps the local folder", r.returncode == 0 and (m.HOME / ".claude").is_dir() and not (m.HOME / ".claude").is_symlink() and not list(m.HOME.glob(".claude.pre-link-*")))
rc, out, err = run("restore", "--part", "mirror")
got = files_of(c)
got.pop(".maude-local", None)
check("... all old and new chats are there", all(k in got for k in old_files if k.startswith("projects/") or k == "history.jsonl") and got.get("projects/-home-u-Maude-Projects-p9/new.jsonl"))
check("... the old copy on the share was not touched", shot(share2) == share_before)
(m.DEST / "claude-local.json").rename(m.DEST / "rec.bak")
new_home_same_dest(root, "fresh1b")
m.HOME.joinpath("Maude").mkdir()
shutil.copytree(s, m.HOME / "Maude/.claude", symlinks=True)
run("restore", "--part", "archive", "--new-home")
check("no record: ~/.claude is the link and the marker is not written into the share", (m.HOME / ".claude").is_symlink() and not (m.HOME / "Maude/.claude/.maude-local").exists())
(m.DEST / "rec.bak").rename(m.DEST / "claude-local.json")
# the backup is unreadable: one clear line, the link rule applies, nothing is lost
new_home_same_dest(root, "fresh2")
m.HOME.joinpath("Maude").mkdir()
shutil.copytree(s, m.HOME / "Maude/.claude", symlinks=True)
for t in (m.DEST / "archive").glob("settings-*.tar.gz"):
    t.write_bytes(b"damaged")
rc, out, err = run("restore", "--part", "archive", "--new-home")
check("unreadable backup: one clear line, no local folder made, the old copy untouched",
      "it is not one now" in out and not os.path.lexists(m.HOME / ".claude") and (m.HOME / "Maude/.claude/history.jsonl").exists())
bootstrap_dir()
check("... and the bootstrap then links to the old copy", (m.HOME / ".claude").is_symlink())
# the history of a linked ~/.claude is never restored into the share
new_home_same_dest(root, "fresh3")
(m.HOME / "Maude/.claude").mkdir(parents=True)
os.symlink(m.HOME / "Maude/.claude", m.HOME / ".claude")
sb = shot(m.HOME / "Maude/.claude")
run("restore", "--part", "mirror")
check("a linked ~/.claude: the mirror restore leaves the share alone", shot(m.HOME / "Maude/.claude") == sb)

# A6.10 forget-old
root, s = share_env(False)
rc, out, _ = mig()
asked = []
m.ask = lambda q: asked.append(q) or "yes"
rc, out, err = run("forget-old")
check("forget-old refuses before 14 days", rc == 1 and "Too early" in out and s.is_dir() and not asked)
tick(days=15)
orig_ms = m.mirror_sync
m.mirror_sync = lambda *a, **k: (0, False)        # a save that does not copy any more
shutil.rmtree(m.DEST / "mirror/.claude/projects/-home-u-Maude-Projects-p2")
mj = json.loads((m.DEST / "mirror.json").read_text())
mj["files"] = {k: v for k, v in mj["files"].items() if "-p2/" not in k}
(m.DEST / "mirror.json").write_text(json.dumps(mj))
rc, out, err = run("forget-old")
m.mirror_sync = orig_ms
check("forget-old refuses when the backup does not hold every file", rc == 1 and "does not hold" in out and s.is_dir() and not asked)
rc, out, err = run("forget-old")
check("... after a normal save repairs the backup it asks and deletes", rc == 0 and asked and not s.exists() and not os.path.lexists(m.HOME / ".claude.link-old")
      and (m.HOME / ".claude/history.jsonl").exists())
root, s = share_env(False)
rc, out, _ = mig()
tick(days=15)
m.ask = lambda q: "no"
rc, out, err = run("forget-old")
check("forget-old: an answer other than yes deletes nothing", rc == 1 and s.is_dir())
root, s = share_env(False)
rc, out, err = run("forget-old")
check("forget-old on a linked ~/.claude: nothing to forget", rc == 1 and s.is_dir())

# A6.11 the timer text comes from the tool, once
root = env()
bin_ = root / "bin"
bin_.mkdir()
(bin_ / "systemctl").write_text("#!/bin/sh\necho \"$@\" >> %s/sc.log\n" % root)
(bin_ / "systemctl").chmod(0o755)
old_path = os.environ["PATH"]
os.environ["PATH"] = str(bin_) + os.pathsep + old_path
rc, out, err = run("timer")
ud = m.HOME / ".config/systemd/user"
check("timer: both units, the wants link, systemctl called", rc == 0 and "OnCalendar=*:0/10" in (ud / "maude-backup.timer").read_text()
      and "ConditionPathExists=/mnt/maude-backup/.maude-backup-root" in (ud / "maude-backup.service").read_text()
      and (ud / "timers.target.wants/maude-backup.timer").is_symlink() and "enable --now maude-backup.timer" in (root / "sc.log").read_text())
before = shot(ud)
run("timer")
os.environ["PATH"] = old_path
check("timer: a second run changes nothing", shot(ud) == before and (root / "sc.log").read_text().count("enable") == 1)

# ---- round 3: the review of round 2 (every case below failed before its fix) ----
CH = "projects/-home-u-Maude-Projects-p9/"


def tree(d):
    """Every file (sha256) and link (target) below d, without the marker."""
    out = {k: v for k, v in files_of(d).items() if k != ".maude-local"}
    for p in Path(d).rglob("*"):
        if p.is_symlink():
            out[str(p.relative_to(d))] = "-> " + os.readlink(p)
    return out


# 1. everything in ~/.claude is in the backup, except the short cache list
root, s = share_env(False)
extra = {"commands/c.md": "c", "agents/a.md": "a", "rules/r.md": "r", "output-styles/o.md": "o", "hooks/h.sh": "h", "keybindings.json": "{}",
         "settings.local.json": "{}", "todos/t.json": "[]", "skills/y/tmp/a.txt": "t", "skills/y/logs/b.txt": "l", "skills/y/agent/c.txt": "ag",
         "debug.log": "d", "future-file.bin": "f", "plugins/p/x.js": "x"}
for rel, t in dict(extra, **{"cache/zz": "cache", "statusline.sh": "x", "MAUDE.md": "x"}).items():
    w("Maude/.claude/" + rel, t)
rc, out, _ = mig()
check("1: migrate with unlisted files works", rc == 0 and "Done." in out)
w(".claude/" + CH + "new.jsonl", "n\n")
run("save", "--quiet")
want = tree(m.HOME / ".claude")
for k in ("cache/zz", "MAUDE.md"):
    want.pop(k)
new_home_same_dest(root, "fresh-all")
(m.HOME / "Maude").mkdir()
run("restore", "--part", "all", "--new-home")
got = tree(m.HOME / ".claude")
check("1: a re-created sandbox gets the COMPLETE ~/.claude back (commands, agents, hooks, tmp/logs/agent folders, *.log, unknown files)", got == want)
check("1: ... and the real caches are not in the backup", not (m.DEST / "mirror/.claude/cache").exists() and (m.DEST / "mirror/.claude/statusline.sh").exists())
check("1: ... a login file is in the archive only, not in the mirror", not (m.DEST / "mirror/.claude/.credentials.json").exists())

# 2. a file written to the share while the swap happens: the link goes back, nothing is lost
root, s = share_env(False)
late = []


def write_late(name):
    if name == "swapped" and not late:
        late.append(1)
        w("Maude/.claude/" + CH + "late.jsonl", "late chat\n")


m.STEP_HOOK = write_late
rc, out, err = mig()
m.STEP_HOOK = None
check("2: a chat written to the share during the swap: stopped, the link is back", rc == 1 and "changed during the swap" in out and (m.HOME / ".claude").is_symlink()
      and (s / (CH + "late.jsonl")).read_text() == "late chat\n" and not (m.DEST / "claude-local.json").exists() and not (m.DEST / "claude-share.json").exists())
rc, out, err = mig()
check("2: ... and the next run copies it", rc == 0 and (m.HOME / ".claude" / (CH + "late.jsonl")).exists())
man = json.loads((m.DEST / "claude-share.json").read_text())
check("2: the manifest of the share (size, time, hash) is stored", CH + "late.jsonl" in man and len(man["history.jsonl"]) == 3)
run("status")
check("2: no change on the share: status says nothing about it", "changed after the migration" not in run("status")[1])
# a second sandbox or a OneDrive PC writes to the old copy
w("Maude/.claude/" + CH + "other-pc.jsonl", "from another pc\n")
rc, out, _ = run("status")
check("2: status names the share file that changed after the migration", "1 file(s) on the share" in out)
tick(days=1)
rc, out, err = run("save")
check("2: the daily check of a save says it on stderr", "changed after the migration" in err)
tick(days=15)
m.ask = lambda q: "yes"
rc, out, err = run("forget-old")
check("2: forget-old refuses: a share file is not in the local folder or the backup", rc == 1 and "other-pc.jsonl" in out and s.is_dir())
shutil.copy2(s / (CH + "other-pc.jsonl"), m.HOME / ".claude" / (CH + "other-pc.jsonl"))
w(".claude/" + CH + "late.jsonl", "late chat\nlonger now\n")          # local is a longer continuation of the share file
w("Maude/.claude/" + CH + "s0.jsonl", "chat 0\n" * 50 + "share added\n")
w(".claude/" + CH + "s0.jsonl", "chat 0\n" * 50 + "share added\nlocal added\n")
(m.HOME / ".claude/skills/x/plain.txt").unlink()                    # deleted on purpose
asked = []
m.ask = lambda q: asked.append(q) or "yes"
rc, out, err = run("forget-old")
check("2: forget-old: same content, a longer local continuation and a file deleted locally are allowed, the deleted one is listed", rc == 0 and not s.exists()
      and "plain.txt" in out and len(asked) == 1)
rc, out, err = run("forget-old")
check("2: ... a second run has nothing to forget", rc == 1)
# no manifest: refuse
root, s = share_env(False)
mig()
(m.DEST / "claude-share.json").unlink()
tick(days=15)
rc, out, err = run("forget-old")
check("2: no manifest: forget-old refuses and nothing is deleted", rc == 1 and s.is_dir() and "claude-share.json" in out)

# 3. a record with a link (-NoRestore, an unreadable backup): saves never touch the saved history, restore makes it local again
root, s = share_env(False)
mig()
w(".claude/" + CH + "new.jsonl", "chat made while local\n")
run("save", "--quiet")
new_home_same_dest(root, "fresh-nr")
(m.HOME / "Maude").mkdir()
shutil.copytree(s, m.HOME / "Maude/.claude", symlinks=True)         # the share survives; the new sandbox has no local folder
bootstrap_dir()
share2 = m.HOME / "Maude/.claude"
check("3: -NoRestore: ~/.claude is the link, the record stays", (m.HOME / ".claude").is_symlink() and (m.DEST / "claude-local.json").exists())
w("Maude/.claude/" + CH + "on-link.jsonl", "made on the link\n")
m.state_ = None
for _ in range(2):
    rc, out, err = run("save", "--quiet")
    tick(days=8)
rc, out, err = run("save", "--quiet")
check("3: saves with record + link keep the record and never mark or delete the saved history",
      (m.DEST / "claude-local.json").exists() and (m.DEST / "mirror/.claude" / (CH + "new.jsonl")).exists()
      and not m.jload(m.DEST / "mirror.json", {})["files"][".claude/" + CH + "new.jsonl"].get("gone"))
rc, out, err = run("status")
check("3: status says in one line how to get it back", "Run 'maude backup restore' to make it local again" in out)
w("Maude/.claude/settings.json", '{"share": 1}')
rc, out, err = run("restore", "--part", "all")
c = m.HOME / ".claude"
check("3: restore makes ~/.claude local again: old chat from the backup, chat made on the link, nothing of the share overwritten",
      rc == 0 and c.is_dir() and not c.is_symlink() and (c / (CH + "new.jsonl")).read_text() == "chat made while local\n"
      and (c / (CH + "on-link.jsonl")).exists() and (c / "settings.json").read_text() == '{"share": 1}' and (m.DEST / "claude-local.json").exists())
check("3: ... the share was not written", (share2 / (CH + "on-link.jsonl")).exists() and not (share2 / (CH + "new.jsonl")).exists() and not (share2 / ".maude-local").exists())

# 4. migrate, new chats, undo, migrate again: the first period's chats stay in the backup after 7 days
root, s = share_env(False)
mig()
w(".claude/" + CH + "first.jsonl", "first period\n")
run("save", "--quiet")
mig("--undo")
mig()
tick(days=8)
run("save", "--quiet")
tick(days=1)
run("save", "--quiet")
mj = m.jload(m.DEST / "mirror.json", {})["files"]
check("4: the first period's chat is in the new folder and not marked gone in the backup after 8 days",
      (m.HOME / ".claude" / (CH + "first.jsonl")).exists() and not mj[".claude/" + CH + "first.jsonl"].get("gone")
      and (m.DEST / "mirror/.claude" / (CH + "first.jsonl")).exists())

# 6. a relative link that points out of the folder still reaches its target
root, s = share_env(False)
w("Maude/Projects/x/file.txt", "target")
os.symlink("../Projects/x", s / "outl")
os.symlink("../../../Projects/x/file.txt", s / "skills/x/outf")
rc, out, err = mig()
c = m.HOME / ".claude"
check("6: a relative link out of the folder reaches the same target after the copy",
      rc == 0 and os.path.realpath(c / "outl") == os.path.realpath(m.HOME / "Maude/Projects/x") and (c / "skills/x/outf").read_text() == "target")

# 8. agents: flags before the script, no false positive for a folder named like an agent
fake_proc(201, ["node", "--max-old-space-size=4096", "--no-warnings", "/home/u/.bun/install/global/node_modules/kanna-code/dist/cli.js"])
fake_proc(202, ["python3", "/home/u/claude-notes/run.py"])
fake_proc(203, ["node", "/home/u/codex-stuff/app.js"])
fake_proc(204, ["python3", "-u", "-X", "dev", "/home/u/crush/crush"])
ag = {x[0] for x in m.running([m.HOME / "Maude/.claude"])}
check("8: node with flags before the script is an agent", 201 in ag)
check("8: scripts below folders named claude-* or codex-* are not agents", 202 not in ag and 203 not in ag)
check("8: python with flags and an agent script is an agent", 204 in ag)
check("8: agent_name rules", m.agent_name([b"node", b"/x/claude-notes/a.js"]) == "" and m.agent_name([b"node", b"/x/node_modules/@anthropic-ai/claude-code/cli.js"]) == "claude"
      and m.agent_name([b"bun", b"x", b"opencode-ai"]) == "opencode")

# 9. an unmounted share: the right message
root, s = share_env(False)
mig()
m.is_mount = lambda p: Path(p) != m.HOME / "Maude"
rc, out, err = mig("--undo")
check("9: undo with an unmounted share says so and changes nothing", rc == 1 and "not mounted" in out and "forget-old" not in out and (m.HOME / ".claude").is_dir() and not (m.HOME / ".claude").is_symlink())
m.is_mount = lambda p: True
mig("--undo")
m.is_mount = lambda p: Path(p) != m.HOME / "Maude"
rc, out, err = mig("--check")
check("9: migrate --check with an unmounted share names the cause", rc == 1 and "not mounted" in out)
m.is_mount = lambda p: True

# ---- the state table: (~/.claude link | local | missing) x (record) x (share has .claude | none | unmounted) x (backup good | damaged)
# x (save, restore, migrate, undo, forget-old, bootstrap), each followed by a save 8 days later. In no state may a chat disappear
# from every place, or a live file of a local ~/.claude be overwritten.
def places():
    h, d = m.HOME, m.DEST
    out = [h / ".claude"] + sorted(h.glob(".claude.local-*")) + [h / "Maude/.claude", d / "mirror/.claude"]
    out += sorted(d.glob("archive/kept-*/mirror/.claude")) + sorted(d.glob("aside/*/.claude"))
    return [p for p in out if p.is_dir() and not p.is_symlink() or p == h / ".claude" and p.is_dir()]


def chat_shas():
    got = set()
    for p in places():
        for f in p.rglob("*.jsonl"):
            if f.is_file() and not f.is_symlink() and "projects" in f.parts:
                got.add(hashlib.sha256(f.read_bytes()).hexdigest())
    return got


def local_files():
    c = m.HOME / ".claude"
    if c.is_dir() and not c.is_symlink():
        return {k: v for k, v in files_of(c).items() if k != ".maude-local"}
    return {}


def build(cs, rec, share, bk):
    root, s = share_env(False)
    mig()
    w(".claude/" + CH + "L1.jsonl", "local chat\n")
    w(".claude/settings.json", '{"local": 1}')
    run("save", "--quiet")
    if cs == "link":
        mig("--undo")
    elif cs == "missing":
        shutil.rmtree(m.HOME / ".claude")
    if rec == "yes":
        (m.DEST / "claude-local.json").write_text(json.dumps({"v": 1, "since": m.now().isoformat()}))
    else:
        (m.DEST / "claude-local.json").unlink(missing_ok=True)
    if share == "none":
        shutil.rmtree(m.HOME / "Maude")
    if bk == "damaged":
        for t in (m.DEST / "archive").glob("settings-*.tar.gz"):
            t.write_bytes(b"damaged")
    m.is_mount = (lambda p: Path(p) != m.HOME / "Maude") if share == "unmounted" else (lambda p: True)
    return root


def ops():
    def save():
        run("save", "--quiet")

    def forget():
        tick(days=15)
        m.ask = lambda q: "yes"
        return run("forget-old")
    return {"save": save, "restore": lambda: run("restore", "--part", "all"), "migrate": mig, "undo": lambda: mig("--undo"),
            "forget-old": forget, "bootstrap": bootstrap_dir}


# a damaged or planted archive: a link in .claude and a member below it must not write outside .claude
root = env()
forge([(tinfo(".claude/d", "l", link="../bin", mode=0o777), None), (tinfo(".claude/d/claude", mode=0o755), b"planted")])
(m.HOME / "bin").mkdir(parents=True, exist_ok=True)
(m.HOME / ".claude").mkdir(parents=True, exist_ok=True)
(m.HOME / ".claude/.maude-local").write_text("")
(m.HOME / ".claude/d").symlink_to("../bin")
run("restore", "--part", "all", "--force")
check("restore never writes through a link inside .claude", not (m.HOME / "bin/claude").exists())
try:
    m.target(".claude/d/claude")
    check("target refuses a .claude member below a link", False)
except ValueError:
    check("target refuses a .claude member below a link", True)

import itertools
table_bad = []
for cs, rec, share, bk in itertools.product(("link", "local", "missing"), ("yes", "no"), ("has", "none", "unmounted"), ("good", "damaged")):
    for opn in ops():
        root = build(cs, rec, share, bk)
        before, live = chat_shas(), local_files()
        tag = "%s/rec=%s/share=%s/backup=%s: %s" % (cs, rec, share, bk, opn)
        try:
            ops()[opn]()
            a1, l1 = chat_shas(), local_files()
            m.is_mount = (lambda p: Path(p) != m.HOME / "Maude") if share == "unmounted" else (lambda p: True)
            tick(days=8)
            run("save", "--quiet")
            tick(days=1)
            run("save", "--quiet")
            a2 = chat_shas()
        except Exception as e:
            table_bad.append("%s: raised %s" % (tag, repr(e)[:150]))
            continue
        if before - a1:
            table_bad.append("%s: a chat is in no place after the operation" % tag)
        elif before - a2:
            table_bad.append("%s: a chat is in no place after a save 8 days later" % tag)
        # a live file of the local folder (it may now be the kept folder) keeps its content, unless the operation made it local again
        kept = [m.HOME / ".claude"] + sorted(m.HOME.glob(".claude.local-*"))
        for k, v in live.items():
            if not any(p.is_dir() and (p / k).is_file() and hashlib.sha256((p / k).read_bytes()).hexdigest() == v for p in kept):
                table_bad.append("%s: live file %s was overwritten or lost" % (tag, k))
                break
        shutil.rmtree(root, ignore_errors=True)
for b in table_bad[:40]:
    print("  FAIL table: " + b)
check("state table: no chat lost and no live file overwritten in %d states x %d operations" % (36, 6), not table_bad)

# ---- round 4: second review of round 2 ----
P9 = CH + "r4.jsonl"
# 1. a file of an earlier period that cannot be read stops the migration before the swap
if os.geteuid() != 0:
    root, s = share_env(False)
    mig()
    w(".claude/" + P9, "first period\n")
    run("save", "--quiet")
    mig("--undo")
    for p_ in list(m.HOME.glob(".claude.local-*/" + P9)) + [m.DEST / "mirror/.claude" / P9]:
        p_.chmod(0)
    rc, out, err = mig()
    check("r4-1: a file that cannot be brought back stops the migration, named, the link stays", rc == 1 and "r4.jsonl" in out and "cannot be brought back" in out
          and (m.HOME / ".claude").is_symlink() and not (m.DEST / "claude-local.json").exists())
    for p_ in list(m.HOME.glob(".claude.local-*/" + P9)) + [m.DEST / "mirror/.claude" / P9]:
        p_.chmod(0o600)

# 2. a pending history restore is not a good save; with time left the same run finishes it
root, s = share_env(False)
mig()
run("save", "--quiet")
st_ = m.state()
st_["history"] = "pending"
m.save_state(st_)
rc, out, err = run("save", "--budget", "0")
check("r4-2: a save with the history restore not finished says so and returns 1", rc == 1 and "not finished" in err + out and "Backup saved" not in out)
w(".claude/" + P9, "new chat\n")
rc, out, err = run("save")
check("r4-2: ... with time left the same run finishes the restore and saves the new chat", rc == 0 and (m.DEST / "mirror/.claude" / P9).exists() and m.state().get("history") == "done")

# 3. a continued chat is not replaced by the older version
root, s = share_env(False)
w("Maude/.claude/" + CH + "cont.jsonl", "line1\n")
w("Maude/.claude/" + CH + "clash.jsonl", "share version\n")
mig()
w(".claude/" + CH + "cont.jsonl", "line1\nline2\n")
w(".claude/" + CH + "clash.jsonl", "local version\n")
w(".claude/" + CH + "only.jsonl", "only local\n")
run("save", "--quiet")
rc, out, err = mig("--undo")
check("r4-3: undo lists chats that are longer locally and chats that exist only there", "cont.jsonl" in out and "only.jsonl" in out and "clash.jsonl" not in out)
rc, out, err = mig()
c = m.HOME / ".claude"
check("r4-3: migrate again: the longer (continued) chat wins over the older share version", (c / (CH + "cont.jsonl")).read_text() == "line1\nline2\n")
check("r4-3: a differing version is kept, both paths are printed", (c / (CH + "clash.jsonl")).read_text() == "share version\n" and "both kept" in out and "clash.jsonl" in out
      and any(p_.read_text() == "local version\n" for p_ in m.DEST.glob("archive/kept-*/mirror/.claude/" + CH + "clash.jsonl")))
(c / (CH + "cont.jsonl")).write_text("line1\n")
os.utime(c / (CH + "cont.jsonl"), ns=(1_800_000_000 * 10**9,) * 2)
run("restore", "--part", "mirror")
check("r4-3: a restore also lets the longer saved chat win", (c / (CH + "cont.jsonl")).read_text() == "line1\nline2\n")

# 4. times come back with a restore (mirror and archive)
root, s = share_env(False)
w("Maude/.claude/commands/c.md", "c")
T1, T2 = 1_700_111_000_123_456_789, 1_700_222_000_987_654_321
os.utime(s / "commands/c.md", ns=(T1, T1))
os.utime(s / "settings.json", ns=(T2, T2))
os.utime(s / (CH.rstrip("/") and "projects/-home-u-Maude-Projects-p0/s0.jsonl"), ns=(T1, T1))
mig()
run("save", "--quiet")
new_home_same_dest(root, "fresh-times")
(m.HOME / "Maude").mkdir()
run("restore", "--part", "all", "--new-home")
c = m.HOME / ".claude"
check("r4-4: the saved times of mirror files and archive files come back", (c / "commands/c.md").stat().st_mtime_ns == T1 and (c / "projects/-home-u-Maude-Projects-p0/s0.jsonl").stat().st_mtime_ns == T1
      and (c / "settings.json").stat().st_mtime_ns == T2)

# 5. forget-old compares the stored sha256, not only size and time
root, s = share_env(False)
mig()
f_ = s / "history.jsonl"
st0 = f_.stat()
f_.write_bytes(b"X" * st0.st_size)
os.utime(f_, ns=(st0.st_atime_ns, st0.st_mtime_ns))
tick(days=15)
m.ask = lambda q: "yes"
rc, out, err = run("forget-old")
check("r4-5: a share file changed with the same size and time is found by its hash", rc == 1 and "history.jsonl" in out and s.is_dir())

# 6. what the user deleted does not come back while a kept folder exists
root, s = share_env(False)
mig()
w(".claude/" + CH + "g.jsonl", "to be deleted\n")
run("save", "--quiet")
mig("--undo")
mig()
(m.HOME / ".claude" / (CH + "g.jsonl")).unlink()
tick(minutes=5)
run("save", "--quiet")
mig("--undo")
mig()
check("r4-6: a chat the user deleted does not come back at the next migrate", not (m.HOME / ".claude" / (CH + "g.jsonl")).exists())

# 7. a damaged share manifest does not stop save and status; forget-old refuses
root, s = share_env(False)
mig()
(m.DEST / "claude-share.json").write_text(json.dumps({"history.jsonl": "x", "a": [1, 2], "b": [1, 2, 3]}))
tick(days=1)
rc1, o1, e1 = run("save")
rc2, o2, e2 = run("status")
tick(days=15)
rc3, o3, e3 = run("forget-old")
check("r4-7: save and status work with a damaged manifest, forget-old refuses", rc1 == 0 and rc2 == 0 and rc3 == 1 and "no usable record" in o3 and s.is_dir())

# 8. nothing silent from a local ~/.claude
root, s = share_env(False)
mig()
c = m.HOME / ".claude"
w(".claude/statusline.sh", "#!/bin/sh\necho mine\n", 0o755)
w(".claude/paste-cache/p.txt", "pasted")
w(".claude/data-journal", "not sqlite")
w(".claude/weird-wal", "not sqlite")
db = sqlite3.connect(c / "app.sqlite")
db.execute("create table t(x)")
db.commit()
db.close()
w(".claude/app.sqlite-wal", "side")
os.symlink("/etc/hostname", c / "abs-out")
os.symlink("../../Maude/Projects/x", c / "rel-out")
run("save", "--quiet")
mf = m.jload(m.DEST / "mirror.json", {})["files"]
check("r4-8: statusline.sh, paste-cache and -journal/-wal files that are no SQLite side files are saved; a real side file is not",
      all(".claude/" + n in mf for n in ("statusline.sh", "paste-cache/p.txt", "data-journal", "weird-wal", "app.sqlite")) and ".claude/app.sqlite-wal" not in mf)
mem = m.archives()[0][1]["members"]
check("r4-8: links that point outside are saved as links", mem.get(".claude/abs-out", {}).get("link") == "/etc/hostname" and ".claude/rel-out" in mem)
new_home_same_dest(root, "fresh-links")
(m.HOME / "Maude").mkdir()
rc, out, err = run("restore", "--part", "all", "--new-home")
check("r4-8: ... and come back as links", rc == 0 and os.readlink(m.HOME / ".claude/abs-out") == "/etc/hostname" and os.path.islink(m.HOME / ".claude/rel-out"))
# a file the backup never saw is not "deleted by you"
root, s = share_env(False)
mig()
tick(days=15)
rel_ = "skills/x/plain.txt"
mj_ = m.jload(m.DEST / "mirror.json", {})
mj_["files"].pop(".claude/" + rel_)
m.jsave(m.DEST / "mirror.json", mj_)
(m.DEST / "mirror/.claude" / rel_).unlink()
(m.HOME / ".claude" / rel_).unlink()
m.ask = lambda q: "yes"
rc, out, err = run("forget-old")
check("r4-8: a share file that was never saved and is missing locally makes forget-old refuse", rc == 1 and "never saved it" in out and s.is_dir())

# 9. restore with a link and a record: nothing is written through the link
root, s = share_env(False)
mig()
run("save", "--quiet")
new_home_same_dest(root, "fresh-nolink")
(m.HOME / "Maude").mkdir()
shutil.copytree(s, m.HOME / "Maude/.claude", symlinks=True)
bootstrap_dir()
sh2 = m.HOME / "Maude/.claude"
(sh2 / ".credentials.json").unlink()
before9 = {k: v for k, v in files_of(sh2).items()}
rc, out, err = run("restore", "--part", "all")
c = m.HOME / ".claude"
check("r4-9: the folder is local first, then the logins are restored into it; the share did not get them",
      rc == 0 and c.is_dir() and not c.is_symlink() and (c / ".credentials.json").exists() and files_of(sh2) == before9 and not (sh2 / ".credentials.json").exists())


# a *.db file that is not SQLite is saved as it is; a locked real database is not copied plain
root = env()
seed()
w(".codex/state_5.sqlite", "not a database")
w(".local/share/kiro-cli/data.sqlite3", "x")
rc, out, err = run("save")
new_home_same_dest(root, "home2")
run("restore")
check("non-SQLite .db files are saved and restored", (m.HOME / ".codex/state_5.sqlite").read_text() == "not a database"
      and (m.HOME / ".local/share/kiro-cli/data.sqlite3").read_text() == "x")
# a locked real database (it has the SQLite header) must not fall into the plain copy
db_ = m.HOME / ".codex/memories_1.sqlite"
db_.parent.mkdir(parents=True, exist_ok=True)
c = sqlite3.connect(db_)
c.execute("create table t(a)")
c.commit()
c.close()
real_connect = m.sqlite3.connect
def locked(*a, **k):
    raise sqlite3.OperationalError("database is locked")
m.sqlite3.connect = locked
try:
    with m.snapshot(db_):
        pass
    ok = False
except OSError:
    ok = True
finally:
    m.sqlite3.connect = real_connect
check("a locked database does not fall into the plain copy", ok)

# backup_missing picks the same case twin as the save: the saved one
root = env()
seed()
w(".claude/projects/p/a.jsonl", "first")
(m.HOME / ".claude" / m.LOCAL_MARK).touch()
run("save")
w(".claude/projects/p/A.jsonl", "second")
tick(minutes=10)
run("save")
done_ = {r: (None, m.file_sha(m.HOME / ".claude" / r)) for r in ("projects/p/a.jsonl", "projects/p/A.jsonl", "settings.json", ".credentials.json", m.LOCAL_MARK)}
twins_ = []
miss_ = m.backup_missing(done_, twins_)
check("the unsaved case twin is named as a twin, not as missing", twins_ == [".claude/projects/p/A.jsonl"] and not any("jsonl" in x for x in miss_))

# a name that differs only by case from a saved file must not overwrite its copy
root = env()
seed()
w(".codex/sessions/a.jsonl", "first")
run("save")
tick(minutes=10)
w(".codex/sessions/A.jsonl", "second")
run("save")
files_ = m.jload(m.DEST / "mirror.json", {})["files"]
check("the saved name keeps its copy, the newcomer is reported and not saved",
      ".codex/sessions/A.jsonl" not in files_ and not (m.DEST / "mirror/.codex/sessions/A.jsonl").exists()
      and any("differs only by case" in p and "A.jsonl" in p for p in m.state()["problems"]))
new_home_same_dest(root, "home2")
run("restore")
check("restore gives the saved file back with its own content", (m.HOME / ".codex/sessions/a.jsonl").read_text() == "first")


for r in ROOTS:
    shutil.rmtree(r, ignore_errors=True)
sys.exit(1 if FAILS else 0)
