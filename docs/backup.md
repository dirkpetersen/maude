# Backup

Maude can save your logins, settings and chat history to a folder on Windows. A new sandbox then restores them. This page tells you what is saved, how to switch it on, and what the limits are.

## What is saved

- **Logins and settings** go into one small archive. This holds the logins of the agents (Claude Code, Codex, Kiro, GitHub CLI, OpenCode and others), `~/.claude.json`, `~/.gitconfig`, your SSH keys in `~/.ssh`, your GPG keys in `~/.gnupg`, the Maude settings and API keys in `~/.maude`, and the Azure and AWS profiles.
- **Chat history** is copied file by file into a mirror. This holds the chats of Claude Code (only when `~/.claude` is a local folder, see below), Codex, Kiro, OpenCode and the Perplexity chats.
- Caches, logs, programs and lock files are not saved.

Old copies of the archive are kept: the newest 3, one per hour for a day, one per day for a week, one per week for a month.

## Where it is saved

The folder is `%LOCALAPPDATA%\Maude\Home\Maude` on Windows. In the sandbox it is mounted as `/mnt/maude-backup`. The backup is never in OneDrive and never in the shared folder. Nothing is saved unless that folder is mounted and holds the file `.maude-backup-root`.

## Switch it on

A new sandbox has it on already. For an older sandbox, run this in Windows PowerShell:

```powershell
curl.exe --ssl-no-revoke -fSLo $env:TEMP\enable-backup.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/enable-backup.ps1
powershell -ExecutionPolicy Bypass -File $env:TEMP\enable-backup.ps1
```

Then type `maude update` in the sandbox. It installs a timer that saves every 10 minutes. A save also runs when an agent closes and when you run `maude update`.

## Check

```bash
maude backup status            # what is saved, how old, any warning
maude backup status --verbose  # the file names
```

## Restore

Setup restores for you. When you remove the sandbox (`teardown-wsl-maude.ps1`) and install it again, the new sandbox gets your logins, keys, settings and history back. The teardown saves first. It keeps the backup folder. Only `-DeleteBackup` removes it, and it asks first.

By hand, in the sandbox:

```bash
maude backup restore --list    # show the copies
maude backup restore           # put the saved files back, never over a file that exists
```

A file that you have already is kept. If it differs, the saved version goes to `archive/kept-<time>` in the backup folder.

## Where `~/.claude` lives

New and older sandboxes have `~/.claude` as a link to `~/Maude/.claude` on the shared folder. Claude Code history is then on Windows already, and it is not part of the backup (`maude backup status` says so). Settings and logins in it are saved.

You can move `~/.claude` into the sandbox, so that the backup holds the history too. You start this by hand. `maude update` never does it.

```bash
maude backup migrate --check   # report only, changes nothing
maude backup migrate           # copy, save, then swap link and folder
maude backup migrate --undo    # the link comes back
maude backup forget-old        # 14 days later: delete the old copy on the shared folder
```

The migration only copies. It never changes, moves or deletes anything in `~/Maude/.claude`. If something goes wrong, you still have the link and the old folder. Close all agents and the web UI first. The command stops and names any program that runs or that has a file open there.

A local `~/.claude` is saved as a whole. Only a short list of caches is left out (`cache`, `downloads`, `debug`, `shell-snapshots`, `session-env`, `statsig`, `telemetry`, `MAUDE.md`). Commands, agents, rules, hooks, todos and every file that a future Claude version adds are in the backup.

The migration checks the share again right after the swap. If a file there changed in that moment, the link comes back and nothing is lost. It also stores a list of the share files (size, time, hash). `maude backup status` and the daily save tell you when the old copy changed after the migration, for example because a second sandbox or a OneDrive PC writes there. `forget-old` refuses when a share file is new or changed and is not in the local folder or in the backup. It lists files that you deleted on purpose and asks.

If you migrate again after `--undo`, chats of the earlier local period come back from the backup and from the kept `~/.claude.local-<number>` folders. Files that exist are never overwritten.

Saved file times come back with a restore, so `claude --continue` picks the right chat. If a chat is longer in the backup than in the new folder and starts with the same text, the longer one wins. If two versions differ otherwise, both are kept and the paths are printed. A file that the migration cannot read stops it before the swap. Files that you deleted are not brought back.

After `--undo`, the local folder stays next to the link as `~/.claude.local-<number>`. Chats that exist only there are listed with their paths.

A sandbox that was moved is created again as a local folder. Setup restores login, settings and history from the backup. If the backup cannot be read, setup says so in one line and links to the old copy on the shared folder. The saved history stays in the backup. Chats made on the link are kept: `maude backup restore` makes `~/.claude` local again and merges them in. Only `migrate --undo` removes the record that says "local".

## Limits

- Up to 10 minutes of work can be lost on a hard stop (the timer runs every 10 minutes, and only while a terminal is open).
- Any program of your Windows user can read the backup folder. It holds your SSH keys and logins.
- An agent in the sandbox can read, change and delete the backup. Old copies of the archive help, but an agent that deletes everything wins. Keep the backup in mind when you give an agent full permissions.
- A chat file that an agent writes at the moment of a save can be copied as half a line. The next save fixes it.
- Windows does not tell apart names that differ only by case, and it refuses some characters. Such a file is reported by `maude backup status` and is not saved. A file that is already saved keeps its copy. A `.db` or `.sqlite` file that is not an SQLite database is saved as a normal file.

## Teardown

Teardown saves first and repeats the save until it is complete. If the save fails, nothing is removed. `-SkipBackup` removes the sandbox anyway. If the backup is not switched on, teardown says what will be lost and asks before it removes anything. Without a terminal it stops.
