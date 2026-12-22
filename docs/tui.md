# TUI

The Maude TUI is a full-screen Textual program. In the sandbox it starts by itself when you open a terminal. Type `maude tui` or `menu` to start it again.

![The Maude TUI](screenshot.png)

On Windows, `maude.exe` runs the same TUI. Some buttons are hidden there. See [maude.exe on Windows](windows-exe.md).

## Layout

The left side has the logo and the settings. The right side has the project list. The buttons are at the bottom.

Projects are sorted by last change, newest first. After you close a project, the cursor returns to it.

## Settings (left side)

| Control | What it does |
|---------|--------------|
| Autostart | The TUI starts at every new terminal. Clear the box to opt out. This creates `~/.maude/tui-disabled`, and you get the text banner instead. |
| Clear History | Off by default. When ticked, the next project you open starts Claude Code with no earlier conversation (no `--continue`). It is reset after each launch. |
| Agent | `Antigravity`, `Claude Code`, `Codex`, `Crush`, `GitHub Copilot CLI`, `Grok CLI`, `Kiro CLI`, `OpenCode` or `Perplexity CLI` (alphabetical by display name). Saved in `~/.maude/maude-tool`. The column shows `Grok` and `GH Copilot` for `Grok CLI` and `GitHub Copilot CLI`, and `Perplexity` for `Perplexity CLI`, a small chat with Perplexity Sonar that Maude brings itself (provider: your Perplexity key; Work by default; `/search <query>`, `/clear`, `/model <id>`, Escape quits). |
| Model | The models of the chosen agent. The first entry is always `auto`: Maude passes no model flag and the agent uses its own default. The list changes when you pick another agent (see below). A new user starts on Claude Code with `opus`; every other agent starts on `auto`. Claude Code's choice is saved in `~/.maude/maude-model` (`opus`; an empty model means Claude Code `auto`; an old `,high` suffix is still read and ignored). The model of every other agent is saved in `~/.maude/agent-models.json`, and comes back when you pick that agent again. |
| Provider | Who you sign in with for this agent: `Anthropic`, `Bedrock`, `AWS Kiro` (Claude Code only), `Foundry`, `Fireworks`, `Google`, `OpenAI`, `OpenRouter`, `Perplexity`, `xAI`, `Custom` or `Own login` (alphabetical; Own login last, only for Kiro CLI, GitHub Copilot CLI and Antigravity). Only the providers the agent can use are shown; the ones your Home/Work ticks do not allow are greyed out. Kiro CLI, GitHub Copilot CLI and Antigravity only have their own login. For Claude Code, Codex and Grok, the platform entry (`Anthropic`, `OpenAI`, `xAI`) uses the saved key, and without one the agent's own login (Claude Code asks you to sign in itself if you are not). Claude Code uses a saved Anthropic key only when "Use this API key" is ticked. |

Claude Code `auto` means no model flag, so Claude Code picks its own default, which is not the same as `opus`. Maude starts Claude Code itself (`~/.local/bin/claude`, never `~/bin/claude`) with `--permission-mode auto`.

The columns are in the order Agent, Provider, Model. There is no Thinking column: Maude never passes a thinking or effort flag. With eight agents the left side is tall. It fits a terminal of about 35 rows or more. In a smaller one (80x24, or the Windows Terminal default 120x30) it has a scrollbar: use the mouse wheel, or move with Tab and the arrow keys, which scroll the focused control into view.

### Agents

| Agent | Command | Model flag | Resume |
|-------|---------|------------|--------|
| Claude Code | `claude [model]` | model as the first word (`--model` outside the sandbox) | `--continue` |
| Codex | `codex` | `-m` | `resume --last` |
| Antigravity | `agy` | `--model` | `-c` |
| Grok CLI | `grok` | `-m` | `-c` |
| Kiro CLI | `kiro-cli chat` (`--trust-all-tools` always in the sandbox, outside it only with the Kiro box ticked: Kiro does not ask before it acts) | `--model` | `--resume` |
| GitHub Copilot CLI | `copilot` | `--model` | `--continue` |
| OpenCode | `opencode` | `--model provider/model` | `--continue` |
| Crush | `crush` | `--model provider/model` | `--continue` |

