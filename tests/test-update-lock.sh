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
suite_summary
