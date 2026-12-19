# Roadmap

This page shows where Maude goes next. It has two kinds of content.
Items marked DECIDED are decisions of the project owner.
Items marked PROPOSAL are ideas that are not agreed yet.

Status words: Released, In progress, Planned, Open question.
This page gives no dates. Phases are in the order of work.
The detailed steps for the backup and the tray app are in [design/plan.md](design/plan.md).

## Goal

One small Windows program in the tray. From it, a user starts coding agents in different places:

- on Windows itself,
- in the local WSL sandbox,
- on any machine reached by SSH,
- on an AWS EC2 instance.

Every place is optional. A place that is not set up shows no errors.

## Where agents run

| Place | Status | What isolates it | What is needed |
|-------|--------|------------------|----------------|
| Windows native | Released | Nothing. The agent has the full rights of the Windows user. | `maude.exe`. Git and GitHub CLI are offered per user. |
| WSL sandbox (Maude Light) | Released | Own WSL distro. Only the shared folder is mounted. | WSL2 and the setup script in `light/`. |
| SSH host | Planned | Nothing from Maude. The agent has all rights of the remote user. | An SSH login to the host. |
| EC2 instance | Planned | A dedicated instance for one user. | An AWS account and the AWS CLI with a profile. |

The first two rows exist in the present code. See `docs/windows-exe.md` and `light/CLAUDE.md`.
The last two rows do not exist yet.

## Rules for all phases

- No secret leaves the machine without a question to the user.
- Nothing is installed on a remote host without a yes.
- Every download is checked with SHA-256.
- A place that is not set up shows no errors.

## What stays where

DECIDED by the owner:

- Keys, logins and settings stay in the normal dotfolders, with the defaults of each agent.
  No database and no special password store.
- The dotfolders of the sandbox are backed up to the host, so the sandbox can be deleted and created again quickly.
  This replaces the older rule that credentials never leave the sandbox.
- `~/.claude` is no longer a link to the shared folder. It is a normal folder in the sandbox and part of the backup.
- The backup contains `~/.ssh` and `~/.gnupg`, so a new sandbox needs no new keys on GitHub.
- A remote host (SSH, EC2) gets nothing from this backup. The user signs in there. On EC2, the instance role is used.
- Kept per place: the agent, provider and model last used for each project.
- The Home and Work rules are part of Maude, so they also apply on a remote host. Each host has its own ticks and tags.
- Shared live between the host and the sandbox: the projects, and the Home and Work ticks and project tags
  (`<share>/.maude/usage.json` and `<share>/.maude/tags.json`).

### Backup of the dotfolders

Status: Planned. DECIDED: it is built before the tray app. The details are a PROPOSAL.

- Why not links: some agents keep SQLite files, and these are not reliable on a linked Windows folder.
- What: a fixed list, without programs and caches. Agents (`~/.claude`, `~/.claude.json`, Codex, Grok, Kiro, OpenCode,
  Gemini and others), keys and settings (`~/.maude`, `~/.azure`, `~/.aws`), Git and SSH (`~/.gitconfig`, `~/.ssh`,
  `~/.gnupg`). To be checked: the exact folders of each agent.
- Where: a folder of its own on the local disk, `%LOCALAPPDATA%\Maude\Home` on Windows. Never in OneDrive or iCloud,
  and not in the shared folder.
- How, two parts. Logins and settings: one small archive that keeps the Linux file permissions, last three kept.
  Chat history: can be more than 1 GB, so only changed files are copied. SQLite files are saved with the backup
  function of SQLite.
- When: after an agent closes, every 10 minutes when something changed, and before Maude stops or removes the sandbox.
- Restore: during setup, before the agents are installed.
- Limit: programs that run under the same host account can read the backup.

Work needed for `~/.claude`:

- Today `light/maude-bootstrap.sh` links it to `~/Maude/.claude`. An installed sandbox must move to a local folder once:
  copy, check the copy, replace the link, and only then remove the old login file from the shared folder.
