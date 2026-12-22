#!/usr/bin/env bash
# test-bash-fixes.sh - fstab escape, maude delete, checked downloads, failed-part reporting.
# Every home is a mktemp folder; curl is faked. Nothing touches the real home or /etc.
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
suite_header "bash fixes"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT

# ── fstab source (root-bootstrap.sh) ──────────────────────────────
printf '\xef\xbb\xbfC:\\Users\\104523\\My Data\\Maude\r\n' > "$d/hostfolder"
snip=$(sed -n '/^HOST_FOLDER=""$/,/^fi$/p' "$R/light/root-bootstrap.sh"; grep -E '^ +FSTAB_SRC=' "$R/light/root-bootstrap.sh")
( eval "${snip//\/tmp\/maude-hostfolder/$d/hostfolder}"; printf '%s /mnt/x drvfs defaults 0 0\n' "$FSTAB_SRC" > "$d/fstab" )
if command -v findmnt >/dev/null 2>&1; then
    assert_eq "fstab reads back the Windows folder (octal digits, spaces, BOM, CR)" \
        'C:\Users\104523\My Data\Maude' "$(findmnt -F "$d/fstab" -n -r -o SOURCE | sed 's/\\x20/ /g; s/\\x5c/\\/g')"
else
    skip "findmnt not installed"
fi

# ── maude delete ──────────────────────────────────────────────────
h="$d/h"; P="$h/Maude/Projects"
mkdir -p "$P/app" "$P/.deleted/app" "$h/Maude/.claude"
echo old > "$P/.deleted/app/f"; echo new > "$P/app/f"; echo keep > "$h/Maude/.claude/f"
del() { echo yes | HOME="$h" MAUDE_RAW="file://$d/none" bash "$R/light/maude" delete "$1" >"$d/out" 2>&1; }
for bad in '' . .. .deleted ../../.claude 'app/x' 'a\b'; do
    assert_exit_nonzero "delete refuses '$bad'" del "$bad"
done
assert_eq "the share's .claude is untouched" "keep" "$(cat "$h/Maude/.claude/f")"
assert_exit_zero "delete app" del app
mkdir -p "$P/app"; echo third > "$P/app/f"
assert_exit_zero "delete app again" del app
assert_eq "older deleted copy kept" "old" "$(cat "$P/.deleted/app/f")"
assert_eq "both newer copies kept under their own names" "new third" \
    "$(cat "$P"/.deleted/app.*/f | sort | tr '\n' ' ' | sed 's/ $//')"
assert_eq "no rm -rf in delete_project" "0" "$(sed -n '/^delete_project() {/,/^}/p' "$R/light/maude" | grep -c 'rm -rf')"
for bad in . .. .claude; do
    assert_exit_nonzero "open refuses '$bad'" env HOME="$h" MAUDE_RAW="file://$d/none" bash "$R/light/maude" "$bad"
done

# ── checked downloads ─────────────────────────────────────────────
mkdir -p "$d/bin"
cat > "$d/bin/curl" <<'SH'
#!/bin/sh
out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
[ -n "$FAKE_BODY" ] || exit 22
printf '%s\n' "$FAKE_BODY" > "$out"
SH
chmod +x "$d/bin/curl"
page='<html>proxy login</html>'
eval "$(sed -n '/^load_lib() {/,/^}/p' "$R/light/maude")"
ll() { ( PATH="$d/bin:$PATH"; MAUDE_LIB_DIR="$d/lib"; GH_RAW=x; export FAKE_BODY="$1"; load_lib t.sh ); }
assert_exit_nonzero "load_lib rejects a proxy page" ll "$page"
assert_eq "load_lib leaves no file behind" "" "$(ls -A "$d/lib")"
mkdir -p "$d/lib"; echo "$page" > "$d/lib/t.sh"
assert_exit_zero "load_lib replaces a bad cached copy" ll 't_fn() { :; }'
assert_contains "... with the good one" "t_fn" "$(cat "$d/lib/t.sh")"

md() { ( HOME="$d/m"; PATH="$d/bin:$PATH"; export FAKE_BODY="$1"; source "$R/light/lib/refresh-md.sh"; refresh_claude_md ); }
md "$page"
assert_eq "CLAUDE.md: proxy page is not written" "" "$(ls -A "$d/m/.claude")"
md '@MAUDE.md'
assert_eq "CLAUDE.md: template is written" "@MAUDE.md" "$(cat "$d/m/.claude/CLAUDE.md")"

# ── maude update: a failed tool download fails the job ────────────
job=$(sed -n '/^    ( mkdir -p "\$(dirname "\$MAUDE_PY")"$/,/JOUT\[maudepy\]/p' "$R/light/maude" | sed '$s/).*/)/')
uj() { ( HOME="$d/m"; MAUDE_PY="$d/m/bin/maude.py"; ts=1; _fetch_maude_py() { :; }
         eval "_fetch_pplx_tui() { return $1; }; _fetch_backup_tool() { return $2; }"; eval "$job" ); }
assert_exit_zero "all fetched: job succeeds" uj 0 0
assert_exit_nonzero "perplexity-tui failure fails the job" uj 1 0
assert_exit_nonzero "backup tool failure fails the job" uj 0 1

# ── bootstrap: a failed download warns, goes on and is listed ─────
B="$R/light/maude-bootstrap.sh"
{ echo 'set -e'; sed -n '/^FAILED=""$/,/^failed() /p' "$B"; echo 'GH_RAW=x'
  sed -n '/^_sl=/,/^unset _sl$/p' "$B"; sed -n '/^if \[\[ -n "\$FAILED" \]\]/,$p' "$B"; } > "$d/boot.sh"
mkdir -p "$d/m/.claude"; echo mine > "$d/m/.claude/statusline.sh"
out=$(HOME="$d/m" PATH="$d/bin:$PATH" FAKE_BODY="$page" bash "$d/boot.sh" 2>&1); rc=$?
assert_eq "bootstrap reaches the end and exits 1" "1" "$rc"
assert_contains "summary names the part" "these parts failed: statusline.sh" "$out"
assert_contains "... and reaches the end" "User bootstrap complete" "$out"
assert_eq "old statusline.sh kept" "mine" "$(cat "$d/m/.claude/statusline.sh")"
{ echo 'set -e'; sed -n '/^FAILED=""$/,/^failed() /p' "$B"; sed -n '/^    _bun=\$(mktemp)/,/^    rm -f "\$_bun"$/p' "$B"; echo 'echo "F=$FAILED"'; } > "$d/bun.sh"
assert_contains "a failed Bun download is reported" "F= Bun" "$(PATH="$d/bin:$PATH" FAKE_BODY= bash "$d/bun.sh" 2>&1)"
for l in "textual<9' || failed textual" 'kanna-code@0.88.0 || failed kanna-code'; do
    assert_exit_zero "guarded: ${l##* }" grep -qF "${l#textual}" "$B"
done

suite_summary
