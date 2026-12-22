# Maude Light

A secure WSL2 sandbox for agentic AI coding. By default, WSL instances mount the entire Windows file system, giving both the user and any AI agent unrestricted access to your documents, files, and everything else on disk. Maude changes that.

Maude creates a single `Maude` subfolder inside `%LOCALAPPDATA%\Maude\Data\Maude` and shares **only** that empty directory with a standard Ubuntu WSL instance. It removes generic `sudo` access (unlike the default Ubuntu configuration) so the user and the AI agent can only run tools that are already installed. New packages can be added through the [`mom`](https://github.com/dirkpetersen/mom) package manager, which supports install, update, and repo refresh — but cannot add arbitrary repositories or run unvetted code. The user decides which files to expose to the AI agent by copying them into the `Maude` folder.

Beyond security, Maude addresses **manageability**: IT departments are often concerned about another OS to manage. Maude is narrow in scope and stores all relevant settings in the `Maude` folder under `%LOCALAPPDATA%`, so the sandbox can be torn down and reinstalled at any time without losing configuration or project data.

Use a TUI

<img width="1094" height="833" alt="image" src="https://github.com/user-attachments/assets/ac27008c-d242-4f43-9fca-7cb3daffd592" />


or a simple CLI
<img width="988" height="466" alt="image" src="https://github.com/user-attachments/assets/4a222cef-227f-49dd-8f4a-9cdfeb14e029" />


## What you get

- **Sandboxed Ubuntu 26.04** (or 24.04 with `-Noble`) — Windows drive automount is disabled; only one folder (`~/Maude`) is shared with the host via drvfs
- **Claude Code with `--permission-mode auto`** — fewer prompts; an optional Settings box skips all permission prompts (sandbox only, off by default)
- **Pre-installed dev tools** — Python, Node.js 24, Go, Rust, build-essential, git, GitHub CLI, ripgrep, and [90+ packages](../packages/ubuntu-packages.yaml)
- **[mom](https://github.com/dirkpetersen/mom)** — install additional system packages without sudo (`mom install <pkg>`)
- **[Claude Code skills](https://github.com/anthropics/skills)** — pdf, docx, xlsx, pptx, and more pre-linked
- **pplx** — command-line client for the Perplexity Search API, a search tool the agents can call (not an agent). Installed on first install and updated by `maude update` (`pplx update`) with the official installer into `~/.local/bin`. It needs your own `PERPLEXITY_API_KEY`; Maude does not set one
- **Project launcher** — `maude project-name` creates a project folder, initializes git, and launches Claude Code
- **Host-persistent storage** — projects live in `~/Maude/Projects` (on the host mount), `~/.claude` is symlinked to `~/Maude/.claude` (or, after `maude backup migrate`, a local folder that the [backup](../docs/backup.md) saves) — all work survives distro removal
- **Fast rebuilds** — packages are baked into a reusable WSL template; teardown + reinstall takes under a minute

## Install

The hard prerequisite for Maude is WSL2 itself. Enabling the WSL Windows feature is the only step that genuinely needs admin — everything else (downloading Ubuntu, building the template, importing the Maude distro, setting up the shared folder, configuring Windows Terminal) is per-user state and runs without elevation.

### If WSL2 is already installed (most modern Windows 10/11)

Open a **non-elevated** PowerShell and run:

```powershell
curl.exe --ssl-no-revoke -fSLo $env:TEMP\setup-wsl-maude.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/setup-wsl-maude.ps1; powershell -ExecutionPolicy Bypass -File $env:TEMP\setup-wsl-maude.ps1
```

The first run takes ~3–5 minutes (downloading Ubuntu and baking in packages — the template build). Future reinstalls reuse the template and complete in ~30 seconds.

> **Tip:** to check if WSL is installed, run `wsl --status` in any PowerShell. If you see version info, you're good. If you see "Windows Subsystem for Linux has no installed distributions" or no command, you need the admin step below.

### If WSL2 is NOT installed yet (rare, admin once)

Open **PowerShell as Administrator** (right-click → "Run as Administrator") and run the admin phase:

```powershell
curl.exe --ssl-no-revoke -fSLo $env:TEMP\setup-wsl-maude.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/setup-wsl-maude.ps1; powershell -ExecutionPolicy Bypass -File $env:TEMP\setup-wsl-maude.ps1 -Admin
```

This installs WSL2, installs Windows Terminal, builds the Ubuntu template, and adds a Windows Defender exclusion for the Maude install path. When it finishes, **close the elevated window** and run the non-elevated user-phase command above to finish setup.

### Reinstall

Just the non-elevated user-phase command — no admin, no UAC.

> **Note:** Use `curl.exe` (not `curl`) — in PowerShell, `curl` is an alias for `Invoke-WebRequest`. Piping via `iex` may be blocked by antivirus on corporate machines; the file-based approach above works reliably everywhere. `--ssl-no-revoke -f` skips the certificate-revocation check that fails behind TLS-inspecting corporate proxies, and makes curl print an error and leave no file when the download fails.

### Install options

| Flag | Phase | Effect |
|------|-------|--------|
| *(default)* | user | `%LOCALAPPDATA%\Maude\Data\Maude` |
| `-Noble` | both | Use Ubuntu 24.04 instead of the default 26.04 |
| `-Admin` | admin | First-time install on a machine where WSL2 isn't yet installed. Required only for the WSL Windows-feature install + Windows Terminal install + Defender exclusion. Once those are present, all subsequent installs run unelevated. |
| `-NoDefenderExclusion` | admin | Don't add the Windows Defender exclusion (use only if your security policy forbids it; user-phase template builds may then hit AV locks) |
| `-Release <tag>` | both | Pin to a tagged release and verify SHA-256 of every downloaded file against `light/checksums.txt` from that tag (see below) |

### Refreshing the template (e.g., new Ubuntu version)

To upgrade from Ubuntu 24.04 to 26.04, or to pick up upstream package changes baked into the template:

```powershell
# 1. Tear down (with -IncludeTemplate to remove the existing template)
... teardown-wsl-maude.ps1 -IncludeTemplate

# 2. User phase rebuilds the template AND imports it as Maude (no admin)
... setup-wsl-maude.ps1 -Noble       # (or omit -Noble for 26.04)
```

### Verified install (recommended for production)

`-Release main` (the default) downloads the latest scripts from `main` without checksum verification. For production, pin to a tagged release:

```powershell
# Add -Admin only if WSL2 itself isn't installed yet:
... setup-wsl-maude.ps1 -Admin -Release v0.4.0

# Otherwise just the user phase:
... setup-wsl-maude.ps1 -Release v0.4.0
```

When `-Release` is anything other than `main`, the script downloads `light/checksums.txt` from that tag and verifies every file's SHA-256 before using it. A mismatch aborts the install.

### What each phase does

**Admin phase** (only when WSL2 isn't yet installed):
1. Install WSL2 and the VM Platform Windows feature
2. Install Windows Terminal (if missing)
3. Build the Ubuntu template: download Ubuntu, bake in all packages from `packages/ubuntu-packages.yaml`
4. Add a permanent Windows Defender exclusion for the Maude install path

**User phase** (default; every install/reinstall, no admin):
1. If the Ubuntu template doesn't exist yet, build it (Store install or Canonical download — per-user, no admin)
2. `wsl --export` the template, `wsl --import` it as `Maude`
3. Run root-level setup (user creation, sandbox isolation, mom, PATH, welcome screen)
4. Create the `Maude` shared folder and pin it to Quick Access
5. Run user-level setup (shell settings, AWS CLI, Node.js (`lib/dev-setup.sh`), `~/bin/claude` (`claude.sh`), Bun, kanna-code, Claude Code skills, maude launcher)
6. Configure the Windows Terminal profile and desktop shortcut

### Disk space

The installer checks free space on C: at startup and prints it in gigabytes:

- **>= 10 GB free** — normal install; the Ubuntu template is kept for fast future reinstalls
- **5--10 GB free** — install proceeds but the template is automatically removed afterward to reclaim space (reinstalls will be slower)
- **< 5 GB free** — warning that Maude may not function properly; you get 10 seconds to press Ctrl+C to cancel before the install continues

## Uninstall

The default teardown runs as your normal user — **no admin/UAC needed**. From any PowerShell:

```powershell
curl.exe --ssl-no-revoke -fSLo $env:TEMP\teardown-wsl-maude.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/teardown-wsl-maude.ps1; powershell -ExecutionPolicy Bypass -File $env:TEMP\teardown-wsl-maude.ps1
```

This removes the Maude distro, Windows Terminal profile, desktop shortcut, and Quick Access pin. The Ubuntu template is kept for fast reinstalls. To remove the template too:

```powershell
... teardown-wsl-maude.ps1 -IncludeTemplate
```

For full machine cleanup (also removes the Windows Defender exclusion the admin phase added — run it as your normal user, it asks for elevation for that step only):

```powershell
... teardown-wsl-maude.ps1 -Admin -IncludeTemplate
```

## Usage

After install, open the **Maude** profile in Windows Terminal (or the desktop shortcut). The TUI launches automatically.

```
  maude tui            Interactive project launcher (auto-launched on login)
  maude project-name   Create or open a coding project
  maude github         Wizard for GitHub identity, SSH/GPG keys, signing
  maude list           Show your projects
  maude delete name    Delete a project (moves to .deleted/)
  maude help           Full usage info

  mom install <pkg>    Install system packages (no sudo needed)
```

Type `menu` at any shell prompt to reopen the TUI. To opt out of TUI auto-launch, uncheck the *Autostart* checkbox in the sidebar.

### Interactive TUI (`maude tui`)

The TUI is a full-screen Textual interface that replaces the command-line workflow for most users.

**Sidebar (left panel)**

| Control | Description |
|---------|-------------|
| *Autostart* checkbox | TUI auto-launch (default ON). Unchecking creates `~/.maude/tui-disabled` so future logins drop straight to the shell with the text banner. |
| *Perplexity MCP* checkbox | Hidden since Home/Work. The code is kept. |
| *Agent installs* | `maude-bootstrap.sh` installs these agents on first install (`maude update` does not touch their binaries; each agent is installed and updated when you open it in the TUI, with a question at most once per 7 days, stamps in `~/.maude/agent-updates.json`; Claude Code is always updated by `maude update`): Codex (`codex`) and Grok (`grok`) through the reviewer libs, Antigravity (`agy`, Google manifest + SHA-512) and GitHub Copilot CLI (`copilot`, official script, no Node needed) through `lib/cli-tools.sh`, next to Kiro CLI and Crush. On Windows (`maude.exe`) and macOS Maude offers the same installs per user when you open a project with a missing agent; see `docs/windows-exe.md`. |
| *Agent*, *Provider*, *Model* radio buttons | *Agent* chooses the tool that opens your projects (`Claude Code` default, `Codex`, `Antigravity`, `Grok CLI`, `Kiro CLI`, `GitHub Copilot CLI`, `OpenCode`, `Crush`, `Perplexity CLI`: a small chat with Perplexity Sonar, needs the Perplexity key). *Provider* is who you sign in with (`Anthropic`, `Bedrock`, `Foundry`, `Fireworks`, `Google`, `OpenAI`, `OpenRouter`, `Perplexity`, `xAI`, `Custom`, and `Own login` for Kiro CLI, GitHub Copilot CLI and Antigravity; Claude Code, Codex and Grok use their own login when no key is saved); agents and providers that the Home or Work ticks of the project do not allow are greyed out. *Model* lists the models of the agent, `auto` first. There is no Thinking column. Each project is Home or Work (press `t` to change it) and remembers its own agent, provider and model. See `docs/tui.md`. |

**Project list (right panel)**

Projects are sorted newest-first by last-modified time. Press **Enter** or click **Open Project** to launch Claude Code for the selected project; the cursor returns to that project when you come back.

**Bottom bar**

| Button | Description |
|--------|-------------|
| Open Project | Launch Claude Code for the selected project |
| + New | Create a new project (spaces become hyphens; git is initialized automatically) |
| Web UI / Stop Web UI | Start or forcefully stop the [kanna](https://github.com/jakemor/kanna) web interface at `http://127.0.0.1:3210`. The kanna process inherits Maude's auth via `CLAUDE_EXECUTABLE=~/bin/claude`. |
| Setup Git(hub) | 4-step wizard for GitHub identity, SSH key, GPG key + commit signing, and final git/keychain config. Also runnable as `maude github`. |
| Settings | Open the Settings modal (formerly "Set Creds"). Four tabs. **Work/Home** (first): ticks for Home and Work, for the AI agents (Antigravity, Claude Code, Codex, Crush, GitHub Copilot, Grok, Kiro, OpenCode) and for the AI platforms (Anthropic, AWS Bedrock, Azure Foundry, Fireworks, Google, OpenAI, OpenRouter, Perplexity, xAI, Custom). By default Claude Code and Codex are ticked for Home and Work; Kiro, GitHub Copilot, Perplexity (agent and platform), AWS Bedrock and Azure Foundry are ticked for Work only; all others for Home only. Ticks you saved are never changed by these defaults. The ticks decide which agents and platforms a Home or Work project may use; they are checked again when an agent starts. **Keys/Auth**: choose a platform, then enter its fields. **Custom**: your own endpoint. **Paste**: `export` lines. Credentials are saved to `~/.azure/clauderc` (mode 0600); the other keys to `~/.maude/anthropic-key`, `~/.maude/opencode-key` and `~/.maude/keys/`, an OpenAI-compatible custom endpoint also to `~/.config/opencode/opencode.json`. |
| Command Line | Exit the TUI and return to the shell prompt |

**Keyboard shortcuts**

| Key | Action |
|-----|--------|
| `Enter` | Open selected project |
| `n` | New project |
| `d` | Delete selected project (soft-delete to `.deleted/`) |
| `q` | Quit to shell |

**Self-update**: `maude tui` downloads a fresh copy of `maude.py` from GitHub once per day, at or after noon local time. The new version takes effect on the next launch.

### Document analysis

Drop files into your `Maude` folder on Windows, then ask Claude to analyze them. Supported formats:

- **PDFs** -- extract text, tables, and structured data
- **Word docs** (.docx) -- read and parse content
- **Spreadsheets** (.xlsx, .csv) -- read, analyze, and compute on data
- **PowerPoint** (.pptx) -- extract text and structure from slides

Claude can summarize, compare multiple documents, extract specific data (names, dates, figures, clauses), identify patterns or inconsistencies, and generate new documents from the analysis. Output files (reports, spreadsheets, presentations) are written to `~/Maude` so you can open them directly on Windows.

Example workflow:
1. Copy your documents into the `Maude` folder on Windows
2. Open the Maude terminal and run `maude my-analysis`
3. Ask Claude: *"Summarize the three PDFs in ~/Maude"* or *"Compare these two contracts and list the differences"*
4. Find the output in your `Maude` folder on Windows

### Web apps & browser

[kanna](https://github.com/jakemor/kanna) provides a web-based UI for Claude Code. WSL2 forwards localhost ports to Windows natively, so kanna is accessible from any Windows browser without enabling interop.

```
maude web
```

This launches kanna and prints a URL (`http://127.0.0.1:3210`). Ctrl+click the link in the terminal to open it in your Windows browser. Kanna data is stored in `~/Maude/.kanna/data` (host-persistent via the shared mount).

### Shared folder

`~/Maude` is mounted from `%LOCALAPPDATA%\Maude\Data\Maude` on your Windows host. Use it to exchange files between Windows and the sandbox — documents, exports, data files, anything you need Claude to read or produce. The folder is pinned to Quick Access in File Explorer for easy access.

### Browser bridge

Sign-ins (Claude, Codex, Kiro, `gh`) reach your Windows browser without copying links. Most sites ask you first (you can choose "Always allow this host"). The sandbox stays isolated: it can only ask Windows to open a web link. New installs have it. For an existing sandbox, run from PowerShell (no admin needed):

```powershell
curl.exe --ssl-no-revoke -fSLo $env:TEMP\enable-bridge.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/enable-bridge.ps1; powershell -ExecutionPolicy Bypass -File $env:TEMP\enable-bridge.ps1
```

Test it inside the sandbox with `xdg-open https://claude.ai`. To remove it, run the same command with `-Remove` at the end. Details: [security](../docs/security.md).

### Updating mom

There is no in-place upgrade path for mom — setup refuses to run on an existing distro, and a teardown + reinstall starts from scratch (picking up the pinned version) — so to upgrade mom in an existing Maude, run this from PowerShell (no admin needed — `wsl -u root` is root inside the distro):

```powershell
wsl -d Maude -u root -e bash -c 'V=0.2.22; . /etc/os-release; T=ubuntu-${VERSION_ID/./}; A=$(dpkg --print-architecture); D=mom-inst_${V}_${T}_${A}.deb; U=https://github.com/dirkpetersen/mom/releases/download/v$V; cd $(mktemp -d) && curl -fsSLO $U/$D && curl -fsSL $U/SHA256SUMS | grep -F $D | sha256sum -c && dpkg -i $D && rm -f $D && mom --version'
```

- Set `V=` to the desired release from https://github.com/dirkpetersen/mom/releases.
- It picks the `.deb` for the distro's Ubuntu version and architecture and verifies the SHA-256 before installing.
- Use `-e`, not `--` — with `--` wsl.exe runs the command through the login shell, which expands `$V`/`$U`/`$D` to empty before bash sees them (curl fails with "URL using bad/illegal format"). The script is single-quoted with no inner double quotes so PowerShell passes it unmodified.

### Dev mode (remove sandbox isolation)

Dev mode sets Maude back to standard WSL behavior. Windows drives are mounted at `/mnt/c` and so on, Windows programs can run, the Windows PATH is added to PATH, and the Maude user gets full `sudo`. Every `sudo` command asks for the user's password, including `reboot` and `shutdown`. The first time you run the script, it asks you to set that password.

**Warning:** If you tick "Skip permission prompts" in Settings, Claude Code runs in bypassPermissions mode. In dev mode the AI agent can read, change and delete files on all your Windows drives. The sudo password does not stop the agent: it runs as the same Linux user, so it can capture the password or use `sudo` right after you did. Treat dev mode as giving the agent root.

Close all open Maude terminals first, because `wsl --terminate Maude` ends every open Maude terminal and running Claude session.

Run this from PowerShell (no admin needed):

```powershell
wsl -d Maude -u root -e bash -c 'd=$(mktemp -d) && curl --max-time 30 -fsSLo $d/dev-mode.sh https://raw.githubusercontent.com/dirkpetersen/maude/main/light/dev-mode.sh && bash $d/dev-mode.sh'; wsl --terminate Maude
```

With the Windows PATH added, Windows commands without a file extension (for example npm shims such as `codex` or `opencode` in `%APPDATA%\npm`) can hide the Linux tools of the same name in `~/.local/bin`. If that happens, set `appendWindowsPath = false` in `/etc/wsl.conf`.

To go back to the isolated sandbox, tear down and reinstall (see Reinstall).

### Second user (your own account in the same distro)

This adds a second Linux user (for example `dp`) to the same Maude distro, and a second Windows Terminal profile "Ubuntu (26.04)" with the Ubuntu logo and colors that opens the distro as that user. The Maude profile and the Maude user do not change. A second user costs no extra memory, because it is the same distro.

The new user gets `sudo`, and `sudo` asks for the user's password. The first time you run the script, it asks you to set that password. Your local Windows drives are mounted at `/mnt/c`, `/mnt/d` and so on for this user only. The `maude` user (the AI agent) gets "permission denied" on these drives. Windows programs still cannot run, because interop stays off for the whole distro.

Do not type this user's password in a Maude terminal. The agent runs there and can see what you type.

Run this from PowerShell (no admin needed). Use `-UserName` to choose another name. The default is your Windows user name.

```powershell
curl.exe --ssl-no-revoke -fSLo $env:TEMP\add-user.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/add-user.ps1; powershell -ExecutionPolicy Bypass -File $env:TEMP\add-user.ps1 -UserName dp
```

Then open the new profile from the Windows Terminal dropdown, or run `wsl -d Maude -u dp --cd ~`. The new user has no Claude Code setup. Install what you need with `sudo`.

## maude.exe (Windows launcher)

`maude.exe` from the GitHub Release runs the Maude TUI in PowerShell (no argument). It lists the projects of the shared Maude folder, and the folders you added with "Open in Maude" (outside the sandbox, shown first, stored in `HKCU\Software\Maude\Projects`). The third column "Features" shows `GitHub` and `No Sandbox`; the logo is red with the caption "running outside the sandbox" (no caption when the Maude sandbox is not installed). Open Project runs the AI tool natively on Windows, outside the sandbox, with normal permission prompts. The PowerShell button opens a PowerShell in the same window (type `exit` to come back to the TUI); quit with `q`. Web UI, Git setup, credentials and update stay in the sandbox. Started from another folder (for example Downloads), it copies itself to `%USERPROFILE%\.local\bin`, adds that folder to the user PATH, and adds "Open in Maude" to the Explorer folder menu (Shift+right-click a folder on Windows 11 if needed). If the chosen AI tool is not installed on Windows, Open Project offers to install it (`Install <Tool> now? [Y/n]`; bun first for OpenCode and Crush) and puts the new bin folders on the PATH. Folders in the shared Maude folder open in the sandbox. For a folder outside it, "Open in Maude" starts the red TUI with that folder preselected and a red warning bar (the AI agents have your full Windows user rights there); nothing starts until you press Enter, and you can still change the model and tool first (`--windows` launches Claude directly). See [docs/windows-exe.md](../docs/windows-exe.md).

## Troubleshooting

### `The argument '...setup-wsl-maude.ps1' to the -File parameter does not exist`

Cause: the download step silently failed, so there was no script for `powershell -File` to run.

Fix: re-run the install command above and read the curl error it prints.

- `schannel` / `CRYPT_E_NO_REVOCATION_CHECK`: your network does TLS inspection and the certificate-revocation check fails. Use `--ssl-no-revoke` (already in the command above).
- Cannot connect: a proxy or firewall blocks `raw.githubusercontent.com`. Try `Invoke-WebRequest https://raw.githubusercontent.com/dirkpetersen/maude/main/light/setup-wsl-maude.ps1 -OutFile $env:TEMP\setup-wsl-maude.ps1` (it uses the system proxy settings), then run `powershell -ExecutionPolicy Bypass -File $env:TEMP\setup-wsl-maude.ps1`.
- No error, but the file vanishes: antivirus removed it. Download to `%USERPROFILE%\Downloads` instead, or ask IT.

### `maude` command prints `value too great for base (error token is "09")`

Symptom (somewhere on a line near `last_s` arithmetic):

```
/home/maude/.local/bin/maude: line 147: 2026-05-09: value too great for base (error token is "09")
Opening project: tui
```

Cause: an old version of the `maude` bash CLI is on disk with a newer `~/.maude-tui-last-update` stamp file. The old CLI used the stamp as a Unix-epoch integer; the newer TUI writes it as `YYYY-MM-DD`, and bash interprets `05` / `09` as octal, which `09` isn't.

Fix — refresh the CLI directly (the running version can't `maude update` past its own arithmetic error):

```bash
curl -fsSL "https://raw.githubusercontent.com/dirkpetersen/maude/main/light/maude?cache=$(date +%s)" \
  -o ~/.local/bin/maude && chmod +x ~/.local/bin/maude
rm -f ~/.maude-tui-last-update
```

Then `maude update` to bring everything else current. (Current versions keep the stamp in `~/.maude/tui-last-update`.)

### Bash login fails with `syntax error near unexpected token 'fi'`

Symptom on every new shell:

```
-bash: /home/maude/.bashrc: line 189: syntax error near unexpected token `fi'
```

Cause: an earlier version of `maude github` step 4 left an orphan `fi` in `~/.bashrc` when stripping the previous keychain block (it stopped at the first `fi` of a nested `if`/`fi` pair).

Fix:

```bash
maude update
```

The current `maude update` runs `python3 ~/.local/bin/maude.py --fix-bashrc`, which scrubs the orphan `fi` and re-emits the sentinel-bracketed keychain block. Idempotent — it does nothing if your `~/.bashrc` is already clean. Open a new terminal afterwards.

### TUI won't auto-launch on login

The TUI auto-launches by default; if it isn't, check whether the opt-out flag exists:

```bash
ls -la ~/.maude/tui-disabled ~/.maude-tui-disabled   # new and old place
```

Delete it (or untick the **Autostart** sidebar checkbox) to re-enable auto-launch. Note: the legacy `~/.maude-tui-autostart` flag is no longer consulted — only `~/.maude/tui-disabled` (or the old `~/.maude-tui-disabled`) matters now.

### Web UI button doesn't start kanna

Click the **Web UI** button again to confirm it's idle. The TUI runs a 1.5s post-launch check and surfaces the kanna log tail in a notification if it died — most causes:

- No LLM credentials configured. Click **Settings** and paste `export ANTHROPIC_API_KEY=…` (or AWS / Foundry / Azure equivalents).
- Port 3210 still held by a previous run. The TUI runs `fuser -k 3210/tcp` before each launch as a backstop, but a wedged kanna from outside the TUI may need `fuser -k 3210/tcp` manually.
- `~/.local/bin/claude` missing. The TUI sets `CLAUDE_EXECUTABLE` to that path and gives kanna Maude's auth environment; install Claude Code (the TUI offers it) if it is gone.

### `mom upgrade` fails with `dpkg: error processing package openssh-server (--configure)`

Maude has no use for an SSH server, but port 22 is often already held by the Windows OpenSSH Server (WSL shares localhost ports), so an `openssh-server` upgrade fails to start `ssh.socket` and leaves dpkg half-configured. New installs mask the SSH units already; on an existing install, run this from PowerShell (no admin needed):

```powershell
wsl -d Maude -u root -e bash -c 'systemctl mask --now ssh.socket ssh.service; dpkg --configure -a'
```

### `gh` upload of GPG key fails with `insufficient OAuth scopes`

`gh auth login` needs the `write:gpg_key` scope. The wizard now requests it automatically; if you authed with an earlier version, click **Re-authenticate** in step 3 and complete the device flow again.

## How it works

```
Windows host
  │
  ├── %LOCALAPPDATA%\Maude\
  │     ├── OS\                                  ← WSL Maude distro (ext4.vhdx)
  │     ├── Template\                            ← Ubuntu template distro
  │     └── Data\
  │           └── Maude\                         ← shared folder (default, has icon)
  │                 ├── Projects/                ← coding projects (directly used by WSL)
  │                 ├── .claude/                 ← Claude Code config (symlinked from WSL)
  │                 └── .kanna/                  ← kanna web UI data (only data/ is linked from WSL)
  │
  └── WSL2: Maude (Ubuntu 26.04, or 24.04 with -Noble)
        ├── ~/Maude/           ← drvfs mount of the shared folder
        │     ├── Projects/    ← coding projects (maude CLI)
        │     ├── .claude/     ← Claude Code config + skills
        │     └── .kanna/      ← kanna web UI data
        ├── ~/.claude          → symlink to ~/Maude/.claude (a local folder after `maude backup migrate`)
        ├── ~/.kanna           local dir; ~/.kanna/data → ~/Maude/.kanna/data
        ├── ~/bin/             ← user scripts (front of PATH)
        └── ~/.local/bin/      ← tool binaries (end of PATH)

  Automount: disabled (no /mnt/c, /mnt/d, etc.)
  Only mount: ~/Maude via /etc/fstab drvfs entry
```

**Why this layout?** `%LOCALAPPDATA%\Maude\Data\Maude` lives under medium-integrity-level `%LOCALAPPDATA%`, where Explorer reliably honours the `desktop.ini` custom-icon mechanism. The earlier `AppData\LocalLow` location was a Low-Integrity-Level folder that quietly rejected the `+S`/`+R` attribute change needed for icons. Teardown only removes `OS\` and `Template\` — the `Data\` subtree is preserved across teardown/reinstall.

## Future: macOS Support

Maude Light could be ported to macOS using [Lima](https://github.com/lima-vm/lima) (lightweight Linux VMs via Apple Virtualization.framework, `brew install lima`). [OrbStack](https://orbstack.dev/) is a polished commercial alternative.

**What changes:**

| Windows (current) | Mac equivalent |
|---|---|
| `setup-wsl-maude.ps1` (PowerShell) | `setup-maude.sh` (bash) |
| `wsl --import` / `--export` | `limactl create` with a YAML config |
| drvfs mount via `/etc/fstab` | Lima `mounts:` config (virtiofs) |
| `wsl.conf` automount=false | Lima default -- no host mounts unless configured |
| Windows Terminal profile + icon | Not needed -- `limactl shell Maude` or alias |
| Desktop `.lnk` shortcut | macOS `.app` bundle or Dock alias (optional) |
| `curl.exe` (not `curl`) | `curl` works natively |
| `%LOCALAPPDATA%` folder detection | `~/Documents` or iCloud Drive detection |

**What stays the same:** `root-bootstrap.sh`, `maude-bootstrap.sh`, the `maude` launcher, the `~/.claude` symlink strategy, `ubuntu-packages.yaml`, and all tooling (Claude Code, mom, skills) run identically inside the Linux VM. The main work is replacing the ~500-line PowerShell orchestrator with a ~200-line bash script that drives Lima instead of WSL.

## Files

| File | Runs as | Purpose |
|------|---------|---------|
| `setup-wsl-maude.ps1` | Two phases (PowerShell) | `-Admin` (elevated): WSL install, distro import, root bootstrap. *(no flag, unelevated)*: host folder, WT profile, shortcut, user bootstrap |
| `teardown-wsl-maude.ps1` | PowerShell (`-Admin` elevates only the Defender step) | Unregister distro, remove WT profile + shortcut, optionally remove template |
| `root-bootstrap.sh` | root (inside WSL) | User creation, wsl.conf, fstab mount, mom, PATH, welcome screen |
| `dev-mode.sh` | root (inside WSL) | Opt-in dev mode: standard WSL behavior + sudo with password; removes sandbox isolation |
| `maude-bootstrap.sh` | maude user (inside WSL) | shell settings, AWS CLI, Node.js (`lib/dev-setup.sh`), `~/bin/claude` (`claude.sh`), Bun, kanna-code, skills, reviewer CLIs (Codex, Grok, OpenCode), Kiro CLI, Crush, Antigravity (`agy`), GitHub Copilot CLI (`copilot`); these agents are updated weekly when you open them in the TUI, not by `maude update`, Claude Code config |
| `maude` | maude user (inside WSL) | CLI launcher: creates projects, inits git, launches Claude Code; warns on suspicious repos |
| `maude.py` | maude user (inside WSL) | Textual TUI: project launcher, model picker, Web UI toggle; self-updates daily at noon |
