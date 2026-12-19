#!/usr/bin/env python3
"""maude-backup: save and restore the dotfolders of the Maude sandbox to a Windows folder.

  save [--budget S] [--quiet] [--force] [--skip] [--hint]   archive (logins, settings) + mirror (history)
  restore [--part archive|mirror] [--force] [--list]       put the saved files back into a new home
  status [--verbose]                                       what is saved, how old, any warning

Standard library only. The destination is the drvfs mount /mnt/maude-backup (see enable-backup.sh).
Nothing is written unless that folder is a mount point AND holds the marker file .maude-backup-root.
Every run is best effort: it never raises, never prints file contents, and prints file names only in
`status --verbose`. Design: design/plan.md section 3.
"""
import argparse
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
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
A = [".claude.json", ".claude/.credentials.json", ".claude/settings.json", ".claude/CLAUDE.md", ".claude/yolo-mode",
     ".claude/claude-wrapper.env", ".claude/mcp-needs-auth-cache.json",
     ".codex/auth.json", ".codex/config.toml", ".codex/installation_id", ".codex/rules",
     ".kiro/settings", ".kiro/identities", ".kiro/enterprise-management", ".local/share/kiro-cli/data.sqlite3",
     ".config/gh", ".config/opencode", ".local/share/opencode/auth.json",
     ".grok", ".copilot", ".config/crush",                                                  # unverified
     ".antigravity", ".config/Antigravity", ".gemini/antigravity",                          # unverified
     ".maude/settings.json", ".maude/keys", ".maude/anthropic-key", ".maude/opencode-key", ".maude/project-tags.json",
     ".maude/agent-models.json", ".maude/maude-model", ".maude/maude-tool", ".maude/crush",
     ".azure/clauderc", ".azure/clauderc.inactive", ".azure/config", ".azure/azureProfile.json", ".azure/msal_token_cache.json",
     ".aws", ".gitconfig", ".ssh", ".gnupg", ".maude-tui-disabled", ".maude-perplexity"]
M = [".claude/projects", ".claude/history.jsonl", ".claude/file-history", ".claude/plans", ".claude/sessions",
     ".claude/backups", ".claude/uploads", ".claude/skills", ".claude/plugins",
     ".codex/sessions", ".codex/history.jsonl", ".codex/session_index.jsonl", ".codex/memories_1.sqlite",
     ".codex/state_5.sqlite", ".codex/thread_history_1.sqlite", ".kiro/sessions", ".kiro/session-index",
     ".local/share/opencode", ".local/share/crush", ".grok/sessions", ".copilot/session-state", ".maude/perplexity"]
UNDER = {".aws": {"cli"}, ".grok": {"sessions"}, ".copilot": {"session-state"}, ".local/share/opencode": {"auth.json"}}
SKIP_NAMES = {"node_modules", ".venv", "tmp", "logs", "__pycache__", "agent", "controlmasters", "random_seed"}
SKIP_END = (".lock", ".log", ".sock", "-wal", "-shm", "-journal")
SKIP_START = ("S.", ".#lk")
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


def listed(r):
    return any(r == x or r.startswith(x + "/") for x in A + M)


TMP_RE = re.compile(r".*\.mbk-tmp-\d+")      # the exact name of this tool's own temp files


def keep(n):
    return n not in SKIP_NAMES and not n.endswith(SKIP_END) and not n.startswith(SKIP_START) and not TMP_RE.fullmatch(n)


def tmp_of(p):
    """Temp name for an atomic write. Below the backup folder all temp files live in DEST/.tmp (one folder to clean)."""
    d = DEST / ".tmp" if DEST in Path(p).parents else Path(p).parent
    d.mkdir(parents=True, exist_ok=True)
    return d / (Path(p).name + ".mbk-tmp-%d" % os.getpid())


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
    if os.path.isabs(target) or "\0" in target:
        return False
    t = os.path.normpath(os.path.join(os.path.dirname(r), target))
    return not t.startswith("..") and listed(t)


def walk(root):
    """Yield (relative path, lstat) of the entries below one list root. Links are yielded, never followed."""
    p = HOME / root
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
                yield fp.relative_to(HOME).as_posix(), s


def is_db(name):
    return name.endswith((".sqlite", ".sqlite3", ".db"))


