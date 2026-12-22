#!/usr/bin/env bash
# test-update-lock.sh — 'maude update' single-run lock, package install timeout, job progress
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
suite_header "maude update lock, install timeout, progress"

d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
YELLOW=''; GREEN=''; NC=''

# Pull the helper functions out of light/maude (up to update_all).
src=$(sed -n '/^_wait_jobs() {/,/^update_all() {/p' "$REPO_ROOT/light/maude" | sed '$d')
eval "$src"

# ── Lock: second run refused while the first holds it ───────────────
mkdir -p "$d/home"
out=$( ( HOME="$d/home"
    _update_lock && echo first-ok
    ( _update_lock && echo second-ok ) 2>&1      # same HOME, other open file
    _update_unlock
    _update_lock && echo third-ok ) 2>&1 )
assert_contains "first run takes the lock" "first-ok" "$out"
assert_contains "second run is refused with one line" "Another 'maude update' is already running" "$out"
assert_contains "refusal shows the holder PID" "PID " "$out"
if [[ "$out" == *second-ok* ]]; then fail_msg=1; else fail_msg=0; fi
assert_eq "second run did not start" "0" "$fail_msg"
assert_contains "lock is free after the first ended" "third-ok" "$out"
out=$( ( HOME="$d/home"; _update_lock; ( _update_lock quiet ) 2>&1 ) )
assert_eq "quiet mode prints nothing when refused" "" "$out"

# ── Install timeout: a hung bun is cut off ──────────────────────────
mkdir -p "$d/bin"
printf '#!/bin/sh\nsleep 1000\n' > "$d/bin/bun"; chmod +x "$d/bin/bun"
out=$( ( HOME="$d/home"; PATH="$d/bin:$PATH"; MAUDE_PKG_TIMEOUT=1
    source "$REPO_ROOT/light/lib/opencode.sh"
    s=$SECONDS
    update_opencode 2>&1
    echo "elapsed=$((SECONDS - s))" ) )
