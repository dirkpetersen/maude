#!/bin/bash
# maude-bootstrap.sh — Runs as the maude user inside the Maude WSL distro.
# Installs dev-station, the maude launcher, and user-level configuration.
#
# Usage:  maude-bootstrap.sh
set -e

GH_RAW="${MAUDE_RAW:-https://raw.githubusercontent.com/dirkpetersen/maude/main/light}"

echo "=== Maude user bootstrap ==="

# ── Ensure directories and PATH ──────────────────────────────────────
mkdir -p "$HOME/bin" "$HOME/.local/bin" "$HOME/Maude/Projects"
export PATH="$HOME/bin:$HOME/.local/bin:$PATH"

# ── Install dev-station (shell-setup, claude-wrapper, nodejs, AWS CLI) ─
# Always pulled fresh from GitHub to pick up latest changes.
# Run without set -e so partial failures don't abort the rest of bootstrap.
echo "Running dev-station installer..."
set +e
curl -fsSL 'https://raw.githubusercontent.com/dirkpetersen/dok/main/scripts/dev-station-install.sh' | bash
set -e

# ── Install textual (Maude TUI dependency) ───────────────────────────
echo "Installing textual..."
# 8.2.3 crashes the Settings modal as it opens with KeyError
# 'text-area--gutter' (textual#6528); >=8.2.4 fixes that. Rapid clicks on the
# mode buttons could still trigger the same KeyError (or NoMatches) on later
# 8.x until CredsEntryScreen kept its mode panes always mounted (toggled
# by `display`, nothing re-mounted). <9 shields against an unknown future
# major-version break.
pip install --quiet --break-system-packages 'textual>=8.2.4,<9'

# ── Source maude shell libraries ──────────────────────────────────────
# Warn-and-continue like update_all: one transient fetch failure (or a
# corporate proxy returning HTML) must not abort the whole bootstrap under
# set -e. Content-validate before sourcing; keep a cached copy if present.
mkdir -p "$HOME/.local/lib/maude"
for _lib in ensure-tools.sh refresh-md.sh update-skills.sh llm-mode.sh codex.sh opencode.sh grok.sh kanna.sh cli-tools.sh pplx.sh kiro-gateway.sh; do
    _lib_dst="$HOME/.local/lib/maude/$_lib"
    if curl -fsSL "$GH_RAW/lib/$_lib" -o "$_lib_dst.tmp" 2>/dev/null \
       && grep -q '^[a-z_]*()' "$_lib_dst.tmp"; then
        mv "$_lib_dst.tmp" "$_lib_dst"
    else
        rm -f "$_lib_dst.tmp"
        echo "WARNING: could not fetch lib/$_lib (kept cached copy if any)"
    fi
    if [[ -f "$_lib_dst" ]]; then
        # shellcheck source=/dev/null
        . "$_lib_dst" || echo "WARNING: failed to source $_lib"
    fi
done
unset _lib _lib_dst

# ── Install Bun + kanna-code ──────────────────────────────────────────
if ! command -v bun >/dev/null 2>&1; then
    echo "Installing Bun..."
    curl -fsSL https://bun.sh/install | bash
    export BUN_INSTALL="$HOME/.bun"
    export PATH="$BUN_INSTALL/bin:$PATH"
fi
echo "Installing kanna-code..."
# pinned: keep in sync with light/maude KANNA_PKG
bun install -g kanna-code@0.88.0
declare -F ensure_tool_symlinks >/dev/null && ensure_tool_symlinks
echo "Tool symlinks updated in ~/.local/bin"

