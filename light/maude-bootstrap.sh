#!/bin/bash
# maude-bootstrap.sh — Runs as the maude user inside the Maude WSL distro.
# Installs shell settings, AWS CLI, Node.js (lib/dev-setup.sh), the maude launcher, and user-level configuration.
#
# Usage:  maude-bootstrap.sh
set -e

GH_RAW="${MAUDE_RAW:-https://raw.githubusercontent.com/dirkpetersen/maude/main/light}"

echo "=== Maude user bootstrap ==="

# A failed download must not stop the setup (set -e): record it, go on, list it at the end.
FAILED=""
failed() { FAILED+=" $1"; echo "WARNING: $1 failed, continuing."; }

# ── Ensure directories and PATH ──────────────────────────────────────
mkdir -p "$HOME/bin" "$HOME/.local/bin" "$HOME/Maude/Projects"
export PATH="$HOME/bin:$HOME/.local/bin:$PATH"

# ── Install textual (Maude TUI dependency) ───────────────────────────
echo "Installing textual..."
# 8.2.3 crashes the Settings modal as it opens with KeyError
# 'text-area--gutter' (textual#6528); >=8.2.4 fixes that. Rapid clicks on the
# mode buttons could still trigger the same KeyError (or NoMatches) on later
# 8.x until CredsEntryScreen kept its mode panes always mounted (toggled
# by `display`, nothing re-mounted). <9 shields against an unknown future
# major-version break.
pip install --quiet --break-system-packages 'textual>=8.2.4,<9' || failed textual

# ── Source maude shell libraries ──────────────────────────────────────
# Warn-and-continue like update_all: one transient fetch failure (or a
# corporate proxy returning HTML) must not abort the whole bootstrap under
# set -e. Content-validate before sourcing; keep a cached copy if present.
mkdir -p "$HOME/.local/lib/maude"
for _lib in ensure-tools.sh refresh-md.sh update-skills.sh llm-mode.sh codex.sh opencode.sh grok.sh kanna.sh cli-tools.sh pplx.sh kiro-gateway.sh dev-setup.sh; do
    _lib_dst="$HOME/.local/lib/maude/$_lib"
    if curl -fsSL "$GH_RAW/lib/$_lib" -o "$_lib_dst.tmp" 2>/dev/null \
       && grep -q '^[a-z_]*()' "$_lib_dst.tmp"; then
        mv "$_lib_dst.tmp" "$_lib_dst"
    else
        rm -f "$_lib_dst.tmp"
        echo "WARNING: could not fetch lib/$_lib (kept cached copy if any)"
        FAILED+=" lib/$_lib"
    fi
    if [[ -f "$_lib_dst" ]]; then
        # shellcheck source=/dev/null
        . "$_lib_dst" || echo "WARNING: failed to source $_lib"
    fi
done
unset _lib _lib_dst

# ── Shell settings, AWS CLI, Node.js, ~/bin/claude (each step warns and continues) ──
if declare -F dev_setup_all >/dev/null; then dev_setup_all || true; FAILED+="${DEV_SETUP_FAILED:-}"; else failed dev-setup; fi

