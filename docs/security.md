# Security

## Sandbox mode (WSL2)

Maude runs the AI tool in a separate WSL2 distro named `Maude`.

- **No automount.** The Windows drives (`/mnt/c`, `/mnt/d`) are not mounted.
- **One shared folder.** Only `~/Maude` is mounted from the host. It maps to `%LOCALAPPDATA%\Maude\Data\Maude`, or to a OneDrive folder if you chose that at install. Projects and kanna data are stored there, so they survive a reinstall. `.claude` is stored there too while `~/.claude` is a link to it (the default). After `maude backup migrate`, `~/.claude` is a local folder in the sandbox and the [backup](backup.md) keeps its history.
- **No generic `sudo`.** The user and the AI agent can run only tools that are installed. New system packages come through [mom](https://github.com/dirkpetersen/mom). It can install, update and refresh, but cannot add repositories or run unvetted code.
- **Permission prompts.** Maude starts Claude Code with `--permission-mode auto`. In Settings (sandbox only) you can tick "Skip permission prompts for Claude Code (bypassPermissions)". It is off by default. Only then does Maude pass `--permission-mode bypassPermissions`. In the sandbox, Maude always starts Kiro CLI with `--trust-all-tools`, so Kiro runs commands and changes files without asking (this also applies in dev mode, where the Windows drives are mounted). For a `kiro-cli` that you start by hand, Kiro has its own box, on all platforms (outside the sandbox it also adds `--trust-all-tools` and lets Kiro change any file on the computer without asking), "Kiro: allow all actions without asking (permissions.yaml)", also off by default: it writes `~/.kiro/settings/permissions.yaml` (first line `# managed by maude`) and removes it when you untick the box. A permissions.yaml of your own, without that first line, is never changed or deleted. On Windows and macOS the box is not offered: it is a bypass, and Maude removes an old file with that first line when you open Settings there. Do this only because of the limits above. The old `~/.claude/yolo-mode` marker is no longer created or read; an existing file does nothing. When you type `claude` yourself, the Maude script `~/bin/claude` adds `--permission-mode auto` (or bypass, only with the Settings box ticked).
- **DANGER-ZONE.txt.** A copy is in `~/Maude/DANGER-ZONE.txt`. It tells you that the AI can read, change and delete anything in the shared folder without asking. Maude restores it at startup if it is missing.
- **Sandbox rules.** `~/.claude/MAUDE.md` is replaced at each `maude` start. It tells the agent to write only to the current project folder. It is not meant for you to edit. Your own settings go in `~/.claude/CLAUDE.md`.

Put into the `Maude` folder only the files that the AI may see and change.

## Backup

The optional [backup](backup.md) writes your logins, SSH and GPG keys, API keys and chat history to `%LOCALAPPDATA%\Maude\Home\Maude`. Know these points:

- **Other programs can read it.** Any program that runs as your Windows user can read that folder. Keep it on a disk that only you use.
- **The agent can damage it.** The sandbox writes the backup itself through a mount, so an agent in the sandbox can change or delete it, and a planted file can come back at the next restore. The agent can already read the same data in the sandbox. Old copies of the archive limit the damage, but they do not stop an agent that deletes everything.
- **The old rule is gone.** Logins and keys no longer stay only in the sandbox once you switch the backup on.

## Browser bridge (the sandbox can open web pages)

Interop stays off and `/etc/wsl.conf` is not changed. Instead, `~/bin/xdg-open` and `~/bin/wslview` in the sandbox write a request file into `~/Maude/.maude/open/`. A small PowerShell helper on Windows (`%LOCALAPPDATA%\Maude\bridge\maude-bridge.ps1`, your user, started at logon) checks the request and opens the link in your browser. The link is also printed in the terminal.

What it allows: **any program in the sandbox, also the AI agent, can ask Windows to open a web page.** It cannot run a program, open a file or open a non-web address. The helper accepts only `http` and `https` links, without user name or password, and allows at most 5 per minute. After three refusals it pauses for 10 minutes.

- Only these open without a question: `https://github.com/login/device` (exactly this page) and the Web UI on `localhost:3210`. Other sign-in sites also have pages that can give a token to a program in the sandbox without a click, so they ask. "Always allow this host" covers all their pages: choose it only if you accept that.
- At most 50 links and dialogs a day.
- Every other address shows a dialog. The default is "Do not open". "Always allow this host" is stored in `%LOCALAPPDATA%\Maude\bridge\bridge-allowed.json`, not on the share. Local and private network addresses ask every time.
- Refusals are logged without the full address in `%LOCALAPPDATA%\Maude\bridge\bridge.log`.

Risks that remain:

- **Phishing.** An agent can open a real sign-in page with a code of its own (for example a device code page on AWS or GitHub). Approve a sign-in only when you started it.
- **Data in the address.** An agent can put data into a link to an allowed host, and the browser sends it. The sandbox already has network access, so this adds little, but the request then comes from your browser with your sign-ins.
- **A page you did not expect** can open in your browser, with your cookies.

To remove it, run `enable-bridge.ps1 -Remove` (see the [install command](https://github.com/dirkpetersen/maude/blob/main/light/README.md#browser-bridge)). Uninstalling Maude removes it too. The sandbox then only prints links.

## AWS Kiro provider (Claude Code through a local gateway)

Maude can start Claude Code with the provider **AWS Kiro**. It uses your `kiro-cli` login (sandbox only). Maude installs and runs the third-party [kiro-gateway](https://github.com/ankitcharolia/kiro-gateway) for this. Know these points before you use it:

- **What the gateway can access.** It runs as your Maude user in the sandbox, so it can reach what that user can reach. It talks to Kiro only through `kiro-cli acp`, and it never reads your Kiro token files (`kiro-cli` keeps the login). It listens on `127.0.0.1` only and wants a random token (`~/.maude/kiro-gateway.json`, mode 0600). Its environment holds no key of another platform. It starts with `ACP_TRUST_TOOLS=false` (Kiro's own agent is not auto-approved to run commands or edit files) and `MCP_DISCOVERY=off` (it does not make `kiro-cli` start the MCP servers from your Claude settings or from a project's `.mcp.json`). Its own working folder is an empty folder in `~/.maude`.
- **Kiro can still read your files.** Even with tool auto-approval off, Kiro's own read-only tools (such as `fs_read`) can run through the gateway. Kiro can read files that your Maude user can read and echo them into its answers. The Kiro box "allow all actions without asking" (`permissions.yaml`) could also apply under `kiro-cli acp`, so Maude refuses the AWS Kiro provider while that box is on.
- **Claude Code's own tools do not run through it.** Kiro answers; the gateway ignores the tools Claude Code declares. Claude Code's Read, Edit and Bash still run in Claude Code, under its permission mode, but the Kiro model cannot call them. Expect a text-only front end to Kiro, not the usual agent loop.
- **It rewrites the prompt.** The gateway removes Claude Code's identity text from the system prompt so that Kiro's prompt-injection check does not fire.
- **No non-AWS download at run time.** The gateway counts tokens with `tiktoken`, which would fetch a vocabulary file from `openaipublic.blob.core.windows.net`. Maude fetches that file once at install time, checks its SHA-256, and points `TIKTOKEN_CACHE_DIR` at it, so the running gateway makes no such request. The gateway code is pinned to one commit and its Python packages to the `uv.lock` of that commit.
- **Terms.** The [Kiro FAQ](https://kiro.dev/faq/) says that use through third-party automation harnesses that route requests outside of Kiro's native interfaces is not permitted. This provider may be such a case. You use it at your own risk; the gateway's own `COMPLIANCE.md` says Kiro publishes no authorization for it. It is ticked for Work only by default.
- **Files it writes.** The Python install puts files in `~/.local/share/uv/python` and `~/.cache/uv` (and `uv` in `~/.local/bin` if you had none). The gateway folder holds an empty `.env` (mode 0600) so that the gateway cannot load a `.env` from a parent folder. `maude update` refreshes an installed gateway; a running one keeps its old code until it is restarted.
- **License.** The gateway is AGPL-3.0. Maude runs it as a separate program and does not copy its code.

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
