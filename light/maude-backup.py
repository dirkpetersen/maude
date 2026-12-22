#!/usr/bin/env python3
"""maude-backup: save and restore the dotfolders of the Maude sandbox to a Windows folder.

  save [--budget S] [--quiet] [--force] [--skip] [--hint]   archive (logins, settings) + mirror (history)
  restore [--part archive|mirror] [--force] [--list]       put the saved files back into a new home
  status [--verbose]                                       what is saved, how old, any warning
  migrate [--check | --undo]                               ~/.claude from the link to the share to a local folder (copies only)
  forget-old                                               delete the old copy on the share (14 days after the migration)
  timer | finish-swap                                      install the 10 minute user timer | finish a half swap of ~/.claude

Standard library only. The destination is the drvfs mount /mnt/maude-backup (see enable-backup.sh).
Nothing is written unless that folder is a mount point AND holds the marker file .maude-backup-root.
Every run is best effort: it never raises, never prints file contents, and prints file names only in
`status --verbose`. Design: design/plan.md section 3.
"""
import argparse
import contextlib
import errno
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

HOME = Path.home()
DEST = Path("/mnt/maude-backup")
STATE = HOME / ".local/state/maude"
MARKER = ".maude-backup-root"
BASHRC_MEMBER = ".maude-bashrc-block"
KEYCHAIN_BEGIN = "# >>> Maude keychain BEGIN"
KEYCHAIN_END = "# >>> Maude keychain END"
MAX_A_FILE = 20 << 20
KEEP_GONE_DAYS = 7
HINT = ("curl.exe --ssl-no-revoke -fSLo $env:TEMP\\enable-backup.ps1 "
        "https://raw.githubusercontent.com/dirkpetersen/maude/main/light/enable-backup.ps1; "
        "powershell -ExecutionPolicy Bypass -File $env:TEMP\\enable-backup.ps1")

# One table. A = archive (logins and settings, small). M = mirror (history, changed files only).
# A new agent is one new row. Candidates marked "unverified" may not exist; a missing path is skipped.
A = [".claude.json", ".claude/.maude-local", ".claude/.credentials.json", ".claude/settings.json", ".claude/CLAUDE.md", ".claude/yolo-mode",
     ".claude/claude-wrapper.env", ".claude/mcp-needs-auth-cache.json",
     ".codex/auth.json", ".codex/config.toml", ".codex/installation_id", ".codex/rules",
     ".kiro/settings", ".kiro/identities", ".kiro/enterprise-management", ".local/share/kiro-cli/data.sqlite3",
     ".config/gh", ".config/opencode", ".local/share/opencode/auth.json",
     ".grok", ".copilot", ".config/crush",                                                  # unverified
     ".antigravity", ".config/Antigravity", ".gemini/antigravity",                          # unverified
     ".maude/settings.json", ".maude/keys", ".maude/anthropic-key", ".maude/opencode-key", ".maude/project-tags.json",
     ".maude/agent-models.json", ".maude/maude-model", ".maude/maude-tool", ".maude/crush",
     ".azure/clauderc", ".azure/clauderc.inactive", ".azure/config", ".azure/azureProfile.json", ".azure/msal_token_cache.json",
     ".aws", ".gitconfig", ".ssh", ".gnupg", ".maude-tui-disabled", ".maude-perplexity",
     ".maude/tui-disabled", ".maude/perplexity-mcp"]
M = [".claude",                                                                # ALL of it (a local ~/.claude), except CLAUDE_SKIP
     ".codex/sessions", ".codex/history.jsonl", ".codex/session_index.jsonl", ".codex/memories_1.sqlite",
     ".codex/state_5.sqlite", ".codex/thread_history_1.sqlite", ".kiro/sessions", ".kiro/session-index",
     ".local/share/opencode", ".local/share/crush", ".grok/sessions", ".copilot/session-state", ".maude/perplexity"]
UNDER = {".aws": {"cli"}, ".grok": {"sessions"}, ".copilot": {"session-state"}, ".local/share/opencode": {"auth.json"}}
SKIP_NAMES = {"node_modules", ".venv", "tmp", "logs", "__pycache__", "agent", "controlmasters", "random_seed"}
SKIP_END = (".lock", ".log", ".sock", "-wal", "-shm", "-journal")
SKIP_START = ("S.", ".#lk")
# Inside ~/.claude only these real caches are left out (top level names), and the database side files. Nothing else:
# commands, agents, rules, hooks, todos, *.log, a folder named tmp or logs ... are in the backup by default.
CLAUDE_SKIP = {"cache", "downloads", "debug", "shell-snapshots", "session-env", "statsig", "telemetry", "MAUDE.md"}
PRIVATE = (".ssh", ".gnupg", ".aws", ".azure", ".maude/keys")


def configure(home, dest, state=None):
    """Tests: point the tool at a fake home and a fake destination."""
    global HOME, DEST, STATE, _kept
    _kept = None
    HOME, DEST = Path(home), Path(dest)
    STATE = Path(state) if state else HOME / ".local/state/maude"


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def is_mount(p):
    return os.path.ismount(p)


def enabled():
    try:
        return is_mount(DEST) and (DEST / MARKER).is_file()
    except OSError:
        return False


ALT = None                                   # migration only: while set, ~/.claude is read from this folder


def P(r):
    """HOME/r, but ~/.claude is read from ALT during the verified save of a migration."""
    return ALT / r[8:] if ALT and (r == ".claude" or r.startswith(".claude/")) else HOME / r


def claude_link():
    return ALT is None and (HOME / ".claude").is_symlink()


def claude_live():
    """The history of ~/.claude is in the mirror only while ~/.claude is a real folder (or a migration saves from the new one).
    In every other state (link, missing, other) the saved copy is left alone: never marked gone, never deleted."""
    c = HOME / ".claude"
    return ALT is not None or (c.is_dir() and not c.is_symlink())


def in_a(r):
    return any(r == x or r.startswith(x + "/") for x in A)


def listed(r):
    return any(r == x or r.startswith(x + "/") for x in A + M)


TMP_RE = re.compile(r".*\.mbk-tmp-\d+")      # the exact name of this tool's own temp files


def keep(n):
    return n not in SKIP_NAMES and not n.endswith(SKIP_END) and not n.startswith(SKIP_START) and not TMP_RE.fullmatch(n)


def tmp_of(p):
    """Temp name for an atomic write. Below the backup folder all temp files live in DEST/.tmp (one folder to clean)."""
    d = DEST / ".tmp" if DEST in Path(p).parents else Path(p).parent
    d.mkdir(parents=True, exist_ok=True)
    return d / (os.fsdecode(os.fsencode(Path(p).name)[:150]) + ".mbk-tmp-%d" % os.getpid())     # a long name must still fit with the suffix


def clean():
    """After the lock: remove what a killed run left. Only this tool's own names: spool and snapshot folders in STATE, DEST/.tmp."""
    for d in STATE.glob("maude-*-*"):
        if re.fullmatch(r"maude-(spool|snap)-\w{8}", d.name) and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    for f in (DEST / ".tmp").glob("*") if (DEST / ".tmp").is_dir() else []:     # another sandbox may be writing: only old ones
        try:
            if time.time() - f.stat().st_mtime > 3600:
                f.unlink()
        except OSError:
            pass                              # gone or locked: the next save tries again
    if archives():                           # a tar without a manifest, older than 1 hour, is a killed save
        for t in (DEST / "archive").glob("settings-*.tar.gz"):
            if not t.with_name(t.name[:-7] + ".json").exists() and time.time() - t.stat().st_mtime > 3600:
                t.unlink(missing_ok=True)


def inside_home(p):
    h = os.path.realpath(HOME)
    return (os.path.realpath(p) + os.sep).startswith(h + os.sep)


def link_ok(r, target):
    """A link is kept only when its target is relative and stays inside the list."""
    if r.startswith(".claude/"):
        return "\0" not in target                # a link in ~/.claude is saved as a link, whatever it points at
    if os.path.isabs(target) or "\0" in target:
        return False
    t = os.path.normpath(os.path.join(os.path.dirname(r), target))
    return not t.startswith("..") and listed(t)


def side_file(d, n):
    """-wal, -shm and -journal are skipped only next to a SQLite file (that file is saved); any other file of that name is data."""
    for e in ("-wal", "-shm", "-journal"):
        if n.endswith(e) and is_db(n[:-len(e)]) and os.path.isfile(os.path.join(d, n[:-len(e)])):
            return True
    return False


def walk(root):
    """Yield (relative path, lstat) of the entries below one list root. Links are yielded, never followed."""
    p = P(root)
    try:
        st = p.lstat()
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        if inside_home(p.parent):
            yield root, st
        return
    if not inside_home(p):
        return
    yield root, st
    skip = UNDER.get(root, ())
    for d, dirs, files in os.walk(p):
        if root == ".claude":
            top = Path(d) == p
            ok = lambda n: not (side_file(d, n) or TMP_RE.fullmatch(n) or (top and (n in CLAUDE_SKIP or n.startswith(".last-"))))
        else:
            ok = lambda n: keep(n) and (Path(d) / n).relative_to(p).as_posix() not in skip
        dirs[:] = sorted(n for n in dirs if ok(n))
        for f in files:                       # a restore that was killed leaves its own temp file here
            if TMP_RE.fullmatch(f):
                (Path(d) / f).unlink(missing_ok=True)
        for n in sorted(dirs + [f for f in files if ok(f)]):
            fp = Path(d) / n
            try:
                s = fp.lstat()
            except OSError:
                continue
            if stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode) or stat.S_ISLNK(s.st_mode):
                yield root + "/" + fp.relative_to(p).as_posix(), s


def is_db(name):
    return name.endswith((".sqlite", ".sqlite3", ".db"))


