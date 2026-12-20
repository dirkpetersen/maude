# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **Active implementation**: `light/` — Maude Light (Windows WSL2 only). This is the only production-ready target today; start here for any user-facing work. The full-appliance code (`scripts/`, `Dockerfile`, `packer/`) is the foundation for the long-term roadmap: macOS support, Linux VM-hosted sandboxes, and Proxmox appliances — but those targets are not yet production. See [`light/CLAUDE.md`](light/CLAUDE.md) for self-contained guidance when working inside `light/`.

## Development Workflow: Agent Delegation (HIGH PRIORITY — standing instruction)

**All code and documentation in this repository must be written by background Sonnet agents and all code changes must be reviewed by a background Fable agent.** This applies every session, not just when the user restates it — including when the orchestrating/main-loop session is itself already running Sonnet.

- **Authoring**: For any non-trivial code or doc change (new/edited `.sh`, `.py`, `.ps1`, `.md`, workflow YAML, etc.), delegate the actual writing to a background agent pinned to Sonnet: `Agent({ description: ..., prompt: <full context — files, line numbers, what to change and why>, model: "sonnet", run_in_background: true })`. Brief it like a colleague with no context on the conversation (per the Agent tool's own guidance) — don't just say "fix the bug," give it the file paths, the root cause, and the specific change.
- **Reviewing**: Before any code change (not docs-only) is presented as complete or committed, run it through a separate background agent pinned to Fable for review: `Agent({ description: ..., prompt: <diff or files to review, what to check for>, model: "fable", run_in_background: true })`. The `fable` alias always means the newest Fable that the installed Claude Code knows, so never pin a version ID; if reviews run on an old Fable, update Claude Code (the alias maps to 5.1 in older builds). The review agent must be a distinct spawn from the authoring agent — an agent must never review its own work — and should look for correctness bugs, security issues, and unrequested scope creep, not just style.
- **Committing (local only) — NO push or release without asking**: Once the Fable review comes back clean — no unresolved findings — commit the change **locally** on `main`. **Never push to GitHub (any branch), create tags, create releases, or dispatch workflows unless the user explicitly says so for that push/release.** Report what is ready and wait for "push" or "release". If the Fable review surfaces real findings, fix them first (Sonnet author → a fresh Fable re-review), and only commit once a review is clean. Follow the repo's usual commit conventions (clear message, `Co-Authored-By` trailer). Direct-to-`main` matches this repo's established practice.
- Do not skip the Fable review step to save time, especially on anything user-facing or production-bound (`light/`). This is the point of the policy, not an optional nicety. The Fable review is the gate: passing it is what authorizes the local commit (pushing still needs the user's explicit go-ahead).
- Use foreground-vs-background judgment as usual: prefer backgrounding both authoring and review agents unless the very next step in the conversation genuinely depends on the result.
- Judgment calls that don't need this ceremony: trivial one-line/config edits, answering questions, pure research/investigation with no code output. When in doubt on a real code or doc change, delegate.

### Test/scratch code safety (HARD RULE — never violate)

**Never write test, scratch, or verification code that runs `rm -rf "$HOME"`, or `rm -rf` on any variable that can expand to a home or other critical path** — including a `HOME` that has been reassigned to a temp dir (e.g. `export HOME=/tmp/x; rm -rf "$HOME"`). The safety guard evaluates the *variable*, sees `$HOME`/critical paths, and blocks the user with a permission prompt. That is unacceptable and must never happen.

- To make a scratch/fake-HOME dir: `d=$(mktemp -d)` and delete it with **`rm -rf "$d"`** — the literal `mktemp` path, never via `$HOME`.
- When a test needs a fake home, set `HOME="$d"` for the test *scope* (subshell/env prefix), but the cleanup must target `"$d"`, never `"$HOME"`.
- Prefer scoping with an env prefix that doesn't reassign the outer shell's HOME: `( HOME="$d"; ...tests... )` then `rm -rf "$d"`.
- This applies to **every subagent too** — include this constraint verbatim in any authoring/review brief where the agent may write or run test harnesses. Review agents in particular tend to write sandbox-HOME harnesses; tell them explicitly to `rm -rf` only a `mktemp` path.
- Same principle for any destructive command (`rm -rf`, `find -delete`, `git clean -fdx`, `chmod -R`): target an explicit `mktemp` path, never a variable that could be a real user path.

## Project Overview

**maude** -- A ready-to-run sandbox appliance for agentic coding, deployable as a VM (VMware/KVM), WSL image, Proxmox appliance, or Docker container. It integrates three upstream projects to create a multi-user Ubuntu environment where users get browser-based terminal access and can rapidly deploy web apps.

**Maude Light** (`light/`) is the current production implementation -- a lightweight WSL2 sandbox that deploys Ubuntu 26.04 (default) or 24.04 (`-Noble` flag) as an isolated distro with a single shared folder to the Windows host. Install with one PowerShell command; no VM or Docker needed.

**Upstream repos** (checked out at `~/gh/`):
- `~/gh/web-term` -- Node.js browser terminal via SSH+tmux (xterm.js frontend)
- `~/gh/appmotel` -- Bash-based PaaS: deploys Python/Node/Go apps as systemd services behind Traefik
- `~/gh/mom` -- Rust setuid tool allowing non-root users to install packages via apt/dnf

## Architecture

### Full Appliance (VM/Docker/WSL image)

```
User browser
    |
    v
Traefik (reverse proxy, HTTP only until maude setup configures a domain)
    |
    +-- web-term  (Node.js, deployed by appmotel, browser terminal)
    +-- user apps (deployed via appmotel)

Each user -> separate Linux account (JIT-created via maude-adduser)
appmotel  -> manages Traefik + app systemd services
mom       -> setuid binary, lets non-root users install packages
```

### Maude Light (WSL2 sandbox)

```
Windows host
    |
    +-- %LOCALAPPDATA%\Maude\Data\Maude\              <- shared folder (default)
    |       +-- Projects/       <- coding projects (directly used by WSL)
    |       +-- .claude/        <- Claude Code config (symlinked from WSL)
    |       +-- .kanna/         <- kanna web UI data (only .kanna/data is linked from WSL)
    |
    +-- WSL2: Maude (Ubuntu 26.04 default, 24.04 with -Noble)
          +-- ~/Maude/          <- drvfs mount of shared folder
          +-- ~/.claude         -> symlink to ~/Maude/.claude (local folder after maude backup migrate)
          +-- ~/.kanna          is a local dir; ~/.kanna/data -> ~/Maude/.kanna/data (kanna needs a local unix socket)
          +-- ~/bin/            <- user scripts (front of PATH)
          +-- ~/.local/bin/     <- tool binaries (end of PATH)

Automount: disabled (no /mnt/c, /mnt/d)
Only mount: ~/Maude via /etc/fstab drvfs entry
```

The setup script (`setup-wsl-maude.ps1`) bakes packages into a reusable `Ubuntu-<version>-Template` WSL distro (`Ubuntu-26.04-Template` by default, `Ubuntu-24.04-Template` with `-Noble`), then imports it as `Maude`. Teardown + reinstall takes under a minute because the template is kept.

## Commands

### Testing & Linting
```bash
make test           # Runs tests/run-all-tests.sh (discovers all tests/test-*.sh files)
make test-fast      # Run tests, stop on first failure
make lint           # Runs tests/test-scripts-syntax.sh (bash -n, no execution)
bash tests/test-path-setup.sh   # Run a single test file
python tests/win_tui_smoke.py       # Headless check of maude.py Windows mode (needs textual; NOT run by make test)
```

### Writing Tests

Tests live in `tests/test-*.sh`. Source `tests/lib.sh` for shared helpers:

```bash
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
suite_header "My feature"
assert_eq      "description" "expected" "$actual"
assert_contains "description" "needle" "$haystack"
assert_file_exists "description" "/path/to/file"
assert_executable  "description" "/path/to/bin"
assert_exit_zero    "description" some_command --args
assert_exit_nonzero "description" some_command --args
skip "reason"
suite_summary  # prints results; exits non-zero if any FAIL
```

**Gotcha**: use `PASS=$((PASS+1))` not `((PASS++))` — the latter exits non-zero when the value is 0 under `set -e`.

### Building

```bash
# Docker
make build-docker                          # Build Docker image locally
make run-docker                            # Run with ports :3000, :2222, :8080
make push-docker                           # Push to GHCR

# WSL (builds via Docker -- works on Linux/WSL/Mac, same as CI)
make build-wsl                             # Build WSL rootfs tarball
make wsl-import WSL_DISTRO=maude-dev WSL_DIR=C:\maude-dev  # Register in WSL
make wsl-test                              # Smoke tests (PATH, hostname, mom, users group)
make wsl-update-scripts                    # Hot-patch scripts into running WSL distro (seconds)

# VM (requires Packer + KVM or VMware)
make build-vm-kvm UBUNTU_ISO_URL=...       # Outputs .qcow2
make build-vm-vmware UBUNTU_ISO_URL=...    # Outputs .ova
```

### Releasing
```bash
make tag VERSION=v0.2.0    # Creates + pushes git tag -> triggers CI release workflow
```

## Development Workflow Tiers

- **Tier 1 -- Unit tests (instant)**: `make test` / `make lint`
- **Tier 2 -- Hot script update (seconds)**: `make wsl-update-scripts` then `make wsl-test`
- **Tier 3 -- Full local build (~3 min)**: `make build-wsl && make wsl-import && make wsl-test`
- **Tier 4 -- Official release (CI only)**: `make tag VERSION=vX.Y.Z`

## Deployment Targets & Priority

1. **Maude Light (WSL2)** -- production-ready; single PowerShell command install from GitHub
2. **VM (VMware + KVM)** -- built with Packer, outputs `.ova` and `.qcow2`
3. **WSL image** -- full appliance variant; manual-only (`build-wsl.yml` dispatch), not currently built
4. **Docker** -- `ghcr.io/dirkpetersen/maude:latest`
5. **Proxmox appliance** -- lower priority

## Key Design Constraints

- **WSL detection**: `[ -f /proc/sys/fs/binfmt_misc/WSLInterop ]` -- when true, Traefik binds to `127.0.0.1` only
- **No TLS initially**: HTTP only until `maude setup` configures a domain (ACME handled by appmotel/Traefik)
- **No Azure AD yet**: Authentication is deferred; web-term uses SSH password auth
- **No containers**: appmotel deploys Python, Node.js, and Go apps only (Rust support deferred)
- **PowerShell install uses `curl.exe`** (not `curl`, which aliases to `Invoke-WebRequest`); `iex` may be blocked by antivirus on corporate machines
- **Line endings**: `.gitattributes` enforces LF for all text, CRLF for `.ps1` files only. PowerShell still re-adds CRLF when piping to external processes — use base64 encode/decode to work around this
- MIT licensed

## Maude Light -- Script Pipeline

The `light/` directory contains the WSL2 sandbox implementation:

| Script | Runs as | Purpose |
|--------|---------|---------|
| `setup-wsl-maude.ps1` | Admin (PowerShell) | 7-step orchestrator: WSL, WT, host folder, template, import, bootstrap |
| `teardown-wsl-maude.ps1` | PowerShell (self-elevates) | Unregister distro, remove WT profile + shortcut, optionally remove template |
| `root-bootstrap.sh` | root (inside WSL) | User creation, wsl.conf, fstab mount, mom-inst (.deb), PATH, welcome stub + user-owned welcome copy, Claude Code |
| `dev-mode.sh` | root (inside WSL) | Opt-in dev mode: standard WSL behavior (Windows drives, interop, Windows PATH) + sudo with password for the Maude user; removes sandbox isolation |
| `add-user.sh` + `add-user.ps1` | root (inside WSL) / PowerShell (normal user) | Opt-in second Linux user in the same distro (`add-user.ps1 -UserName dp`): sudo with password, Windows drives mounted for that user only (`uid/gid/umask=077` fstab lines), plus a static "Ubuntu (<VERSION_ID>)" Windows Terminal profile. `wsl.conf` is not changed |
| `maude-backup.py` | maude user (inside WSL) | Stdlib Python backup tool (`maude backup save/restore/status/migrate/forget-old/timer`) for the dotfolders; writes only to the mounted, marked folder `/mnt/maude-backup` (set up by `enable-backup.sh` / `enable-backup.ps1`); fetched like `perplexity-tui.py`. See `light/CLAUDE.md` and `design/plan.md` section 3 |
| `maude-bootstrap.sh` | maude user (inside WSL) | shell settings, AWS CLI, Node.js (`lib/dev-setup.sh`), `~/bin/claude` (`claude.sh`), Bun, kanna-code, skills, reviewer CLIs (Codex, OpenCode, Grok — see `docs/multi-cli-reviewers.md`), Kiro CLI + Crush (`lib/cli-tools.sh`), Claude Code config |
| `lib/*.sh` | maude user (inside WSL) | Sourced helpers fetched at runtime: `cli-tools.sh` (Kiro CLI + Crush install-if-missing, `link_kiro_skills`), `llm-mode.sh` (credential-mode detection, must be sourced first), `codex.sh`/`grok.sh`/`opencode.sh` (reviewer CLI install + config), `pplx.sh` (`update_pplx`: Perplexity search CLI `pplx`, a tool for the agents, not an agent; official installer, `pplx update`), `kanna.sh`, `ensure-tools.sh`, `refresh-md.sh`, `update-skills.sh`. Canonical reviewer skills live at repo-root `.claude/skills/{codex,grok,opencode}/SKILL.md` |
| `lib/kiro-gateway.sh` | maude user (inside WSL) | `update_kiro_gateway`: user-level install of the third-party kiro-gateway (AGPL-3.0) for the Claude Code provider AWS Kiro: uv (pinned 0.13.9, SHA-256) or an existing uv, Python 3.14 via `uv python install`, the repo at one pinned commit (`git rev-parse` checked) in `~/.local/share/maude/kiro-gateway`, `uv sync --frozen --no-dev --no-install-project`, and the tiktoken `cl100k_base` vocabulary downloaded once with a SHA-256 check into `tiktoken-cache/` (so the running gateway makes no non-AWS request). Tested by `tests/test-kiro-gateway.sh` |
| `maude` | maude user (inside WSL) | CLI launcher: creates projects, inits git, launches Claude Code (`maude <name>`, `maude list`, `maude delete`, `maude web`, `maude tui`, `maude github`, `maude update`) |
| `maude.py` | maude user (inside WSL) | Textual TUI — always launched via `maude tui`, downloaded fresh from GitHub daily (stamp: `~/.maude-tui-last-update`). Also runs natively on Windows inside `maude.exe` (guarded by `IS_WIN`; Windows mode, red logo, caption "running outside the sandbox" only when the `Maude` WSL distro is registered (`mx.has_sandbox()`), none without a sandbox; `MaudeApp(select=<folder>, model=)` preselects an outside folder and shows a red warning bar; project list = outside-sandbox projects from `HKCU\Software\Maude\Projects` first, then share projects; third column "Features" = `GitHub`/`No Sandbox` plus the tag (`Home`, nothing for Work, `Untagged`); see `docs/windows-exe.md`) |
| `maude_exe.py` | Windows (native) | Stdlib-only launcher packed with `maude.py` into `maude.exe` by PyInstaller (`--onefile`, CI: `build-maude-exe.yml`). Copies itself to `%USERPROFILE%\.local\bin`, adds HKCU "Open in Maude" Explorer entries, routes folders inside the share into the sandbox; a folder outside the share (no flag, what the menu passes) starts the Windows TUI with that folder preselected and a warning, no y/N question (`--windows` launches Claude directly); no arg = TUI in Windows mode. Pure helpers tested by `tests/test-maude-exe.sh`; see `docs/windows-exe.md` `maude.exe` saves the console window placement (size, position, maximized) to `~/.maude/window.json` when the TUI ends and restores it at the next TUI start (`save_window`/`restore_window`; conhost or the Windows Terminal window that owns the console; only when Maude is alone in its console, so a shared WT window with other tabs is left alone; skipped off-screen or minimized; `MAUDE_NO_WINDOW_RESTORE=1` turns it off). |

Key implementation details:
- **Runtime fetch model**: `maude`, `maude-bootstrap.sh`, and `root-bootstrap.sh` pull `lib/*.sh` (cached into `~/.local/lib/maude/`), `maude.py` (daily), `MAUDE.md` (daily, via `lib/refresh-md.sh`), and `welcome-stub.sh` from `GH_RAW=https://raw.githubusercontent.com/dirkpetersen/maude/main/light` at runtime. `main` is therefore the effective release channel for Maude Light — no tag needed for these files to reach installed sandboxes. `MAUDE_RAW` overrides the base URL (e.g. to test a fork/branch)
- Files are piped into WSL via `Get-Content -Raw | wsl ... bash -c "cat > /tmp/..."` (automount is disabled, so wslpath/cp don't work). Package install scripts use base64 encode/decode to avoid PowerShell CRLF corruption when piping
- `/tmp` is cleared on `wsl --terminate` -- files must be re-piped after restart (step 6 re-pipes maude-bootstrap.sh)
- Windows Terminal auto-generates profiles with `source=Microsoft.WSL` -- can't delete them, must hide with pre-hidden stubs
- WT profile cleanup runs BEFORE self-elevation (elevated process has different `$env:LOCALAPPDATA`)
- `~/.claude` is symlinked to `~/Maude/.claude` so settings persist on the host mount; after the optional, hand-started `maude backup migrate` it is a local folder (marker `.maude-local`) saved by the backup, and the old copy on the share stays untouched (see `docs/backup.md`)
- **Security model**: automount disabled + no generic sudo = AI agent can only access the shared `Maude` folder and installed tools; Claude Code runs with `--permission-mode auto`; the sandbox-only Settings box "Skip permission prompts" (off by default) switches it to bypassPermissions. The `~/.claude/yolo-mode` marker is no longer created (an existing file is left alone). Maude starts Claude Code itself on every platform: `claude_launch()` builds the argv and env and runs `~/.local/bin/claude` by full path, never `~/bin/claude` (the Maude script `light/claude.sh` for a hand-run `claude`: environment from `maude.py --claude-env`, `--permission-mode auto` or bypass as Maude does; `maude update` replaces only an old dok wrapper, kept once as `~/bin/claude-wrapper.sh.dok-old`). It copies the wrapper's backend order (custom `ANTHROPIC_BASE_URL`, claude.ai login, Foundry, Bedrock), its per-backend model ids with `[1m]` and the `~/.claude.json` key approval seed. Maude pre-approves Claude Code's "external CLAUDE.md imports" question for each project it opens (owner policy), because Maude's own MAUDE.md and the user's rules live outside the project folder. Permissions: always `--permission-mode auto`; in the sandbox only, with the Settings box "Skip permission prompts for Claude Code (bypassPermissions)" (`claude_bypass` in `~/.maude/settings.json`, off by default) `--permission-mode bypassPermissions` plus `IS_SANDBOX=1` (Kiro has its own box in the sandbox only, "Kiro: allow all actions without asking (permissions.yaml)", `kiro_allow_all`, which manages `~/.kiro/settings/permissions.yaml` with the marker `# managed by maude`; in the sandbox Maude always starts Kiro CLI with `--trust-all-tools` (owner policy), never on Windows/macOS); Claude bypass never on Windows/macOS, never `--dangerously-skip-permissions`.
- **DANGER-ZONE.txt**: copied to `~/Maude/DANGER-ZONE.txt` on the shared host mount; warns users about the AI's unrestricted access to this folder. Auto-restored on each startup if missing
- The `maude` CLI auto-updates Claude Code weekly (stamp file: `~/.claude/.last-update-check`)
- **Sandbox instructions split**: `~/.claude/MAUDE.md` is always overwritten on each `maude` launch (sandbox rules, not user-editable); `~/.claude/CLAUDE.md` is created once if missing and user-owned. `CLAUDE.md` includes sandbox rules via `@MAUDE.md`
- `maude delete <name>` is a soft-delete — moves to `Projects/.deleted/`, not permanent
- `maude <name>` runs `python3 maude.py --open <dir> [--fresh]` (the saved agent, model and thinking level, through `open_project`)

## Maude TUI (`maude tui`)

A Textual-based full-screen TUI which is the default welcome experience for new terminal sessions. Launched by `maude-welcome.sh` on login, by `maude tui`, or in wizard-only mode via `maude github` (`python3 maude.py --github`).

### Layout

```
┌─ Maude ──────────────────────────────────────────────────────────────┐
│  ASCII logo (green)         │  Projects                              │
│  ──────────────             │ ┌────────────────────────────────────┐ │
│  Tips:                      │ │ banana    Modified: Apr 10, 2026   │ │
│   Screen split  Alt+Sh+±    │ │ my-app    Modified: Apr 9, 2026    │ │
│   Share image  drop file    │ │ ...                                │ │
│   Voice  Win+H              │ └────────────────────────────────────┘ │
│  ──────────────             │                                        │
│ Agent  Provider Model  │                                        │
│ ( ) Antigr.. (o) auto  auto │                                        │
│ (o) Claude.. ( ) fable low  │                                        │
│ ( ) Codex    ( ) opus  ...  │                                        │
│ ... (8)      ...       max  │                                        │
│  ──────────────             │                                        │
│ [x] Clear History           │                                        │
│ [ ] Perplexity MCP          │                                        │
│ [x] Autostart               │                                        │
├─────────────────────────────┴────────────────────────────────────────┤
│ [Open Project] [+ New] [Web UI] [Setup Git] [Settings] [CLI]  │
└──────────────────────────────────────────────────────────────────────┘
```

### Key behaviors
- **Open project**: `app.suspend()` → `claude <model> --continue` (fallback: `claude <model> --resume` only if the project has saved sessions, then `claude <model>`) → resume TUI; cursor is restored to the project that was just open. On Windows (`maude.py` `_open_claude` with `mx.has_claude_sessions`) and macOS, `--continue` is passed only when Claude has saved sessions for the folder (`has_claude_sessions()` / `_mac_has_claude_sessions()`; both conservative: long or non-BMP paths, `CLAUDE_CODE_PROJECT_DIR_NAME` set, and errors count as "has sessions"; NFC/NFD forms of the path are tried), so a project without sessions starts Claude once instead of twice (failed `--continue`, then retry). `MAUDE_STEP_TIMING=1` prints per-step `Maude timing:` lines to stderr on the open path (`maude_exe.timed()`), from the TUI and the Explorer menu alike (the separate `MAUDE_TIMING` quits the TUI at first paint).
- **Delete**: confirm modal → soft-delete to `Projects/.deleted/`
- **Project menu and Rename**: right click on a project row (or `m` / Shift+F10) opens `ProjectMenuScreen` (an OptionList near the mouse; Escape closes): Open, Home, Work, Remove Home/Work flag (only when tagged), Rename... (share projects only), Delete. A right click is handled by `ProjectTable` (a `DataTable` subclass: moves the cursor, posts `RightClicked`; the plain DataTable would open the project when the highlighted row is clicked). Home/Work go through `_set_tag` (same path as `t`); Remove flag = `clear_project_tag()` (drops only the tag, agent/provider/model stay). Rename = `rename_project()` (name rules of New project plus no separator, no leading dot, no clash even by case; refused when `.git` is a file): `os.rename`, then Claude Code's `~/.claude/projects/<path with every non-alphanumeric character as ->` dir (`claude_history_names()`, same encoding as `_has_claude_sessions`; never overwritten, on a clash both are kept and Maude warns), the `project-tags.json` record, and `~/.maude/perplexity/<sha256 of the path>.json`. Other agents' history files are not rewritten (message: "Claude Code keeps its history. Other agents start a new session in the renamed folder."). A running agent is not detected (Maude's own TUI is suspended while an agent runs). Outside-sandbox folders are not renamable. Tested by `tests/test-project-menu.sh` and `tests/win_tui_smoke.py`.
- **New project**: modal dialog, spaces auto-replaced with hyphens, git init
- **Web UI**: launches kanna in its own process group with `CLAUDE_EXECUTABLE=$HOME/.local/bin/claude` and the backend env from `plat_claude_env()` (Foundry/Bedrock/login/key, no wrapper). Click again to stop — `SIGTERM` → `SIGKILL` on the group plus `fuser -k 3210/tcp` as a backstop. Refuses to launch without credentials and pops `CredsEntryScreen` as a recovery path
- **Setup Git**: opens `GitSetupWizard`, a 4-step modal for first-run users. Step 1 looks up the GitHub username via `api.github.com/users/<name>` to pre-fill name/email. Step 2 detects/generates an ed25519 SSH key + verifies via `ssh -T git@github.com`. Step 3 detects/generates a GPG key (ed25519 + cv25519 subkey) and round-trips a clearsign to verify. Step 4 sets `git config user.name/email/init.defaultBranch=main`, runs `mom install -y keychain`, and appends a keychain block to `~/.bashrc`. Step 2's SSH key upload is a manual paste flow; step 3 authenticates `gh` (`gh auth login --web`) and uploads the signing key with it. On Windows/macOS the wizard and To Github run natively with SSH signing instead of gpg (OS OpenSSH, no mom/keychain/`.bashrc`); see `light/CLAUDE.md` and `docs/windows-exe.md`
- **Command Line**: exits TUI, returns to shell prompt
- **"Autostart" checkbox** (last of the toggle column): TUI auto-launches by default for every new terminal session. Unchecking the box creates `~/.maude-tui-disabled` (an *opt-out* flag); `maude-welcome.sh` skips the auto-launch when that file is present and shows the text banner instead. `maude tui` is invoked (not `exec`) so the shell survives after TUI exit
- **"Perplexity MCP" checkbox** (hidden since Home/Work: `FEATURES` perplexity is off; the code stays): under Clear History, off by default. State is the flag file `~/.maude-perplexity` (exists = checked). `sync_perplexity()` runs at the start of `open_project()`: checked and connector missing -> `claude mcp add --transport http --scope user perplexity-computer https://www.perplexity.ai/rest/computer/mcp` then `claude mcp login`; exists but not Connected -> login only; unchecked does nothing at project open; unticking the box runs `claude mcp remove --scope user` once (`remove_perplexity()`), so a connector added by hand is never touched while the box was never ticked. The connector is user-scope MCP config in `~/.claude.json`. Failures only print a warning; the project always opens. Tested by `tests/test-perplexity-sync.sh`
- **Home/Work and the pickers** (left column: Agent, Provider, Model; no Thinking column, Maude never passes an effort flag; an old `,effort` suffix in `~/.maude/maude-model` is still read and ignored). Every project is Home or Work (`~/.maude/project-tags.json`, key = real path, record `{tag, agent, provider, model}`; not `projects.json`, which macOS already uses for outside folders). The Projects table has no Home/Work column: the Features column shows the tag as one more feature (`Home`; Work shows nothing; `Untagged` = not chosen yet; `feature_cell()`). Highlighting a project restores the agent, provider and model it was last launched with; the choice is saved when the project is launched (`open_project`, so for the TUI, `--open`, the Explorer menu and `--windows` alike), a picker change alone is not saved, and Open launches the shown pickers. The Claude login of the Settings screen runs in the project folder it was opened for. A pick stays shown (Settings closed, table rebuilt, refused open) until another project is highlighted; only new ticks snap it, with a warning. An untagged project shows what Home or Work allow together; opening it asks Home or Work (`HomeWorkScreen`, Cancel = do not open); `t` changes the tag. New project asks Home or Work with nothing preselected and Create disabled until one is chosen. Delete forgets the record. Agents and providers the ticks of the tag do not allow are greyed out (`allowed_agents`, `allowed_providers`, `provider_block`, `valid_choice`). Providers (`AGENT_PROVIDERS`, alphabetical, Custom, then Own login last, which only Antigravity, Kiro CLI and GitHub Copilot CLI have): Anthropic, Bedrock, AWS Kiro (Claude Code only), Foundry, Fireworks, Google, OpenAI, OpenRouter, Perplexity, xAI, Custom, Own login. A project that has no stored agent gets the first approved agent (`default_choice(tag, usage, custom)`): the first in the Agent column (alphabetical order, strict: the first ticked one; Antigravity is ticked for nothing by default, so Claude Code with the default ticks) that the ticks of the tag allow with at least one provider, credentials not needed. Rule (no detected backend, no saved-key test): when the effective Home/Work ticks equal the built-in defaults (`usage == usage_defaults()`, so a file that holds exactly the defaults counts) and the tag allows Claude Code with Foundry (Work, untagged), the choice is Claude Code + Azure Foundry; otherwise (ticks changed, or Home, where Foundry is not ticked by default) the first allowed agent with its first allowed provider in the Provider column order (default ticks, Home: Claude Code + Anthropic; Anthropic ticked for Work after a change: Claude Code + Anthropic; one other tick changed in Work: Claude Code + Bedrock). AWS Kiro is never picked outside the sandbox. Claude Code, Codex and Grok CLI have no Own login entry: their platform entry (Anthropic, OpenAI, xAI) means saved key first, else the agent's own login (`PLATFORM_LOGIN`, `norm_provider()`, `effective_provider()`; "login" stays the internal launch mode; an old record with provider "login" is read as the platform in `_project_record`). Claude Code + Anthropic counts a key only when "Use this API key" is ticked (`claude_key(ctx)`) or clauderc holds a key, token or base URL; a shell key alone does not count; otherwise it starts in login mode on every platform with no Anthropic variable in the env, and Claude Code asks for /login itself. Codex openai and Grok xai without a saved key also start the own login (no Settings page; their Model column then shows the agent's own list). OpenCode and Crush still need the key. Antigravity, Kiro CLI and GitHub Copilot CLI keep Own login. The credential gate runs `claude auth status` (scrubbed env, `~/.local/bin/claude`, off the UI thread, cached in `_LOGIN_OK`) on every platform and shows only on a clear "not logged in" for provider anthropic/login; Cancel still opens; the Web UI check and `maude web` do the same. With no key for a provider that needs one (not Anthropic for Claude Code, not OpenAI or xAI for Codex or Grok), Open goes to Settings on that provider's page. Never the global last agent (`~/.maude/maude-tool`). New projects and the Home/Work question use it too; `--open` uses it for a tagged record without an agent. Launch (`launch_spec`, `open_project`): the launch is checked again against the ticks and the keys, the environment is scrubbed of every platform variable that is not the provider's (`scrub_env`, `PLATFORM_ENV`), the provider's own variables are added after the scrub, and the Perplexity key is passed only when the tag allows Perplexity. Kiro CLI and Copilot CLI only use their own login. **AWS Kiro** (provider `kiro`, platform `kiro`, Claude Code only, after Bedrock in its provider list, Work only by default, sandbox only, no key file): `kiro_prepare()` (called in `_open_claude`) offers the gateway install (`sandbox_kiro_gateway_install`, `lib/kiro-gateway.sh`), makes sure kiro-cli is installed and logged in (`kiro-cli whoami`, else `kiro_login()`: `kiro-wsl` when Windows interop is on, else the device flow), then `kiro_gateway_ensure()` starts the pinned third-party kiro-gateway (AGPL-3.0; `python main.py --host 127.0.0.1 --port <free>`, env from `kiro_gateway_env()`: random token, `ACP_TRUST_TOOLS=false`, `MCP_DISCOVERY=off`, `TIKTOKEN_CACHE_DIR` = the pre-seeded vocabulary, every other platform scrubbed) or reuses a running one (state `~/.maude/kiro-gateway.json` 0600 = pid, port, token; reuse needs `/proc/<pid>/cmdline` equal to `kiro_gateway_argv(port)`, /health and a token-checked count_tokens; it keeps running between launches because its start takes seconds), and sets `ctx["kiro"]`. Claude Code then gets only `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` (never `ANTHROPIC_API_KEY`), model `claude-auto` (`kiro_model_id`: only a full `claude-*` id passes through), no `[1m]` ids. Claude Code's own tools do not run through the gateway (Kiro answers only). An empty 0600 `.env` in the gateway folder stops its `load_dotenv()` walk. Refused while `kiro_allow_all` is on (`launch_block`, ctx key `kiro_allow_all`). `valid_choice(..., prefer=self._hint)` keeps a Foundry/Bedrock user on that backend in every TUI snap path (a stored choice only; a project without one follows `default_choice`). `maude update` re-runs `update_kiro_gateway` when `.maude-ok` exists. `uv python install` runs with `UV_PYTHON_INSTALL_BIN=0`. Windows/macOS refuse it in `launch_block` ("AWS Kiro works only in the Maude sandbox.", Settings page workhome) before the record is saved, so `default_choice` and the snap skip it natively. Settings > Keys/Auth > AWS Kiro shows a note, no key. Tested by `tests/test-kiro-gateway.sh` (installer with fakes) and `tests/kiro_gateway_check.py` (fake gateway process). Google (platform id `google`, off by default for Home and Work (`USAGE_OFF_BY_DEFAULT`, like the Antigravity agent; saved ticks are never changed and the migration raises a tick only for a platform an existing project already uses), key `~/.maude/keys/google`, variable `GEMINI_API_KEY`; the three variables `GEMINI_API_KEY`, `GOOGLE_API_KEY` and `GOOGLE_GENERATIVE_AI_API_KEY` are scrubbed unless Google is the provider) is a provider of OpenCode (id `google`) and Crush (OpenAI-compatible endpoint `generativelanguage.googleapis.com/v1beta/openai`, not run against a live key); the own login of Antigravity follows the Google tick, like Claude login follows Anthropic. OpenCode, Crush, Codex and Grok use only the selected provider (`_provider_launch`, builders `opencode_launch`/`crush_launch`/`codex_launch`/`grok_launch`): the saved key of that provider is added to the env after `scrub_env` (never in argv, a log or a config file; `OPENCODE_CONFIG_CONTENT` holds `{file:}` references only), Crush gets a Maude-owned `~/.maude/crush/<provider>/crush.json` (0600, dirs 0700, written by `write_launch_files` before the launch; with Model auto it uses the first model of `provider_models`, custom = the custom model), and Codex/Grok login get the scrubbed env only. **Codex with Bedrock/Foundry** (`AGENT_PROVIDERS["Codex"]` = bedrock, foundry, openai, custom, login; `CODEX_CLOUD`, `codex_launch(..., cloud)`, `foundry_openai_url()`): no new key and no config file; the credentials are Claude Code's. Bedrock = built-in provider `amazon-bedrock-runtime` with `-c ...aws.profile="bedrock"` (only when the `[bedrock]` profile exists) and `...aws.region` (clauderc `AWS_REGION`, default us-west-2), the clauderc `AWS_*` values (Windows/macOS) go into the env, SigV4 through the AWS SDK chain. Foundry = provider `maude-foundry` on `ANTHROPIC_FOUNDRY_BASE_URL` with `/anthropic` swapped for `/openai/v1`, `wire_api=responses`, key in `AZURE_OPENAI_API_KEY` (env_key and `env_http_headers` api-key), env only. Model auto = the first model of the provider list (Codex's default model is not on these platforms; Foundry ids are deployment names, extend with `models.json`). `provider_missing` has no key check for them, `_provider_launch` raising ValueError opens Settings on bedrock/foundry. Work only by default (platform ticks). Not run against a live account; see `docs/codex-cloud-providers.md`. A missing key (OpenCode/Codex custom also need the custom key; OpenCode/Crush custom need a model) is refused with the Settings page opened. For these four agents the Model column shows `provider_models(agent, provider)` (custom: the custom model), auto first; Windows uses the same code (Explorer menu and `--windows` go through `headless_open` and `open_project`). Tested by `tests/launch_env_check.py` section E. One-time migration (`migrate_workhome`, marker `projects_migrated`): existing untagged projects get the tag of the Claude backend in use (Foundry/Bedrock = Work, login/Anthropic key = Home) with the saved agent, model and provider, and the ticks are raised so that choice stays allowed: no question, same backend and model. A one-time notice (marker `workhome_notice`) tells the user on all platforms. The old `native_only_approved` restriction is removed. Explorer menu: always the TUI with the folder selected (no question, tagged or not); `--open` / `--windows`: an untagged folder starts the TUI with that folder selected, a tagged folder opens directly. Native rules: Bedrock/Foundry in `provider_missing` count the same merge as `detect_claude_backend` (clauderc plus environment; natively an ambient `[profile bedrock]` alone is not Bedrock); a keyless Custom Anthropic endpoint gets the dummy key (never the claude.ai login); natively the Perplexity key reaches only the Perplexity CLI agent (`launch_keep(..., agent)`); `migrate_workhome` does not mark itself done natively when no backend is detected (macOS Keychain login is invisible), it retries at the next start; macOS project keys are NFC + casefold; New project and Rename share `valid_project_name` (no trailing dot or space, no Windows device names). `docs/macos.md` has the manual start on a clean Mac. The Perplexity MCP checkbox is hidden (`FEATURES` perplexity off everywhere), its code is kept. Tested by `tests/test-workhome.sh`, `tests/test-launch-env.sh` (incl. the Foundry upgrade proof) and `tests/win_tui_smoke.py`.
- **Agent / Provider / Model pickers** (left column). **Agent** (`#agent-select`): `Antigravity`, `Claude Code`, `Codex`, `Crush`, `GitHub Copilot CLI`, `Grok CLI`, `Kiro CLI`, `OpenCode`, `Perplexity CLI` (alphabetical by display name; the default agent of a project with nothing stored is the first one ticked, so Claude Code with the default ticks) (`AGENTS`), saved to `~/.maude/maude-tool` (the legacy `~/.maude-tool` is moved into it once). The column shows `Grok` and `GH Copilot` for the internal names `Grok CLI` and `GitHub Copilot CLI` (`Kiro CLI` is shown as is) (display only; the internal names stay in the files and keys). **Perplexity CLI** (agent, shown `Perplexity`; internal name `Perplexity CLI`, `PPLX_AGENT`): Maude's own chat TUI `light/perplexity-tui.py` (single file, stdlib + textual), not a vendor binary. Provider: only `perplexity` (key `~/.maude/keys/perplexity`, passed as `PERPLEXITY_API_KEY`; the Perplexity platform tick of the project tag decides, as for any key provider; a missing key opens Settings on Keys/Auth Perplexity). Default ticks: the agent and the Perplexity platform are both Work only (`USAGE_WORK_BY_DEFAULT`), so it works in Work projects by default and nowhere in Home (saved ticks are never changed). Models (`maude-models.json`): `sonar`, `sonar-pro`, `sonar-reasoning-pro`, `sonar-deep-research`; auto = `sonar`. Command: `<python> perplexity-tui.py [--model M] [--continue]` (`tool_command`, `pplx_prefix()`: `sys.executable`, or `maude.exe --perplexity-tui` when frozen). It posts the conversation to `https://api.perplexity.ai/chat/completions` (non-streaming; the key only from the environment, never printed; HTTP errors as one line), shows answers as Markdown with the sources, and has `/search <query>` (runs `pplx search web`; `pplx` has no chat command), `/clear`, `/model <id>`, `/help`; Escape or Ctrl+C quits. `--continue` reloads `~/.maude/perplexity/<sha256 of the folder>.json` (dir 0700, file 0600). Delivery: next to `maude.py` (`pplx_tui_path()`: sandbox `~/.local/bin`), fetched by `maude update` (`_fetch_pplx_tui` in `light/maude`) and on first use (`ensure_pplx_tui()`, `fetch_pplx_tui()`: validate, import check, then move); `maude.exe` bundles it (`--add-data` in `build-maude-exe.yml`, run by `maude_exe.run_perplexity_tui`). No weekly update question. Note: Perplexity announced the end of Sonar Chat Completions support (27 Sep 2026) in favour of the Agent API; sync and streaming requests keep working while being reformulated, the endpoint is the constant `API_URL`. Tested by `tests/test-perplexity-tui.sh`. Binaries come from `AGENT_BIN` (built on `AGENT_BINARIES`, shared with the installers; `INSTALL_LABEL` maps an agent to its `mx.TOOL_INSTALL` key: `Grok CLI` -> `Grok`, `GitHub Copilot CLI` -> `Copilot CLI`). Command lines (`tool_command()`): `claude [model] --continue`, `codex [-m M] [resume --last]`, `agy [--model M] [-c]`, `grok [-m M] [-c]`, `kiro-cli chat [--trust-all-tools] [--model M] [--resume]` (the flag in the sandbox only) (if `kiro-cli whoami` fails, `kiro_login()` signs in: in the sandbox with Windows interop on (dev mode) with the browser script `kiro-wsl` (a hand-installed `~/.local/bin/kiro-wsl`, else the pinned, SHA-256 checked copy `~/.local/lib/maude/kiro-wsl-<first 8 of the hash>`); else, or if that fails or on Ctrl+C, with `kiro-cli login --use-device-flow`), `copilot [--model M] [--continue]`, `opencode [--model P/M] [--continue]`, `crush [--model P/M] [--continue]`. Failures stay visible: a normal quit (`NORMAL_QUIT_CODES`: 0, 130, -2, -15, 0xC000013A; `agent_quit_normally()`) never retries or pauses; otherwise `_after_agent()` retries once without the resume flag when one was used (`agent_retry_fresh()`, `RESUME_FALLBACK_AGENTS`, model kept), and only if that run also fails (or no resume flag was used) it stops with "<agent> exited with code N" plus "try Model: auto" when a model was passed, and waits for Enter. Perplexity sync runs only for Claude Code. A missing binary: sandbox offer "<Agent> is not installed. Install it now? [Y/n]" (`sandbox_install_agent()`, runs the lib function from `~/.local/lib/maude`; the sandbox runs `~/.local/bin/<binary>` before PATH for Codex, Antigravity, Grok, Kiro CLI and Copilot, `sandbox_agent_path()`); an installed agent is offered "Check for a <Agent> update? (last checked N days ago | never checked)" at most once per 7 days, in a Yes/No dialog (`AgentUpdateScreen`, Yes focused, Escape = No) shown before the TUI suspends (`agent_update_question()`; the answer goes on as `update_answer`, and the console prompt `[Y/n]` of `offer_agent_update()` stays for the Explorer/`--windows` route) (pure `agent_update_due()`, stamps in `~/.maude/agent-updates.json` = `{"<Agent>": <epoch seconds>}`, written whether the user says yes or no and whether the update works; Claude Code never asks, `maude update` still updates it; `maude update` no longer touches the other seven agents' binaries), Windows `mx.ensure_tool(label)` offers the install (`mx.find_tool` plus a hint only for an agent without an installer entry), macOS `mac_ensure_tool`. **Model** (`#model-select`): a fixed pool of `MODEL_SLOTS` radio buttons relabelled (with `rich.text.Text`, so a label is never parsed as markup) when the agent changes. The first entry is always built-in `auto` (no model flag). Defaults: Claude Code `opus` when nothing is saved (auto there means the wrapper's own default, haiku, only when explicitly picked), every other agent `auto`, also when a saved model is not in the agent's list (`resolve_model()`, `initial_selection()`). Lists: embedded `MODELS_FALLBACK_JSON` (identical to `light/maude-models.json`, checked by `tests/test-models-config.sh`) < `~/.maude/models-default.json` (that file, fetched daily at or after noon by `maybe_update_models()` on a daemon thread started in `on_mount`, `validate_models_bytes()`, atomic write, stamp `~/.maude/models-last-update`, `MAUDE_MODELS_REFRESH=0` disables it; the app keeps one cached copy `self._cfg` and re-reads it only when the refresh wrote a new file) < optional user `~/.maude/models.json` (`"models"` replaces, `"models": []` = auto only, `"extra"` appends). `"version"` must be 1 if present. Entries: `{"label": ..., "id": ...}`; a label must be printable, without `[` or `]`, and is cut to `LABEL_MAX` (9); ids are checked with `fullmatch` (`MODEL_ID_RE`), and for Claude Code only an alias or `claude-*` id (`claude_model_ok()`; never `update`/`default`). `~/.maude/maude-model` is CLAUDE CODE ONLY: `<alias or claude-* id>` (`opus`; an old `,effort` suffix is read and ignored; no file = opus; an EMPTY model field, `,` or `,high`, = Claude Code auto. An already-installed older maude.exe's OPEN_SH rejects an empty model and runs opus, so it never gets `claude auto`; the word `auto` is never written). Other agents' models live in `~/.maude/agent-models.json` (`save_agent_model()`, `recall_model()`, `remember_model()`), restored when switching back. `maude_dir()` / `maude_exe.maude_dir()` create `~/.maude` with mode 0700. `maude.exe` (`OPEN_SH` inside WSL) treats `auto` as no model flag and gives claude only fable/opus/sonnet/haiku/claude-* ids. Pure helpers are tested by `tests/test-ai-tools.sh` and `tests/test-models-config.sh` (both use `tests/maude-extract.py`). On Windows the tip reads `Paste image  Alt+V` instead of `Share image`.
- **Toggles**: one column of one-line checkboxes under the pickers, box left of the label: `Clear History` (`#fresh-context`, fresh=True skips `--continue`), `Perplexity MCP` (`#perplexity`, hidden), `Autostart` (`#autostart`, hidden on Windows).
- **Settings file**: `~/.maude/settings.json` (`load_settings()` / `save_settings(d)`: atomic, mode 0600; loading never touches the file, a corrupt one gives the defaults and is kept as `settings.json.bak` by the next `save_settings`). Layout: the pickers are 17 (Agent), 15 (Provider) and 13 (Model) columns wide (`#pick-row` CSS) with `overflow-y: auto`; at 80x24, 100x30 and 120x30 it scrolls, and `tests/win_tui_smoke.py` (`check_reach`) checks that every picker, every button and the toggles can be reached with Tab, arrows and the mouse there.
- **Work/Home helpers** (`light/maude.py`, pure, used by the TUI and by `--open`; `tests/test-workhome.sh`): per-project `~/.maude/project-tags.json` (`load_projects`, `save_project`, `forget_project`, `project_tag`), the provider matrix (`AGENT_PROVIDERS`, `provider_block`, `allowed_agents`, `allowed_providers`, `valid_choice`), the key scrub (`PLATFORM_ENV`, `scrub_env`) and the tag migration (`detect_claude_backend`, `migrate_tags`).
- **Credential gate**: `CredsEntryScreen` modal blocks TUI startup if no LLM credentials are configured (checks `ANTHROPIC_API_KEY`, `ANTHROPIC_FOUNDRY_API_KEY`, `~/.aws/credentials`, `~/.azure/clauderc`). On Windows/macOS the same screen, **Settings** button and gate exist, but credentials live in `~/.maude/clauderc` (`clauderc_path()`, same format and parser) which Maude loads into every AI tool it starts (`plat_claude_env()`), and the gate never locks out a native claude login: it shows only when `claude auth status` says "not logged in" and nothing is configured, and Cancel still opens the project. The credentials file is written `export K='V'` (bash-safe), Bedrock keys replace only the `[bedrock]` / `[profile bedrock]` sections of `~/.aws/*` (one-time `.maude-bak`), and the wrapper rules apply natively only when `~/.maude/clauderc` exists. The user can paste shell-style `export` lines; the modal parses recognised credential vars (ANTHROPIC_*/CLAUDE_*/AWS_*/AZURE_*) and writes them to `~/.azure/clauderc` (mode 0600). The screen is titled **Settings** (button formerly "Set Creds") and has the tabs **Work/Home** (first; Home and Work ticks per agent and per AI platform, `settings.json` key `"usage"` = `{"agents": {"<agent>": {"home": bool, "work": bool}}, "platforms": {"<id>": ...}}`, ids anthropic, bedrock, foundry, fireworks, openai, openrouter, perplexity, xai, custom; helpers `usage_defaults()`, `load_usage()`, `agent_allowed_in()`, `platform_allowed_in()`; enforced at launch), **Keys/Auth** (platform selector: Anthropic, AWS Bedrock, Azure Foundry as before; Fireworks, Google, OpenAI, OpenRouter, Perplexity, xAI keys in `~/.maude/keys/<id>`, given to the agent whose provider it is at launch), **Custom** (OpenAI- or Anthropic-compatible endpoint) and **Paste**; the gate opens on Keys/Auth, Anthropic; see `light/CLAUDE.md`. Also reachable from the **Settings** bottom-bar button and triggered automatically when the user clicks **Web UI** without credentials Save warns (`tick_warnings()`, `notify(severity="warning")`, never blocks) when an agent is ticked for Home or Work but none of its platforms is, e.g. "Codex is ticked for Work, but none of its platforms are: tick OpenAI for Work."; the greyed agent's tooltip in the project list uses the same sentence. The Work/Home ticks are shared between the sandbox and maude.exe through `<share>/.maude/usage.json`; keys are never shared. The Home/Work tag of a project in the share is shared between the sandbox and maude.exe through `<share>/.maude/tags.json` (keyed by folder name); agent, provider and model stay per machine. Both files live in `<share>/.maude/` (`usage_share_file()` is the one path source; the folder is made only when a file is moved or written, never followed when it is a link). Old `<share>/.maude-usage.json` and `.maude-tags.json` are moved there automatically at the first access (if the move fails the old path stays in use; if both exist the new file wins). On Windows `seed_share()` makes the share folder at start, so maude.exe without a sandbox already leaves the files for a sandbox set up later.
- **Status line**: `~/.claude/statusline.sh` (installed by `maude-bootstrap.sh`) renders Claude Code's status line as `~/cwd  [NN% free]`. The bootstrap merges this into `~/.claude/settings.json` `statusLine.command` while preserving any existing user customisations
- **Exit hint**: after quitting the TUI, prints "Please type menu \<Enter\> to get back to the TUI or type maude help \<Enter\>"
- **Daily update**: `maude.py` self-updates from GitHub once per day, at or after noon local time. Stamp file `~/.maude-tui-last-update` holds today's date in `YYYY-MM-DD` format; the check fires inside `maybe_self_update()` at module entry, before `app.run()`. Downloads are validated (static checks + a subprocess import, written to a temp file then moved; no stamp on failure) and tested by `tests/test-self-update.sh`
- **Foundry model versions**: Settings > Keys/Auth > Azure Foundry box "If a model is not available, try older versions" (`foundry_older_models`, default on). Before a Claude Code or Codex launch with provider foundry (`foundry_prepare` in `open_project`), Maude probes each id of `FOUNDRY_VERSIONS` (newest first) with one tiny request (`foundry_probe`: `api-key` header, no redirects, 5 s each, 10 s in all, a 404 or 400 that clearly says the model or deployment does not exist = missing, only 200 = exists, anything else unknown and retried after 10 minutes) and stores the newest id per family in `~/.maude/foundry-models.json` (0600, bound to a sha256 of URL+key, rechecked after 7 days, also with `MAUDE_NO_UPDATE`). `claude_model_ids` uses it (`[1m]` only for current ids and Sonnet 4.6), `claude_launch` adds `--fallback-model` (up to 3 older ids, Foundry only), Codex Model auto uses it. A user value in clauderc/env wins. Web UI only reads the file. Tested by `tests/test-foundry-models.sh` (fake server); `docs/tui.md`.
- **Update switch**: `MAUDE_NO_UPDATE=1` (non-empty, not `0`) or the file `~/.maude-no-update` turns off every automatic update (weekly `maude update`, weekly Claude Code update, daily `maude.py` / model list / `MAUDE.md` refresh, weekly agent question). `0` overrides the file. No stamp is written; missing files are still fetched; a hand-typed `maude update` and the Update Maude button still run. Helpers: `maude_no_update` (bash, `light/maude`) and `updates_off()` (`light/maude.py`). The file is needed because `/etc/profile.d` (the TUI at login) runs before `~/.bashrc`. The libs job of `maude update` fetches the 12 files in parallel (`--max-time 30`, temp dir, atomic move). Tested by `tests/test-no-update.sh`.
- **Colors**: green logo, dusty-rose accents, warm-grey toggles (overrides Textual's default blue accent on `Checkbox`/`RadioButton`)
- **Dependencies**: `textual` Python package — installed via `pip install textual` in `maude-bootstrap.sh`

## PATH Convention

All users must have `~/bin` at the **front** of PATH and `~/.local/bin` also present. The `maude-path.sh` profile script runs at the **end** of `~/.bashrc` so it executes after tool installers (e.g., Claude Code) that prepend their own paths -- then re-enforces `~/bin` first and deduplicates `~/.local/bin`.

## Image Build Strategy (Full Appliance)

- **Base**: Ubuntu 26.04 (full appliance + Maude Light default) / Ubuntu 24.04 (Maude Light with `-Noble`)
- **Package list**: `packages/ubuntu-packages.yaml` defines all packages baked into the image (also `packages/rhel-packages.yaml` for RPM targets)
- **Package installation during build**: `apt` directly (running as root), not mom
- **mom**: installed via `mom-inst` .deb package for post-boot user package management (old raw binary installs are purged first if present)
- **appmotel + web-term**: pulled from their GitHub releases/repos during image build; no submodules

## First Boot & User Experience (Full Appliance)

1. `first-boot.sh` runs via systemd oneshot (sentinel: `/etc/maude/.first-boot-done`):
   - Installs appmotel, deploys web-term, runs WSL detection, configures firewall
2. User logs in -> `maude setup` wizard prompts for domain/hostname
3. New users: Linux account JIT-created by `maude-adduser` (username regex: `^[a-z][a-z0-9_-]{0,31}$`; system names blocked)

## appmotel Permission Model

Three-tier sudo model:
- `apps` user -> `sudo -u appmotel` -> manages all apps
- `appmotel` user -> `sudo systemctl` -> manages only Traefik system service

Always prefix appmotel CLI calls with `sudo -u appmotel appmo ...`

## Key Runtime Config Files

- `/etc/maude/maude.conf` -- `MAUDE_HOSTNAME`, `MAUDE_BASE_DOMAIN`, `MAUDE_TLS_EMAIL`, `MAUDE_DEPLOY_TARGET`, `MAUDE_VERSION`
- `/etc/mom/mom.conf` -- setuid group + deny list path
- `/etc/mom/deny.list` -- blocked packages (nmap, tcpdump, wireshark, metasploit, etc.)
- `/etc/wsl.conf` -- WSL-specific boot config (hostname, systemd, interop)

## CI/CD Workflows

- **build-wsl.yml** -- Builds WSL rootfs tarball. DISABLED: manual (`workflow_dispatch`) only, because only Maude Light ships today and it does not use this build; re-add the `push` trigger when the full appliance is worked on again
- **build-docker.yml** -- Builds and pushes Docker image to GHCR. DISABLED: manual (`workflow_dispatch`) only, same reason as build-wsl.yml
- **release.yml** -- Triggered on version tags (`v*.*.*`); verifies `light/checksums.txt`, builds `maude.exe` (via `build-maude-exe.yml`), and creates the GitHub Release with `maude.exe` + `maude.exe.sha256` only (no WSL tarball, no Docker image), then dispatches `docs.yml`
- **build-maude-exe.yml** -- Windows runner; on push to main (paths: `light/maude_exe.py`, `light/maude.py`, `tests/win_tui_smoke.py`, the workflow), manual dispatch, or `workflow_call` from release.yml: runs `tests/win_tui_smoke.py`, builds `maude.exe` with PyInstaller (version = tag, else `dev`), smoke-tests `--version`/`--selftest`, uploads it as a workflow artifact (no release asset published by this workflow itself)
- **docs.yml** -- Builds the docs site from `docs/` with Zensical (`zensical.toml`, nav defined there) and deploys to GitHub Pages on push to main (paths: `docs/**`, `zensical.toml`, the workflow, `scripts/docs-set-release.py`) or dispatch (optional `tag` input, default newest release)
- **maude.exe download links in docs (rule)**: always point straight at the asset, `https://github.com/dirkpetersen/maude/releases/download/<tag>/maude.exe` (and `.../maude.exe.sha256`) with link text `Download maude.exe (<tag>)`, never at the releases page. The URLs are real versioned URLs in the markdown (so they also work on GitHub). `docs.yml` runs `scripts/docs-set-release.py <tag> docs` before the build, rewriting them to the newest release tag (the `tag` input if it is strict `vX.Y.Z`, else `gh release view`); `release.yml` job `update-docs` (after `create-release`) runs `gh workflow run docs.yml --ref main -f tag=<tag>`: a release made with `GITHUB_TOKEN` does not trigger other workflows, and `workflow_call` would run on the tag ref, which the `github-pages` environment rejects (main only). Zensical 0.1.3 has no `{{ }}` variables or macros (verified), so do not try one. When adding a new maude.exe link, use exactly that URL/text format so the script matches it.
- New pages under `docs/` must be added to the `nav` in `zensical.toml`.