assert_contains "timeout is reported as failure" "cli:failed" "$out"
assert_contains "timeout message shown" "timed out after 1 s" "$out"
el=${out##*elapsed=}
[[ "$el" -le 20 ]] && r=ok || r="slow($el)"
assert_eq "hung bun was cut off quickly" "ok" "$r"

# ── Files live in ~/.maude; the old ones are removed ────────────────
fh="$d/fresh"; mkdir -p "$fh" "$d/okbin"
printf '#!/bin/sh\necho "$@" >> "$HOME/bun.log"\n' > "$d/okbin/bun"; chmod +x "$d/okbin/bun"
( HOME="$fh"; PATH="$d/okbin:/usr/bin:/bin"; source "$REPO_ROOT/light/lib/opencode.sh"; update_opencode ) >/dev/null 2>&1
assert_contains "fresh HOME: install really ran" "install -g opencode-ai" "$(cat "$fh/bun.log" 2>/dev/null)"
assert_file_exists "fresh HOME: package lock in ~/.maude" "$fh/.maude/pkg-install.lock"
assert_eq "~/.maude is created 0700" "700" "$(stat -c %a "$fh/.maude")"
: > "$fh/.maude-update.lock"; : > "$fh/.maude-pkg-install.lock"
( exec 7<"$fh/.maude-pkg-install.lock"; flock 7; HOME="$fh"; _remove_old_locks )
assert_eq "old free lock removed" "no" "$([[ -e "$fh/.maude-update.lock" ]] && echo yes || echo no)"
assert_file_exists "old held lock not removed" "$fh/.maude-pkg-install.lock"
( HOME="$fh"; _remove_old_locks )
assert_eq "old lock removed once it is free" "no" "$([[ -e "$fh/.maude-pkg-install.lock" ]] && echo yes || echo no)"
# handover from an older script: fd 8 holds the OLD lock file
out=$( ( HOME="$fh"; exec 8>>"$fh/.maude-update.lock"; flock -n 8; _MAUDE_UPDATE_STAGE2=1
    _update_lock && echo took
    ( _MAUDE_UPDATE_STAGE2=0; _update_lock ) 2>&1
    flock -n "$fh/.maude-update.lock" true && echo old-free ) 2>&1 )
assert_contains "handover: new lock taken" "took" "$out"
assert_contains "handover: second run refused on the new lock" "already running" "$out"
assert_contains "handover: old lock released" "old-free" "$out"

# ── Progress helper (non-TTY) ───────────────────────────────────────
declare -A JPID=() JRC=()
( exit 0 ) & JPID[a]=$!
( sleep 1; exit 0 ) & JPID[b]=$!
( sleep 3; exit 3 ) & JPID[c]=$!
MAUDE_PROGRESS_EVERY=1 _wait_jobs a b c > "$d/prog.txt"   # no $(...): jobs must be our children
out=$(cat "$d/prog.txt")
assert_contains "ok job gets a check line" "✓ a (" "$out"
assert_contains "second ok job gets a check line" "✓ b (" "$out"
assert_contains "failed job gets a cross line" "✗ c failed (" "$out"
assert_contains "still-running line for a long job" "still running" "$out"
assert_eq "JRC slow failing job" "3" "${JRC[c]}"
JPID=(); JRC=()
( exit 0 ) & JPID[a]=$!
( exit 3 ) & JPID[c]=$!
sleep 0.3
MAUDE_PROGRESS_EVERY=1 _wait_jobs a c >/dev/null
assert_eq "JRC ok" "0" "${JRC[a]}"
assert_eq "JRC fail" "3" "${JRC[c]}"

# ── Bun self-update (_update_bun) with a fake bun ───────────────────
bh="$d/bunhome"; mkdir -p "$bh/.bun/bin"
cat > "$bh/.bun/bin/bun" <<'FAKE'
#!/bin/sh
# FAKE_MODE: update (version file changes on upgrade) | same | fail | hang
case "$1" in
  --version) cat "$HOME/ver" ;;
  upgrade)
    case "$FAKE_MODE" in
      update) echo 1.3.0 > "$HOME/ver" ;;
      same) : ;;
      fail) exit 1 ;;
      hang) sleep 1000 ;;
    esac ;;
esac
FAKE
chmod +x "$bh/.bun/bin/bun"
bunrun() { ( HOME="$bh"; FAKE_MODE="$1"; export FAKE_MODE; MAUDE_PKG_TIMEOUT=${2:-30}; echo 1.2.0 > "$bh/ver"; _update_bun ); }
out=$(bunrun update 2>&1); rc=$?
assert_eq "bun: updated -> rc 0" "0" "$rc"
assert_eq "bun: version change reported" "bun:updated (1.2.0 -> 1.3.0)" "$out"
out=$(bunrun same 2>&1); rc=$?
assert_eq "bun: unchanged -> rc 0" "0" "$rc"
assert_eq "bun: already up to date" "bun:already up to date (v1.2.0)" "$out"
out=$(bunrun fail 2>&1); rc=$?
assert_eq "bun: failure -> rc 1" "1" "$rc"
assert_contains "bun: failure reported" "bun upgrade failed (exit code 1)" "$out"
s=$SECONDS
out=$(bunrun hang 1 2>&1); rc=$?
assert_contains "bun: hang is a timeout" "upgrade timed out after 1 s" "$out"
[[ $((SECONDS - s)) -le 20 ]] && r=ok || r=slow
assert_eq "bun: hang cut off quickly" "ok" "$r"
out=$( ( HOME="$d/nobun"; mkdir -p "$HOME"; PATH=/usr/bin:/bin; _update_bun ) 2>&1 )
assert_eq "bun: missing -> skipped quietly" "skipped" "$out"