@contextlib.contextmanager
def snapshot(p):
    """The file itself, or for an SQLite file a consistent copy made with the SQLite backup function."""
    head = b""
    if is_db(p.name):
        with open(p, "rb") as f:
            head = f.read(16)
    if head != b"SQLite format 3\0":       # not a database by content (a locked or damaged one has the header): plain copy
        yield p
        return
    d = Path(tempfile.mkdtemp(prefix="maude-snap-", dir=STATE))
    try:
        s = t = None
        try:
            s = sqlite3.connect("file:%s?mode=ro" % quote(str(p)), uri=True, timeout=5)
            t = sqlite3.connect(str(d / "db"))
            s.backup(t)
        except sqlite3.Error as e:
            raise OSError("sqlite: %s" % e)
        finally:
            for c in (s, t):
                if c:
                    c.close()
        yield d / "db"
    finally:
        shutil.rmtree(d, ignore_errors=True)


_kept = None


def kept_dir():
    """One folder per run for everything that must never be rotated: archive/kept-<UTC>/ (mirror files below mirror/)."""
    global _kept
    if _kept is None:
        _kept = DEST / "archive" / ("kept-" + now().strftime("%Y%m%dT%H%M%SZ"))
        _kept.mkdir(parents=True, exist_ok=True)
    return _kept


def keep_aside(src, rel=None):
    """Copy a file into the kept folder (mirror files keep their relative path under mirror/)."""
    sub = "mirror/" + rel if rel else Path(src).name
    size = Path(src).stat().st_size
    if any(k.stat().st_size == size and file_sha(k) == file_sha(src) for k in (DEST / "archive").glob("kept-*/" + sub)):
        return                                # the same content is already kept
    dst = kept_dir() / sub
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def shrink_aside(old, rel, new_size, db):
    """The saved copy is about to be replaced by a smaller one: keep it in aside/<day>/ (one per file per day,
    removed after 30 days). A database is only kept when it lost more than half (its WAL makes it vary a little)."""
    if not old.is_file() or (new_size * 2 >= old.stat().st_size if db else new_size >= old.stat().st_size):
        return
    dst = DEST / "aside" / now().strftime("%Y%m%d") / rel
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old, dst)


def expire_aside():
    cut = (now() - datetime.timedelta(days=30)).strftime("%Y%m%d")
    for d in (DEST / "aside").glob("[0-9]" * 8):
        if d.name < cut:
            shutil.rmtree(d, ignore_errors=True)


def file_sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def jload(p, default):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


def jsave(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_of(p)
    try:
        tmp.write_text(json.dumps(obj))
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)


def state():
    s = jload(STATE / "backup-state.json", {})
    if not isinstance(s, dict):
        return {}
    e = s.get("history_errors", [])
    if not (isinstance(e, list) and all(isinstance(r, str) for r in e)):
        del s["history_errors"]
        s["history"] = "pending"              # the list is damaged: go through the history again, nothing is deleted until then
    if not isinstance(s.get("history_pos", ""), str):
        del s["history_pos"]
    return s


def save_state(s):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    jsave(STATE / "backup-state.json", s)


def archives():
    """Manifests of the archives, newest first. Order = a counter that only grows (a clock that goes back changes nothing)."""
    d = DEST / "archive"
    out = []
    for m in d.glob("settings-*.json") if d.is_dir() else []:
        j = jload(m, None)
        if isinstance(j, dict) and isinstance(j.get("members"), dict) and (d / str(j.get("tar", ""))).name == j.get("tar"):
            out.append((m, j))
    return sorted(out, key=lambda x: (x[1].get("seq", 0), x[1].get("created", "")), reverse=True)


def made(j):
    try:
        return datetime.datetime.fromisoformat(j["created"]).timestamp()
    except (KeyError, ValueError):
        return 0


