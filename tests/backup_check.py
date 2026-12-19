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
w(".local/share/kiro-cli/data.sqlite3", "this is not a database")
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

for r in ROOTS:
    shutil.rmtree(r, ignore_errors=True)
sys.exit(1 if FAILS else 0)