# ── One-time Gemini cleanup (_remove_gemini_once) ───────────────────
gh="$d/gemhome"; mkdir -p "$gh/.claude/skills/gemini" "$gh/.gemini" "$gh/.local/bin" "$gh/.bun/bin"
printf -- "---\nname: gemini\ndescription: Wield Google's Gemini CLI as a powerful auxiliary tool\n---\nbody\n" > "$gh/.claude/skills/gemini/SKILL.md"
echo keep > "$gh/.gemini/.env"
ln -s "$gh/.bun/bin/gemini" "$gh/.local/bin/gemini"
printf '#!/bin/sh\necho "$@" >> "$HOME/bun.log"\n' > "$gh/.bun/bin/bun"; chmod +x "$gh/.bun/bin/bun"
( HOME="$gh"; _remove_gemini_once )
assert_eq "gemini cleanup: skill removed" "no" "$([[ -e "$gh/.claude/skills/gemini" ]] && echo yes || echo no)"
assert_eq "gemini cleanup: ~/.gemini untouched" "keep" "$(cat "$gh/.gemini/.env")"
assert_eq "gemini cleanup: symlink removed" "no" "$([[ -L "$gh/.local/bin/gemini" ]] && echo yes || echo no)"
assert_eq "gemini cleanup: bun remove -g ran" "remove -g @google/gemini-cli" "$(cat "$gh/bun.log")"
assert_file_exists "gemini cleanup: marker written" "$gh/.maude/gemini-removed"
( HOME="$gh"; _remove_gemini_once )
assert_eq "gemini cleanup: runs once" "1" "$(wc -l < "$gh/bun.log" | tr -d ' ')"
# a user's own gemini skill (no Maude description line) is kept
gu="$d/gemuser"; mkdir -p "$gu/.claude/skills/gemini"; printf -- '---\nname: gemini\n---\nmine\n' > "$gu/.claude/skills/gemini/SKILL.md"
( HOME="$gu"; PATH=/usr/bin:/bin; _remove_gemini_once ) >/dev/null
assert_file_exists "gemini cleanup: user's own skill kept" "$gu/.claude/skills/gemini/SKILL.md"
# a skill dir with user files is never deleted
rm -f "$gh/.maude/gemini-removed"; mkdir -p "$gh/.claude/skills/gemini"
printf -- '---\n' > "$gh/.claude/skills/gemini/SKILL.md"; echo mine > "$gh/.claude/skills/gemini/notes.txt"
( HOME="$gh"; _remove_gemini_once ) >/dev/null
assert_eq "gemini cleanup: user files kept" "mine" "$(cat "$gh/.claude/skills/gemini/notes.txt")"

# ── MAUDE_NO_CLI=1: skill + config only, no installer run ───────────
nh="$d/nocli"; mkdir -p "$nh/bin"
printf '#!/bin/sh\necho "$0 $@" >> "$HOME/tool.log"; exit 0\n' > "$nh/bin/bun"; chmod +x "$nh/bin/bun"
cp "$nh/bin/bun" "$nh/bin/npm"
out=$( ( HOME="$nh"; PATH="$nh/bin:$PATH"; MAUDE_NO_CLI=1; MAUDE_RAW="file://$REPO_ROOT/light"
    source "$REPO_ROOT/light/lib/llm-mode.sh"
    for t in codex grok opencode; do source "$REPO_ROOT/light/lib/$t.sh"; update_$t; done ) 2>&1 )
assert_contains "no-cli: codex says binary not touched" "cli:not touched (updated when you open Codex)" "$out"
assert_contains "no-cli: grok says binary not touched" "cli:not touched (updated when you open Grok)" "$out"
assert_contains "no-cli: opencode says binary not touched" "cli:not touched (updated when you open OpenCode)" "$out"
assert_contains "no-cli: skills still refreshed" "skill:installed (new)" "$out"
assert_eq "no-cli: no installer was run" "no" "$([[ -e "$nh/tool.log" ]] && echo yes || echo no)"

suite_summary