def retain():
    """Keep the newest 3, the newest per hour for 24 hours, per day for 7 days, per week for 4 weeks. Delete the rest."""
    a, t = archives(), now().timestamp()
    keep = set(range(3))
    for span, n in ((3600, 24), (86400, 7), (604800, 4)):
        seen = set()
        for i, (m, j) in enumerate(a):
            if t - span * n <= made(j) and made(j) // span not in seen:
                seen.add(made(j) // span)
                keep.add(i)
    for i, (m, j) in enumerate(a):
        if i not in keep:
            (DEST / "archive" / j["tar"]).unlink(missing_ok=True)
            m.unlink(missing_ok=True)
    return len(keep & set(range(len(a))))


def spool(src, sp, n, cap=MAX_A_FILE):
    """Copy a file into the spool folder (0600) as a stream, hashing as it goes. Returns (path, sha256, size). Over cap: OSError."""
    dst, h, size = sp / str(n), hashlib.sha256(), 0
    with open(src, "rb") as f, os.fdopen(os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as o:
        for c in iter(lambda: f.read(1 << 20), b""):
            size += len(c)
            if cap and size > cap:
                raise OSError("over 20 MB")
            h.update(c)
            o.write(c)
    return dst, h.hexdigest(), size


def collect(prev, sp):
    """The members of the new archive: {name: info}, spooled file contents {name: path}, problems, link flag."""
    members, data, problems = {}, {}, []
    link = claude_link()
    prev_tar = None
    for root in A + ([".claude"] if claude_live() else []):
        for r, st in walk(root):
            m = st.st_mode
            if root == ".claude" and not stat.S_ISLNK(m):
                continue                      # the files of a local ~/.claude are in the mirror; only its links go here
            if stat.S_ISDIR(m):
                members[r] = {"t": "d", "mode": stat.S_IMODE(m)}
            elif stat.S_ISLNK(m):
                try:
                    tg = os.readlink(P(r))
                except OSError:
                    continue
                if link_ok(r, tg):
                    members[r] = {"t": "l", "mode": 0o777, "link": tg}
                else:
                    problems.append("link skipped: " + r)
            else:
                try:
                    with snapshot(P(r)) as src:
                        data[r], sha, size = spool(src, sp, len(data), 0 if is_db(r) else MAX_A_FILE)   # a login database has no cap
                    if r == ".claude.json":
                        json.loads(data[r].read_bytes())
                except (OSError, ValueError):
                    data.pop(r, None)
                    old = prev.get(r)
                    if old and old["t"] == "f":      # in the last archive: carry it over, never drop it silently
                        prev_tar = prev_tar or tarfile.open(prev["__tar__"])
                        try:
                            data[r] = sp / str(len(data))
                            with os.fdopen(os.open(data[r], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as o:
                                shutil.copyfileobj(prev_tar.extractfile(r), o)
                            members[r] = dict(old)
                            problems.append("unreadable, kept from the last archive: " + r)
                        except (OSError, KeyError, tarfile.TarError):
                            data.pop(r, None)
                            problems.append("unreadable and lost: " + r)
                    else:
                        problems.append("unreadable or over 20 MB, skipped: " + r)
                    continue
                members[r] = {"t": "f", "mode": stat.S_IMODE(m), "size": size, "sha": sha, "mt": st.st_mtime_ns}
    try:
        txt = (HOME / ".bashrc").read_text(errors="replace")
        i, j = txt.find(KEYCHAIN_BEGIN), txt.find(KEYCHAIN_END)
        if 0 <= i < j:
            b = (txt[i:j + len(KEYCHAIN_END)] + "\n").encode()
            data[BASHRC_MEMBER] = sp / "bashrc"
            data[BASHRC_MEMBER].write_bytes(b)
            members[BASHRC_MEMBER] = {"t": "f", "mode": 0o644, "size": len(b), "sha": sha_bytes(b)}
    except OSError:
        pass
    if prev_tar:
        prev_tar.close()
    return members, data, problems, link


def write_archive(members, data, seq):
    d = DEST / "archive"
    d.mkdir(parents=True, exist_ok=True)
    ts = now().strftime("%Y%m%dT%H%M%SZ")
    base, n = "settings-" + ts, 0
    while (d / (base + ".json")).exists() or (d / (base + ".tar.gz")).exists():
        n += 1
        base = "settings-%s-%d" % (ts, n)
    tar_p, man_p = d / (base + ".tar.gz"), d / (base + ".json")
    tmp, mtmp = tmp_of(tar_p), tmp_of(man_p)
    try:
        with tarfile.open(tmp, "w:gz") as t:
            for name, i in members.items():
                ti = tarfile.TarInfo(name)
                ti.mode, ti.mtime = i["mode"], int(time.time())
                if i["t"] == "d":
                    ti.type = tarfile.DIRTYPE
                    t.addfile(ti)
                elif i["t"] == "l":
                    ti.type, ti.linkname = tarfile.SYMTYPE, i["link"]
                    t.addfile(ti)
                else:
                    ti.size = i["size"]
                    with open(data[name], "rb") as f:
                        t.addfile(ti, f)
        whole = file_sha(tmp)
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        man = {"v": 1, "seq": seq, "created": now().isoformat(), "tar": tar_p.name, "tar_sha256": whole, "members": members}
        bad = verify(tmp, man)               # read it again before it becomes a copy
        if bad:
            raise OSError("check failed: " + bad)
        os.replace(tmp, tar_p)
        mtmp.write_text(json.dumps(man))
        os.replace(mtmp, man_p)               # the manifest is the commit point
    except BaseException:
        tar_p.unlink(missing_ok=True) if not man_p.exists() else None
        raise
    finally:
        tmp.unlink(missing_ok=True)
        mtmp.unlink(missing_ok=True)
    return man_p


def verify(tar_path, man):
    """Empty string = the archive matches its manifest. Else the reason."""
    try:
        if file_sha(tar_path) != man.get("tar_sha256"):
            return "archive checksum"
        with tarfile.open(tar_path) as t:
            seen = set()
            for ti in t:
                i = man["members"].get(ti.name)
                if not i or ti.name in seen:
                    return "member not in manifest"
                seen.add(ti.name)
                if ti.isreg() and sha_bytes(t.extractfile(ti).read()) != i.get("sha"):
                    return "member checksum"
            if seen != set(man["members"]):
                return "member missing"
    except (OSError, tarfile.TarError, KeyError, EOFError) as e:
        return "unreadable archive (%s)" % type(e).__name__
    return ""


def counts(members):
    f = [i for i in members.values() if i["t"] == "f"]
    return len(f), sum(i["size"] for i in f)


def sig(p, st):
    s, mt = st.st_size, st.st_mtime_ns
    if is_db(p.name):
        try:
            w = Path(str(p) + "-wal").stat()
            s, mt = s + w.st_size, max(mt, w.st_mtime_ns)
        except OSError:
            pass
    return [s, mt]


def mirror_sources():
    out = {}
    for root in M:
        if root == ".claude" and not claude_live():
            continue                          # a link: that history is already on the host
        for r, st in walk(root):
            if stat.S_ISREG(st.st_mode) and not (root == ".claude" and in_a(r)):      # logins are in the archive, not in the mirror
                out[r] = st
    return out


def put_file(dest, chunks_src, mode, want_sha=None):
    """Write via a temp file in the same folder, then replace. Returns (sha256, size)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_of(dest)
    h, n = hashlib.sha256(), 0
    try:
        with open(chunks_src, "rb") as s, os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as o:
            for c in iter(lambda: s.read(1 << 20), b""):
                h.update(c)
                n += len(c)
                o.write(c)
            o.flush()
            os.fsync(o.fileno())
        if want_sha and h.hexdigest() != want_sha:
            raise OSError("checksum mismatch")
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass                              # drvfs ignores modes; the manifest holds them
        os.replace(tmp, dest)
        if dest.stat().st_size != n:
            raise OSError("size differs after copy")
    finally:
        tmp.unlink(missing_ok=True)
    return h.hexdigest(), n


def mirror_sync(deadline, force, st, problems):
    mp = DEST / "mirror.json"
    man = jload(mp, {"v": 1, "files": {}})
    files = man.setdefault("files", {})
    src = mirror_sources()
    prot = set() if force else set(st.get("history_errors", []))      # not restored yet: never marked gone, never deleted
    dirty = False
    day = now().strftime("%Y%m%d")
    if st.get("adopt_day") != day:            # shortcut: one walk of the mirror per day finds files a killed save left without an entry
        st["adopt_day"] = day
        for r in mirror_files():
            f = DEST / "mirror" / r
            try:
                if r not in files and mirror_ok(r) and f.is_file():
                    files[r] = {"sig": None, "size": f.stat().st_size, "sha": file_sha(f), "mode": 0o600, "gone": None}
                    dirty = True
            except OSError:
                problems.append("history file in the backup not readable: " + r)
    live = [r for r, v in files.items() if not v.get("gone")]
    lost = [r for r in live if r not in src and r not in prot and not (r.startswith(".claude/") and not claude_live())]   # saved while ~/.claude was local: stays after an undo or a link
    if len(live) >= 20 and len(lost) * 2 > len(live) and not force:
        st["warning"] = "mirror: %d of %d saved history files are gone from the sandbox; nothing changed (save --force accepts)" % (len(lost), len(live))
        return None
    t, partial, nowt, flushed = 0, False, now().timestamp(), time.monotonic()
    # Names already saved come first: a later name that differs only by case must not overwrite their copy.
    fold = {r.casefold(): r for r in live if r in src or r in prot}
    for r in sorted(src):
        if fold.setdefault(r.casefold(), r) != r:     # the Windows folder cannot hold two names that differ only by case
            problems.append("name differs only by case from another file, not saved: " + r)
            continue
        if r in prot:                         # the saved copy is not restored yet: a new file must not replace it
            continue
        e, s = files.get(r), sig(P(r), src[r])
        if e and not e.get("gone") and e.get("sig") == s:
            continue
        if time.monotonic() > deadline:
            partial = True
            break
        try:
            old = DEST / "mirror" / r
            if e and not e.get("gone"):
                shrink_aside(old, r, src[r].st_size, is_db(old.name))   # history only grows: keep the old copy of a smaller file
            with snapshot(P(r)) as p:
                h, n = put_file(old, p, stat.S_IMODE(src[r].st_mode))
        except OSError:
            problems.append("history file not copied: " + r)
            continue
        files[r] = {"sig": s, "size": n, "sha": h, "mode": stat.S_IMODE(src[r].st_mode), "gone": None, "mt": src[r].st_mtime_ns}
        t, dirty = t + 1, True
        if t % 50 == 0 or time.monotonic() - flushed > 5:     # a kill must not leave newer files than the manifest knows
            jsave(mp, man)
            flushed = time.monotonic()
    for r in lost:
        if not files[r].get("gone"):
            files[r]["gone"], dirty = nowt, True
    expire_aside()
    if not st.get("warning"):                 # delete a copy only 7 days after it vanished, and never while a warning is open
        for r in [r for r, v in files.items() if v.get("gone") and r not in prot and nowt - v["gone"] > KEEP_GONE_DAYS * 86400
                  and not (r.startswith(".claude/") and not claude_live())]:
            if not any(k != r and k.casefold() == r.casefold() and not v.get("gone") for k, v in files.items()):
                (DEST / "mirror" / r).unlink(missing_ok=True)   # else (renamed only by case) it is the other name's copy
            del files[r]
            dirty = True
    if dirty:
        jsave(mp, man)
    return t, partial


def lock(wait=0):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    f = open(STATE / "backup.lock", "w")
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if time.monotonic() >= end:
                return None
            time.sleep(1)


def hint(st, always=False):
    day = now().strftime("%Y-%m-%d")
    if always or st.get("hint_day") != day:
        print("Backup of the sandbox settings is not enabled. In Windows PowerShell run:\n  " + HINT)
        st["hint_day"] = day
        save_state(st)


def skip_old():
    """save --skip: the user declined the old backup. Move every old generation aside, never rotate it."""
    k = kept_dir()
    for p in list((DEST / "archive").glob("settings-*")) + [DEST / "mirror", DEST / "mirror.json"]:
        if p.exists():
            os.replace(p, k / p.name)


def cmd_save(a, held=None):
    st = state()
    if not enabled():
        if a.hint:
            hint(st)
        return 0
    lk = held or lock()
    if lk is None:
        return 0
    if "restore" not in st:
        if archives() or (DEST / "mirror.json").exists():
            if not a.skip:
                print("The backup folder holds an older save. Run 'maude backup restore', or 'maude backup save --skip' to keep it aside.", file=sys.stderr)
                return 1
            skip_old()
            st["restore"] = "declined"
        else:
            st["restore"] = "fresh"
        save_state(st)                    # a kill during this first save must not leave an archive without this decision
    arch = archives()
    prev = dict(arch[0][1]["members"], __tar__=str(DEST / "archive" / arch[0][1]["tar"])) if arch else {}
    clean()
    if a.force:
        st.pop("history_errors", None)
    if st.get("history") == "pending":    # an interrupted history restore: continue it first; no gone marks or deletions until it is done
        if restore_mirror(False, st, time.monotonic() + a.budget):
            st["history"] = "done"
        save_state(st)
    elif st.get("history_errors"):        # files the restore could not read: try again quietly
        restore_mirror(False, st, time.monotonic() + a.budget, only=set(st["history_errors"]))
        save_state(st)
    sp = Path(tempfile.mkdtemp(prefix="maude-spool-", dir=STATE))
    try:
        members, data, problems, link = collect(prev, sp)
        return save_rest(a, st, arch, members, data, problems, link)
    finally:
        shutil.rmtree(sp, ignore_errors=True)


def save_rest(a, st, arch, members, data, problems, link):
    pm = arch[0][1]["members"] if arch else {}
    pf, pb = counts(pm)
    nf, nb = counts(members)
    st.pop("warning", None)
    result = []
    if pf >= 4 and (nf * 2 < pf or nb * 2 < pb) and not a.force:
        st["warning"] = "archive: %d of %d saved files (names in 'status --verbose') are gone from the sandbox; nothing changed (save --force accepts)" % (pf - nf, pf)
    elif members != {k: v for k, v in pm.items()}:
        write_archive(members, data, max([x[1].get("seq", 0) for x in arch] or [0]) + 1)
        retain()
        result.append("archive %d files" % nf)
    r = None if st.get("history") == "pending" else mirror_sync(time.monotonic() + a.budget, a.force, st, problems)   # own time
    if r:
        result.append("history +%d files%s" % (r[0], " (partial, the rest next time)" if r[1] else ""))
    if st.get("history") == "pending":
        st["warning"] = "the history restore is not finished, so new chats are not saved yet. Run 'maude backup save' again."
    st.update(last=int(time.time()), problems=problems, link=link)
    if st.get("share_day") != now().strftime("%Y%m%d") and claude_state() == "local":     # once a day, stat only
        st["share_day"] = now().strftime("%Y%m%d")
        ch = share_changes()
        st["share_changed"] = len(ch or [])
        if ch:
            print("Backup: %d file(s) in the old copy ~/Maude/.claude changed after the migration (maude backup status)." % len(ch), file=sys.stderr)
    save_state(st)
    sync_record()
    if st.get("warning"):
        print("Backup warning: " + st["warning"], file=sys.stderr)
        return 1
    if problems:
        print("Backup: %d file(s) had a problem; see 'maude backup status'." % len(problems), file=sys.stderr)
    if not a.quiet:
        print("Backup saved: " + (", ".join(result) or "nothing changed"))
    return 0


# ---- restore ----

def check_member(ti):
    """Raise ValueError when an archive member is not allowed."""
    n = ti.name
    if (not n or n.startswith("/") or "\\" in n or "\0" in n or os.path.normpath(n) != n
            or ".." in n.split("/") or not (listed(n) or n == BASHRC_MEMBER)):
        raise ValueError("path not allowed")
    if ti.issym():
        if not link_ok(n, ti.linkname):
            raise ValueError("link not allowed")
    elif not (ti.isreg() or ti.isdir()):
        raise ValueError("member type not allowed")


def final_mode(r, is_dir, mode):
    if any(r == p or r.startswith(p + "/") for p in PRIVATE):
        return 0o700 if is_dir else 0o600
    return (mode & 0o755) | (0o700 if is_dir else 0o600)


def target(r, modes=None):
    """HOME/r for a checked name, or raise when a parent leads out of the home. Missing parent folders get the saved
    mode, else 0700 (every listed path is below a dot folder)."""
    p = HOME / r
    for q in reversed(list(Path(r).parents)[:-1]):
        d = HOME / q
        if q.parts[0] == ".claude" and len(q.parts) > 1 and d.is_symlink():   # a save never follows links, so no real member is below one
            raise ValueError("parent is a link")
        if not d.exists() and inside_home(d.parent):
            d.mkdir()
            d.chmod((modes or {}).get(q.as_posix(), {}).get("mode", 0o700))
    if not inside_home(p.parent):
        raise ValueError("parent outside home")
    return p


def load_archive(m, j):
    d = DEST / "archive"
    bad = verify(d / j["tar"], j)
    if bad:
        raise ValueError(bad)
    with tarfile.open(d / j["tar"]) as t:
        for ti in t:
            check_member(ti)
            if ti.name == ".claude.json":
                json.loads(t.extractfile(ti).read())


def link_claude():
    """A sandbox keeps ~/.claude as a link to the share (round 1). Make the link before restoring, so the saved
    logins and settings land in the share folder. Same rule as setup_claude_dir in maude-bootstrap.sh: an empty folder
    goes, a folder with the .maude-local marker stays, any other folder with content is moved aside, never deleted."""
    c, s = HOME / ".claude", HOME / "Maude" / ".claude"
    if s.is_dir() and not c.is_symlink():
        try:
            if c.is_dir():
                try:
                    c.rmdir()
                except OSError:
                    if (c / ".maude-local").exists():
                        return
                    os.replace(c, HOME / (".claude.pre-link-%d" % time.time()))
            if not c.exists():
                os.symlink(s, c)
        except OSError:
            pass


def write_bashrc(block):
    """Append the keychain block once. Binary mode, temp file + replace, mode kept."""
    rc = HOME / ".bashrc"
    old = rc.read_bytes() if rc.exists() else b""
    if KEYCHAIN_BEGIN.encode() in old:
        return
    tmp = rc.with_name(".bashrc.mbk-tmp-%d" % os.getpid())
    try:
        tmp.write_bytes(old + b"\n" + block)
        if rc.exists():
            shutil.copymode(rc, tmp)
        os.replace(tmp, rc)
    finally:
        tmp.unlink(missing_ok=True)


def set_mt(p, mt):
    """The saved time of a file comes back (Claude Code continues the chat that was changed last)."""
    if isinstance(mt, int) and 0 < mt < 1 << 62:
        try:
            os.utime(p, ns=(mt, mt))
        except OSError:
            pass


LAST_ARCH = None


def continues(a, b):
    """True when file b is longer than file a and starts with all of a (the same chat, continued)."""
    sa = os.path.getsize(a)
    if os.path.getsize(b) <= sa:
        return False
    h, left = hashlib.sha256(), sa
    with open(b, "rb") as f:
        while left:
            c = f.read(min(left, 1 << 20))
            if not c:
                return False
            h.update(c)
            left -= len(c)
    return h.hexdigest() == file_sha(a)


def restore_archive(force, new_home=False, claude_only=False, use=None):
    """Newest archive that passes every check goes into HOME. Existing files stay unless force; a differing one
    keeps the saved version in archive/kept-<UTC>/ (the archive is rotated, that folder never). On a new-home restore
    (--new-home, only setup passes it) the saved ~/.claude.json wins over one an installer made (the installer's file is moved aside, an earlier aside file is never overwritten)."""
    global LAST_ARCH
    arch = [use] if use else archives()
    if not arch:
        return None
    for m, j in arch:
        try:
            load_archive(m, j)
        except (ValueError, OSError, tarfile.TarError) as e:
            print("Backup copy %s is not usable (%s), trying the next one." % (m.name[9:25], e), file=sys.stderr)
            continue
        done, kept, errs, differ = 0, 0, 0, []
        LAST_ARCH = (m, j)
        local_claude() or link_claude()
        shared = (HOME / ".claude").is_symlink()
        no_share = shared and (DEST / RECORD).is_file()     # the backup says local: nothing of .claude is written through the link
        with tarfile.open(DEST / "archive" / j["tar"]) as t:
            for ti in t:
                try:
                    if claude_only and not (ti.name == ".claude" or ti.name.startswith(".claude/")):
                        continue
                    if no_share and (ti.name == ".claude" or ti.name.startswith(".claude/")):
                        continue
                    if shared and ti.name == ".claude/" + LOCAL_MARK:
                        continue              # the marker belongs to a local folder, never into the share
                    p = target(ti.name, j["members"])
                    exists = os.path.lexists(p)
                    force_here = force and not (shared and ti.name.startswith(".claude/"))  # files on the share are never overwritten
                    if ti.isdir():
                        p.mkdir(exist_ok=True)
                        if not exists:
                            os.chmod(p, final_mode(ti.name, True, ti.mode))
                        continue
                    if exists and ti.isreg() and new_home and ti.name == ".claude.json" and file_sha(p) != j["members"][ti.name].get("sha"):
                        aside = p.with_name(".claude.json.pre-restore")
                        os.replace(p, aside if not os.path.lexists(aside) else p.with_name(aside.name + "-%d" % time.time()))
                        exists = False
                    if exists and not force_here:
                        kept += 1
                        if ti.isreg() and (p.is_symlink() or not p.is_file() or file_sha(p) != j["members"][ti.name].get("sha")):
                            differ.append(ti.name)
                        continue
                    if ti.issym():
                        if exists:
                            p.unlink()
                        os.symlink(ti.linkname, p)
                    elif ti.name == BASHRC_MEMBER:
                        write_bashrc(t.extractfile(ti).read())
                    else:
                        tmp = p.with_name(p.name + ".mbk-tmp-%d" % os.getpid())
                        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as o:
                            shutil.copyfileobj(t.extractfile(ti), o)
                        os.chmod(tmp, final_mode(ti.name, False, ti.mode))
                        os.replace(tmp, p)
                        set_mt(p, j["members"][ti.name].get("mt"))
                    done += 1
                except (OSError, ValueError):
                    errs += 1
        for p in PRIVATE:
            q = HOME / p
            if q.is_dir() and not q.is_symlink():
                os.chmod(q, 0o700)
        print("Restored %d files from the copy of %s (%d existing files kept, %d errors)." % (done, m.name[9:24], kept, errs))
        if differ or errs:                    # the next saves rotate the archive: keep this generation for good
            keep_aside(DEST / "archive" / j["tar"])
            keep_aside(m)
            print("Kept your own version of: %s\nThe saved version is in %s" % (", ".join(differ) or "-", kept_dir()))
        return True
    print("No usable copy of the settings in the backup.", file=sys.stderr)
    return False


def has_mirror():
    return (DEST / "mirror.json").exists() or (DEST / "mirror").is_dir()


def mirror_files():
    """The manifest entries plus files that lie in the mirror folder without an entry (a kill before the manifest write)."""
    files = dict(jload(DEST / "mirror.json", {}).get("files", {}))
    base = DEST / "mirror"
    for d, _, fs in os.walk(base):
        for f in fs:
            r = (Path(d) / f).relative_to(base).as_posix()
            if r not in files and not TMP_RE.fullmatch(f):
                files[r] = {}
    return files


def mirror_ok(r):
    """A history path from the manifest or the folder: relative, in the M list, and really below <dest>/mirror (no folder links)."""
    base = os.path.realpath(DEST / "mirror")
    return (not os.path.isabs(r) and ".." not in r.split("/") and os.path.normpath(r) == r
            and any(r == x or r.startswith(x + "/") for x in M) and os.path.realpath(DEST / "mirror" / r).startswith(base + os.sep))


def restore_mirror(force, st, deadline=None, only=None):
    """Copy saved history back. A file the user already has is kept; when it differs, the saved copy goes to
    archive/kept-<UTC>/mirror/ (once). Gone marks are ignored. A saved file whose checksum does not match its entry
    is restored anyway, with a warning. A file that cannot be read now (OSError) goes to st["history_errors"]: a save
    retries it quietly and never marks it gone or deletes it. st["history_pos"] is where a timed run stopped.
    Returns True when every file was handled."""
    files = mirror_files()
    done = kept = errs = handled = 0
    differ, odd, bad, ok = [], [], set(), set()
    complete, last = True, ""
    pos = "" if only is not None else st.get("history_pos", "")
    link = (HOME / ".claude").is_symlink()
    for r, v in sorted(files.items()):
        if (only is not None and r not in only) or (pos and r <= pos) or not isinstance(v, dict) or (link and r.startswith(".claude/")):
            continue                          # a link to the share: that history is not restored into the share
        if deadline and handled and time.monotonic() > deadline:
            complete = False
            break
        handled += 1
        last = r
        try:
            if not mirror_ok(r):
                raise ValueError("path not allowed")
            src = DEST / "mirror" / r
            if not stat.S_ISREG(src.lstat().st_mode):
                raise ValueError("not a file")
            p = target(r)
            want = v.get("sha")
            if want and file_sha(src) != want:
                older = [k for k in (DEST / "archive").glob("kept-*/mirror/" + r) if file_sha(k) == want]
                odd.append(r + (" (an older copy is in %s)" % older[0].parent.parent.parent.name if older else ""))
                want = None                   # the file is newer than its entry: restore what is there
            if os.path.lexists(p) and not force and not (p.is_file() and not p.is_symlink() and continues(p, src)):
                kept += 1
                if p.is_symlink() or not p.is_file() or file_sha(p) != file_sha(src):
                    keep_aside(src, r)
                    differ.append(r)
            else:
                put_file(p, src, final_mode(r, False, int(v.get("mode", 0o600))), want)
                sg = v.get("sig")
                set_mt(p, v.get("mt") or (sg[1] if isinstance(sg, list) and len(sg) == 2 and not is_db(p.name) else None))
                done += 1
            ok.add(r)
        except OSError:
            errs += 1
            bad.add(r)
        except (ValueError, TypeError):
            errs += 1
        if (done + errs) % 500 == 0 and done + errs and only is None:
            print("  history: %d files..." % (done + errs), flush=True)
    left = (set(st.get("history_errors", [])) - ok) | bad
    st["history_errors"] = sorted(left)
    if not left:
        st.pop("history_errors")
    if complete:
        st.pop("history_pos", None)
    elif only is None:
        st["history_pos"] = last
    if only is not None and not (errs or odd or differ):
        return complete                       # a quiet retry
    print("Restored %d history files (%d existing kept, %d errors)." % (done, kept, errs))
    if bad:
        print("%d history file(s) could not be read; a later save tries again (status lists them)." % len(bad))
    if odd:
        print("Warning: %d saved file(s) did not match their checksum (a save was interrupted); restored as they are: %s" % (len(odd), ", ".join(odd[:10]) + (" ..." if len(odd) > 10 else "")))
    if differ:
        print("Kept your own version of %d history file(s): %s\nThe saved versions are in %s" % (len(differ), ", ".join(differ[:20]) + (" ..." if len(differ) > 20 else ""), _kept or "archive/kept-*/mirror"))
    return complete


def cmd_restore(a):
    if not enabled():
        print("Backup is not enabled; nothing to restore.")
        return 0
    lk = lock(60)
    if lk is None:
        print("Another backup run holds the lock; try again in a minute.", file=sys.stderr)
        return 1
    clean()
    for r in A + M:                           # the walk removes temp files a killed restore left in the home
        for _ in walk(r):
            pass
    if a.list:
        for m, j in archives():
            f, b = counts(j["members"])
            print("%s  %d files, %d bytes" % (m.name[9:-5], f, b))
        return 0
    st = state()
    ok = True
    if a.part in ("archive", "all"):
        r = restore_archive(a.force, a.new_home)
        if r is None:
            print("The backup has no saved settings: nothing to restore.")
            st["restore"] = "fresh"
        elif r:
            st["restore"] = "done"
            if has_mirror():
                st["history"] = "pending"     # no gone marks or deletions until the history is back
        else:
            ok = False
        save_state(st)
    if a.part in ("mirror", "all") and has_mirror():
        st["restore"], st["history"] = "done", "pending"
        save_state(st)
        if restore_mirror(a.force, st):
            st["history"] = "done"
    save_state(st)
    if a.part in ("archive", "all") and (DEST / RECORD).is_file():
        if ok and claude_state() == "link":
            ok = make_local(lk) and ok                # the backup says local: copy the share (with any chats made on the link) and swap
            if ok and LAST_ARCH and claude_state() == "local":
                restore_archive(a.force, a.new_home, claude_only=True, use=LAST_ARCH)       # then the logins, into the local folder
        if claude_state() != "local":
            print("The backup says ~/.claude is a local folder, but it is not one now. Chats made on the link are on the share "
                  "(~/Maude/.claude); the saved history stays in the backup. Run 'maude backup restore' again when the cause is gone.")
            ok = False
    return 0 if ok else 1


def make_local(lk):
    """~/.claude is a link but the backup says local (setup with -NoRestore, an unreadable backup): the migration copy, which also
    merges the saved history in. Files that exist are never overwritten."""
    c, s, new, old = cl()
    try:
        bad, notes, r = preflight(s)
        for b in bad:
            print("  STOP: " + b)
        return not bad and migrate(lk, c, s, new, old) == 0
    except Stop as e:
        print("Making ~/.claude local again stopped, nothing changed: %s" % e)
    except OSError as e:
        print("Making ~/.claude local again stopped, nothing changed: %s %s" % (e.strerror or e, e.filename or ""))
    return False


def cmd_status(a):
    st = state()
    if not enabled():
        print("Backup: not enabled.")
        hint(st)
        return 0
    arch = archives()
    print("Backup: enabled, restore state: %s" % st.get("restore", "not decided (a new save asks first)"))
    if arch:
        m, j = arch[0]
        f, b = counts(j["members"])
        t = datetime.datetime.fromisoformat(j["created"])
        print("  settings: %d files, %d KB, %d copies, newest %d min old" % (f, b >> 10, len(arch), (now() - t).total_seconds() // 60))
    else:
        print("  settings: no archive yet")
    files = jload(DEST / "mirror.json", {}).get("files", {})
    live = [v for v in files.values() if not v.get("gone")]
    print("  history: %d files, %d MB" % (len(live), sum(v.get("size", 0) for v in live) >> 20))
    if st.get("history_errors"):
        print("  history: %d file(s) not restored yet (a save retries them)%s" % (len(st["history_errors"]), ": " + ", ".join(st["history_errors"][:20]) if a.verbose else ""))
    cs = claude_state()
    if cs == "link" and (DEST / RECORD).is_file():
        print("  This backup says ~/.claude is a local folder, but it is a link to the share now. Run 'maude backup restore' to make it local again.")
    elif cs == "link":
        print("  Claude history is on the share (~/Maude/.claude), not in this backup.")
    elif cs == "local":
        print("  Claude history is in the local folder ~/.claude and saved in this backup.")
        ch = share_changes()
        if ch:
            print("  %d file(s) on the share (~/Maude/.claude) changed after the migration, for example %s. Another sandbox or program writes there; 'maude backup migrate --undo' or a look at them is needed before forget-old." % (len(ch), ch[0]))
    elif not os.path.lexists(HOME / ".claude") and os.path.islink(HOME / ".claude.link-old"):
        print("  ~/.claude is half moved: 'maude backup finish-swap' finishes it.")
    if st.get("last"):
        print("  last save: %d min ago" % ((time.time() - st["last"]) // 60))
    if st.get("warning"):
        print("  WARNING: " + st["warning"])
    pr = st.get("problems", [])
    if pr:
        print("  %d file(s) had a problem%s" % (len(pr), ":" if a.verbose else " (status --verbose lists them)"))
        for x in pr if a.verbose else []:
            print("    " + x)
    if a.verbose and arch:
        for n in sorted(arch[0][1]["members"]):
            print("    saved: " + n)
    return 0


# ---- migrate ~/.claude from the link to the share to a local folder (design/plan.md A6) ----
# The share folder is only ever READ here: no write, rename, delete, utime or chmod below ~/Maude/.claude, in any command.
LOCAL_MARK = ".maude-local"
RECORD = "claude-local.json"                 # in the backup folder: this sandbox keeps ~/.claude local (a re-created one comes back local)
PROC = Path("/proc")
AGENTS = {"claude", "codex", "agy", "grok", "kiro-cli", "copilot", "opencode", "crush", "kanna"}
STEP_HOOK = None                             # tests: called at every step, may kill the process
UNITS = {"maude-backup.service": """[Unit]
Description=Maude backup of settings and history
ConditionPathExists=/mnt/maude-backup/.maude-backup-root
[Service]
Type=oneshot
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=120
ExecStart=/usr/bin/python3 %h/.local/bin/maude-backup.py save --budget 60 --quiet
""", "maude-backup.timer": """[Unit]
Description=Maude backup every 10 minutes
[Timer]
OnCalendar=*:0/10
Persistent=true
[Install]
WantedBy=timers.target
"""}


class Stop(Exception):
    """A reason to stop that the user can read. Nothing was changed in ~/.claude or on the share."""


def step(name):
    if STEP_HOOK:
        STEP_HOOK(name)


def cl():
    """(~/.claude, the share folder, the new local folder, the place for the old link)"""
    return HOME / ".claude", HOME / "Maude" / ".claude", HOME / ".claude.maude-new", HOME / ".claude.link-old"


def claude_state():
    """link (to the share) | local (real folder with the marker) | other | none"""
    c, s = cl()[:2]
    if c.is_symlink():
        return "link" if os.path.realpath(c) == os.path.realpath(s) else "other"
    if c.is_dir():
        return "local" if (c / LOCAL_MARK).is_file() else "other"
    return "none" if not os.path.lexists(c) else "other"


def exchange(a, b):
    """Swap two paths in one step (renameat2 with RENAME_EXCHANGE). False when the system cannot do it."""
    try:
        import ctypes
        r = ctypes.CDLL(None, use_errno=True).renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2)
    except (AttributeError, OSError):
        return False
    if r == 0:
        return True
    e = ctypes.get_errno()
    if e in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
        return False
    raise OSError(e, os.strerror(e), str(a))


def keep_path():
    """A new name for a local folder that is kept aside (never an existing one: a rename onto a non-empty folder fails)."""
    n = int(time.time())
    while os.path.lexists(HOME / (".claude.local-%d" % n)):
        n += 1
    return HOME / (".claude.local-%d" % n)


def finish_swap():
    """Finish what a killed move of ~/.claude left. A half swap (only without renameat2) is a missing ~/.claude and a link
    in ~/.claude.link-old: the complete new folder (it holds the marker) is moved in, else the link is put back.
    Normal case: ~/.claude exists, one lexists call. Returns a text or ''."""
    c, s, new, old = cl()
    out = ""
    if not os.path.lexists(c) and os.path.islink(old):
        if os.path.isdir(new) and not os.path.islink(new) and (new / LOCAL_MARK).is_file():
            os.replace(new, c)
            out = "~/.claude: the move to a local folder was finished.\n"
        else:
            os.replace(old, c)
            out = "~/.claude: the link to the share was put back.\n"
    if os.path.islink(new):                  # the swap is done, the old link was not renamed yet
        os.replace(new, old)
    if os.path.isdir(old) and not os.path.islink(old):    # an undo that stopped after its swap: keep the local folder
        os.replace(old, keep_path())
    return out


def agent_name(argv):
    """The agent a process is: its program name, or for node/bun/python the script (after any flags) when the script is the
    agent itself or lives in the node_modules package of one. A folder named claude-notes is not an agent."""
    a = [x.decode(errors="replace") for x in argv if x]
    if not a:
        return ""
    b = os.path.basename(a[0])
    if b in AGENTS:
        return b
    if b in ("node", "nodejs", "bun") or b.startswith("python"):
        rest = [x for x in a[1:] if not x.startswith("-")]
        pkg = b == "bun" and rest[:1] in (["x"], ["run"])      # bun x <package>: the name is a package, not a path
        for x in rest[1:2] if pkg else rest[:2]:
            parts = x.split("/")
            names = [(re.sub(r"\.[cm]?js$", "", parts[-1]), pkg)]
            if "node_modules" in parts:
                k = len(parts) - 1 - parts[::-1].index("node_modules") + 1       # the package below the last node_modules
                names.append((parts[k + 1] if parts[k].startswith("@") and k + 1 < len(parts) else parts[k], True))
            for n, is_pkg in names:
                n = n.split("@")[0] or n
                if n in AGENTS or (is_pkg and n.split("-")[0] in AGENTS):
                    return n if n in AGENTS else n.split("-")[0]
    return ""


def running(folders):
    """Programs of this user that are agents, or that have a file open or their cwd below one of the folders:
    [(pid, name, reason)]. This tool itself is left out."""
    roots = tuple(os.path.realpath(f) + os.sep for f in folders)
    found = []
    for p in sorted(PROC.iterdir(), key=lambda x: x.name) if PROC.is_dir() else []:
        try:
            if not p.name.isdigit() or int(p.name) == os.getpid() or p.stat().st_uid != os.getuid():
                continue
            argv = (p / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        name, why = agent_name(argv), "is an agent program"
        links = [p / "cwd"] + (list((p / "fd").iterdir()) if (p / "fd").is_dir() else [])
        for lk in [] if name else links:
            try:
                t = os.readlink(lk)
            except OSError:
                continue
            if (t + os.sep).startswith(roots):
                why = ("has its folder" if lk.name == "cwd" else "has open") + " " + t
                name = name or os.path.basename(argv[0].decode(errors="replace")) or "?"
                break
        if name:
            found.append((int(p.name), name, why))
    return found


def _raise(e):
    raise e


def scan(root):
    """{relative path: (type, size, mtime_ns, link target)} of everything below root. Only reads."""
    out = {}
    for d, dirs, files in os.walk(root, onerror=_raise):
        for n in dirs + files:
            p = os.path.join(d, n)
            st = os.lstat(p)
            k = stat.S_IFMT(st.st_mode)
            reg = k == stat.S_IFREG
            out[os.path.relpath(p, root)] = (k, st.st_size if reg else 0, st.st_mtime_ns if reg else 0, os.readlink(p) if k == stat.S_IFLNK else None)
    return out


SHAREMAN = "claude-share.json"              # in the backup folder: what the share held when ~/.claude became local {rel: [size, mtime_ns, sha256]}


def share_man():
    """The manifest of the share, or None when it is missing or damaged (wrong types): then nothing is checked and forget-old refuses."""
    man = jload(DEST / SHAREMAN, None)
    ok = isinstance(man, dict) and all(isinstance(v, list) and len(v) == 3 and isinstance(v[0], int) and isinstance(v[1], int) and isinstance(v[2], str)
                                       for v in man.values())
    return man if ok else None


def share_changes():
    """Files of the share that are new or changed since the migration (stat only). None = no manifest."""
    man = share_man()
    if man is None:
        return None
    out = []
    try:
        for rel, (k, size, mt, tg) in scan(cl()[1]).items():
            if k == stat.S_IFREG and rel != LOCAL_MARK and man.get(rel, [None])[:2] != [size, mt]:
                out.append(rel)
    except OSError:
        return None
    return sorted(out)


def survey(src):
    """What a migration would meet. Reads every file in full (a OneDrive file that is only in the cloud is fetched now)."""
    r = {"files": 0, "bytes": 0, "sessions": 0, "odd_links": [], "special": [], "unreadable": [], "case": [], "long": []}
    seen = {}
    for rel, (k, size, mt, tg) in scan(src).items():
        d, n = os.path.split(rel)
        if seen.setdefault((d, n.casefold()), n) != n:
            r["case"].append(rel)
        if len(os.fsencode(n)) > 255 or len(os.fsencode(rel)) > 3500:
            r["long"].append(rel)
        if k == stat.S_IFLNK:
            if os.path.isabs(tg) or os.path.normpath(os.path.join(os.path.dirname(rel), tg)).startswith(".."):
                r["odd_links"].append("%s -> %s" % (rel, tg))
        elif k == stat.S_IFREG:
            r["files"] += 1
            r["bytes"] += size
            r["sessions"] += rel.startswith("projects/") and rel.endswith(".jsonl") and rel.count("/") == 2
            try:
                file_sha(os.path.join(src, rel))
            except OSError:
                r["unreadable"].append(rel)
        elif k != stat.S_IFDIR:
            r["special"].append(rel)
    return r


def preflight(src):
    """(blockers, notes, survey). Changes nothing."""
    bad, notes = [], []
    st = state()
    if "restore" not in st and (archives() or (DEST / "mirror.json").exists()):
        bad.append("The backup folder holds an older save. Run 'maude backup restore', or 'maude backup save --skip', first.")
    try:
        t = tmp_of(DEST / "migrate-test")
        t.write_text("x")
        t.unlink()
    except OSError as e:
        bad.append("The backup folder is not writable (%s)." % (e.strerror or e))
    if not is_mount(HOME / "Maude"):
        return bad + ["The shared folder ~/Maude is not mounted. Start the sandbox from its Windows shortcut and try again."], notes, None
    if not src.is_dir():
        return bad + ["No folder %s." % src], notes, None
    try:
        r = survey(src)
    except OSError as e:
        return bad + ["Cannot read %s (%s)." % (src, e.strerror or e)], notes, None
    for k, msg in (("unreadable", "cannot be read"), ("long", "has a name that is too long for the sandbox disk")):
        bad += ["%s %s." % (x, msg) for x in r[k][:10]]
    if shutil.disk_usage(HOME).free < 2 * r["bytes"]:
        bad.append("Not enough free space: the copy needs about %d MB, twice that must be free." % ((r["bytes"] >> 20) + 1))
    for pid, name, why in running([src, HOME / ".claude"]):
        bad.append("%s (pid %d) %s. Close it first." % (name, pid, why))
    notes += ["not copied (not a file, folder or link): " + x for x in r["special"][:20]]
    notes += ["link outside the folder, copied as it is: " + x for x in r["odd_links"][:20]]
    notes += ["name differs only by case from another one (the backup on Windows keeps one): " + x for x in r["case"][:20]]
    return bad, notes, r


def copy_file(src, dst):
    """Copy one file, hashing the source while it is read. Returns (sha256, source stat before, changed while reading)."""
    h, n, head = hashlib.sha256(), 0, b""
    with open(src, "rb") as f, open(dst, "xb") as o:
        a = os.fstat(f.fileno())
        for c in iter(lambda: f.read(1 << 20), b""):
            head = head or c[:4]
            h.update(c)
            n += len(c)
            o.write(c)
        b = os.fstat(f.fileno())
    exe = a.st_mode & 0o111 and (head[:2] == b"#!" or head == b"\x7fELF")     # drvfs shows every file as executable: look at the content
    os.chmod(dst, 0o700 if exe else 0o600)
    os.utime(dst, ns=(a.st_mtime_ns, a.st_mtime_ns))     # Claude Code picks the last session by time
    return h.hexdigest(), a, (a.st_size, a.st_mtime_ns) != (b.st_size, b.st_mtime_ns) or n != a.st_size


def link_target(s, tg, src, dst):
    """A relative link that points out of the folder is written so that it reaches the same target from the new place."""
    if os.path.isabs(tg):
        return tg
    t = os.path.normpath(os.path.join(os.path.dirname(s), tg))
    if t == str(src) or t.startswith(str(src) + os.sep):
        return tg
    return os.path.relpath(t, os.path.dirname(os.path.join(dst, os.path.relpath(s, src))))


def copy_pass(src, dst, snap, done):
    changed = False
    for rel in sorted(snap):                 # a folder sorts before its content
        k, size, mt, tg = snap[rel]
        s, d = os.path.join(src, rel), os.path.join(dst, rel)
        step("file")
        if k == stat.S_IFDIR:
            os.makedirs(d, mode=0o700, exist_ok=True)
        elif k == stat.S_IFLNK:
            if not os.path.islink(d):
                os.symlink(link_target(s, tg, src, dst), d)   # shortcut: the time of a link is not kept
        elif k == stat.S_IFREG:
            if done.get(rel, (None,))[0] == snap[rel] and os.path.isfile(d):
                continue
            if os.path.lexists(d):
                os.unlink(d)
            sha, a, ch = copy_file(s, d)
            if ch or (a.st_size, a.st_mtime_ns) != (size, mt):
                changed = True
                done.pop(rel, None)
            else:
                done[rel] = (snap[rel], sha)
    return changed


def migrate_copy(src, dst):
    """Copy src to the new folder dst and compare every file by sha256. A file that changed in the source is copied again
    (3 rounds at most). Returns (scan of the source, {file: (signature, sha256)})."""
    done = {}
    for rnd in range(3):
        snap = scan(src)
        changed = copy_pass(src, dst, snap, done)
        for rel in sorted(scan(dst), reverse=True):      # a file that vanished from the source
            if rel not in snap:
                p = os.path.join(dst, rel)
                shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
        if not changed and scan(src) == snap:
            break
        print("  a file changed while it was copied, copying again")
    else:
        raise Stop("Files in ~/Maude/.claude keep changing. Close the program that writes there and run again.")
    for rel in sorted((r for r, v in snap.items() if v[0] == stat.S_IFDIR), reverse=True):
        a = os.lstat(os.path.join(src, rel))
        os.utime(os.path.join(dst, rel), ns=(a.st_mtime_ns, a.st_mtime_ns))
    back = scan(dst)
    for rel, v in snap.items():
        w = back.get(rel)
        want_t = link_target(os.path.join(src, rel), v[3], src, dst) if v[0] == stat.S_IFLNK else v[3]
        if not w or (w[0], w[1], w[3]) != (v[0], v[1], want_t):
            raise Stop("The copy differs from the source at %r." % rel)
        if v[0] == stat.S_IFREG and file_sha(os.path.join(dst, rel)) != done[rel][1]:
            raise Stop("The copy of %r differs from the source." % rel)
    return snap, done


def bring_back(new, done):
    """Before the first save of the new folder: history that an earlier local period left in the backup mirror or in a kept
    ~/.claude.local-* folder, and that the new folder lacks, is copied in (not what the user deleted: the gone marks count).
    A file that exists is never overwritten, except by a longer continuation of itself; a different version is kept aside.
    Returns (files brought back, files that could not be read, [(file, kept copy)] of differing versions)."""
    n, failed, clash = 0, [], []
    mj = jload(DEST / "mirror.json", {}).get("files", {})
    srcs = [DEST / "mirror" / ".claude"] + [k for k in sorted(HOME.glob(".claude.local-*"), key=lambda k: (len(k.name), k.name)) if k.is_dir() and not k.is_symlink()]
    for base in srcs:
        for d, dirs, files in os.walk(base):
            top = Path(d) == base
            dirs[:] = sorted(x for x in dirs if not (top and (x in CLAUDE_SKIP or x.startswith(".last-"))))
            for f in sorted(files):
                fp = Path(d) / f
                rel = fp.relative_to(base).as_posix()
                if ((top and (f in CLAUDE_SKIP or f.startswith(".last-"))) or f == LOCAL_MARK or TMP_RE.fullmatch(f) or fp.is_symlink()
                        or mj.get(".claude/" + rel, {}).get("gone") or in_a(".claude/" + rel)):
                    continue
                dst = new / rel
                try:
                    if os.path.lexists(dst):
                        if dst.is_file() and not dst.is_symlink() and file_sha(dst) != file_sha(fp):
                            if continues(dst, fp):                       # the saved chat is the longer one
                                tmp = dst.with_name(dst.name + ".mbk-tmp-%d" % os.getpid())
                                sha, a, ch = copy_file(fp, tmp)
                                os.replace(tmp, dst)
                                done[rel] = (None, sha)
                            elif not continues(fp, dst):
                                keep_aside(fp, ".claude/" + rel)
                                clash.append((str(dst), "archive/kept-*/mirror/.claude/" + rel))
                        continue
                    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    sha, a, ch = copy_file(fp, dst)
                    done[rel] = (None, sha)
                    n += 1
                except OSError:
                    failed.append(str(fp))
    return n, failed, clash


def backup_missing(done, twins=None):
    """Files below ~/.claude (or ALT) that the tool saves but the backup does not hold with the same checksum."""
    arch = archives()
    mem = arch[0][1]["members"] if arch else {}
    mir = jload(DEST / "mirror.json", {}).get("files", {})
    out = []
    # As mirror_sync: the name already saved wins over one that differs only by case.
    fold = {r.casefold(): r for r, v in mir.items() if not v.get("gone") and P(r).exists()}
    for root in A + M:
        for r, st in walk(root) if root == ".claude" or root.startswith(".claude/") else []:
            if not stat.S_ISREG(st.st_mode) or r == ".claude/" + LOCAL_MARK or (root == ".claude" and in_a(r)):
                continue
            if root not in A and fold.setdefault(r.casefold(), r) != r:
                if twins is not None:
                    twins.append(r)
                continue                      # a name that differs only by case: the mirror keeps one of them (a problem line says so)
            want = done.get(r[8:])
            got = (mem if root in A else mir).get(r)
            if not want or not got or (root not in A and got.get("gone")) or (not is_db(r) and got.get("sha") != want[1]):
                out.append(r)
    return out


def link_back(keep):
    """~/.claude becomes the link to the share again; the local folder goes to `keep`. One swap, or two renames."""
    c, s, new, old = cl()
    if not os.path.islink(old):
        os.symlink(str(s), old)
    if exchange(c, old):
        os.replace(old, keep)
    else:
        os.replace(c, keep)
        step("half")
        os.replace(old, c)


def sync_record():
    """local -> the backup folder records it. The record is never dropped here (a link made by -NoRestore must not hide the saved chats)."""
    s, p = claude_state(), DEST / RECORD
    if s == "local" and not p.exists():
        jsave(p, {"v": 1, "since": now().isoformat(), "share": str(cl()[1])})
    # Only `migrate --undo` removes the record. A link with a record means "restore me": status says so, saves leave the saved history alone.


def local_claude():
    """The backup says ~/.claude is local: make it a real folder with the marker so the restore fills it. False = the link rule."""
    c = HOME / ".claude"
    try:
        if not jload(DEST / RECORD, {}).get("v") or (c.is_symlink() and os.path.exists(c)):
            return False
        if c.is_symlink():
            c.unlink()                        # a link to a share folder that is gone
        c.mkdir(mode=0o700, exist_ok=True)
        (c / LOCAL_MARK).touch()
        return True
    except OSError:
        return False


def sessions_only_in(c, s):
    """Chats that exist only in the local folder or are longer there than on the share."""
    out = []
    for p in (c / "projects").glob("*/*.jsonl"):
        q = s / "projects" / p.parent.name / p.name
        if not q.exists() or (q.is_file() and continues(q, p)):
            out.append(str(p.relative_to(c)))
    return sorted(out)


def save_args(**k):
    return argparse.Namespace(**dict(dict(budget=86400, quiet=True, force=False, skip=False, hint=False), **k))


def cmd_migrate(a):
    c, s, new, old = cl()
    if not enabled():
        print("Backup is not enabled. Switch it on first (maude backup status shows the command).")
        return 1
    lk = lock(60)
    if lk is None:
        print("Another backup run holds the lock; try again in a minute.", file=sys.stderr)
        return 1
    try:
        print(finish_swap() or "", end="")
        st = claude_state()
        if a.undo:
            return undo(lk)
        if st == "local":
            print("~/.claude is a local folder already.")
            return 0
        if st != "link":
            print("~/.claude is not the link to ~/Maude/.claude (%s); nothing to do." % ("missing" if st == "none" else "something else"))
            return 1
        bad, notes, r = preflight(s)
        print("Folder %s: %s" % (s, "%d files, %d MB, %d chats" % (r["files"], r["bytes"] >> 20, r["sessions"]) if r else "not readable"))
        for n in notes:
            print("  note: " + n)
        for b in bad:
            print("  STOP: " + b)
        if a.check or bad:
            print("Check %s." % ("found nothing in the way" if not bad else "failed; nothing was changed"))
            return 1 if bad else 0
        return migrate(lk, c, s, new, old)
    except Stop as e:
        print("Migration stopped, nothing changed: %s" % e)
        return 1
    except OSError as e:
        print("Migration stopped, nothing changed in ~/.claude or on the share: %s %s" % (e.strerror or e, e.filename or ""))
        return 1


def migrate(lk, c, s, new, old):
    global ALT
    step("start")
    for attempt in range(3):
        if os.path.lexists(new):
            shutil.rmtree(new) if os.path.isdir(new) and not os.path.islink(new) else os.unlink(new)
        os.mkdir(new, 0o700)
        step("cleaned")
        try:
            print("Copying %s ..." % s)
            snap, done = migrate_copy(s, new)
            step("copied")
            back, failed, clash = bring_back(new, done)
            if failed:
                raise Stop("%d file(s) of an earlier local period cannot be read, so they cannot be brought back (nothing was changed): %s" % (len(failed), ", ".join(failed[:5])))
            if back:
                print("  %d file(s) from an earlier local period are back in the new folder" % back)
            for a_, b_ in clash:
                print("  two versions of one file, both kept: %s and %s (in the backup folder)" % (a_, b_))
            (new / LOCAL_MARK).touch(mode=0o600)         # the copy is complete and compared
            expect = scan(new)
            expect.pop(LOCAL_MARK, None)
            os.sync()
            print("Saving the backup from the new folder (the first time this can take minutes) ...")
            ALT = new
            try:
                rc = cmd_save(save_args(), lk)
                miss = backup_missing(done) if rc == 0 else ["the save failed (maude backup status)"]
            finally:
                ALT = None
            if miss:
                raise Stop("the backup does not hold: %s" % ", ".join(miss[:5]))
            step("saved")
            ag = running([s, new])                       # the last checks, right before the swap
            if ag:
                raise Stop("%s (pid %d) %s. Close it first." % (ag[0][1], ag[0][0], ag[0][2]))
            if scan(s) != snap:
                print("  a file changed in the share folder, copying again")
                continue
            jsave(DEST / SHAREMAN, {r: [v[1], v[2], done[r][1]] for r, v in snap.items() if v[0] == stat.S_IFREG})
            break
        except BaseException:
            (DEST / SHAREMAN).unlink(missing_ok=True)
            shutil.rmtree(new, ignore_errors=True) if os.path.isdir(new) and not os.path.islink(new) else None
            raise
    else:
        raise Stop("Files in ~/Maude/.claude keep changing. Close the program that writes there and run again.")
    step("swap")
    if exchange(c, new):                     # now ~/.claude is the folder and the new name is the link
        step("swapped")
        os.replace(new, old)
    else:
        if os.path.lexists(old) and not os.path.islink(old):
            raise Stop("%s exists and is not a link." % old)
        os.replace(c, old)
        step("half")
        os.replace(new, c)
    step("after")
    try:
        got = scan(c)
        got.pop(LOCAL_MARK, None)
        if {k: (v[0], v[1], v[3]) for k, v in got.items()} != {k: (v[0], v[1], v[3]) for k, v in expect.items()}:
            raise OSError("the new folder differs from the copy")
        if claude_state() != "local":
            raise OSError("the new folder is not in place")
    except OSError as e:
        (DEST / SHAREMAN).unlink(missing_ok=True)
        link_back(keep_path())
        raise Stop("check after the swap failed (%s); the link is back" % e)
    try:
        late = scan(s) != snap                           # an agent or a second sandbox wrote to the share just now
    except OSError:
        late = True
    if late:
        (DEST / SHAREMAN).unlink(missing_ok=True)
        link_back(keep_path())
        raise Stop("a file in the share changed during the swap; the link is back. Run again.")
    sync_record()
    if os.path.islink(old):
        os.unlink(old)                                   # a leftover link could be put back by finish-swap later
    step("recorded")
    print("Done. ~/.claude is now a local folder (%d chats), saved by the backup." % sum(1 for k in done if k.startswith("projects/") and k.count("/") == 2))
    print("The old copy stays untouched at %s.\nSwitch back: maude backup migrate --undo. After 14 days you can free the space: maude backup forget-old." % s)
    return 0


def undo(lk):
    c, s, new, old = cl()
    if claude_state() != "local":
        print("~/.claude is not a local folder made by the migration; nothing to undo.")
        return 1
    if not is_mount(HOME / "Maude"):
        print("The shared folder ~/Maude is not mounted. Start the sandbox from its Windows shortcut and try again. Nothing changed.")
        return 1
    if not s.is_dir():
        print("The old copy %s is gone (forget-old), so there is no link to go back to. Nothing changed." % s)
        return 1
    ag = running([c])
    if ag:
        print("%s (pid %d) %s. Close it first." % (ag[0][1], ag[0][0], ag[0][2]))
        return 1
    if os.path.lexists(new):
        shutil.rmtree(new) if os.path.isdir(new) and not os.path.islink(new) else os.unlink(new)
    cmd_save(save_args(), lk)                # best effort: the newest chats reach the backup first
    keep = keep_path()
    only = sessions_only_in(c, s)
    step("undo")
    link_back(keep)
    step("undone")
    (DEST / RECORD).unlink(missing_ok=True)
    (DEST / SHAREMAN).unlink(missing_ok=True)
    print("Done. ~/.claude is the link to ~/Maude/.claude again.\nThe local folder is kept at %s." % keep)
    if only:
        print("%d chat(s) exist only there or are longer there than on the share:" % len(only))
        for i, n in enumerate(only[:50], 1):
            print("  %d. %s/%s" % (i, keep, n))
    print("The saved copy of that history stays in the backup.")
    return 0


def ask(q):
    return input(q) if sys.stdin.isatty() else ""


def forget_check(c, s):
    """(refusals, deleted locally) for the share folder s. A file of the share that has not changed since the migration (size,
    time and sha256 as stored) was copied and compared then, so the local folder may differ from it. One that is missing locally
    is called deleted only when the backup knew it as saved and later gone; a never saved one refuses (caches on the skip list
    do not count). A file that is new or changed on the share after the migration must be in the local folder (same content,
    or the local file is a longer continuation) or in the backup mirror."""
    man = share_man()
    if man is None:
        return ["no usable record of the share at the migration (%s); the old copy is kept" % SHAREMAN], []
    mj = jload(DEST / "mirror.json", {}).get("files", {})
    arch = [j["members"] for _, j in archives()]
    why, gone = [], []
    for rel, (k, size, mt, tg) in sorted(scan(s).items()):
        if k != stat.S_IFREG or rel == LOCAL_MARK:
            continue
        e, loc = man.get(rel), c / rel
        sha = file_sha(s / rel)
        m = mj.get(".claude/" + rel, {})
        if e and e[:2] == [size, mt] and e[2] == sha:
            if loc.exists() or rel.split("/")[0] in CLAUDE_SKIP or rel.startswith(".last-") or TMP_RE.fullmatch(rel.split("/")[-1]):
                continue
            if m.get("gone") or any(".claude/" + rel in a_ for a_ in arch):
                gone.append(rel)
            else:
                why.append("%s (not in the local folder, and the backup never saved it)" % rel)
            continue
        if loc.is_file() and not loc.is_symlink():
            with open(loc, "rb") as f:
                h = hashlib.sha256(f.read(size)).hexdigest()
            if h == sha:
                continue
        if m.get("sha") == sha and not m.get("gone"):
            continue
        why.append("%s (%s since the migration)" % (rel, "new" if not e else "changed"))
    return why, gone


def cmd_forget(a):
    c, s, new, old = cl()
    rec = jload(DEST / RECORD, {})
    if not enabled() or claude_state() != "local" or not rec.get("since"):
        print("Nothing to forget: ~/.claude is not a local folder made by 'maude backup migrate'.")
        return 1
    day = datetime.datetime.fromisoformat(rec["since"]) + datetime.timedelta(days=14)
    if now() < day:
        print("Too early. The old copy is kept for 14 days after the migration; ask again after %s." % day.strftime("%Y-%m-%d %H:%M"))
        return 1
    lk = lock(60)
    if lk is None:
        print("Another backup run holds the lock; try again in a minute.", file=sys.stderr)
        return 1
    if cmd_save(save_args(), lk) != 0:
        print("The backup is not up to date (maude backup status). Nothing was deleted.")
        return 1
    twins = []
    miss = backup_missing({r: (None, file_sha(c / r)) for r, v in scan(c).items() if v[0] == stat.S_IFREG}, twins)
    if twins:
        print("Nothing was deleted. These files are not in the backup, because their name differs only by case from a saved file. Rename or delete them, then run this again: %s" % ", ".join(twins[:5]))
        return 1
    if miss:
        print("The backup does not hold these files with the same content, nothing was deleted: %s" % ", ".join(miss[:5]))
        return 1
    if not s.is_dir() or s.is_symlink():
        print("%s is not a folder; nothing to delete." % s)
        return 1
    why, gone = forget_check(c, s)
    if why:
        print("Nothing was deleted. The share copy holds data that is not safe in the local folder or the backup:")
        for w in why[:20]:
            print("  " + w)
        return 1
    if gone:
        print("These files are in the old copy but you deleted them in ~/.claude (they are deleted with it):")
        for w in gone[:20]:
            print("  " + w)
    print("This deletes %s for good (%d files). If a second sandbox uses the same share and still links to it, that sandbox loses its Claude folder." % (s, len(scan(s))))
    if ask("Delete it? Type yes: ").strip().lower() != "yes":
        print("Nothing deleted.")
        return 1
    shutil.rmtree(s)
    if os.path.islink(old):
        os.unlink(old)
    print("Deleted.")
    return 0


def cmd_timer(a):
    """Install the user timer (units from UNITS, the one source). Quiet when nothing changes."""
    ud = HOME / ".config/systemd/user"
    changed = False
    for n, t in UNITS.items():
        if jtext(ud / n) != t:
            tmp = tmp_of(ud / n)
            tmp.write_text(t)
            os.replace(tmp, ud / n)
            changed = True
    wants = ud / "timers.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    if not (wants / "maude-backup.timer").is_symlink():
        os.symlink("../maude-backup.timer", wants / "maude-backup.timer")
        changed = True
    if changed:
        for args in (["daemon-reload"], ["enable", "--now", "maude-backup.timer"]):
            try:
                subprocess.run(["systemctl", "--user"] + args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            except (OSError, subprocess.SubprocessError):
                pass                          # no user manager yet: it starts the timer at the next login
    return 0


def jtext(p):
    try:
        return Path(p).read_text()
    except OSError:
        return None


def cmd_finish(a):
    print(finish_swap(), end="")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="maude backup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("save")
    s.add_argument("--budget", type=float, default=20)
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--force", action="store_true")
    s.add_argument("--skip", action="store_true")
    s.add_argument("--hint", action="store_true")
    r = sub.add_parser("restore")
    r.add_argument("--part", choices=("archive", "mirror", "all"), default="all")
    r.add_argument("--force", action="store_true")
    r.add_argument("--list", action="store_true")
    r.add_argument("--new-home", action="store_true")
    t = sub.add_parser("status")
    t.add_argument("--verbose", action="store_true")
    g = sub.add_parser("migrate")
    g.add_argument("--check", action="store_true")
    g.add_argument("--undo", action="store_true")
    sub.add_parser("forget-old")
    sub.add_parser("timer")
    sub.add_parser("finish-swap")
    a = ap.parse_args(argv)
    global _kept
    _kept = None
    try:
        return {"save": cmd_save, "restore": cmd_restore, "status": cmd_status, "migrate": cmd_migrate,
                "forget-old": cmd_forget, "timer": cmd_timer, "finish-swap": cmd_finish}[a.cmd](a)
    except KeyboardInterrupt:
        return 1
    except Exception as e:                    # best effort: one short line, no traceback
        print("Backup stopped: %s (%s)" % (type(e).__name__, getattr(e, "strerror", None) or "see 'maude backup status'"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