@contextlib.contextmanager
def snapshot(p):
    """The file itself, or for an SQLite file a consistent copy made with the SQLite backup function."""
    if not is_db(p.name):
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
    link = (HOME / ".claude").is_symlink()
    prev_tar = None
    for root in A:
        for r, st in walk(root):
            m = st.st_mode
            if stat.S_ISDIR(m):
                members[r] = {"t": "d", "mode": stat.S_IMODE(m)}
            elif stat.S_ISLNK(m):
                try:
                    tg = os.readlink(HOME / r)
                except OSError:
                    continue
                if link_ok(r, tg):
                    members[r] = {"t": "l", "mode": 0o777, "link": tg}
                else:
                    problems.append("link skipped: " + r)
            else:
                try:
                    with snapshot(HOME / r) as src:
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
                members[r] = {"t": "f", "mode": stat.S_IMODE(m), "size": size, "sha": sha}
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
        if root.startswith(".claude/") and (HOME / ".claude").is_symlink():
            continue                          # still a link to the share: that history is already on the host
        for r, st in walk(root):
            if stat.S_ISREG(st.st_mode):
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
    lost = [r for r in live if r not in src and r not in prot]
    if len(live) >= 20 and len(lost) * 2 > len(live) and not force:
        st["warning"] = "mirror: %d of %d saved history files are gone from the sandbox; nothing changed (save --force accepts)" % (len(lost), len(live))
        return None
    t, partial, nowt, flushed = 0, False, now().timestamp(), time.monotonic()
    for r in sorted(src):
        if r in prot:                         # the saved copy is not restored yet: a new file must not replace it
            continue
        e, s = files.get(r), sig(HOME / r, src[r])
        if e and not e.get("gone") and e.get("sig") == s:
            continue
        if time.monotonic() > deadline:
            partial = True
            break
        try:
            old = DEST / "mirror" / r
            if e and not e.get("gone"):
                shrink_aside(old, r, src[r].st_size, is_db(old.name))   # history only grows: keep the old copy of a smaller file
            with snapshot(HOME / r) as p:
                h, n = put_file(old, p, stat.S_IMODE(src[r].st_mode))
        except OSError:
            problems.append("history file not copied: " + r)
            continue
        files[r] = {"sig": s, "size": n, "sha": h, "mode": stat.S_IMODE(src[r].st_mode), "gone": None}
        t, dirty = t + 1, True
        if t % 50 == 0 or time.monotonic() - flushed > 5:     # a kill must not leave newer files than the manifest knows
            jsave(mp, man)
            flushed = time.monotonic()
    for r in lost:
        if not files[r].get("gone"):
            files[r]["gone"], dirty = nowt, True
    expire_aside()
    if not st.get("warning"):                 # delete a copy only 7 days after it vanished, and never while a warning is open
        for r in [r for r, v in files.items() if v.get("gone") and r not in prot and nowt - v["gone"] > KEEP_GONE_DAYS * 86400]:
            (DEST / "mirror" / r).unlink(missing_ok=True)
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


def cmd_save(a):
    st = state()
    if not enabled():
        if a.hint:
            hint(st)
        return 0
    lk = lock()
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
    st.update(last=int(time.time()), problems=problems, link=link)
    save_state(st)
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


def restore_archive(force, new_home=False):
    """Newest archive that passes every check goes into HOME. Existing files stay unless force; a differing one
    keeps the saved version in archive/kept-<UTC>/ (the archive is rotated, that folder never). On a new-home restore
    (--new-home, only setup passes it) the saved ~/.claude.json wins over one an installer made (the installer's file is moved aside, an earlier aside file is never overwritten)."""
    arch = archives()
    if not arch:
        return None
    for m, j in arch:
        try:
            load_archive(m, j)
        except (ValueError, OSError, tarfile.TarError) as e:
            print("Backup copy %s is not usable (%s), trying the next one." % (m.name[9:25], e), file=sys.stderr)
            continue
        done, kept, errs, differ = 0, 0, 0, []
        link_claude()
        shared = (HOME / ".claude").is_symlink()
        with tarfile.open(DEST / "archive" / j["tar"]) as t:
            for ti in t:
                try:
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
    for r, v in sorted(files.items()):
        if (only is not None and r not in only) or (pos and r <= pos) or not isinstance(v, dict):
            continue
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
            if os.path.lexists(p) and not force:
                kept += 1
                if p.is_symlink() or not p.is_file() or file_sha(p) != file_sha(src):
                    keep_aside(src, r)
                    differ.append(r)
            else:
                put_file(p, src, final_mode(r, False, int(v.get("mode", 0o600))), want)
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
    return 0 if ok else 1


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
    if (HOME / ".claude").is_symlink():
        print("  Claude history is on the share (~/Maude/.claude), not in this backup.")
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
    a = ap.parse_args(argv)
    global _kept
    _kept = None
    try:
        return {"save": cmd_save, "restore": cmd_restore, "status": cmd_status}[a.cmd](a)
    except KeyboardInterrupt:
        return 1
    except Exception as e:                    # best effort: one short line, no traceback
        print("Backup stopped: %s (%s)" % (type(e).__name__, getattr(e, "strerror", None) or "see 'maude backup status'"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
