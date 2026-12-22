# Implementation plan: backup, tray app, bridge

Status: A1 to A5 are built (second round: A6 to A8). B and C are plan only.
DECIDED = from ROADMAP.md. PROPOSAL = idea to check or change.
Rules for work: Sonnet agents write, a separate Fable agent reviews, commits stay local until the owner says push.
Step ids: 0, A1..A8, B1..B9. "Owner PC" = needs the owner on a real Windows PC.

## 1. Where the code differs from the ROADMAP (checked)

1. ROADMAP says `light/maude.py` on Windows reads the sandbox chat history through the share. It does not.
   Only the Rename code touches it (`light/maude.py:2634-2638`: `base.parent / ".claude" / "projects"`).
   `has_claude_sessions` in `light/maude_exe.py:1250` reads the Windows profile, not the sandbox.
   After step A6 the sandbox history is not on the share. Rename from Windows must then move it with `wsl.exe` (A6).
2. `light/teardown-wsl-maude.ps1` has no question to the user today (no `Read-Host`). The "keep the backup?" question is new code (A7).
3. `setup-wsl-maude.ps1` cannot run again on an existing sandbox: step 1 imports the distro (line 906) and has no "exists" path.
   So an existing sandbox gets its new mount from a small script like `light/add-user.ps1` (A2), not from a setup re-run.
4. `light/maude-bootstrap.sh:72-74` runs `rm -rf "$HOME/.claude"` when it is a real folder and the share has `.claude`.
   With a local `~/.claude` this line deletes the logins. It must change before anything else in A (A1).
5. `~/.claude.json` is a local file in the home folder today (283 KB on a dev machine). It is not on the share. It is lost at every reinstall now.
6. The ROADMAP backup list has no `~/.config/gh`, no `~/.maude` details and no Antigravity folder. They are in the table in A3.
7. `maude_exe.py:92-93` finds the share by the fstab line `/home/<user>/Maude` (`parse_fstab_share`, fullmatch on the mount point).
   A second drvfs line with another mount point is ignored by it. I checked the regex. This is why the backup mount point is `/mnt/maude-backup`.
8. The systemd user manager exists (`/etc/wsl.conf` has `systemd = true`, `root-bootstrap.sh:111`). On the one dev WSL machine I looked at,
   `loginctl` showed `Linger=no`. So the manager lives only while a login session is open. This matters for the timer (A5).
9. The sandbox has `xdg-open` already: the package `xdg-utils` is in `packages/ubuntu-packages.yaml:118`, so `/usr/bin/xdg-open` exists in the sandbox.
   `~/bin` is first in PATH (`root-bootstrap.sh:200-215`), so a Maude script named `xdg-open` there wins. `wslu` (`wslview`) is not installed
   (`light/maude.py:3134`).

## 2. Step 0: gate, release of the test branch

Status of the code: the test work is on the GitHub branch `test-stage2`. It is pushed from the local `main` of the development checkout,
so there is no local branch with that name. GitHub `main` does not have this work yet.

- 0.1 Owner PC tests, from ROADMAP: Claude sign-in from a project; Kiro browser sign-in in dev mode; new `maude.exe` on a real PC;
  the two shared files in `<share>/.maude/`.
- 0.2 `make test` and `make lint` pass on the branch. `python tests/win_tui_smoke.py` passes.
- 0.3 Fable review of the diff to `main`. No open finding.
- 0.4 Owner says "push" or "release". Only then: push, `make tag VERSION=...`. `light/checksums.txt` is made by `make tag`.
- Done when: `main` holds the work, a release has `maude.exe` and `maude.exe.sha256`, and the owner has said the four tests passed.
- Owner PC: yes (0.1).
- Rule: A1 to A8 start after step 0, because they change the same files (`maude-bootstrap.sh`, `maude.py`).

## 3. Part A: backup and restore of the sandbox dotfolders

DECIDED: built before the tray app. Folders are plain dotfolders. `~/.claude` stops being a link. Backup holds `~/.ssh` and `~/.gnupg`.
DECIDED (owner, build approval): the tool is Python standard library only (`light/maude-backup.py`); mount model, the sandbox writes the backup itself
(second drvfs line, no pull model for now); the `.claude` migration is started by hand (`maude backup migrate`) and is offered by `maude update` only after the rollout steps 1 to 3 (A6, not in round 2); the old copy on the share stays until the user deletes it (A6).
Everything else below is PROPOSAL.
Built state of A1 to A5: see the "Built" notes at each step. Deviations: no `save --final` (teardown uses `save --budget 120`), no `enable-hint` command
(a function: `save --hint` and `status` print it once a day), no `status --verify`, `migrate` is built in round 2 (A6), the vanish warning is shown by `status` and by the one stderr line of a save, not at TUI start.

### 3.1 Design

**Tool** (PROPOSAL): `light/maude-backup.py`, Python standard library only (`tarfile`, `sqlite3`, `hashlib`, `fcntl`, `json`).
Commands: `save`, `restore`, `status`, `migrate`, `enable-hint`. The `maude` script gets `maude backup <command>` (new `case` branch next to `update`, `light/maude:1287`).
Reason: the sandbox has `python3`. The same file works in a Lima VM later (phase 6). No Rust is needed in the sandbox.
Delivery: like `perplexity-tui.py`. Fetched by `_fetch_pplx_tui`-style code in `light/maude` (new `_fetch_backup_tool`, near `light/maude:219`),
by `maude update`, and at first install. Validate (shebang, size, `python3 -I -c "import ast"` parse), then move into `~/.local/bin/maude-backup.py`.
The installer also pipes it: add to `$filesToDownload` (`setup-wsl-maude.ps1:492-500`) and to `$filesToPipe` (`:1063-1069`).
`scripts/gen-checksums.sh` reads the `Key =` entries, so `light/checksums.txt` follows by itself.