- On Windows, Rename in `light/maude.py` moves the chat history of the sandbox through the shared folder. That must change.
- The first backup must exist before the old data in the shared folder is removed.

## Terminal or window

DECIDED: the project list stays in the terminal. It looks and works the same on Windows, in the sandbox and on a
remote host (SSH, EC2). The window of the tray app has no project list.

PROPOSAL for the settings:

- Terminal, in each place: agent, provider and model, API keys and logins.
- Window, Windows only: set up, remove, start and stop the sandbox, shared folder, start at login, updates,
  SSH keys, GitHub login, the list of remote hosts.
- Both: the Home and Work ticks. The file is already shared between Windows and the sandbox.
- For keys, the window has only a button that opens the settings in the terminal.

## Phase 0: release the test-branch work to main

Status: In progress

Work for Maude Light and `maude.exe` is on the branch `test-stage2`. It must go to `main` and into a release.
Before that, these things need a real test:

- Claude sign-in from a project.
- Kiro browser sign-in in dev mode.
- A new `maude.exe` on a real Windows PC.
- The two shared files, now in `<share>/.maude/`.

Pushes and releases happen only when the owner says so.

## Phase 1: tray app

Status: Planned. Building starts when the owner says so.

DECIDED: the tray app is a separate program in Rust, named `maude-tray.exe`. Its source goes in `tray/`.

Why Rust: agents write the code and nobody reads it line by line, so a strict compiler is worth more than simple code.
Rust also fits Windows well and is the language of Astrum.

It has these functions:

- Open Maude.
- Show recent projects.
- Show the sandbox status.
- Set up and remove the sandbox.
- Start and stop the sandbox.
- Check for updates. The download is checked with SHA-256.
- Start at login. This is off by default.

The first version starts the existing `maude.exe` and the existing setup scripts.
The sandbox is optional. Without it, the tray app shows no error.

### Browser bridge

DECIDED: the sandbox can open a web page in the browser of the host, and WSL interop stays off.
With interop on, an agent could start any Windows program with the rights of the Windows user. Interop is set for
the whole distro, not per user, and mounting only `System32` does not help (it contains `cmd.exe` and PowerShell).

PROPOSAL, how it works:

- In the sandbox, `wslview` and `xdg-open` are small scripts of Maude. They write the address to a request file in
  `<share>/.maude/open/`.
- The tray app reads the file, deletes it and opens the default browser. Nothing is started from the sandbox.
- The tray app trusts nothing in the file: one address, a length limit, only `http` and `https`, links are not followed,
  and only a few requests per minute. The address is never passed through a command shell.
- For a new website the tray app shows its name and asks once, because the page opens with the logins of the user.
  The sign-in pages of the supported agents and of GitHub open without a question.
- Addresses of the local network need a yes every time. `localhost` pages of the sandbox (Web UI) are allowed.
- Without the tray app, the script prints the link. Ctrl+click opens it in Windows Terminal.
- The same bridge works on macOS with the menu bar program (phase 6).
- To be tested: the return to `localhost` in the sandbox after a sign-in, for each agent.

### Second Linux user

DECIDED: the sandbox can have a second Linux user who sees the Windows drives. This user needs only the files and
starts no Windows programs, so interop stays off for the whole distro. The Maude user stays isolated.

- Present code: `light/add-user.ps1` does most of this. The drives are mounted at `/mnt/<letter>` and only the second
  user can open them. This user has sudo with a password.
- Planned change: mount the drives in the home folder of the second user (`~/mnt/c`).
- Planned: the tray app can add this user.

DECIDED: after the first version, Rust replaces the PowerShell setup code step by step:

1. Downloads and SHA-256 checks.
2. Import, removal, start and stop of the sandbox (through `wsl.exe`), Windows Terminal profile, shortcut.
3. The part that needs admin rights (switch WSL on). Only this step asks for admin rights.

