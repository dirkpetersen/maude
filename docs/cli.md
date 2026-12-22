# Command line

Run these commands in a Maude shell (the sandbox). Type `maude` or `maude help` to see the list.

| Command | What it does |
|---------|--------------|
| `maude <project>` | Opens a project. Creates it if it does not exist. |
| `maude list` (or `ls`) | Shows your projects. |
| `maude delete <project>` (or `rm`) | Asks for confirmation, then moves the project to `Projects/.deleted/`. It is not a permanent delete. An older deleted copy of the same name stays: the new one gets a date and time in its name. |
| `maude tui` | Starts the [TUI](tui.md). |
| `maude web` | Starts the kanna web UI. It prints `http://127.0.0.1:3210`. Data is in `~/Maude/.kanna/data`. |
| `maude github` | Starts the Git, SSH and GPG wizard. |
| `maude backup <command>` | Saves and restores logins, settings and history: `save`, `restore`, `status`, and `migrate` (moves `~/.claude` into the sandbox). See [Backup](backup.md). |
| `maude update` | Updates Claude Code, the Maude TUI and kanna. Installs Kiro CLI and Crush if they are missing. |
| `maude help` | Shows the help. |

## Projects

A project name can use letters, digits, dots, dashes and underscores. Projects are folders in `~/Maude/Projects`. On Windows this is the shared folder. Press Tab to complete a project name.

`maude <project>` creates the folder and runs `git init` for a new project. Then it starts Claude Code. If Claude Code is not installed, Maude asks to install it. A warning shows when a project has a `.claude/` folder or a `CLAUDE.md` file, because these can change the sandbox rules.

Maude updates Claude Code about once a week.

## Stop automatic updates

To test a branch, you can stop all automatic updates (the weekly `maude update`, the daily refresh of `maude.py`, the model lists and `MAUDE.md`, and the weekly agent question). Do one of these:

- Create the file `~/.maude/no-update` (`mkdir -p ~/.maude && touch ~/.maude/no-update`; the old place `~/.maude-no-update` still works). Use this one for the sandbox: the TUI starts at login, before `~/.bashrc` runs, so an `export` in `~/.bashrc` does not reach it.
- Or set `MAUDE_NO_UPDATE=1` in the environment. `MAUDE_NO_UPDATE=0` overrides the file.

No stamp is written while the switch is on, so updates start again when you remove it. Files that are missing are still downloaded. `maude update` and the Update Maude button still run when you start them by hand. `maude help` shows a line when the switch is on.

## Other commands

| Command | What it does |
|---------|--------------|
| `menu` | Opens the TUI again. |
| `mom install -y <package>` | Installs a system package without `sudo`. See [mom](https://github.com/dirkpetersen/mom). |

## Windows

`maude.exe` is a different program with its own options. See [maude.exe on Windows](windows-exe.md).