# ── ~/.claude: link to the share, or a real local folder ─────────────
# Never rm -rf ~/.claude (a real folder can hold restored logins). The link to ~/Maude/.claude stays for an
# existing sandbox. A new sandbox gets a real folder when the backup mount is active (the backup holds it).
# An old share .claude with content is never dropped: with no backup archive the link is kept (the content
# stays in use); with an archive the real folder is used and one line says where the old copy is.
bk_active() { mountpoint -q /mnt/maude-backup 2>/dev/null && [[ -f /mnt/maude-backup/.maude-backup-root ]]; }
bk_archive() { compgen -G "/mnt/maude-backup/archive/settings-*.json" >/dev/null; }
setup_claude_dir() {
    local c="$HOME/.claude" s="$HOME/Maude/.claude" full=0 link=0
    [[ -d "$s" && -n "$(ls -A "$s" 2>/dev/null)" ]] && full=1
    [[ -L "$c" ]] && return 0
    if [[ -d "$s" ]]; then
        if [[ $full == 1 ]]; then { bk_active && bk_archive; } || link=1; else bk_active || link=1; fi
    fi
    if [[ $link == 1 ]]; then
        # move a real folder aside (installers may have made it); never delete it
        [[ -d "$c" ]] && { rmdir "$c" 2>/dev/null || mv "$c" "$c.pre-link-$(date +%s)"; }
        ln -sfn "$s" "$c"
        echo "~/.claude symlinked to ~/Maude/.claude (host-persistent)."
    else
        mkdir -p "$c"
        [[ $full == 1 ]] && echo "~/.claude is local (restored). The old copy stays in ~/Maude/.claude; it is not used."
    fi
    return 0
}
setup_claude_dir

# ── Backup timer (user level, every 10 minutes) ──────────────────────
# Inert without the backup mount: maude-backup.py then exits at once. A timer only runs while the user manager
# lives (a terminal is open); the save after each agent close and `maude update` cover the rest.
ud="$HOME/.config/systemd/user"
mkdir -p "$ud/timers.target.wants"
cat > "$ud/maude-backup.service" <<'UNIT'
[Unit]
Description=Maude backup of settings and history
[Service]
Type=oneshot
Nice=19
IOSchedulingClass=idle
TimeoutStartSec=120
ExecStart=/usr/bin/python3 %h/.local/bin/maude-backup.py save --budget 60 --quiet
UNIT
cat > "$ud/maude-backup.timer" <<'UNIT'
[Unit]
Description=Maude backup every 10 minutes
[Timer]
OnCalendar=*:0/10
Persistent=true
[Install]
WantedBy=timers.target
UNIT
ln -sfn ../maude-backup.timer "$ud/timers.target.wants/maude-backup.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true

# ── ~/.kanna is a local dir; only ~/.kanna/data links to the host share ──
declare -F ensure_kanna_layout >/dev/null && ensure_kanna_layout || true
# Best-effort: never let a fragile/read-only drvfs mount abort the rest of
# bootstrap under set -e (statusline install, Claude settings, yolo marker...).
declare -F ensure_kanna_ready >/dev/null && { ensure_kanna_ready || true; }

# ── Claude Code: status line (cwd + context-window % free) ───────────
curl -fsSL "$GH_RAW/statusline.sh" -o "$HOME/.claude/statusline.sh"
chmod +x "$HOME/.claude/statusline.sh"
echo "Claude Code: statusline.sh installed."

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

# ── YOLO marker: read only by the dok claude wrapper (hand-run `claude`), not by Maude's own launches ───────────────────────
if [[ ! -f "$HOME/.claude/yolo-mode" ]]; then
    echo "Remove this file to disable YOLO mode for Maude" > "$HOME/.claude/yolo-mode"
    echo "Claude Code: yolo-mode marker created."
fi

# ── Copy Anthropic skills into ~/.claude/skills (via update_skills lib) ─
echo "Cloning Anthropic skills repo..."
if count=$(update_skills); then
    echo "  Copied $count skills."
else
    echo "  WARNING: could not clone skills repo — skipping."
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
    fi
done
unset _tool
# pplx: Perplexity search CLI for the agents (not an agent). The API key is set up later; nothing is set here.
echo "Installing pplx CLI..."
if update_pplx; then echo "  pplx CLI installed."; else echo "  WARNING: pplx install had problems, continuing."; fi
link_kiro_skills || echo "  WARNING: could not link ~/.kiro/skills — continuing."

# ── Claude Code: project instructions (MAUDE.md + CLAUDE.md template) ─
# Uses refresh_claude_md() from refresh-md.sh, which validates the download
# and populates the local cache for subsequent project opens.
if declare -F refresh_claude_md >/dev/null; then
    MAUDE_RAW="$GH_RAW" refresh_claude_md
else
    echo "WARNING: refresh-md.sh not loaded — MAUDE.md refresh skipped."
fi
echo "Claude Code: MAUDE.md installed."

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

echo "=== User bootstrap complete ==="