The PowerShell scripts stay as a fallback until the Rust version has worked on several PCs.
The shell scripts that run inside the sandbox stay as they are.
PROPOSAL: sign the program, and do not add a Windows Defender exclusion. An unsigned program that downloads files,
asks for admin rights and adds an exclusion is likely to be blocked by virus scanners.

## Phase 2: SSH agent and GitHub CLI on Windows

Status: Planned. DECIDED: this is in scope. The details below are a PROPOSAL.

PROPOSAL, SSH agent:

- Use the OpenSSH agent that is part of Windows (service `ssh-agent`).
- The service is often disabled. To enable it, an administrator is needed once.
- Show the state of the service.
- List the loaded keys.
- Add or remove a key.
- Create an ed25519 key if there is none.
- Never read, copy or store a private key.
- Agent forwarding is off by default. A remote root user could use a forwarded agent.

PROPOSAL, GitHub CLI:

- Show the login state.
- Run `gh auth login --web`.
- Upload the SSH public key.
- Clone a repository as a project.
- This works on Windows and on remote hosts.

Present code: the Setup Git wizard in `light/maude.py` already runs natively on Windows.
It uses the Windows OpenSSH tools and only detects the `ssh-agent` service (`ssh-add -l`). It never starts the service.
See "Git, SSH and commit signing" in `docs/windows-exe.md`.
The proposal should reuse that code. Check what can be shared with the tray app.

## Phase 3: remote SSH hosts with Astrum

Status: Planned. DECIDED:

- Maude installs and runs Astrum on every remote host and updates it weekly.
- Maude runs inside Astrum. The user starts Claude Code, Codex and the other agents from Maude, as in the sandbox.
- The built-in agent of Astrum is not used by default. Maude does not set it up and gives it no key.

The flow and the update method below are a PROPOSAL.