**Destination** (PROPOSAL): `%LOCALAPPDATA%\Maude\Home\<distro name>` (default `...\Maude\Home\Maude`). Never OneDrive, never the share.
`LOCALAPPDATA` is not moved by OneDrive folder backup. Teardown rule: like `Data\`, never removed without a question (A7).

**Two ways to get the backup to Windows. Compare:**

| | Mount (second drvfs line) | Windows pulls with `wsl.exe` |
|---|---|---|
| Needs a Windows program | no | yes (tray app or `maude.exe`) |
| Works when started from Windows Terminal | yes | only if the program runs at that time |
| Agent can read the backup | yes | no |
| Agent can damage old copies | yes | no |
| Part A can ship alone, before the tray | yes | no |
| Cost | one root step on old sandboxes | tray must exist first, `wsl.exe` wakes the distro |

Recommendation: the mount, because DECIDED order puts backup before the tray app, and a pull cannot run when the user works only in a terminal.
Honest effect on security: the agent runs as the Maude user, and that user needs write access to the mount. So the agent can read, change
and delete the backup. It can read the same data in the sandbox today, so reading is not new. New: (a) a damaged or poisoned backup
survives "remove and create again", and restore puts a planted file (for example a hook in `settings.json`) into the new sandbox.
Today `<share>/.claude` has the same problem. (b) Other programs of the same Windows user can read `~/.ssh` copies and logins.
Measures: fixed list only; restore checks paths and modes; older copies (day, week) give a way back; `status` warns on strange changes.
They do not stop an agent that deletes everything. The pull model is the stronger design and stays a later option (B-phase, tray app).

**Mount** (PROPOSAL): one line in `/etc/fstab`: `<Windows path, spaces as \040> /mnt/maude-backup drvfs defaults,uid=<id>,gid=<id>,umask=077 0 0`.
Mount point `/mnt/maude-backup` (automount is off, so `/mnt` is free; `add-user.sh` uses only `/mnt/<one letter>`).
The Windows folder holds a marker file `.maude-backup-root`. The tool saves only when `mountpoint -q` is true AND the marker is there.
Reason: a failed mount leaves an empty folder on the distro disk. A save into it would be lost with the distro
(same trap that `lib/kanna.sh:33` guards against).
- New sandbox: `root-bootstrap.sh` writes the line (new block after the Maude mount, `:164-186`), reading the path from a new `/tmp/maude-backupfolder`.
  `setup-wsl-maude.ps1` creates the folder and marker at step 2 (after `:977`) and pipes the path (like `/tmp/maude-hostfolder`, `:1088`).
- Old sandbox: no mount, no root for the Maude user. `light/enable-backup.ps1` (normal user, like `add-user.ps1`) creates the folder and runs
  `wsl -d Maude -u root -e ... enable-backup.sh` (adds the line, `mount`). The same root script serves `root-bootstrap.sh`.
  Like `add-user.ps1:32` it fetches the root script from `main` without a checksum. Note this in the file header. `maude backup status` and `maude update`
  print the exact one-line command when the mount is missing (same style as the `user@.service` hint in `light/maude:965`).
- **Safe state without the mount:** `save` exits 0 and says "backup is not enabled" once per day; `migrate` refuses; `~/.claude` stays the link. Nothing is lost, nothing changes.

**Backup layout** under the destination:
```
.maude-backup-root            marker + format version
archive/settings-<UTC>.tar.gz   one small archive (logins, settings), modes and symlinks kept
archive/settings-<UTC>.json     manifest: every member, size, sha256; archive sha256
mirror/<path relative to home>  history files, one file each, same mode
mirror.json                     manifest: path, size, mtime_ns, sha256, gone_since
```

### 3.2 What is saved

Class: **A** = archive (logins and settings), **M** = mirror (history, changed files only), **S** = SQLite, saved with `sqlite3.Connection.backup()`
(to a temp file, then into the archive if class A or the mirror if class M; `-wal` and `-shm` are never copied), **X** = skipped.
"V" = I saw these names on a dev machine (names only, no contents). "U" = unverified, to check on a real sandbox with the agent installed.

| Path | Holds | Class | Check |
|---|---|---|---|
| `~/.claude.json` | trust state, MCP list, key approval | A (JSON must parse before it is saved) | V |
| `~/.claude/.credentials.json`, `settings.json`, `CLAUDE.md`, `yolo-mode`, `claude-wrapper.env`, `mcp-needs-auth-cache.json` | login, settings | A | V |
| `~/.claude/projects/`, `history.jsonl`, `file-history/`, `plans/`, `sessions/`, `backups/`, `uploads/` | chat history (895 MB of 1.1 GB on the dev machine) | M | V |
| `~/.claude/skills/` (19 MB) | skills incl. user-made ones | M (bootstrap installs 8 Maude skills again, `lib/update-skills.sh:12`) | V |
| `~/.claude/plugins/` (220 MB) | plugins and marketplaces | M, skip `node_modules`. Not sure Claude fetches them again | V/U |
| `~/.claude/cache`, `downloads`, `debug`, `paste-cache`, `shell-snapshots`, `session-env`, `statusline.sh`, `MAUDE.md`, `.last-*` | cache, copies Maude makes | X | V |
| `~/.codex/auth.json` (not seen), `config.toml`, `installation_id`, `rules/` | login, settings | A | config V, auth U |
| `~/.codex/sessions/`, `history.jsonl`, `session_index.jsonl`, `memories_1.sqlite`, `state_5.sqlite`, `thread_history_1.sqlite` | history, thread state | M / S | V |
| `~/.codex/logs_*.sqlite*`, `packages/` (486 MB), `tmp`, `*.lock`, `shell_snapshots` | logs, programs | X | V |
| `~/.kiro/settings/`, `identities/`, `enterprise-management/` | settings, identity | A | V |
| `~/.kiro/sessions/`, `session-index/` | history | M | V |
| `~/.kiro/logs`, `cloud-cache`, `session-leases`, `skills` (link made by `lib/cli-tools.sh:106`) | logs, cache, link | X | V |
| `~/.local/share/kiro-cli/data.sqlite3` (76 KB) | login or state of kiro-cli, not known which | S, class A | V/U |
| `~/.local/share/kiro-cli/runtime`, `run` (880 MB), feed cache, locks | programs | X | V |
| `~/.local/share/maude/kiro-gateway/` | gateway install | X (rebuilt by `update_kiro_gateway`) | V |
| `~/.config/gh/hosts.yml`, `config.yml` | GitHub CLI token | A | V |
| `~/.config/opencode/`, `~/.local/share/opencode/auth.json` | settings, login | A | folder V (empty), auth U |
| `~/.local/share/opencode/` other (sessions, maybe SQLite) | history | M / S | U |
| `~/.grok/`, `~/.copilot/`, `~/.config/crush/`, `~/.local/share/crush/` | config, login, sessions | A for config and login, M for sessions | U, not on the dev machine |
| Antigravity (`agy`): folder not known (candidates `~/.antigravity`, `~/.config/Antigravity`, `~/.gemini/antigravity`) | login | A | U, find on a real sandbox |
| `~/.gemini/` | Gemini was removed from Maude (`light/CLAUDE.md`, Gemini paragraph); Maude leaves the folder alone | X, no list entry | V |
| `~/.maude/` : `settings.json`, `keys/`, `anthropic-key`, `opencode-key`, `project-tags.json`, `agent-models.json`, `maude-model`, `maude-tool`, `crush/` | Maude settings, API keys | A | settings V |
| `~/.maude/perplexity/*.json` | Perplexity chats | M | U |
| `~/.maude/kiro-gateway.json`, `models-default.json`, `*-last-update`, `agent-updates.json` | process state, stamps | X | V |
| `~/.azure/`: `clauderc`, `clauderc.inactive`, `config`, `azureProfile.json`, `msal_token_cache.json` | Foundry and Azure login | A (356 MB total on the dev machine, mostly `bin` and `cliextensions`: X) | V |
| `~/.aws/`: `config`, `credentials`, `*.maude-bak`, `sso/` | Bedrock profile | A (skip `cli/cache`) | V |
| `~/.gitconfig` | Git identity, signing | A | V |
| `~/.ssh/` (all except `agent/`, `controlmasters/`, sockets) | keys, config, known_hosts | A, modes `0700` dir and `0600` private files | V |
| `~/.gnupg/` (all except sockets `S.*`, `.#lk*`, `random_seed`) | signing keys | A, mode `0700` | V |
| `~/.maude/tui-disabled`, `~/.maude/perplexity-mcp` | opt-out flags | A | V |
| `~/.maude/update.lock`, `.maude/pkg-install.lock`, `.maude/tui-last-update`, `.keychain/` | locks, stamps, agent pids | X | V |
| `~/.bashrc` | PATH hook, keychain block, vendor lines | not saved as a file. Only the block between `# >>> Maude keychain BEGIN` and `END` (`maude.py:5151`) goes into the archive as a text member; restore adds it again if missing | V |
| `~/.kanna/data` | links to `<share>/.kanna/data` today | unchanged in A (PROPOSAL). It stays on the share and survives teardown. Not checked: whether kanna keeps SQLite there | U |

Always excluded (all folders): binaries, caches, sockets, `*.lock`, `*.log`, `logs/`, `node_modules/`, `.venv/`, `tmp/`, `*.sock`, the kiro-gateway install.
Class lists live as data at the top of `maude-backup.py`, one table, so a new agent is one new row.

### 3.3 Safety rules (PROPOSAL, all in `maude-backup.py`)

- Write to `<name>.tmp-<pid>` in the same folder, `fsync`, check, then `os.replace`. Archives get a unique name, so no replace over an open file.
  Manifests are replaced. Whether `os.replace` over an existing file works on drvfs: **test item on the owner PC**.
- After writing an archive: read it again, compare every member sha256 and the archive sha256 with the manifest. Fail = delete temp, keep old copies, warn.
- Mirror: sha256 computed during copy; size compared after the replace. `status --verify` reads everything again.
- `flock` on `~/.local/state/maude/backup.lock` (on the distro disk, not on drvfs). A second run exits at once.
- **Restore gate:** local state `~/.local/state/maude/backup-state.json` = `restore: done|declined|fresh`. No state file and the destination holds an archive
  = `save` refuses ("run maude backup restore, or --skip"). A new empty sandbox has no state file, so it can never overwrite a good backup.
  `--skip` moves all old generations to `archive/kept-<UTC>/` first (never rotated). Only a destination with no archive gives state `fresh`.
- **Vanish check:** if the new archive has less than half of the files or bytes of the newest one, or the mirror source lost more than half of its files (at least 20),
  do not save, keep the old copies, write `warning` into the state, show it in `status` and at TUI start. `save --force` accepts. One deleted login file does not trigger it.
- **Nothing runs unchanged:** the archive is made only when the member list with sha256 differs from the newest manifest. The mirror copies only files whose size or `mtime_ns` changed.
- Appended history files may be read in the middle of a write. The copy can end in a half line. Accept; the next run fixes it. Note it in `status`.
- Budget: `save --budget 20` stops copying after 20 seconds and leaves the rest for the next run (per-file, so it resumes). The first full copy of 1 GB over drvfs
  can take minutes; `migrate` and `status` show a size first.

**Retention** (built, archive): time buckets, one small function (`retain`). Keep the newest 3 copies, the newest per hour for 24 hours, per day for 7 days, per week for 4 weeks (at most 38).
Reason: a file that is deleted or damaged is still in a copy that is minutes or hours old, not only in one slot per day. Order of the copies is a counter in the manifest (`seq`, only grows), so a clock that goes back
does not make an old copy the newest. A restore that kept a differing file copies its generation to `archive/kept-<UTC>/`, which is never rotated (like `save --skip`).
Mirror: a file that vanished from the source gets `gone_since`. The copy is deleted after 7 days, only when no vanish warning is open. Restore ignores the gone mark.
Overwritten history files are not versioned, but history is append-mostly: a source file that is smaller than the saved copy first copies the saved one to `archive/kept-<UTC>/mirror/`.
A restore that finds a different file keeps it and copies the saved one there too. The archive step and the mirror have each their own time budget. Class A files are streamed (spool folder), 20 MB cap each.

### 3.4 When it runs (PROPOSAL)

1. After an agent closes: in `open_project()`, the `finally` block (`light/maude.py:3826-3834`). One place for TUI, `--open`, `maude <name>` and the Explorer route
   (`OPEN_SH` in `maude_exe.py:37` runs `maude.py --open`). Only when `current_platform() == "linux-sandbox"`. Call `maude-backup.py save --budget 20 --quiet` in the foreground
   (a background process may die when WSL stops the idle distro). Errors print one yellow line, never raise.
2. systemd user timer, every 10 minutes: `OnCalendar=*:0/10`, `Persistent=true`, service `Type=oneshot`, `Nice=19`, `IOSchedulingClass=idle`.
   Unit files are written by `maude-bootstrap.sh` (user level, `~/.config/systemd/user/`) and `systemctl --user enable --now`.
   **Test item (owner PC):** does the user manager stay alive without a login session? On the machine I checked `Linger=no`, so the timer probably runs only while a terminal is open.
   That covers the main case (a long agent session inside a terminal). `loginctl enable-linger` is NOT proposed until the test shows what it does to the idle stop of the distro.
3. Before teardown or re-create: `save --final --budget 120` (A7).
4. `maude update` runs `save` too.

### 3.5 Restore

Place: `setup-wsl-maude.ps1`, new step between `wsl --terminate` (`:1094`) and the bootstrap call (`:1096-1105`). The mount is active after the terminate (fstab).
The tool is already in the distro: `root-bootstrap.sh` installs it like the launcher (`:313-317`), because `/tmp` is cleared by the terminate.
Two parts: (1) archive, blocking, before `maude-bootstrap.sh`. (2) mirror, after the bootstrap, same setup run, with a progress line. Neither overwrites an existing file
(`--force` does). `maude-bootstrap.sh:97-103` already merges into an existing `settings.json` with `jq`, and `:107` keeps an existing `yolo-mode`. Restore before bootstrap fits.
- Only the fixed list. Own extract loop, not `extractall`. Reject: absolute names, `..`, names outside the list, hard links, device and fifo members,
  symlinks whose target leaves the list, any path whose parent resolves through a symlink to outside `$HOME`.
- Set modes after extract: `~/.ssh` `0700`, private keys `0600`, `~/.gnupg` `0700` and files `0600`, `~/.aws`, `~/.azure`, `~/.maude/keys` `0700`.
- Newest archive fails the check (sha256, member check, JSON parse of `~/.claude.json`): try the next slot. Say which one was used and its age.
- Print: what was restored (names of agents, key count, history size), what was not, and the copy date. State `restore: done`. Sign-ins to check by hand: Kiro, any token that expired.
- `--skip` = declined (see 3.3). `--list` shows copies without restoring.

### 3.6 Steps

**A1. Fix the bootstrap, no data change.** Built, round 1 rule: `~/.claude` stays a link to `<share>/.claude` for EVERY sandbox, old and new, with or without the mount
(reason: moving to a real folder before the migration of A6 has proved itself would leave the Claude history on the share and out of the backup; the owner wants that move rolled out carefully).
`setup_claude_dir` in `maude-bootstrap.sh` never deletes: a link is kept; an empty real folder (installer-made) is removed with `rmdir` (it fails on content); a real folder with content
that holds the marker file `.maude-local` is the live folder and is kept (A6 writes the marker when its migration finishes); any other real folder with content is moved aside to
`.claude.pre-link-<time>` and the link is made. No share folder: a local folder. `setup-wsl-maude.ps1` keeps creating `<share>/.claude`.
Done when: a fake home with a real `~/.claude` with content and a share `.claude` loses nothing (test passes).

**A2. Mount scripts.** Built: `enable-backup.sh` takes the path plain or as `--b64` (PowerShell 5.1 drops inner quotes, so `enable-backup.ps1` sends base64). `light/enable-backup.sh` (root, idempotent, validates path, writes fstab line, creates mount point, `mount`), `light/enable-backup.ps1` (user), changes to
`root-bootstrap.sh` and `setup-wsl-maude.ps1` (folder + marker + piped path). `maude_exe.py` `parse_fstab_share` unchanged (checked). Tests: `tests/test-backup.sh` part for the fstab line and for
idempotence (run twice = one line); `tests/test-maude-exe.sh` case: a two-line fstab still returns the share.
Done when: tests pass; Owner PC: `enable-backup.ps1` on an old sandbox gives a mounted `/mnt/maude-backup` that survives `wsl --terminate`, and the Windows folder shows a file written by the sandbox.

**A3. The tool, `save`/`status`.** `light/maude-backup.py` with the table in 3.2, archive + mirror + SQLite + retention + safety rules. `maude backup` in `light/maude`; fetch function.
Tests (`tests/test-backup.sh`, python module loaded with `importlib` from the file path, fake home and fake root made with `mktemp -d`, cleaned with `rm -rf "$d"`):
- round trip with modes and symlinks (`0600` stays `0600`);
- WAL database saved while a second connection writes, then restored and opened (`PRAGMA integrity_check`);
- write interrupted (raise after temp write): no final file, old copies untouched;
- damaged newest archive (flip a byte): restore uses the next slot and says so;
- empty new home does not overwrite (restore gate), and `--skip` keeps old copies;
- vanish check blocks a save with 40 % of the files, `--force` allows it;
- unchanged run writes nothing (compare directory listing and mtimes);
- retention buckets with a fake clock (10 minute steps over 9 days);
- mirror deletion applied only after 7 days;
- mountpoint missing or marker missing: exit 0, no write.
Done when: `make test` passes; on a real sandbox `maude backup save` makes an archive and a mirror, `status` shows sizes and age.

**A4. Restore and setup wiring.** Restore makes the `~/.claude` link first (`link_claude`, only when `<home>/Maude/.claude` exists and `~/.claude` is absent or an empty folder), so the saved logins and settings land in the share folder; files that exist on the share are never overwritten, not even with `--force`. A share with no `.claude` content gets them back through the link. `status` says "Claude history is on the share, not in this backup" while the link exists. `restore` command with all checks in 3.5. Setup step added; `-NoRestore` switch for tests. Tests:
- hostile archive: member `../x`, absolute name, hard link, symlink to `/etc`, member outside the list: each refused, nothing written;
- mode fix-up on `.ssh` and `.gnupg`;
- bashrc block added once;
- existing file is kept without `--force`.
Done when: Owner PC: remove the sandbox (teardown keeps the backup, A7), run setup, and the new sandbox has the old GitHub SSH key (no new key on GitHub), `~/.gitconfig`, Claude login and history.

**A5. Hooks and timer.** Built: `backup_after_agent()` in `maude.py`; unit files in `maude-bootstrap.sh` (new sandboxes only; an old sandbox gets the same units from `maude update` through `maude-backup.py timer`, round 2: the unit text lives only in the tool); `maude update` runs one `save --hint`. Hook in `maude.py` `open_project` finally block; unit files in `maude-bootstrap.sh`; `maude update` calls `save`. Tests: extend `tests/test-claude-launch.sh` style
or a small python check that the hook is called only on `linux-sandbox` and never raises (`tests/maude-extract.py` pattern).
Done when: Owner PC: close an agent, then `maude backup status` shows a new save within a minute; leave a terminal open 25 minutes with a changed file, then the file is in the mirror; the linger test result is written into this plan.

**A6. Migrate `~/.claude` from the link to a local folder (existing sandboxes).** DECIDED by the owner: the migration only copies.
It never moves, renames, changes or deletes anything in `<share>/.claude`, also not the login file. Reasons: the way back must always work,
and two sandboxes can use the same share. Commands: `maude backup migrate --check`, `migrate`, `migrate --undo`, `forget-old`.
1. Check, change nothing: backup enabled and a verified save possible; `~/.claude` is the link to `~/Maude/.claude`; every file readable (OneDrive files that are
   only in the cloud are read in full or the check fails); free space at least twice the size; no agent or web UI running. `--check` stops here and prints a report.
2. Copy to a new folder next to the link. Keep file times (Claude Code picks the last session by time). Modes: folders `0700`, files `0600`, scripts keep `+x`.
3. Compare every file by sha256. Files that changed in the source during the copy are copied again (at most 3 rounds), else stop.
4. Save, with the new folder as the source of `.claude`, and verify that save.
5. Last look for running agents and source changes, then swap link and folder in ONE step: `renameat2` with `RENAME_EXCHANGE` (tested on ext4: works).
   If the system call is missing: two renames, and every start of Maude and of the tool finishes a half swap first.
6. Check after the swap; on any error swap back.
A kill at any point leaves either the old link or the complete new folder. A copy that was not finished is thrown away at the next run.
`--undo`: the link comes back; the local folder is kept aside and its path printed, with the number of sessions that exist only there.
`forget-old`: offered at the earliest 14 days after the migration, asks, deletes `<share>/.claude` only when no other sandbox uses the share link (ask the user,
it can not be detected for sure) and the backup is verified.
A new sandbox after a migration: the backup is newer than the old copy on the share. The backup folder records that `.claude` is local, and setup then makes a
local folder and restores it from the backup. It must not link to the old copy.
Rollout (DECIDED): 1. automatic tests with a kill at every step; 2. `--check`; 3. a spare sandbox, the owner's sandbox, some volunteers, started by hand only;
4. then `maude update` offers it with one question; 5. new sandboxes get a local folder only after that. Steps 4 and 5 are NOT switched on in this round.
Other code that reads or writes `<share>/.claude`, to change:
- `light/maude-bootstrap.sh:68-83` (A1); `light/setup-wsl-maude.ps1:974,977` (stop creating `<share>/.claude`: NOT in round 2, new sandboxes still get the link; do it with rollout step 5);
- `light/maude.py` `rename_project` (Windows): the sandbox history is inside the distro (link or local, `~/.claude/projects` in both). Round 2: `wsl_move_history` runs one fixed `wsl.exe -d Maude -e python3 -I -c <fixed code> <old> <new>`, 20 s limit; on a failure the project is still renamed and one line says so. No shell string, no `mv`
  (starts the distro; if it is not registered, skip with the existing note). Same code path in `tests/test-project-menu.sh:125-130` (update the test);
- `light/lib/llm-mode.sh:71-96`, `lib/refresh-md.sh:19-25`, `lib/update-skills.sh:6`, `lib/cli-tools.sh:106`: use `~/.claude`, work with a real folder; the comment in `llm-mode.sh:91-92` about a dangling link is updated;
- docs and rules the agent reads: `light/MAUDE.md:24`, `light/README.md:27,371,379,407`, `light/CLAUDE.md:24,29,173,289`, `CLAUDE.md:64,69,183`, `docs/security.md:8`.
  `light/MAUDE.md` is refreshed to every sandbox daily, so it must be accurate on the day the release lands.
Tests: `tests/test-backup.sh` migration cases: stop after each of steps 2 to 6 (inject failure), then run again and check that `~/.claude` is complete and the link or folder exists;
agent running = refuse; nothing below `<share>/.claude` is changed in any step (the login file stays on the share too, DECIDED: the migration only copies); `--undo` restores the link.
Done when: Owner PC: an existing sandbox migrates, Claude Code opens the project with `--continue` and the history, the login still works, `<share>/.claude` is unchanged (the old copy stays until `forget-old`), a re-created sandbox comes back with a local `~/.claude`.

**A7. Teardown.** `teardown-wsl-maude.ps1`, before the unregister (`:177-190`): if the distro is registered, run `maude-backup.py save --final` as the Maude user through `wsl.exe`
(starts the distro), `save --budget 60` under a 2 minute limit (no `--final`). Round 2 rules: backup enabled and the save fails: ask "Remove the sandbox anyway?" (default no; not interactive: go on);
backup not enabled or no tool (old sandbox): say what is lost and print the enable command, go on. The backup folder is NEVER removed by default; `-DeleteBackup` asks (default no) and deletes only
`%LOCALAPPDATA%\Maude\Home\<distro>` with its marker. The save and the questions run in the normal user's process and so do all other user steps with `-Admin`; only the Defender step is elevated. No `-KeepBackup`.
`-IncludeTemplate` never touches `Home\`. Done when: Owner PC: teardown with "keep" leaves `Home\Maude`; with "delete" removes it; a sandbox without mount does not fail the teardown.
Tests: `tests/test-scripts-syntax.sh` covers `bash -n` only; add a text check that the teardown never mentions removal of `Home` without the switch. PowerShell is not tested by CI (no Pester today).

**A8. Docs and rollout.** New page `docs/backup.md` (add to `zensical.toml` nav), `docs/security.md` update (the rule "credentials never leave the sandbox" is replaced), CLAUDE.md files.
**Built in round 2 (A6, A7, A8).** A6: `maude backup migrate --check | migrate | migrate --undo | forget-old`, `finish-swap`, `timer` in `light/maude-backup.py`; record file `claude-local.json` in the backup folder (kept equal to the real state by every save); marker `.maude-local` is also in the archive list; restore makes a local `~/.claude` when the record exists (unreadable backup or `-NoRestore`: one line and the link); `maude`, `maude.py --open` and the TUI finish a half swap. A7: the teardown saves (2 minute limit) before the unregister, asks only when an enabled backup fails, tells what is lost when the backup is off, never deletes the backup folder without `-DeleteBackup` and a yes, and does the save and the questions before it elevates. A8: `docs/backup.md` and the corrected docs. Tests: `tests/backup_check.py`, `tests/backup_kill.py` (kills at every step and at random moments), `tests/test-backup.sh`.
Roll out order: A1 first (new bootstrap), then A2 to A5, then A6 offered by `maude update`. Known limits stated in the docs: up to 10 minutes of history lost on a hard kill;
programs of the same Windows user can read the backup; the agent can damage it.
Done when: docs build (`docs.yml`), `make test` passes, Fable review has no open finding.

## 4. Part B: tray app in Rust

DECIDED: `maude-tray.exe`, source in `tray/`, Rust. First version starts the existing `maude.exe` and the existing scripts.
The sandbox is optional; without it the tray shows no error. Start at login is off by default. Terminal keeps the project list.

### 4.1 Layout and crates (PROPOSAL)

```
tray/Cargo.toml          workspace
tray/maude-core/         library, no Windows API: pure logic, runs tests on Linux
tray/maude-tray/         binary, Windows layer, thin
```
`maude-core`: parse `wsl.exe` output (UTF-16LE), distro state, update manifest and SHA-256 check, bridge request check, policy list, config files, recent projects. `maude-tray`: icon, menu, registry, process start, mutex, dialogs.
Reason: CI on Linux can run most tests; the Windows part stays small. An agent can review the pure part without a Windows PC.

| Crate | Use | Why |
|---|---|---|
| `windows` (windows-rs) | registry (HKCU), mutex, ShellExecute, MessageBox, file attributes | Microsoft crate, one dependency for all Win32 calls |
| `tray-icon` + `muda` | tray icon and menu | maintained, small; it needs a Win32 message loop on its thread: own `GetMessage` loop, to verify in B1 |
| `sha2`, `hex` | SHA-256 | RustCrypto |
| `serde`, `serde_json` | request files, config | standard |
| `url` | parse and check addresses | WHATWG parser, one rule set |
| `notify` | watch the request folder | to verify: events from the WSL side on drvfs may not arrive; add a 2 second poll |
| `thiserror` | errors | small |
Downloads in B4: call `curl.exe --ssl-no-revoke -fSL` like the scripts do, and check SHA-256 in Rust. Reason: corporate TLS inspection broke schannel revocation (`light/CLAUDE.md`, curl.exe paragraph);
a Rust HTTP client with its own roots would not trust the company root. Replace later; test with `rustls-platform-verifier` on a TLS-inspection PC (unverified).
Window library, only for B8 (PROPOSAL; compare):
- egui/eframe: MIT or Apache-2.0, immediate mode, one exe, no designer. Screen reader support is weaker (AccessKit, check).
- Slint: declarative, small runtime. License: GPLv3, a royalty-free license with conditions, or a paid one. I could not check the current terms here. **To be checked** before any choice; a GPL result does not fit an MIT project.
- Recommendation: egui, unless the Slint terms are clean. Also consider no window at all: open the existing terminal screens for everything (the DECIDED terminal rule already goes this way).

CI (PROPOSAL): `.github/workflows/build-maude-tray.yml` like `build-maude-exe.yml`: job 1 `ubuntu-latest` runs `cargo test -p maude-core` and `cargo clippy`;
job 2 `windows-latest` builds `--release`, injects the version (tag or `dev`), runs `--version` and `--selftest`, writes `maude-tray.exe.sha256`, uploads an artifact.
`release.yml` adds both files to the release. Docs links follow the rule in `CLAUDE.md` (direct asset URL). Windows on ARM: build x64 first; ARM target is a later check.

Rules for all steps: one instance (named mutex `Local\MaudeTray`); no admin rights except the one step that turns WSL on; no key, token or URL query in logs;
log file in `%LOCALAPPDATA%\Maude\tray.log`, size limit; `cargo deny` or `cargo audit` in CI.
**Status without waking the sandbox** (PROPOSAL): registered = registry `HKCU\...\Lxss` (`maude_exe.py:1198-1215`, `lxss_names`). Running = `wsl.exe --list --running --quiet`, with `WSL_UTF8=1` set.
`wsl.exe` writes UTF-16LE when piped (`light/CLAUDE.md`, encoding gotcha). Decode UTF-16LE, strip BOM and NULs, compare lines with the distro name exactly. Do not parse the "no running distributions" text: it is localized.
`wsl --list` does not start a distro (to confirm on the owner PC). Do not use `wsl -d Maude -e ...` for status; that starts it.

### 4.2 Steps

**B1. Tray icon, Open Maude, status.** Icon, menu: Open Maude (runs `wt.exe -p Maude` or `maude.exe`; the profile uses `wsl.exe -d Maude -u <user> --cd ~`, `setup-wsl-maude.ps1:1169`), status line (not installed / stopped / running), Quit.
Tests: `maude-core` unit tests: UTF-16 parse (with and without BOM, with NULs, empty, localized text line), distro name match.
Done when: Owner PC: icon shows; status flips when the sandbox starts and stops without the tray waking it; with no sandbox the menu shows "Not set up" and no error.

**B2. Start, stop, start at login.** Stop = `wsl --terminate Maude`. Start = open a hidden `wsl -d Maude -e true`. Autostart = HKCU `Run` value, off by default, user switch in the menu.
Done when: Owner PC: both work; Task Manager shows one `maude-tray.exe` after two starts (mutex); autostart off means no entry in HKCU Run.

**B3. Set up and remove.** Menu items run the existing scripts in a visible console (the password prompt in `add-user.sh:36` and the setup progress need a terminal): download with `curl.exe`, SHA-256 against the release `checksums.txt`
for pinned releases, same as `setup-wsl-maude.ps1` (`-Release <tag>`). Remove runs `teardown-wsl-maude.ps1` (which saves first, A7). Admin: only if WSL itself is missing, via one `runas` call.
Done when: Owner PC: set up from the tray on a PC with WSL gives a working sandbox; remove asks the backup question; a PC without WSL asks for admin once and only then.

**B4. Checked updates.** Check latest release, download `maude-tray.exe` and `.sha256`, compare, stage next to the exe, swap on next start (rename-aside like `maude_exe.apply_staged`). Never replace while running. Dev builds are never replaced. Weekly check; ask or silent is an owner decision (ROADMAP open question 4, tray side).
Tests: core: hash mismatch refused, truncated file refused, version compare. Done when: Owner PC: a faked newer release is staged and applied; a wrong hash is refused with a message.

**B5. Recent projects (shortcut).** **Not confirmed by the owner.** Menu lists the last 5 folders of `<share>/Projects` by modification time (plus `HKCU\Software\Maude\Projects`); a click runs the same call as the Explorer menu (`maude.exe "<folder>"`) and opens a terminal. No list of its own beyond the menu. Drop this step if the owner does not want it.
Done when: Owner PC: the entries match the TUI order and open the project.

**B6. Browser bridge.** DECIDED: interop stays off; the sandbox asks, the tray opens. Details are PROPOSAL.
A PowerShell version exists (`light/bridge/`, `light/enable-bridge.ps1`); not yet run on a Windows PC. The tray can take over the same request format.
- Sandbox side: `light/bridge/xdg-open` and `light/bridge/wslview` (same script), installed in `~/bin` (before `/usr/bin` in PATH). `BROWSER` is set in `/etc/profile.d/maude-shell.sh`. They accept exactly one argument that starts with `http://` or `https://`, max 2048 bytes, no control characters.
  They write `<share>/.maude/open/req-<ns>-<random>.tmp`, then rename to `.json`. With no share, no tray or a failed write they print the link (Ctrl+click in Windows Terminal) and exit 0.
  The sandbox path for Windows is needed: `~/Maude/.maude/open/`.
- File format, one JSON object, at most 4096 bytes: `{"v":1,"url":"https://...","agent":"codex","t":1700000000}`. Unknown fields: reject. `agent` is text only for the dialog, never a command.
- Tray checks, in order, and deletes the file in every case: regular file, not a link or reparse point; size limit; `t` not older than 60 s; strict JSON; `url` parsed with the `url` crate; scheme `http` or `https`; no user or password part; host present;
  length limit; no backslash; link is never followed or fetched by the tray; at most 5 requests a minute and 3 waiting (more are dropped); three refusals in a row pause the bridge for 10 minutes.
  Open with `ShellExecuteW` and the parsed URL string as `lpFile`. Never `cmd /c`, never a shell string.
- Policy: built-in list of sign-in hosts opens without a question (to collect from real sign-ins; start with `claude.ai`, `platform.claude.com`, `github.com/login/device` and the AWS device pages: **unverified**).
  `localhost`, `127.0.0.1`, `[::1]` open without a question only on the Web UI port `3210`. Other ports ask every time,
  because on Windows `localhost` is also the address of programs of the Windows user. Private ranges (`10/8`, `172.16/12`, `192.168/16`, `169.254/16`, `fc00::/7`, `fe80::/10`, names without a dot, `.local`, `.internal`) ask every time. All other hosts: ask once, name shown in punycode.
  "Always allow" is stored in `%LOCALAPPDATA%\Maude\bridge-allowed.json`, never on the share (the agent can write the share).
- Dialog before B8: `MessageBox` with Yes/No, default No.
- Test items for the owner PC: do change notifications arrive when WSL writes a file to the share? (poll fallback exists). Return to `localhost` after sign-in, per agent:

| Agent | Sign-in way | Needs Windows browser to reach a sandbox `localhost` port? |
|---|---|---|
| Claude Code | `/login`, user pastes the URL today (`light/CLAUDE.md`) | unverified; paste code flow suggests no |
| Codex | `codex login`, local callback server (port not checked) | probably yes, unverified; a device code mode may exist |
| Kiro CLI | browser flow with `kiro-wsl`, or `--use-device-flow` (`maude.py:3118-3150`) | device flow: no. Browser flow: unverified |
| Antigravity (`agy`) | Google sign-in | probably yes, unverified |
| Grok CLI | unverified | unverified |
| GitHub Copilot CLI, `gh` | device code | no, unverified |
| OpenCode, Crush | per provider | unverified |
WSL2 forwards sandbox `localhost` ports to Windows by default, so a callback may work in the default NAT mode. Test with the real agents.
Tests: core: URL table (about 60 cases: `javascript:`, `file:`, `http://user@host`, IPv6, punycode lookalikes, long, newline, `\`, mixed case scheme, empty, port 0), rate limit, file checks (symlink, size, age). Sandbox side: `tests/test-bridge.sh` for the two scripts (fake share in `mktemp -d`, bad arguments refused, atomic rename, fallback print).
Done when: Owner PC: `xdg-open https://claude.ai` in the sandbox opens the Windows browser; an unknown host asks; a 10-request burst opens at most 5; interop is still off (`cat /etc/wsl.conf`); the Kiro sign-in in non-dev mode opens the browser.

**B7. Second user with `~/mnt/c`.** DECIDED. `add-user.sh:49-61`: mount point becomes `<home of second user>/mnt/<letter>` (created, owned by that user); fstab line keeps `uid/gid/umask=077`.
Re-run on a sandbox that has old `/mnt/<letter>` lines: delete those lines and `umount` them. `add-user.ps1` stays the front door; the tray menu opens it in a console (it needs a password prompt, `add-user.sh:36`). `/etc/wsl.conf` is not changed, interop stays off.
Tests: update `tests/test-add-user.sh` (new path, old lines removed, idempotent). Done when: Owner PC: the second user sees `~/mnt/c`; the Maude user gets "permission denied" there and cannot run a Windows program.

**B8. Small window.** PROPOSAL, after the library choice is checked. Tabs: Sandbox (set up, remove, start, stop, share folder, start at login, update), Machines (the list of remote hosts, empty until phase 3), SSH and GitHub (phase 2 state), Home/Work (ticks, same file as the sandbox, `<share>/.maude/usage.json`).
No project list, no key entry (a button opens the terminal Settings).
Done when: Owner PC: each tab shows real state; Home/Work ticks changed in the window show up in the TUI.

**B9. Replace the PowerShell setup, step by step.** DECIDED order. Each sub-step has the PowerShell version as fallback and a switch to choose.
1. Downloads and SHA-256 (`setup-wsl-maude.ps1:492-560`).
2. Import, remove, start, stop (`:893-910`, teardown), Windows Terminal profile and shortcut (`:1110-1233`, the WT JSON edit is the risky part: back up `settings.json`, keep the "hidden stub" logic).
   Piping files into the distro is simpler in Rust: write raw bytes to `wsl.exe` stdin, no CRLF problem.
3. Admin part (`:587-700`): only "turn WSL on". Windows Terminal install (`:616-670`) is in the admin phase today; check if a per-user install is enough. No Defender exclusion in Rust (PROPOSAL, ROADMAP); the PowerShell one stays for now.
Tests: core unit tests for each pure function (JSON edit of WT settings with fixtures), plus a Windows runner smoke test that imports a tiny rootfs as a throw-away distro name. PowerShell scripts stay until several PCs worked. `tests/test-checksums.sh` rule stays for the scripts.
Done when: Owner PC, at least two different PCs (one with TLS inspection): full install and remove with only `maude-tray.exe`, no PowerShell script run.

**Signing** (PROPOSAL). Needed before wide release: an unsigned exe that downloads files and starts programs is likely blocked by SmartScreen and scanners. The present `build-maude-exe.yml` has no signing step. Options: Azure Trusted Signing, SignPath (offers free use for open source, terms to check), an OV or EV certificate. Cost and provider: owner decision 4.

**What CI cannot test:** the tray icon and menu, real `wsl.exe` behaviour and localized output, drvfs change events, HKCU autostart effect, SmartScreen and Defender, TLS inspection, real sign-in flows, `os.replace` on drvfs, linger. These need the owner PC.

## 5. Part C: outlines

**C1. SSH agent and `gh` on Windows (ROADMAP phase 2).** Reuses: `maude.py` Setup Git wizard code (native OpenSSH tools, `ssh_tool()`, `signing_roundtrip()`), backup of `~/.ssh` and `~/.config/gh` (A), the tray menu and console launcher (B1, B3).
First step: show the `ssh-agent` service state and loaded keys in the tray (read only). Main risk: the service is often disabled and enabling needs admin once; never read or copy a private key.

**C2. Remote hosts with Astrum (phase 3).** Reuses: `maude-backup.py` is NOT used (decided: a remote host gets nothing from the backup), tray host list (B8), the checked-download code (B4), the safe URL and host checks (B6), `~/.ssh/config` parse in `maude-core`.
First step: a separate platform value for "remote host" in `maude.py` (today every Linux system is `linux-sandbox`, `maude.py:89-91`), so Kiro does not get `--trust-all-tools` and bypass mode stays off there. Main risk: a weekly auto update of a 0.x tool; and the Maude install script has WSL-only parts to split first.

**C3. EC2 (phase 4).** Reuses: the remote host flow of C2, the tray menu (state: running, stopped), checked downloads. First step: list, start and stop an existing instance with the user's AWS CLI profile, no create. Main risk: cost and a wrong delete; creation needs the owner's answers to ROADMAP open questions 1 and 2.

**C4. macOS with Lima (phase 6).** Reuses: `maude-backup.py` unchanged (destination is another local folder outside iCloud; mount by Lima `mounts` instead of drvfs), the `maude-core` crate for the menu bar program, the bridge protocol (B6). First step: a Lima template for Ubuntu 26.04 with only `~/Maude` mounted, no home mount, no passwordless sudo, agent forwarding off, plus the marker file. Main risk: needs a Mac for every test; the two Lima defaults to switch off; vfkit is the DECIDED fallback, so keep Lima code in one small module.

## 6. Risks

| Risk | Effect | What we do |
|---|---|---|
| Migration copies wrong or half | lost logins or history | copy first, compare sha256, first backup verified, old data kept renamed, undo command |
| Old `rm -rf ~/.claude` line in an old bootstrap | deletes local logins | A1 ships first; share `.claude` is renamed so the old condition is false; setup stops creating it |
| Mount missing, writes go to the distro disk | backup lost with the distro | `mountpoint` and marker check before every write |
| Agent deletes or poisons the backup | no recovery, persistent hook after reinstall | day and week slots, fixed list, path and mode checks, honest note in docs; pull model kept as option |
| `os.replace` or `flock` behave badly on drvfs | torn files | unique names, lock on the distro disk, test on owner PC |
| History copy slow (1 GB) | agent exit feels slow | budget of 20 s, per-file resume, timer finishes |
| Timer does not run without a login | gaps in backup | after-agent hook, `Persistent=true`, test and document the limit |
| Restore overwrites newer data | lost work | never overwrite without `--force`, restore only into a fresh home |
| Bridge opens a bad address | phishing with the user's logins | the checks in B6, host ask, allow list outside the share, no shell |
| Agent floods the bridge | user fatigue, wrong "yes" | rate limit, pause after refusals |
| Tray update replaced by a bad file | malware path | SHA-256 from the release, staged swap, signed exe |
| Unsigned exe blocked | users cannot install | signing decision; no Defender exclusion |
| Slint license does not fit MIT | rework | check terms first; egui as default |
| TLS inspection breaks Rust downloads | no updates | use `curl.exe --ssl-no-revoke` first |
| Sign-in needs `localhost` return | agent login fails without interop | table in B6, test each agent, device flows as fallback |
| Several steps change `maude.py` (10,000 lines) | merge trouble | small hook, one new file for the tool |

## 7. Decisions needed from the owner

(Decided and moved to section 3: mount model, user-only delete of the old copy, one question in `maude update`, Python tool.)
4. Code signing: provider and cost (Azure Trusted Signing, SignPath, certificate)?
5. Is B5 (recent projects in the tray menu) wanted at all?
6. Tray update: ask first or silent weekly (same as ROADMAP open question 4)?
7. May the tray window use egui (MIT or Apache-2.0)? Slint terms are not checked yet.
8. May `loginctl enable-linger` be tested for the timer, if the plain timer does not run without a login?

**Round 3 (review of round 2).** A local `~/.claude` is mirrored as a whole (`CLAUDE_SKIP` list of caches only). The record `claude-local.json` is removed only by `--undo`. While the record says local and `~/.claude` is a link (or missing), saves never mark or delete the saved `.claude` history; `maude backup restore` makes it local again. `bring_back` merges the mirror and the `~/.claude.local-*` folders into a new migration. The migration rescans the share after the swap, stores `claude-share.json` and `forget-old` checks it. Relative links that leave the folder are rewritten. `~/.claude.link-old` is removed after a good migration. Teardown deletes the backup folder only after the distro is gone and passes `-DistroName` and `-InstallDir` to the elevated child. `agent_name` matches the program or the package, not any folder name. The state table test (link/local/missing x record x share x backup x operation) checks that no chat leaves every place.

**Round 4.** `bring_back` stops the migration on a file it cannot read, respects gone marks and lets a longer continuation of a chat win (restore does the same). Restore keeps the saved file times (`mt`). A save with a pending history restore returns 1. `forget-old` checks the stored sha256, refuses a never saved missing file and a damaged manifest. A local `~/.claude` is saved with statusline.sh, paste-cache and links that point out. `restore` with a link and a record makes the folder local first, then restores the logins. Teardown repeats the save, stops when it fails (`-SkipBackup` overrides) and names the loss of local Claude chats.