If an agent exits with an error code, Maude does not paint the TUI over the message. A normal quit (exit code 0, Ctrl+C: 130, a SIGINT/SIGTERM signal, or the Windows Ctrl+C status) is not an error. When a resume flag was used (agents that can fail for want of a session), Maude first starts the agent once more without it, keeping the model. If that run fails too, or no resume flag was used, it prints `<agent> exited with code N` and waits for Enter, adding "try Model: auto" when a model was passed. Once a week, when you open a project with an installed agent, Maude asks "Check for a <Agent> update?" in a Yes/No dialog (Yes is the default: Enter = Yes, Escape = No). Claude Code never asks. A missing agent: in the sandbox `maude update` installs all eight; on Windows and macOS Maude offers to install it when you open a project. Kiro CLI asks for a device-code sign-in on first use. In the sandbox in dev mode (Windows interop on), it opens the Windows browser to sign in with the script `kiro-wsl`, and uses the device code only if that fails.

### Model lists

The list for each agent comes from a JSON file, never from the code alone:

1. Built in: a copy of [`light/maude-models.json`](https://github.com/dirkpetersen/maude/blob/main/light/maude-models.json) inside `maude.py` (used when nothing else is available, for example `maude.exe` offline).
2. `~/.maude/models-default.json`: that same file, downloaded in the background once per day (at or after noon, like `maude.py`). A download is checked first (valid JSON, version 1, every agent has a `models` list) and written atomically. It takes effect at the next start, or at once when it arrives while the TUI runs.
3. `~/.maude/models.json` (optional, yours): per agent, `"models"` replaces the list (`[]` means `auto` only) and `"extra"` adds entries.

```json
{"agents": {"Codex": {"extra": [{"label": "mine", "id": "gpt-x"}]},
            "Crush": {"models": [{"label": "opus", "id": "anthropic/claude-opus-5-5"}]}}}
```

Claude Opus 5.6 and Sonnet 5.6 (released 2026-12-21) are the first Opus and Sonnet entries in the lists of Kiro CLI, GitHub Copilot CLI, OpenCode and Crush. The 5.5 entries stay below them, labelled `opus 5.5` and `son 5.5`. Claude Code keeps the `opus` and `sonnet` aliases, which Anthropic moves to the newest version.

`label` is shown and `id` is what the agent's command line gets. A label must be printable text without `[` or `]`, and is cut to 9 characters (the column width). Ids are checked: letters, digits and `._:/@+#-` only, and for Claude Code only `fable`, `opus`, `sonnet`, `haiku` or a `claude-*` id. `auto` is built in: it is always first and never listed twice. A corrupt file, a bad entry or an unknown `version` is ignored. If the saved model is not in the list of the chosen agent, the agent's default is selected (`opus` for Claude Code, `auto` for the others).

Claude Code, Kiro CLI, GitHub Copilot CLI and OpenCode list `fable`, `opus`, `sonnet`, `haiku` first, then vendor models (Kiro CLI: OpenAI GPT-6.2 Astra and Grok 4.7; GitHub Copilot CLI: OpenAI GPT-6.x and GPT-5.6). Codex lists OpenAI models and Grok CLI lists `grok-4.x`. Antigravity lists `gemini-4-hydrogen-high` and `gemini-3.8-flash-high`: its ids carry the thinking level, so add other variants with `"extra"` (`agy models` lists them). Crush is `auto` only for now: its model ids are not confirmed, so add your own with `"extra"`, or wait for the daily file. Grok CLI has no Claude models because they need a `[model.<id>]` entry in `~/.grok/config.toml` that Maude does not write.

Kiro CLI: when Maude continues a saved Kiro chat (`--resume`, Clear History off), Kiro keeps that chat's own model and ignores Model (kiro-cli 3.7.1 applies `--model` to new chats only). Tick Clear History to start a new chat on the picked model, or switch with `/model` inside Kiro.

### Outside the sandbox

Outside the sandbox (`maude.exe` and macOS) there is no separate restriction any more: the Home/Work ticks decide (see Home and Work). The old setting `native_only_approved` is gone.

## Home and Work

This is optional and off by default: Settings > Work/Home starts with the switch **Allow different settings for work and home projects**. While it is off, the tab has one tick column (Allowed); no project is asked, tagged or shown as Home or Work, and every project gets what Home and Work allow together. Stored tags and the old ticks are kept, so turning the switch on again brings them back. The rest of this section describes the switch on.

Every project is **Home** or **Work**. The Projects table shows it in the Features column: `Home` for a Home project, nothing for a Work project, `Untagged` when no choice was made yet. In Settings > Work/Home you tick which agents and which AI platforms each one allows. When you highlight a project, the agent, provider and model it was last launched with come back. Maude saves them when the project starts, not when you change a picker: if you only browse the pickers and go to another project, nothing changes. Open starts what the pickers show. A project that has no saved choice yet starts on the first agent (alphabetical order) that Home or Work allows: Claude Code with the default ticks, even when nothing is set up. The provider does not depend on the backend you use today or on saved keys. With the default Home/Work ticks, a Work or untagged project starts on Claude Code with Azure Foundry and a Home project on Claude Code with Anthropic. If you have no Anthropic API key but you are logged in with a claude.ai subscription, a Home project starts on Claude Code with Own login instead, so it opens at once. Once you changed any tick (or when Foundry is not allowed for the tag), it is the first allowed agent with the first provider in the Provider column that Home or Work allows (for example AWS Bedrock in Work). If it has no key yet, Open shows the Settings page for it. The last agent you used in another project is not used. A project without a tag shows what Home and Work allow together; when you open it, Maude asks Home or Work (Cancel = do not open). Press `t` to change the tag of a project. A new project asks Home or Work, and Create stays off until you choose. The Work/Home ticks are shared between the sandbox and maude.exe through `<share>/.maude/usage.json`; keys are never shared. The Home/Work tag of a project in the share is shared between the sandbox and maude.exe through `<share>/.maude/tags.json` (keyed by folder name); agent, provider and model stay per machine. Older Maude versions kept these two files as `.maude-usage.json` and `.maude-tags.json` in the share folder; Maude moves them into `.maude` by itself.

When Maude starts an agent, it checks the ticks again, removes the keys of every platform that is not the provider of this launch, and passes the Perplexity key only if the tag allows Perplexity. OpenCode, Crush, Codex and Grok get only the key of the selected provider, and their Model column lists the models of that provider. Codex can also use AWS Bedrock and Azure Foundry: it takes the credentials that Claude Code uses (the `bedrock` AWS profile, or the Foundry URL and key), and Maude passes the provider settings as command-line overrides without a secret; see [Codex with AWS Bedrock and Azure Foundry](codex-cloud-providers.md). Crush reads a config that Maude writes in `~/.maude/crush/<provider>/`. If the key for the provider is missing, Maude does not start the agent and opens Settings on that provider.

All projects start untagged. Maude does not tag a project by itself. Press `t` or right-click a project to set Home or Work. Maude also asks when you open an untagged project. An untagged project can use everything that Home or Work allow. A tag change does not change the "Last modified" date or the order of the list.

The first time you turn the Home/Work option on, Maude removes all old tags. The agent, provider and model of each project stay the same. Later, tags that you set are kept when you turn the option off and on. A one-time message explains this on all platforms. The Perplexity MCP checkbox is hidden.

## Project menu

Right click on a project, or press `m` (or Shift+F10), to open a small menu: **Open**, **Home**, **Work**, **Remove Home/Work flag** (the project is then untagged and keeps its agent, provider and model), **Rename...** and **Delete**. Escape closes it.

Rename works for projects in the Maude Projects folder. The name follows the rules of New project (spaces become hyphens). It cannot hold a slash, start or end with a dot, end with a space, use a Windows device name (`con`, `prn`, `aux`, `nul`, `com1` to `com9`, `lpt1` to `lpt9`, with or without an extension) or match another project, and a git worktree (its `.git` is a file) is refused. The New project dialog checks the same rules and shows the reason instead of creating the folder. Maude renames the folder and moves the Claude Code history, the Home/Work choice and the Perplexity chat with it. If Claude Code already has a history for the new name, both are kept and Maude warns. Other agents (Codex, Grok, Kiro, Copilot, OpenCode, Crush, Antigravity) keep their history inside their own files: they start a new session in the renamed folder. Claude Code may ask to trust the renamed folder again, and its up-arrow prompt history starts fresh (its per-folder entry in `~/.claude.json` is not moved, on purpose). On Windows, Maude moves the history of both the native and the sandbox side when you rename in the Windows Maude; a rename made inside the sandbox does not move native Windows history.

## Buttons

| Button | What it does |
|--------|--------------|
| Open Project | Starts the agent in the project folder with the chosen model. It resumes the last session when there is one (`--continue` for Claude Code). |
| + New | Creates a project. Spaces become hyphens. Git is set up for you. |
| Web UI | Starts or stops the [kanna](https://github.com/jakemor/kanna) web UI at `http://127.0.0.1:3210`. A web UI started here also stops when the TUI ends. |
| Setup Git | A 4-step wizard. See below. Also available as `maude github`. |
| Settings | Opens the Settings window (formerly "Set Creds"). Four tabs. **Work/Home** (first): ticks for Home and Work, for the AI agents (Antigravity, Claude Code, Codex, Crush, GitHub Copilot, Grok, Kiro, OpenCode) and for the AI platforms (Anthropic, AWS Bedrock, AWS Kiro, Azure Foundry, Fireworks, Google, OpenAI, OpenRouter, Perplexity, xAI, Custom). By default Claude Code and Codex are ticked for Home and Work; Antigravity (agent) and Google (platform) are ticked for neither (tick both to use Antigravity); Kiro, GitHub Copilot, Perplexity (agent and platform), AWS Bedrock and Azure Foundry are ticked for Work only; all others for Home only (except those two). Ticks you saved are never changed by these defaults. The ticks decide which agents and platforms a Home or Work project may use; they are checked again when an agent starts. The tab also has the box "Kiro: allow all actions without asking (permissions.yaml)" (all platforms, off by default; it writes `~/.kiro/settings/permissions.yaml` and never changes a file of your own; in the sandbox, the Kiro CLI that Maude starts has `--trust-all-tools` whatever this box says) and, in the sandbox only, "Skip permission prompts for Claude Code (bypassPermissions)". **Keys/Auth**: choose a platform, then enter its fields. **Custom**: your own endpoint. **Paste**: `export` lines. Keys/Auth holds **Anthropic** (Claude Login button, an `ANTHROPIC_API_KEY` field and "Use this API key": checked = Maude starts Claude with this key, even if you are logged in; unchecked = the key is kept but Claude Login / Bedrock / Foundry are used), **AWS Bedrock**, **AWS Kiro** (no key: a note only, see below), **Azure Foundry**, and one API key each for Fireworks, Google, OpenAI, OpenRouter, Perplexity and xAI (kept in `~/.maude/keys/`; the agent that uses that provider gets its key at launch; Save stores every one you typed). Save stores the platform shown. **AWS Kiro** (sandbox only, Work by default) lets Claude Code use your Kiro subscription: it uses your `kiro-cli` login and starts a local gateway (see Security). The first time, Maude offers to install the gateway (about a minute; it needs Python 3.14, which `uv` installs for you, no sudo), signs you in to Kiro with the device code flow if needed, and starts it on 127.0.0.1. It keeps running between launches; its state is in `~/.maude/kiro-gateway.json` and its log in `~/.maude/kiro-gateway.log`. The Model picker has no effect on this provider: Claude Code gets Kiro's own `auto` model, unless you add a full `claude-*` id in `~/.maude/models.json`. Maude refuses AWS Kiro while the Settings box "Kiro: allow all actions without asking" is on. Kiro can still read files you can read and repeat them in answers; Claude Code's own tools do not run. A project that already uses Foundry or Bedrock keeps its saved choice. AWS Kiro is the default only when it is the first provider that Work allows. Check the [Kiro terms](https://kiro.dev/faq/) before you use it. Custom takes a type (OpenAI-compatible or Anthropic-compatible), a URL, an API key and an optional model name. OpenCode uses an OpenAI-compatible endpoint with a model name (Model `auto`); the Anthropic type is only stored for now (key in `~/.maude/keys/custom-anthropic`). Remove deletes the endpoint. `http://` is only accepted for localhost. Credentials are saved to `~/.azure/clauderc` (mode 0600); the Anthropic key and the OpenCode key are kept in their own files `~/.maude/anthropic-key` and `~/.maude/opencode-key`, the OpenCode endpoint goes to `~/.config/opencode/opencode.json`, other settings to `~/.maude/settings.json`. API key mode works on every platform (Maude starts Claude Code itself). The old "Default to AWS Bedrock" checkbox is gone: each project picks its own provider. A clauderc it parked as `clauderc.inactive` is moved back once at the next start, only when no active clauderc exists. After the move a hand-run `claude`, `maude web` and the reviewer CLIs follow that file (Foundry if it holds the Foundry flag); projects saved with Bedrock stay Bedrock. Saving warns when an agent is ticked for Home or Work but none of its platforms is (for example Codex for Work without OpenAI); the greyed agent in the project list shows the same sentence as a tooltip. |
| Command Line | Closes the TUI and returns to the shell. |

## Keys

| Key | Action |
|-----|--------|
| `Enter` | Open the selected project |
| `n` | New project |
| `t` | Change the tag of the selected project (Home or Work). The agent, provider and model shown are checked against the new tag and the allowed choice is saved. |
| `m` or Shift+F10 | Open the project menu (also a right click on a project). |
| `d` | Delete the selected project. It moves to `Projects/.deleted/`. An older deleted copy with the same name stays; the new one gets a time stamp. |
| `q` | Quit to the shell |

## Credentials

If no LLM credentials are set, the TUI shows the Settings window at start. Maude checks `ANTHROPIC_API_KEY`, `ANTHROPIC_FOUNDRY_API_KEY`, `~/.aws/credentials` and `~/.azure/clauderc`. The Web UI button opens the same window when credentials are missing.

## Setup Git

The wizard has four steps:

1. Look up your GitHub user name to fill in name and email.
2. Find or make an ed25519 SSH key, and test it with `ssh -T git@github.com`.
3. Find or make a GPG key, and test it with a signed message.
4. Set `user.name`, `user.email` and `init.defaultBranch=main`. Install `keychain` and add it to `~/.bashrc`.

You paste the public keys into GitHub yourself. The wizard needs no `gh` login.

## Azure Foundry: older model versions

On Azure Foundry a model works only when you deployed it. Maude asks for the newest ids (for example `claude-opus-5-6`; Opus 5.5 and Sonnet 5.5 stay as older versions to fall back to). In Settings > Keys/Auth > Azure Foundry the box "If a model is not available, try older versions" is on by default (`foundry_older_models` in `~/.maude/settings.json`).

- Before Claude Code or Codex starts with the provider Foundry, Maude sends one tiny request per candidate id to your Foundry URL (all in parallel, 5 s each, 10 s at most, one line "Checking which Foundry models are available..."). Only a clear "deployment or model does not exist" counts as missing. A 200 or a 400 about parameters means the model exists. 401, 403, 429, 5xx, a timeout or a network error is "unknown": Maude keeps what it knew and asks again at the next start, but not more than once per 10 minutes.
- Versions, newest first: Opus 5.6, 5.5, 5, 4.8, 4.7; Sonnet 5.6, 5.5, 5, 4.6; Fable 5.2, 5.1, 5; Haiku 5.5, 4.5. Codex (Model auto): gpt-6.3-astra, gpt-6.2-astra, gpt-6-astra.
- The result is kept in `~/.maude/foundry-models.json` (mode 0600), tied to a sha256 of your URL and key (never the key). A new URL or key means a new check. After 7 days Maude looks for newer versions again, also with `MAUDE_NO_UPDATE` set (it installs nothing), and says "Opus 5.5 is now available on Foundry." when one appears.
- `ANTHROPIC_DEFAULT_*_MODEL` in your clauderc or environment always wins and is not checked. A model you pick by full id is not replaced.
- Claude Code also gets `--fallback-model` with up to three older ids of the model family (Foundry only), so it can switch at run time. The Web UI only reads the saved result.
- Box off: no request, no flag, the newest ids as before.

## Updates

The TUI downloads a new `maude.py` from GitHub once per day, at or after noon. The new version runs at the next start.

Kiro CLI must be version 3.12.0 or newer, so that it can sign in with a work email. Maude checks this before each Kiro use and asks to update an older version. `maude update` updates an installed old version. A missing Kiro CLI is not installed by `maude update`.

Kiro CLI signs in with your browser by default. Maude prints a link that you open in Windows. If the browser sign-in does not work, tick "Kiro: sign in with a device code (no browser)" in Settings (sandbox only).