About Astrum (https://robert-mcdermott.github.io/astrum/):

- A terminal session manager with tabs, panes and a built-in agent.
- Sessions keep running after a disconnect.
- Written in Rust. License Apache-2.0.
- Version 0.15.0 of 2026-12-09. It is still version 0.x.
- Static Linux builds for x86-64 and ARM64.
- It installs to `~/.local/bin/astrum` without root. The installer checks `SHA256SUMS`.
- It has no native Windows build and no web UI.

PROPOSAL, flow:

1. The tray app takes hosts from `~/.ssh/config`, or a host the user types.
2. It checks the SSH connection. The normal host key check stays on. It is never switched off.
3. After a yes from the user, it installs Astrum and Maude on the host, for that user only.
4. It opens Windows Terminal with `ssh -t <host> ~/.local/bin/astrum`. The first tab shows Maude (an Astrum layout).
   After a disconnect, the next connect shows the same tabs and the agents still run.

PROPOSAL, weekly update:

- Main way: a systemd user timer on the host with `Persistent=true`. It runs `astrum upgrade --fetch`.
  By the Astrum documentation, this installs without a question. Running sessions move to the new version and their shells keep running.
- Fallback for hosts without systemd user services: the tray app checks at connect time when the last check is more than 7 days old.
- Some hosts end user processes at logout. There, `loginctl enable-linger` is needed. It may need admin rights on that host.

Notes:

- Astrum is not a sandbox. An agent there has all rights of that remote user.
- Keys typed in Astrum may be stored in a file that only the user can read.
- A weekly automatic update of a 0.x tool from another project can bring breaking changes.
  Keep the previous binary and show the installed version.

Work needed in Maude for this:

- `light/maude.py` treats every Linux system as the WSL sandbox. A remote host is not a sandbox, so it must be
  its own platform. Without this, Kiro CLI would start with `--trust-all-tools` there, and the setting that
  skips all permission prompts of Claude Code would be available.
- An install script for Maude without the WSL parts (no shared folder, no Windows Terminal, no `mom`).
- To be checked: which installers in `light/lib/` run outside the Maude sandbox.

## Phase 4: EC2 instance

Status: Planned. DECIDED: this is in scope. The details below are a PROPOSAL.

- Use the existing AWS CLI profile of the user.
- Step 1: use an existing instance. List, start, stop and connect by SSH.
- Step 2: create one dedicated instance. First show the instance type, the region and a link to the price. Then ask for a clear yes.
- A dedicated instance per user is the isolation.
- Inbound access: no open port when SSM Session Manager is used. Otherwise SSH only from the address of the user.
- IMDSv2 is required.
- The instance role has only what is needed, for example Bedrock model calls. No copied keys.
- Stop the instance when idle to save cost. Show the running state in the tray.
- Delete an instance only after a confirmation that names the instance.

After creation, the instance is a normal remote host (phase 3).

## Phase 5: Maude Light in Rust as the main software

Status: Planned. DECIDED: the language is Rust. Open question: when.

Today, the TUI is Python with Textual, about 10,000 lines, plus shell and PowerShell scripts.

- Pro: one file, no Python, fast start, the same code on Windows, Linux and macOS.
- Con: a full rewrite, with a long list of tests to port. Textual has mouse support, forms, dialogs and tables built in.
  In Rust (Ratatui), part of that must be added.

Design: two samples of the start screen, in Rust and in Go, are in [design/start-screen](design/start-screen/README.md).
DECIDED: Rust. PROPOSAL: the look of the Go sample is the model (logo, highlighted choices, filled button).

![Start screen, Go sample](design/start-screen/screenshots/go-120x36.png)

PROPOSAL: Maude stays in Python for now. Parts move to Rust when the tray app or a remote host needs them.
The behavior tests are written before the code. A second agent reviews every change.

## Phase 6: sandbox on macOS

Status: Planned. DECIDED: this is in scope, with Lima (https://lima-vm.io). It can start after phase 1.
The details are a PROPOSAL.

Lima runs a Linux virtual machine with the virtualization of macOS 13.5 or later, on Apple and Intel Macs.
License Apache-2.0. It has a template for Ubuntu 26.04.

- Maude downloads a fixed Lima version and checks it with SHA-256.
- It creates a machine `maude` from a template of Maude: Ubuntu 26.04, only `~/Maude` of the Mac is mounted.
- The template must turn off two defaults of the Lima Ubuntu setup: the read-only mount of the whole Mac home folder,
  and full admin rights (sudo without a password) for the Linux user. Agent forwarding stays off.
- The setup scripts in `light/` run inside. The parts only for WSL must be separated first.
- Setup writes a marker file that says what kind of place it is. Maude uses it to tell a sandbox from a remote host.
- The dotfolders use the same backup as on Windows, in a local folder outside iCloud.
- Memory: 4 GB as a start.
- DECIDED: vfkit (https://github.com/crc-org/vfkit) is the fallback if Lima becomes a problem. All code that is
  only for Lima stays in one small part.
- The menu bar program can share the Rust code of the tray app. It needs signing and approval by Apple.
- Not tried yet. A Mac is needed for the tests.

## Long-term targets from the project plan

These targets are older than this roadmap. None is production-ready.

- macOS without a sandbox: a native path exists in the code (see `docs/macos.md`). It is not production-ready.
- Linux VM sandboxes: VMware and KVM images built with Packer.
- Proxmox appliance: lower priority.
- Full multi-user appliance: Ubuntu with web-term, appmotel and Traefik. It is alpha.

## Open questions for the owner

1. SSM or SSH for EC2?
2. May Maude create EC2 instances, or only use existing ones?
3. Should projects be synced to the remote host, or cloned with git? PROPOSAL: git only.
4. Weekly update: unattended, or ask first? Current decision: weekly. PROPOSAL: unattended, with the old binary kept.
