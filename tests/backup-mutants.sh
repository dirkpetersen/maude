#!/usr/bin/env bash
# tests/backup-mutants.sh - mutation check for the A6 tests (not part of `make test`: it takes minutes).
# Each mutant removes one protection from a copy of light/maude-backup.py. The tests must then FAIL.
# Usage: bash tests/backup-mutants.sh [kill]     ("kill" also runs the SIGKILL mutant, about 1 minute)
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
bad=0
mutant() {   # name, python replace "old|||new", test (check|kill)
    local name="$1" old="${2%%|||*}" new="${2##*|||}" kind="${3:-check}" out
    python3 - "$REPO/light/maude-backup.py" "$d/m.py" "$old" "$new" <<'PY' || { echo "BAD MUTANT $name (pattern not found)"; bad=1; return; }
import sys
s = open(sys.argv[1]).read()
if s.count(sys.argv[3]) != 1:
    sys.exit(1)
open(sys.argv[2], "w").write(s.replace(sys.argv[3], sys.argv[4]))
PY
    if [[ $kind == kill ]]; then out=$(python3 -I "$REPO/tests/backup_kill.py" "$d/m.py" 5 2>&1); else out=$(python3 -I "$REPO/tests/backup_check.py" "$d/m.py" 2>&1); fi
    local n; n=$(grep -c "  FAIL " <<< "$out" || true)
    if grep -q "  FAIL \|Traceback" <<< "$out"; then echo "caught   $name ($n failing checks: $(grep '  FAIL ' <<< "$out" | head -2 | sed 's/^ *FAIL //' | tr '\n' ';'))"; else echo "SURVIVED $name"; bad=1; fi
}
mutant "no running-agent check"              $'    roots = tuple(os.path.realpath(f) + os.sep for f in folders)|||    return []\n    roots = tuple(os.path.realpath(f) + os.sep for f in folders)'
mutant "half swap is never finished"         $'    out = ""\n    if not os.path.lexists(c) and os.path.islink(old):|||    out = ""\n    if False:'
mutant "half swap always goes forward"       $'if os.path.isdir(new) and not os.path.islink(new) and (new / LOCAL_MARK).is_file():|||if os.path.isdir(new):'
mutant "forget-old without the 14 days"      $'    if now() < day:|||    if False:'
mutant "backup is not verified before the swap" $'    out = []\n    for root in A + M:\n        for r, st in walk(root) if root.startswith(".claude/") else []:|||    return []\n    for root in A + M:\n        for r, st in walk(root) if root.startswith(".claude/") else []:'
mutant "re-created sandbox links to the old copy" $'    c = HOME / ".claude"\n    try:\n        if not jload(DEST / RECORD, {}).get("v") or c.is_symlink():|||    c = HOME / ".claude"\n    try:\n        if True:'
mutant "undo writes into the share"          $'    step("undo")|||    (s / "x").write_text("x")\n    step("undo")'
mutant "a changed source is not copied again" $'        if not changed and scan(src) == snap:|||        if True:'
mutant "copy is not compared by sha256"      $'        if v[0] == stat.S_IFREG and file_sha(os.path.join(dst, rel)) != done[rel][1]:|||        if False:'
mutant "the record is not kept in step"      $'    elif s == "link" and p.exists():\n        p.unlink()|||    elif False:\n        pass'
mutant "an unreadable file is not a blocker" $'        bad += ["%s %s." % (x, msg) for x in r[k][:10]]|||        pass'
if [[ ${1:-} == kill ]]; then
    mutant "first save keeps no restore decision (kill test)" $'        save_state(st)                    # a kill during this first save|||        pass                              # a kill during this first save' kill
    mutant "swap before the copy is marked complete (kill test)" $'            (new / LOCAL_MARK).touch(mode=0o600)         # the copy is complete and compared|||            pass' kill
fi
exit $bad
