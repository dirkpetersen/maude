# Security

## Sandbox mode (WSL2)

Maude runs the AI tool in a separate WSL2 distro named `Maude`.

- **No automount.** The Windows drives (`/mnt/c`, `/mnt/d`) are not mounted.
- **One shared folder.** Only `~/Maude` is mounted from the host. It maps to `%LOCALAPPDATA%\Maude\Data\Maude`, or to a OneDrive folder if you chose that at install. Projects, `.claude` and kanna data are stored there, so they survive a reinstall.
- **No generic `sudo`.** The user and the AI agent can run only tools that are installed. New system packages come through [mom](https://github.com/dirkpetersen/mom). It can install, update and refresh, but cannot add repositories or run unvetted code.
- **Permission prompts.** Maude starts Claude Code with `--permission-mode auto`. In Settings (sandbox only) you can tick "Skip permission prompts for Claude Code (bypassPermissions)". It is off by default. Only then does Maude pass `--permission-mode bypassPermissions`. Kiro has its own box on all platforms, "Kiro: allow all actions without asking (permissions.yaml)", also off by default: it writes `~/.kiro/settings/permissions.yaml` (first line `# managed by maude`) and removes it when you untick the box. A permissions.yaml of your own, without that first line, is never changed or deleted. Outside the sandbox Kiro then acts with your full user rights. The file location on Windows and macOS is not verified. Do this only because of the limits above. The old `~/.claude/yolo-mode` marker is read only by the dok wrapper when you type `claude` yourself.
- **DANGER-ZONE.txt.** A copy is in `~/Maude/DANGER-ZONE.txt`. It tells you that the AI can read, change and delete anything in the shared folder without asking. Maude restores it at startup if it is missing.
- **Sandbox rules.** `~/.claude/MAUDE.md` is replaced at each `maude` start. It tells the agent to write only to the current project folder. It is not meant for you to edit. Your own settings go in `~/.claude/CLAUDE.md`.

Put into the `Maude` folder only the files that the AI may see and change.

## Weaker modes

These options remove part of the isolation. They are opt-in.

- **Dev mode.** Windows drives, Windows programs and the Windows PATH come back. The Maude user gets `sudo` with a password. The agent runs as the same user, so treat this as root for the agent.
- **Second user.** Adds your own Linux user with `sudo` and the Windows drives for that user only. Do not type its password in a Maude terminal.

The commands are in the [Maude Light README](https://github.com/dirkpetersen/maude/blob/main/light/README.md).

## Windows mode (no sandbox)

`maude.exe` can open a folder outside the sandbox. This is different in these ways:

- The AI tool runs natively on Windows with your full user rights. It can reach all your files, SSH keys and browser data.
- Maude passes `--permission-mode auto` (needs Claude Code 2.1.77 or newer; `maude update` keeps it current) and never a bypass flag outside the sandbox, whatever settings.json says. It never passes `--dangerously-skip-permissions`.
- A folder outside the shared folder never opens in the sandbox. With the Explorer menu (or `maude.exe <folder>`) it opens the red Windows TUI with that folder preselected and a red warning that the AI agents have your full Windows user rights; you start it with Enter. `--windows` starts Claude Code there directly.
- A folder inside the shared folder opens in the sandbox, unless you use `--windows`. If no Maude sandbox is installed, it does not start (exit code 2) unless you use `--windows`.
- Home/Work decides which agents and providers a project may use, in every mode. Maude removes the keys of every platform that is not the provider of the launch before it starts the agent, so a Work key never reaches a Home agent. This is a guard against mistakes. It is not a barrier: the agent itself still runs with your user rights outside the sandbox. The saved keys are passed in the environment of the agent only. They are never put in a command line, a log or a config file that Maude writes (OpenCode reads a custom key from its key file; Crush config files contain `$VAR` names). The key files in `~/.maude` stay readable by the agent's shell tool.
- Web UI, Git setup, credentials and update are hidden. They need the sandbox.
- The red logo shows that you are in this mode. With a sandbox installed it also says "running outside the sandbox"; without one the caption is left out, because there is no sandbox to be outside of.

See [maude.exe on Windows](windows-exe.md) for details.