# ── Install Bun + kanna-code ──────────────────────────────────────────
if ! command -v bun >/dev/null 2>&1; then
    echo "Installing Bun..."
    _bun=$(mktemp)   # not a pipe: without pipefail a failed curl would look like success
    if ! { curl -fsSL https://bun.sh/install -o "$_bun" && head -n1 "$_bun" | grep -q '^#!' && bash "$_bun"; }; then failed Bun; fi
    rm -f "$_bun"
    export BUN_INSTALL="$HOME/.bun"
    export PATH="$BUN_INSTALL/bin:$PATH"
fi
echo "Installing kanna-code..."
# pinned: keep in sync with light/maude KANNA_PKG
bun install -g kanna-code@0.88.0 || failed kanna-code
if declare -F ensure_tool_symlinks >/dev/null; then ensure_tool_symlinks || failed tool-symlinks; fi
echo "Tool symlinks updated in ~/.local/bin"

# ── ~/.claude: a link to the share (round 1 of the backup work) ──────
# ~/.claude stays a link to ~/Maude/.claude for every sandbox, so Claude history stays on the host.
# Nothing is ever deleted here: a link is kept; an empty real folder (an installer made it) is removed with
# rmdir, which fails on content; a real folder with content that carries the marker .maude-local (written by
# the migration of round 2) is the live folder and is kept; any other real folder is moved aside to
# .claude.pre-link-<time>. Without a share folder a real local folder is made.
setup_claude_dir() {
    local c="$HOME/.claude" s="$HOME/Maude/.claude"
    [[ -L "$c" ]] && return 0
    if [[ -d "$s" ]]; then
        if [[ -d "$c" ]]; then
            rmdir "$c" 2>/dev/null || { [[ -f "$c/.maude-local" ]] && return 0; } || true
            [[ -d "$c" ]] && { mv "$c" "$c.pre-link-$(date +%s)" || return 0; }
        fi
        ln -sfn "$s" "$c"
        echo "~/.claude symlinked to ~/Maude/.claude (host-persistent)."
    else
        mkdir -p "$c"
        echo "WARNING: ~/Maude/.claude not found, using local ~/.claude"
    fi
    return 0
}
setup_claude_dir

# ── Backup timer (user level, every 10 minutes) ──────────────────────
# The unit text lives in maude-backup.py (one source; `maude update` installs the same units on older sandboxes). Inert without
# the backup mount (the unit has a condition). A timer only runs while the user manager lives (a terminal is open);
# the save after each agent close and `maude update` cover the rest.
[[ -f "$HOME/.local/bin/maude-backup.py" ]] && python3 "$HOME/.local/bin/maude-backup.py" timer || true

# ── ~/.kanna is a local dir; only ~/.kanna/data links to the host share ──
declare -F ensure_kanna_layout >/dev/null && ensure_kanna_layout || true
# Best-effort: never let a fragile/read-only drvfs mount abort the rest of
# bootstrap under set -e (statusline install, Claude settings, yolo marker...).
declare -F ensure_kanna_ready >/dev/null && { ensure_kanna_ready || true; }

# ── Claude Code: status line (cwd + context-window % free) ───────────
_sl="$HOME/.claude/statusline.sh"
if curl -fsSL "$GH_RAW/statusline.sh" -o "$_sl.tmp" \
   && head -n1 "$_sl.tmp" | grep -q '^#!/bin/bash' && grep -q 'context_window' "$_sl.tmp"; then
    chmod +x "$_sl.tmp"
    mv -f "$_sl.tmp" "$_sl"
    echo "Claude Code: statusline.sh installed."
else
    rm -f "$_sl.tmp"
    failed statusline.sh
fi
unset _sl

# ── Claude Code: settings.json (defaultMode auto + statusLine) ──────
# Merge with jq so existing user customisations are preserved.
SETTINGS="$HOME/.claude/settings.json"
[[ -s "$SETTINGS" ]] || echo '{}' > "$SETTINGS"
jq --arg cmd "$HOME/.claude/statusline.sh" '
    .permissions.defaultMode = "auto"
    | .skipDangerousModePermissionPrompt = true
    | .statusLine = {type: "command", command: $cmd}
' "$SETTINGS" > "$SETTINGS.tmp" && mv "$SETTINGS.tmp" "$SETTINGS"
echo "Claude Code: settings.json updated (defaultMode auto + statusLine)."


# ── Copy Anthropic skills into ~/.claude/skills (via update_skills lib) ─
echo "Cloning Anthropic skills repo..."
if count=$(update_skills); then
    echo "  Copied $count skills."
else
    echo "  WARNING: could not clone skills repo — skipping."
    FAILED+=" skills"
fi
unset count

# ── Install reviewer CLIs (Codex, OpenCode, Grok) + skills ───────────
# Warn-and-continue: a reviewer failing to install
# must never abort the bootstrap.
for _tool in codex opencode grok; do
    echo "Installing ${_tool} CLI + skill..."
    if "update_${_tool}"; then
        echo "  ${_tool} CLI + skill installed."
    else
        echo "  WARNING: ${_tool} install had problems — continuing."
        FAILED+=" ${_tool}"
    fi
done
unset _tool

# ── Install the extra TUI "AI tool" CLIs (Kiro CLI, Crush, Antigravity, Copilot CLI) ───────────
for _tool in kiro crush antigravity copilot; do
    echo "Installing ${_tool} CLI..."
    if "update_${_tool}"; then
        echo "  ${_tool} CLI installed."
    else
        echo "  WARNING: ${_tool} install had problems — continuing."
        FAILED+=" ${_tool}"
    fi
done
unset _tool
# pplx: Perplexity search CLI for the agents (not an agent). The API key is set up later; nothing is set here.
echo "Installing pplx CLI..."
if update_pplx; then echo "  pplx CLI installed."; else failed pplx; fi
link_kiro_skills || echo "  WARNING: could not link ~/.kiro/skills — continuing."

# ── Claude Code: project instructions (MAUDE.md + CLAUDE.md template) ─
# Uses refresh_claude_md() from refresh-md.sh, which validates the download
# and populates the local cache for subsequent project opens.
if declare -F refresh_claude_md >/dev/null; then
    MAUDE_RAW="$GH_RAW" refresh_claude_md || true
else
    echo "WARNING: refresh-md.sh not loaded — MAUDE.md refresh skipped."
fi
if [[ -f "$HOME/.claude/MAUDE.md" && -f "$HOME/.claude/CLAUDE.md" ]]; then
    echo "Claude Code: MAUDE.md installed."
else
    failed MAUDE.md/CLAUDE.md
fi

# ── Ensure key env vars are in ~/.bashrc ─────────────────────────────
for _ev in \
    "export COLORTERM=truecolor" \
    "export PYTHONDONTWRITEBYTECODE=1"; do
    _key=$(echo "$_ev" | sed 's/export //;s/=.*//')
    if ! grep -q "export ${_key}=" "$HOME/.bashrc" 2>/dev/null; then
        printf '\n%s\n' "$_ev" >> "$HOME/.bashrc"
    fi
done
unset _ev _key

# ── Write initial version stamp ──────────────────────────────────────
# 'maude update' will overwrite this with the real commit SHA; 'dev' is
# the right default for a fresh install that hasn't updated yet.
_ver_stamp="$HOME/.local/share/maude/version"
if [[ ! -f "$_ver_stamp" ]]; then
    mkdir -p "$(dirname "$_ver_stamp")"
    printf 'dev\n' > "$_ver_stamp"
fi
unset _ver_stamp
# Everything was just installed: the first weekly 'maude update' is due in 7 days, not at the first start.
_upd_stamp="$HOME/.local/share/maude/.last-maude-update"
[[ -f "$_upd_stamp" ]] || date +%s > "$_upd_stamp"
unset _upd_stamp

if [[ -n "$FAILED" ]]; then
    echo "WARNING: these parts failed:$FAILED"
    echo "'maude update' retries textual, the libraries, kanna-code (needs Bun), statusline.sh, skills and pplx."
    echo "Maude offers to install a missing agent when you open it. MAUDE.md comes back when you open a project."
    echo "Bun, AWS CLI, Node.js and the shell settings: only a reinstall (teardown, then setup) brings them back."
fi
echo "=== User bootstrap complete ==="
[[ -z "$FAILED" ]]   # exit 1 makes setup-wsl-maude.ps1 warn; it goes on
