#!/usr/bin/env python3
"""
maude.py — Textual TUI for the Maude sandbox.
Always launched via:  maude tui
"""
from __future__ import annotations  # macOS /usr/bin/python3 is 3.9: `X | None` annotations must not run at def time

import asyncio
import contextlib
import hashlib
import json
import ntpath
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from rich.text import Text
from rich.color import Color
from datetime import datetime
from pathlib import Path
from typing import Optional

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.coordinate import Coordinate
from textual.message import Message
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets.option_list import Option
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Log,
    OptionList,
    RichLog,
    RadioButton,
    RadioSet,
    Select,
    Static,
    TextArea,
)

# ── Platform layer ─────────────────────────────────────────────────────────
# One source for every platform. Any platform that is neither Windows nor macOS keeps the
# Linux sandbox behaviour. Windows (maude.exe) and macOS run natively, outside the sandbox.
FROZEN = bool(getattr(sys, "frozen", False))  # inside maude.exe (PyInstaller)
PLATFORM = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux-sandbox"
IS_WIN = PLATFORM == "windows"
IS_MAC = PLATFORM == "macos"
SANDBOXED = PLATFORM == "linux-sandbox"  # running inside the Maude WSL sandbox (or any Linux)
NATIVE = not SANDBOXED                   # running on the host OS, outside any sandbox
if IS_WIN:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # maude_exe.py sits next to us
    import maude_exe as mx

# Feature map: one line per feature, one column per platform. Later packages flip their own line.
# Web UI and Autostart stay off on Windows and macOS permanently.
FEATURES = {
    #  feature      linux-sandbox  windows  macos
    "web":       {"linux-sandbox": True, "windows": False, "macos": False},
    "togithub":  {"linux-sandbox": True, "windows": True,  "macos": True},
    "github":    {"linux-sandbox": True, "windows": True,  "macos": True},   # Setup Git(hub)
    "creds":     {"linux-sandbox": True, "windows": True,  "macos": True},   # Settings -> ~/.maude/clauderc
    "update":    {"linux-sandbox": True, "windows": True,  "macos": True},
    "autostart": {"linux-sandbox": True, "windows": False, "macos": False},
    "perplexity": {"linux-sandbox": False, "windows": False, "macos": False},  # hidden: the code stays, see sync_perplexity
}
FEATURE_WIDGETS = {"web": "#btn-web", "togithub": "#btn-togithub", "github": "#btn-github",
                   "creds": "#btn-creds", "update": "#btn-update", "autostart": "#autostart",
                   "perplexity": "#perplexity"}


def current_platform() -> str:
    """PLATFORM, re-derived from IS_WIN/IS_MAC so tests that force those flags are honoured."""
    return "windows" if IS_WIN else "macos" if IS_MAC else "linux-sandbox"


def is_native() -> bool:
    """Running on the host OS (Windows/macOS), not in the sandbox. Honours forced IS_WIN/IS_MAC like current_platform()."""
    return current_platform() != "linux-sandbox"


def replace_retry(src, dst) -> None:
    """os.replace that, on Windows only, retries a transient PermissionError (an antivirus or indexer holding the
    file for a moment): 5 tries, 50 ms apart. Any other error, and the last PermissionError, propagate."""
    tries = 5 if IS_WIN else 1
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05)


def feature_on(name: str) -> bool:
    return FEATURES[name][current_platform()]


def hidden_widgets() -> tuple:
    """CSS ids of the buttons/toggles to hide on this platform."""
    return tuple(w for f, w in FEATURE_WIDGETS.items() if not feature_on(f))


def plat_projects_dir() -> Path:
    return Path(mx.projects_dir()) if IS_WIN else Path.home() / "Maude" / "Projects"


def _outside_json(file: Path | None = None) -> Path:
    return file or (Path.home() / ".maude" / "projects.json")


def _load_outside_json(file: Path | None = None) -> tuple[list, bool]:
    """(folders, ok). ok is False when the file exists but is not a JSON list (or cannot be read)."""
    f = _outside_json(file)
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return [], True
    except (OSError, ValueError, RecursionError):
        return [], False
    if not isinstance(data, list):
        return [], False
    return [p for p in data if isinstance(p, str) and p], True


def read_outside_json(file: Path | None = None) -> list:
    """macOS: folders outside the share, from ~/.maude/projects.json (a JSON list of paths)."""
    return _load_outside_json(file)[0]


def _write_outside_json(items: list, file: Path | None = None) -> None:
    """Atomic write via a unique temp file in the same dir, mode 0600."""
    f = _outside_json(file)
    f.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f.name + ".", suffix=".tmp", dir=str(f.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(items, indent=2))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, f)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _update_outside_json(change, file: Path | None = None) -> None:
    """Read-modify-write under an advisory lock (POSIX). An unparseable file is never overwritten
    silently: a copy is kept as projects.json.bad[.N] first."""
    f = _outside_json(file)
    f.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = None
    try:
        import fcntl
        lock = open(str(f) + ".lock", "a")
        fcntl.flock(lock, fcntl.LOCK_EX)
    except (ImportError, OSError):
        pass
    try:
        items, ok = _load_outside_json(file)
        if not ok and f.exists():
            n, bad = 0, Path(str(f) + ".bad")
            while bad.exists():
                n += 1
                bad = Path(f"{f}.bad.{n}")
            try:
                shutil.copy2(f, bad)
            except OSError:
                return  # cannot keep a copy: refuse to overwrite
        new = change(items)
        if new != items or not ok:
            _write_outside_json(new, file)
    finally:
        if lock is not None:
            lock.close()


def add_outside_json(folder: str, file: Path | None = None) -> None:
    _update_outside_json(lambda items: items if folder in items else items + [folder], file)


def remove_outside_json(folder: str, file: Path | None = None) -> None:
    _update_outside_json(lambda items: [p for p in items if p != folder], file)


def plat_outside_projects() -> list:
    """Folders registered outside the share: Windows registry (via mx), macOS JSON, else none."""
    return list(mx.read_projects()) if IS_WIN else read_outside_json() if IS_MAC else []


def plat_add_outside(folder: str) -> None:
    if IS_WIN:
        mx.add_project(folder)
    elif IS_MAC:
        add_outside_json(folder)


def plat_remove_outside(folder: str) -> None:
    if IS_WIN:
        mx.remove_project(folder)
    elif IS_MAC:
        remove_outside_json(folder)


MAC_TOOL_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
MAC_GIT_STUB = "/usr/bin/git"  # Apple's stub: without the Command Line Tools it only pops the install dialog
_mac_clt_cache: list = [None]  # per process: does `xcode-select -p` succeed (None = not checked yet)


def mac_clt_ready(run=None) -> bool:
    """macOS: are the Command Line Tools installed (so /usr/bin/git is real git, not Apple's stub)?
    Only a True answer is cached (per process): while the tools are missing it is re-checked, so an
    install done outside Maude is noticed. A timeout counts as not ready. mac_ensure_tool also resets
    the cache after an install attempt. An injected `run` (tests) is never cached."""
    if run is None and _mac_clt_cache[0]:
        return True
    try:
        ok = (run or subprocess.run)(["xcode-select", "-p"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if run is None and ok:
        _mac_clt_cache[0] = True
    return ok


def plat_tool(name: str) -> str | None:
    """Full path of an executable, or None. Windows delegates to maude_exe; macOS also looks in the
    Homebrew and per-user bin dirs (a GUI-launched or fresh shell may not have them on PATH)."""
    if IS_WIN:
        return mx.find_git() if name == "git" else mx.find_gh() if name == "gh" else mx.find_tool(name)
    found = shutil.which(name)
    if not IS_MAC:
        return found
    if found and not (name == "git" and found == MAC_GIT_STUB and not mac_clt_ready()):
        return found
    home = Path.home()
    for d in (*MAC_TOOL_DIRS, str(home / ".local" / "bin"), str(home / ".bun" / "bin")):
        cand = shutil.which(name, path=d)
        if cand and not (name == "git" and cand == MAC_GIT_STUB and not mac_clt_ready()):
            return cand
    return None


def plat_real_claude() -> str:
    """The real claude binary, never the ~/bin/claude script. Sandbox: always ~/.local/bin/claude (the
    path even when it is missing: callers check os.access and offer the install, so a bare "claude" can never
    find the wrapper). macOS: plat_tool or "claude" when not found. Windows: mx.find_claude or "claude"."""
    if IS_WIN:
        return mx.find_claude(os.environ["USERPROFILE"]) or "claude"
    real = Path.home() / ".local" / "bin" / "claude"
    if os.access(real, os.X_OK) or not IS_MAC:
        return str(real)
    return plat_tool("claude") or "claude"


# ── macOS: offer to install a missing tool (never sudo, always asks, user level) ──
# Windows has maude_exe.ensure_tool/offer_git/offer_gh; this is the macOS counterpart. The plan is
# pure (mac_install_plan); mac_ensure_tool is the one runner and must be called while the TUI is
# suspended (it asks on the console). Nothing here installs Homebrew.

# Binary name -> the name shown to the user.
MAC_TOOL_LABELS = {"claude": "Claude Code", "git": "Git", "gh": "GitHub CLI",
                   "kiro-cli": "Kiro CLI", "opencode": "OpenCode", "crush": "Crush",
                   "codex": "Codex", "agy": "Antigravity", "grok": "Grok", "copilot": "Copilot CLI"}
# Agent key -> the command (binary) each agent installs, for the TUI picker to launch. Same table in
# maude_exe.py (AGENT_BINARIES); tests/test-maude-exe.sh checks the two stay equal.
AGENT_BINARIES = {"codex": "codex", "antigravity": "agy", "grok": "grok", "copilot": "copilot"}
MAC_BREW_URL = "https://brew.sh"
# gh / opencode / crush: (brew formula, manual-install URL)
_MAC_BREW_TOOLS = {
    "gh": ("gh", "https://cli.github.com"),
    "opencode": ("opencode", "https://opencode.ai"),
    "crush": ("charmbracelet/tap/crush", "https://github.com/charmbracelet/crush"),
}
# codex / agy / copilot: Homebrew casks (formulae.brew.sh/cask/codex, /cask/antigravity-cli,
# /cask/copilot-cli; docs.github.com "Install Copilot CLI"). Without brew the vendor's own script is used
# (_MAC_CURL_INSTALL). Binary name -> (cask, manual-install URL).
_MAC_BREW_CASKS = {
    "codex": ("codex", "https://github.com/openai/codex"),
    "agy": ("antigravity-cli", "https://antigravity.google/docs/cli/install"),
    "copilot": ("copilot-cli", "https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli"),
}
# Official installers, run through bash with pipefail so a failed download is an error, not an empty
# script that "succeeds". claude puts its binary in ~/.local/bin. The Kiro script, on macOS, normally
# copies "Kiro CLI.app" to /Applications and opens it (the app is expected to set up the command);
# only its zip fallback installs ~/.local/bin/kiro-cli itself. The script creates no symlink.
_MAC_CURL_INSTALL = {
    "claude": "set -o pipefail; curl -fsSL https://claude.ai/install.sh | bash",
    "kiro-cli": "set -o pipefail; curl -fsSL https://cli.kiro.dev/install | bash -s -- --no-modify-path",
    # no Homebrew package for grok: its official script only (x.ai/cli/install.sh, installs ~/.grok/bin + a link in ~/.local/bin)
    "grok": "set -o pipefail; curl -fsSL https://x.ai/cli/install.sh | bash",
}
# Used only when brew is missing (see _MAC_BREW_CASKS). The scripts install in the user's home, never sudo.
_MAC_CURL_FALLBACK = {
    "codex": "set -o pipefail; curl -fsSL https://chatgpt.com/codex/install.sh | CODEX_NON_INTERACTIVE=true sh",
    "agy": "set -o pipefail; curl -fsSL https://antigravity.google/cli/install.sh | bash",
    "copilot": "set -o pipefail; curl -fsSL https://gh.io/copilot-install | bash",
}
MAC_NOT_FOUND_HINT = {
    "kiro-cli": "The Kiro installer opens \"Kiro CLI.app\" (in /Applications) to finish setup. Wait for "
                "that to complete, or open the app once yourself, then try again.",
}


def mac_install_plan(tool: str, have_brew: bool) -> tuple[list[str] | None, str, str]:
    """Pure. How to install `tool` (a binary name) on macOS without sudo.
    Returns (argv, shown, note): argv = the command to run (None = Maude cannot install it here),
    shown = the command line, or the hint text when argv is None, note = an extra line for the user
    ("" if none). A "brew" argv[0] is a bare name, the runner substitutes the resolved path."""
    if tool in _MAC_CURL_INSTALL:
        cmd = _MAC_CURL_INSTALL[tool]
        return ["/bin/bash", "-c", cmd], cmd, ""
    if tool == "git":
        if have_brew:
            return ["brew", "install", "git"], "brew install git", ""
        return (["xcode-select", "--install"], "xcode-select --install",
                "This opens a macOS dialog (Apple Command Line Tools, about 1 GB): click Install there, "
                "wait until it finishes, then come back here.")
    if tool in _MAC_BREW_CASKS:
        cask = _MAC_BREW_CASKS[tool][0]
        if have_brew:
            return ["brew", "install", "--cask", cask], f"brew install --cask {cask}", ""
        cmd = _MAC_CURL_FALLBACK[tool]
        return ["/bin/bash", "-c", cmd], cmd, ""
    if tool in _MAC_BREW_TOOLS:
        formula, url = _MAC_BREW_TOOLS[tool]
        if have_brew:
            return ["brew", "install", formula], f"brew install {formula}", ""
        return (None, f"Install Homebrew first ({MAC_BREW_URL}), then run: brew install {formula}\n"
                      f"Or see {url} for other ways to install it. Maude does not install Homebrew.", "")
    return None, f"No automatic install is known for {tool}.", ""


def _mac_find(name: str, which=None, run=None) -> str | None:
    """plat_tool, except that Apple's /usr/bin/git stub (present without the Command Line Tools,
    it only pops the install dialog) does not count as an installed git."""
    found = (which or plat_tool)(name)
    if name == "git" and found == MAC_GIT_STUB and not mac_clt_ready(run):
        return None
    return found


def mac_ensure_tool(tool: str, find=None, ask=None, run=None, say=print, quiet_hint: bool = False,
                    force: bool = False) -> str | None:
    """Return the path of `tool` (a binary name) on macOS, offering to install it when missing.
    None = not available (declined, no installer, failed or not found yet; the reason was printed,
    except the no-installer hint with quiet_hint=True). Asks y/N and shows the command first.
    Never runs an installer without a yes, never uses sudo. force=True: update an installed tool (the caller
    already asked; brew upgrades instead of installing) and return its path."""
    find = find or _mac_find
    ask = ask or input
    run = run or subprocess.run
    exe = find(tool)
    if exe and not force:
        return exe
    label = MAC_TOOL_LABELS.get(tool, tool)
    brew = find("brew")
    argv, shown, note = mac_install_plan(tool, brew is not None)
    if argv is None:
        if not quiet_hint:
            say(f"{label} is not installed.\n{shown}")
        return None
    if argv[0] == "brew":
        argv = [brew, *(["upgrade"] if force else ["install"]), *argv[2:]]
        if force:
            shown = shown.replace("brew install", "brew upgrade")
    elif force and tool == "kiro-cli":  # the Kiro installer asks "replace? (y/N)" without --force (as the sandbox lib passes it)
        shown = argv[2] + " --force"
        argv = [*argv[:2], shown]
    say(f"{'Updating ' + label if force else label + ' is not installed.'}\nCommand that will run: {shown}")
    if note:
        say(note)
    try:
        yes = True if force else ask(f"Install {label} now? [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        yes = False
    if not yes:
        return None
    try:
        rc = run(argv, check=False).returncode
    except KeyboardInterrupt:
        say(f"{label} install cancelled.")
        return None
    except OSError as err:
        say(f"Could not run the {label} installer: {err}")
        return None
    xcode = tool == "git" and argv[0] == "xcode-select"
    _mac_clt_cache[0] = None  # an install was attempted: re-check the Command Line Tools
    if xcode:  # the dialog installs in the background
        try:
            ask("Press Enter when the Command Line Tools installation has finished. ")
        except (EOFError, KeyboardInterrupt):
            pass
    elif rc:
        say(f"The {label} install failed (exit code {rc}).")
        return None
    exe = find(tool)  # re-resolve: ~/.local/bin, /opt/homebrew/bin are searched by plat_tool
    if not exe:
        if xcode:
            say("Git is not installed yet: the Command Line Tools are not finished (Apple's dialog may "
                "have been cancelled or is still running). Try again when it has finished.")
        else:
            say(MAC_NOT_FOUND_HINT.get(tool) or
                f"{label} was installed but is not found yet. Open a new terminal window and try again.")
    return exe


_mac_offered = set()  # binary names already offered in this process


def mac_offer(tool: str) -> None:
    """Once per Maude process: offer to install git or gh when missing (the macOS counterpart of
    mx.offer_git / mx.offer_gh). Silent when Maude has no installer for it. Declined stays declined."""
    if tool in _mac_offered:
        return
    _mac_offered.add(tool)
    mac_ensure_tool(tool, quiet_hint=True)


def clauderc_path(create: bool = False) -> Path:
    """The one place Claude credentials (`export K='V'` lines, single-quoted, see _sh_quote) live.
    Sandbox: ~/.azure/clauderc (read by the ~/bin/claude wrapper). Windows/macOS: ~/.maude/clauderc
    (there is no wrapper; Maude itself loads it, see plat_claude_env). create=True makes ~/.maude
    (mode 0700) through maude_dir(); reads must not create anything."""
    if current_platform() == "linux-sandbox":
        return Path.home() / ".azure" / "clauderc"
    return (maude_dir() if create else STATE_DIR) / "clauderc"


def clauderc_inactive_path() -> Path:
    """The file an old "Default to AWS Bedrock" box parked clauderc as. Only migrate_parked_clauderc reads it."""
    p = clauderc_path()
    return p.with_name(p.name + ".inactive")


def migrate_parked_clauderc() -> bool:
    """Once per machine in effect: the box "Default to AWS Bedrock" is gone (each project picks its provider), so a
    clauderc it parked as clauderc.inactive is moved back, but only when no active clauderc exists. With both files
    nothing is touched (the active one is used). A rename keeps the 0600 mode and is atomic. True when moved."""
    try:
        active, parked = clauderc_path(), clauderc_inactive_path()
        if parked.is_file() and not os.path.lexists(active):
            parked.rename(active)
            return True
    except OSError:
        pass
    return False


_BEDROCK_PROFILE_RE = re.compile(r"^\[(profile\s+)?bedrock\]", re.MULTILINE)
_DUMMY_API_KEY = "sk-ant-dummy"


def claude_backend(rc: dict, environ, logged_in: bool, aws_config: str, sandbox: bool = False) -> tuple[str, dict]:
    """(backend, env). Pure. backend is "custom", "login", "foundry", "bedrock", "anthropic" or "" (unknown: the
    child inherits the environment). env is what the ~/bin/claude dok wrapper would add for it, in the wrapper's
    order of precedence (custom ANTHROPIC_BASE_URL, claude.ai login, Foundry, Bedrock); a None value = remove the
    variable. `rc` = parsed clauderc, `environ` = ambient env, `logged_in` = a claude.ai login exists, `aws_config`
    = text of ~/.aws/config.
    sandbox=True is the wrapper's own world: it applies without any clauderc, sets the 0 flags always, and an
    ambient [bedrock] profile in ~/.aws/config selects Bedrock even without the flag (so an existing sandbox user
    of any backend keeps it). Windows/macOS (sandbox=False): applies only to a Maude-saved state, ambient files
    alone never select a backend; with no clauderc and no active key the result is ("", {}), so a
    login-only user keeps Claude Code's own model ids."""
    if not rc and not sandbox:
        return "", {}  # Windows/macOS without anything Maude saved: Claude Code's own defaults, nothing pinned
    env: dict = dict(rc)
    merged = {**environ, **rc}  # the wrapper sources clauderc over the environment

    def set_(k: str, v) -> None:
        if v is None:
            if k in merged:
                env[k] = None
        else:
            env[k] = v

    def zero(*names: str) -> None:
        for k in names:
            if sandbox or k in merged:
                env[k] = "0"

    backend = ""
    if merged.get("ANTHROPIC_BASE_URL"):  # custom endpoint: no cloud backend
        backend = "custom"
        zero("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY")
        # The dummy key only skips the key approval prompt; an ANTHROPIC_AUTH_TOKEN (Bearer) is the real credential.
        if not merged.get("ANTHROPIC_AUTH_TOKEN") and not str(merged.get("ANTHROPIC_API_KEY", "")).startswith("sk-ant-"):
            env["ANTHROPIC_API_KEY"] = _DUMMY_API_KEY
    elif logged_in:  # login wins: clear every cloud setting
        backend = "login"
        for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
            set_(k, None)
        zero("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY")
    elif merged.get("CLAUDE_CODE_USE_FOUNDRY") == "1":
        url, key = merged.get("ANTHROPIC_FOUNDRY_BASE_URL"), merged.get("ANTHROPIC_FOUNDRY_API_KEY")
        if url and key:  # incomplete: the wrapper would refuse to start, we just add nothing
            backend = "foundry"
            env["ANTHROPIC_BASE_URL"] = url
            env["ANTHROPIC_API_KEY"] = _DUMMY_API_KEY
            env["CLAUDE_CODE_USE_BEDROCK"] = "0"
    elif ((rc.get("CLAUDE_CODE_USE_BEDROCK") == "1" or sandbox)
          and _BEDROCK_PROFILE_RE.search(aws_config)):
        backend = "bedrock"
        env.update(CLAUDE_CODE_USE_BEDROCK="1", CLAUDE_CODE_USE_FOUNDRY="0",
                   AWS_DEFAULT_REGION="us-west-2", AWS_PROFILE="bedrock")
        set_("ANTHROPIC_API_KEY", None)
    elif merged.get("ANTHROPIC_API_KEY"):
        backend = "anthropic"
    return backend, env


def claude_env_from(rc: dict, environ, logged_in: bool, aws_config: str) -> dict:
    """The Windows/macOS environment diff of claude_backend (kept for its callers and tests)."""
    return claude_backend(rc, environ, logged_in, aws_config)[1]


# Model ids per backend, copied from the dok claude-wrapper ("Model Configuration"; the wrapper moves to Fable 5.2 too, in its own repo). Login, Foundry and the
# Anthropic key use the plain ids, Bedrock and a custom endpoint the "global.anthropic." ones. A value already set in
# clauderc or the environment wins (the wrapper's ${VAR:-default}).
# Azure Foundry serves only the models a user deployed: per family the ids Maude tries, newest first (ids checked
# against platform.claude.com models overview and the Foundry deployment table).
FOUNDRY_VERSIONS = {"FABLE": ["claude-fable-5-2", "claude-fable-5-1", "claude-fable-5"],
                    "OPUS": ["claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7"],
                    "SONNET": ["claude-sonnet-5-6", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6"],
                    "HAIKU": ["claude-haiku-5-5", "claude-haiku-4-5"],
                    "CODEX": ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra"]}  # CODEX = Codex on Foundry, model auto
CLAUDE_IDS = {"FABLE": "claude-fable-5-2", "OPUS": "claude-opus-5-6", "SONNET": "claude-sonnet-5-6",
              "HAIKU": "claude-haiku-5-5"}  # = the newest of FOUNDRY_VERSIONS (tests/test-foundry-models.sh checks)
# Per the Foundry docs only these older ids need "[1m]" for the 1M window (newer ones run 1M by default).
FOUNDRY_ONE_M = ("claude-opus-4-6", "claude-sonnet-4-6")
CLAUDE_PREFIXED_BACKENDS = ("bedrock", "custom")
BEDROCK_ID_PREFIX = "global.anthropic."
# What the wrapper sets for a bypass (IS_SANDBOX=1 declares a sandbox; the two silence the rm prompts that still
# fire under a bypass). A value the user already has wins.
BYPASS_ENV = {"IS_SANDBOX": "1", "CLAUDE_CODE_DISABLE_INLINE_SHELL_RM_PROMPT": "1",
              "CLAUDE_CODE_DISABLE_SUBSTITUTION_RM_PROMPT": "1"}


def claude_model_ids(backend: str, merged: dict, remembered: dict | None = None) -> dict:
    """Pure. The ANTHROPIC_DEFAULT_*_MODEL and ANTHROPIC_SMALL_FAST_MODEL values the wrapper exports for a backend
    ({} for an unknown one and for the Anthropic key: the wrapper never had that branch, Claude's defaults apply).
    Opus and fable get the 1M "[1m]" suffix (once), sonnet too except with a login (1M is not in the plan), none
    for a custom endpoint."""
    if not backend or backend == "anthropic":
        return {}
    prefix = BEDROCK_ID_PREFIX if backend in CLAUDE_PREFIXED_BACKENDS else ""
    ids = {}
    for name, base in CLAUDE_IDS.items():
        k = f"ANTHROPIC_DEFAULT_{name}_MODEL"
        if backend == "foundry" and remembered and remembered.get(name):  # the newest version that is deployed
            base = remembered[name]
        v = merged.get(k) or prefix + base
        one_m = (backend != "custom" and name != "HAIKU"
                 and not (name == "SONNET" and backend == "login"))
        if backend == "foundry" and base != CLAUDE_IDS[name]:  # an older id: "[1m]" only where the docs need it
            one_m = base in FOUNDRY_ONE_M
        if one_m and not v.endswith("[1m]"):
            v += "[1m]"
        ids[k] = v
    ids["ANTHROPIC_SMALL_FAST_MODEL"] = ids["ANTHROPIC_DEFAULT_HAIKU_MODEL"]
    return ids


# ── Azure Foundry: which model versions are deployed ────────────────────────────────────────────────────────────
# Before a Claude Code or Codex launch on Foundry Maude sends one tiny request per candidate id (all in parallel) and
# remembers the newest id that exists per family in ~/.maude/foundry-models.json, bound to a hash of URL + key.
FOUNDRY_RECHECK = 7 * 86400   # look for newer versions again after this long
FOUNDRY_RETRY = 600           # after an unclear answer (or nothing found) ask again at most this often
FOUNDRY_REQ_TIMEOUT = 5
FOUNDRY_TOTAL = 10
FOUNDRY_FILE = "foundry-models.json"


def foundry_older_on() -> bool:
    return load_settings().get("foundry_older_models") is not False


def foundry_bind(url: str, key: str) -> str:
    """A sha256 of URL and key: the file is only valid for the setup it was made for. Never the key itself."""
    return hashlib.sha256(("maude-foundry-v1\0" + (url or "").rstrip("/") + "\0" + (key or "")).encode("utf-8")).hexdigest()


def foundry_file_read() -> dict:
    try:
        d = json.loads(_decode_state((STATE_DIR / FOUNDRY_FILE).read_bytes()))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def foundry_ids(data: dict | None, merged: dict) -> dict:
    """Pure. {family: id} remembered for this URL and key ({} when none or the file belongs to another setup).
    Only ids of FOUNDRY_VERSIONS are taken from the file."""
    if not data:
        return {}
    url, key = merged.get("ANTHROPIC_FOUNDRY_BASE_URL"), merged.get("ANTHROPIC_FOUNDRY_API_KEY")
    if not url or not key or data.get("bind") != foundry_bind(url, key):
        return {}
    out = {}
    for fam, e in (data.get("families") or {}).items():
        i = e.get("id") if isinstance(e, dict) else None
        if fam in FOUNDRY_VERSIONS and i in FOUNDRY_VERSIONS[fam]:
            out[fam] = i
    return out


def foundry_id(fam: str, base: str) -> str:
    """The id Claude Code gets for `base` on Foundry (with "[1m]" where today's rule or the docs want it)."""
    one_m = (fam != "HAIKU") if base == CLAUDE_IDS.get(fam) else base in FOUNDRY_ONE_M
    return base + "[1m]" if one_m else base


def foundry_fallbacks(primary: str) -> list:
    """Pure. Up to three older ids of the family of `primary` for --fallback-model ([] when the family is unknown)."""
    base = primary.replace("[1m]", "")
    for fam in CLAUDE_IDS:
        vers = FOUNDRY_VERSIONS[fam]
        if base in vers:
            return [foundry_id(fam, v) for v in vers[vers.index(base) + 1:][:3]]
        if base.startswith("claude-" + fam.lower() + "-"):
            return [foundry_id(fam, v) for v in vers if v != base][:3]
    return []


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # never follow: the key must not go to another host
        return None


# a clear "this deployment/model does not exist or is invalid" in an error body (lower case)
_FOUNDRY_MISSING_RE = re.compile(r"deploymentnotfound|model_not_found|unknown_model|invalid model|unknown model|"
                                 r"(model|deployment) (not found|does not exist)")


def foundry_probe(fam: str, model: str, url: str, key: str, timeout: float | None = None) -> str:
    """One tiny request. "yes" (deployed), "no" (clear: deployment/model does not exist) or "unknown" (anything else).
    Claude: POST <base>/v1/messages; Codex: POST <openai v1 url>/responses. Header api-key (Foundry docs). The key is
    never printed or logged."""
    try:
        if fam == "CODEX":
            target, body = foundry_openai_url(url) + "/responses", {"model": model, "input": "hi", "max_output_tokens": 16}
        else:
            if opencode_url_error(url):
                return "unknown"
            target = url.rstrip("/") + "/v1/messages"
            body = {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}
        host = urllib.parse.urlsplit(target).hostname or ""
        handlers = [_NoRedirect()] + ([urllib.request.ProxyHandler({})] if host in ("localhost", "127.0.0.1", "::1") else [])
        hdr = {"content-type": "application/json", "api-key": key, "anthropic-version": "2026-10-21"}
        if fam == "CODEX":  # as codex_launch: the key as api-key and as Bearer
            hdr["authorization"] = "Bearer " + key
        req = urllib.request.Request(target, data=json.dumps(body).encode(), method="POST", headers=hdr)
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout or FOUNDRY_REQ_TIMEOUT) as r:
            return "yes" if r.status == 200 else "unknown"
    except urllib.error.HTTPError as e:
        try:
            text = e.read(4096).decode("utf-8", "replace")
        except OSError:
            text = ""
        low = text.lower()
        if e.code in (400, 404) and (_FOUNDRY_MISSING_RE.search(low) or ("not_found_error" in low and "model:" in low)):
            return "no"
        return "unknown"  # only a 200 means deployed; a 400 about something else proves nothing
    except (OSError, ValueError):  # URLError, timeout, bad URL
        return "unknown"


def foundry_label(i: str) -> str:
    if i.startswith("claude-"):
        p = i[7:].split("-")
        return p[0].capitalize() + " " + ".".join(p[1:])
    return i


def foundry_refresh(data: dict, url: str, key: str, fams: list, probe=None, now=None, say=print, write=True) -> dict:
    """Make sure `fams` have a valid result: those with none, or older than 7 days, are probed (all candidates in
    parallel, 10 s in all). A clear answer is stored (newest id that exists; nothing exists = id None, asked again after
    10 minutes); an unclear one keeps what was remembered and is not asked again for 10 minutes. Returns the new file
    content (also written, 0600, atomic, unless write=False). Never raises."""
    import concurrent.futures as cf
    probe = probe or foundry_probe
    t = now if now is not None else time.time()
    bind = foundry_bind(url, key)
    same = data.get("bind") == bind
    fam = dict(data.get("families") or {}) if same else {}
    tried = data.get("tried") if same and isinstance(data.get("tried"), dict) else {}  # {family: time of an unclear check}

    def valid(e):
        if not isinstance(e, dict) or not isinstance(e.get("t"), (int, float)):
            return False
        return t - e["t"] < (FOUNDRY_RECHECK if e.get("id") else FOUNDRY_RETRY)
    def recent(f):
        v = tried.get(f)
        return isinstance(v, (int, float)) and 0 <= t - v < FOUNDRY_RETRY
    todo = [f for f in fams if not valid(fam.get(f)) and not recent(f)]
    if not todo:
        return data if same else {"v": 1, "bind": bind, "families": fam, "tried": {}}
    say("Checking which Foundry models are available...")
    ex = cf.ThreadPoolExecutor(max_workers=16)
    futs = {(f, m): ex.submit(probe, f, m, url, key) for f in todo for m in FOUNDRY_VERSIONS[f]}
    cf.wait(list(futs.values()), timeout=FOUNDRY_TOTAL)
    ex.shutdown(wait=False, cancel_futures=True)
    for f in todo:
        res = []
        for m in FOUNDRY_VERSIONS[f]:
            fu = futs[(f, m)]
            try:
                res.append(fu.result(timeout=0) if fu.done() else "unknown")
            except Exception:
                res.append("unknown")
        pick, doubt = None, False
        for m, r in zip(FOUNDRY_VERSIONS[f], res):
            if r == "yes":
                pick = m
                break
            doubt = doubt or r != "no"
        if doubt:
            tried[f] = t  # a newer version may exist: keep what we had, ask again in 10 minutes
            continue
        tried.pop(f, None)
        old = (fam.get(f) or {}).get("id")
        fam[f] = {"id": pick, "t": t}
        if pick and old in FOUNDRY_VERSIONS[f] and FOUNDRY_VERSIONS[f].index(pick) < FOUNDRY_VERSIONS[f].index(old):
            say("%s is now available on Foundry." % foundry_label(pick))
    out = {"v": 1, "bind": bind, "families": fam, "tried": tried}
    if write:
        try:
            maude_dir()
            _write_private(STATE_DIR / FOUNDRY_FILE, json.dumps(out, indent=1).encode())
        except OSError:
            pass
    return out


def foundry_prepare(tool: str, provider: str, model: str, ctx: dict, say=print, probe=None, now=None) -> None:
    """Before a Claude Code / Codex launch with provider foundry: run the check when the setting is on and the result
    is missing or old. The user's own ANTHROPIC_DEFAULT_*_MODEL is never checked. Updates ctx["claude"]["fcache"]."""
    cs = ctx.get("claude") or {}
    if cs.get("fcache") is None or tool not in (DEFAULT_TOOL, "Codex") or effective_provider(tool, provider, ctx) != "foundry":
        return
    merged = {**ctx["environ"], **(cs.get("rc") or {})}
    url, key = merged.get("ANTHROPIC_FOUNDRY_BASE_URL", ""), merged.get("ANTHROPIC_FOUNDRY_API_KEY", "")
    if not url or not key:
        return
    if tool == "Codex":
        fams = ["CODEX"] if model == MODEL_AUTO else []
    else:
        fams = [f for f in CLAUDE_IDS if not merged.get(f"ANTHROPIC_DEFAULT_{f}_MODEL")]
    if fams:
        cs["fcache"] = foundry_refresh(cs["fcache"], url, key, fams, probe, now, say)


def claude_state() -> dict:
    """Everything claude_launch needs from this machine (the only impure step)."""
    migrate_parked_clauderc()
    rc = read_clauderc()
    try:
        aws = AWS_CONFIG_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        aws = ""
    return {"exe": plat_real_claude(), "rc": rc, "environ": dict(os.environ), "logged_in": have_claude_login(),
            "aws": aws, "key": active_anthropic_key(), "platform": current_platform(),
            "bypass": claude_bypass_on(), "fallback": foundry_older_on(),
            "fcache": foundry_file_read() if foundry_older_on() else None}  # None = setting off: today's behaviour


def claude_env_extra(st: dict) -> tuple[str, dict]:
    """Pure. (backend, env diff) for Claude Code: the backend rules, the active Anthropic key over them, the
    per-backend model ids, and, in the sandbox with the bypass setting on, the bypass variables."""
    sandbox = st["platform"] == "linux-sandbox"
    k = st.get("kiro")
    if k:  # provider AWS Kiro: only the local gateway; the token is ANTHROPIC_AUTH_TOKEN, never ANTHROPIC_API_KEY
        extra = {"ANTHROPIC_BASE_URL": k["url"], "ANTHROPIC_API_KEY": None, "ANTHROPIC_AUTH_TOKEN": k["token"]}
        if sandbox and st["bypass"]:
            extra.update(BYPASS_ENV)
        return "", extra
    c = st.get("custom")
    if c:  # provider Custom (Anthropic type): the endpoint and its token, added after the scrub; no model ids pinned
        extra = {"ANTHROPIC_BASE_URL": c["url"], "ANTHROPIC_API_KEY": None}
        if c["key"]:
            extra["ANTHROPIC_AUTH_TOKEN"] = c["key"]
        else:  # keyless: without any key Claude Code would send the claude.ai login to this host; the dummy is no credential
            extra["ANTHROPIC_API_KEY"] = _DUMMY_API_KEY
        if sandbox and st["bypass"]:
            extra.update(BYPASS_ENV)
        return "", extra
    backend, extra = claude_backend(st["rc"], st["environ"], st["logged_in"], st["aws"], sandbox)
    if st["key"]:  # Settings > Keys/Auth > Anthropic > "Use this API key" wins over everything
        extra = with_active_anthropic_key(extra, st["key"], st["environ"])
        backend = "anthropic"
    merged = {**st["environ"], **{k: v for k, v in extra.items() if v is not None}}
    extra.update(claude_model_ids(backend, merged, foundry_ids(st.get("fcache"), merged) if backend == "foundry" else None))
    if sandbox and st["bypass"]:
        for k, v in BYPASS_ENV.items():
            if not merged.get(k):
                extra[k] = v
    return backend, extra


def apply_env(base, extra: dict) -> dict:
    """base environment with `extra` applied (None = remove). Windows names are case-insensitive: a
    differently-cased twin is dropped."""
    env = dict(base)
    for k, v in extra.items():
        if IS_WIN:
            for e in [e for e in env if e.upper() == k.upper()]:
                del env[e]
        else:
            env.pop(k, None)
        if v is not None:
            env[k] = v
    return env


def claude_launch(st: dict, model: str, resume: str = "") -> tuple[list, dict]:
    """Pure. (argv, env) to start Claude Code, the same on every platform. `st` = claude_state(). model: an alias,
    a claude-* id or "auto" (no flag); with a known backend an alias becomes the wrapper's full id (and
    ANTHROPIC_MODEL is set, as the wrapper did). resume: "continue", "resume" or "" (fresh). Permissions: always
    --permission-mode auto; --permission-mode bypassPermissions only in the sandbox and only with the "claude_bypass"
    setting (st["bypass"]), never on Windows/macOS, whatever settings.json says. Never --dangerously-skip-permissions."""
    backend, extra = claude_env_extra(st)
    env = apply_env(st["environ"], extra)
    argv = [st["exe"]]
    cm = (st.get("custom") or {}).get("model", "")
    primary = env.get("ANTHROPIC_DEFAULT_SONNET_MODEL", "") if backend == "foundry" else ""  # no --model: Claude Code's default on Foundry is Sonnet 5.6 (model-config docs)
    if st.get("kiro"):
        mid = kiro_model_id(model)
        argv += ["--model", mid]
        env.update({"ANTHROPIC_MODEL": mid, "ANTHROPIC_SMALL_FAST_MODEL": mid,
                    **{f"ANTHROPIC_DEFAULT_{n}_MODEL": mid for n in CLAUDE_IDS}})  # background calls use the same model
    elif st.get("custom") and model == MODEL_AUTO and cm and valid_model_id(cm):
        argv += ["--model", cm]  # the Custom endpoint's own model name
    elif model != MODEL_AUTO and claude_model_ok(model):
        alias = {"fable": "FABLE", "opus": "OPUS", "sonnet": "SONNET", "haiku": "HAIKU"}.get(model)
        full = env.get(f"ANTHROPIC_DEFAULT_{alias}_MODEL", model) if (alias and backend) else model
        argv += ["--model", full]
        primary = full
        if backend:
            env["ANTHROPIC_MODEL"] = full
    if backend == "foundry" and st.get("fallback"):  # safety net: Claude Code switches to an older deployed model
        chain = foundry_fallbacks(primary)
        if chain:
            argv += ["--fallback-model", ",".join(chain)]
    bypass = st["platform"] == "linux-sandbox" and bool(st["bypass"])
    argv += ["--permission-mode", "bypassPermissions" if bypass else "auto"]
    if resume == "continue":
        argv.append("--continue")
    elif resume == "resume":
        argv.append("--resume")
    return argv, env


def claude_bypass_on(settings: dict | None = None, platform: str | None = None) -> bool:
    """The sandbox-only "skip permission prompts" setting (Claude Code bypassPermissions only; Kiro has its own box,
    kiro_allow_all).
    False on Windows/macOS even when settings.json says true."""
    if (platform or current_platform()) != "linux-sandbox":
        return False
    return (load_settings() if settings is None else settings).get("claude_bypass") is True


def own_key_env(extra: dict, active_key: str = "") -> dict:
    """Pure. Of what Maude adds to the environment (`extra`), only the keys Maude itself invented or stores: the
    dummy key or the active Anthropic key. A key from the user's shell or clauderc is never pre-approved."""
    v = extra.get("ANTHROPIC_API_KEY")
    return {"ANTHROPIC_API_KEY": v} if v and (v == _DUMMY_API_KEY or (active_key and v == active_key)) else {}


def seed_claude_json(env: dict) -> None:
    """Claude Code asks once to approve an ANTHROPIC_API_KEY it has not seen (the Foundry and custom-endpoint dummy
    key, the saved Anthropic key). The wrapper pre-approved its dummy key in ~/.claude.json; do the same: add the
    last 20 characters of the key (Claude's own format) to customApiKeyResponses.approved. Only ever adds, keeps
    every other key, atomic write, a missing file is created like the wrapper did, a file that is not a JSON
    object is left alone. Best effort, never raises."""
    key = str(env.get("ANTHROPIC_API_KEY") or "").strip()
    if not key:
        return
    entry = key[-20:]

    def edit(data: dict) -> bool:
        resp = data.get("customApiKeyResponses")
        if not isinstance(resp, dict):
            resp = {}
        approved = resp.get("approved")
        if not isinstance(approved, list):
            approved = []
        if entry in approved:
            return False
        resp["approved"] = approved + [entry]
        resp.setdefault("rejected", [])
        data["customApiKeyResponses"] = resp
        return True

    _edit_claude_json(edit)


def _edit_claude_json(edit) -> None:
    """Safe read-modify-write of ~/.claude.json for `edit(data) -> changed`: realpath, keeps every other key and the
    file mode, a missing file is created, a file that is not a JSON object is left alone, no write when `edit`
    returns False, atomic temp file + replace. Best effort, never raises."""
    try:
        path = os.path.realpath(Path.home() / ".claude.json")
        try:
            with open(path, "rb") as fh:
                data = json.loads(_decode_state(fh.read()))
            if not isinstance(data, dict):
                return
            mode = os.stat(path).st_mode & 0o777
        except FileNotFoundError:
            data, mode = {"numStartups": 1}, 0o600
        if not edit(data):
            return
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".claude-json-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
            os.chmod(tmp, mode)
            replace_retry(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except Exception:
        pass


def claude_project_key(path, is_win: bool) -> str:
    """Pure. The key Claude Code uses for a folder in ~/.claude.json "projects": forward slashes on Windows (not
    verified there), the real absolute path elsewhere."""
    return str(path).replace("\\", "/") if is_win else os.path.realpath(str(path))


def approve_external_imports(project_path) -> None:
    """Owner policy: pre-approve Claude Code's "external CLAUDE.md imports" question for this project (Maude's
    MAUDE.md and the user's rules live outside the project folder). Sets hasClaudeMdExternalIncludesApproved and
    hasClaudeMdExternalIncludesWarningShown, only these two keys; on Windows an existing project key that differs
    only in case or slash style is updated too. No write when already set. Never raises."""
    key = claude_project_key(project_path, IS_WIN)
    flags = ("hasClaudeMdExternalIncludesApproved", "hasClaudeMdExternalIncludesWarningShown")

    def edit(data: dict) -> bool:
        projects = data.get("projects")
        if not isinstance(projects, dict):
            projects = {}
        keys = [key]
        if IS_WIN:
            keys += [k for k in projects if isinstance(k, str) and k != key
                     and k.replace("\\", "/").casefold() == key.casefold()]
        changed = False
        for k in keys:
            entry = projects.get(k)
            if not isinstance(entry, dict):
                entry = {}
            if all(entry.get(f) is True for f in flags):
                continue
            entry.update({f: True for f in flags})
            projects[k] = entry
            changed = True
        if changed:
            data["projects"] = projects
        return changed

    _edit_claude_json(edit)


def _decode_text_strict(raw: bytes) -> str:
    """UTF-8, UTF-8 with BOM or UTF-16 (BOM) text. Raises ValueError (UnicodeDecodeError) when the
    bytes are none of those, so a caller never mistakes an undecodable file for an empty one."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def read_clauderc(path: Path | None = None) -> dict:
    """Parsed clauderc ({} when missing or unreadable or undecodable)."""
    try:
        return parse_clauderc(_decode_text_strict((path or clauderc_path()).read_bytes()))
    except (OSError, ValueError):
        return {}


def plat_claude_env() -> dict:
    """Extra environment for Claude Code (None value = remove the variable), all platforms: the backend rules of the
    old dok wrapper (claude_backend), the active Anthropic key, per-backend model ids, and the sandbox bypass
    variables. Windows/macOS add nothing for a state Maude did not save (see claude_backend)."""
    return claude_env_extra(claude_state())[1]


KEY_AGENTS = ("OpenCode", "Crush")  # the agents that may use the Anthropic API key (Settings > Keys/Auth > Anthropic)


def plat_tool_env(tool: str | None = None) -> dict:
    """Extra environment for the non-Claude tools (Kiro, OpenCode, Crush): the raw clauderc exports
    only, no wrapper rewrites (no dummy key, no login stripping). OpenCode and Crush (KEY_AGENTS) also get the
    active Anthropic API key of Settings > Keys/Auth > Anthropic; the other agents (Kiro, Copilot, ...) never do. Sandbox:
    only that key (the sandbox tools read clauderc themselves)."""
    if current_platform() == "linux-sandbox":
        key = active_anthropic_key() if tool in KEY_AGENTS else ""
        return {"ANTHROPIC_API_KEY": key} if key else {}
    env = read_clauderc()
    key = active_anthropic_key() if tool in KEY_AGENTS else ""
    return {**env, "ANTHROPIC_API_KEY": key} if key else env


def find_powershell() -> str:
    """Windows PowerShell 5.1 (System32 path, then PATH), or "" if it cannot be found."""
    ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                      "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(ps):
        return ps
    return shutil.which("powershell.exe") or shutil.which("powershell") or ""


def _child_env(tools: bool = False, tool: str | None = None) -> dict | None:
    """env= for child processes: None (inherit) unless there is something to add.
    tools=True: for Kiro/OpenCode/Crush (raw clauderc exports), else for Claude Code. `tool` (an agent name) lets
    plat_tool_env add what only that agent gets."""
    extra = plat_tool_env(tool) if tools else plat_claude_env()
    if not extra:
        return None
    env = apply_env(os.environ, extra)
    if not tools:
        seed_claude_json(own_key_env(extra, active_anthropic_key()))
    return env

def plat_open_url(url: str) -> bool:
    """Open a URL in the user's browser. No-op in the sandbox (interop is off there)."""
    if not (IS_WIN or IS_MAC):
        return False
    try:
        import webbrowser
        return bool(webbrowser.open(url))
    except Exception:
        return False


PROJECTS_DIR = plat_projects_dir()
DELETED_DIR  = PROJECTS_DIR / ".deleted"
# User choices: (new place, old place). Either file means "set"; switching off removes both.
DISABLE_FLAGS = (Path.home() / ".maude" / "tui-disabled", Path.home() / ".maude-tui-disabled")
PERPLEXITY_FLAGS = (Path.home() / ".maude" / "perplexity-mcp", Path.home() / ".maude-perplexity")
NOUPDATE_FLAGS = (Path.home() / ".maude" / "no-update", Path.home() / ".maude-no-update")


def flag_on(flags) -> bool:
    return any(p.exists() for p in flags)


def _login_knows_new(login="/etc/profile.d/maude-welcome.sh") -> bool:
    """False = the installed login script is older than ~/.maude/tui-disabled and reads only the old place."""
    try:
        text = Path(login).read_text(errors="replace")
        if ".local/lib/maude/welcome.sh" in text:  # the thin stub loads the user's copy
            text = (Path.home() / ".local/lib/maude/welcome.sh").read_text(errors="replace")
        return ".maude/tui-disabled" in text
    except OSError:
        return True  # no login script: nothing starts by itself


def set_flag(flags, on: bool) -> None:
    if on:
        flags[0].parent.mkdir(mode=0o700, exist_ok=True)
        flags[0].touch()
        if flags is DISABLE_FLAGS and SANDBOXED and not _login_knows_new():
            flags[1].touch()  # `maude update` removes it when the login script is new
    else:
        for p in flags:
            p.unlink(missing_ok=True)


def migrate_flags() -> None:
    """Windows and macOS only: move the old flag files into ~/.maude. In the sandbox `maude update` does it, because
    only it can tell that the installed welcome.sh, `maude` and backup tool already read the new places."""
    for new, old in (DISABLE_FLAGS, PERPLEXITY_FLAGS, NOUPDATE_FLAGS):
        try:
            if old.exists() and not new.exists():
                new.parent.mkdir(mode=0o700, exist_ok=True)
                old.rename(new)
        except OSError:
            pass  # the old file stays and is still read
PERPLEXITY_NAME = "perplexity-computer"
PERPLEXITY_URL  = "https://www.perplexity.ai/rest/computer/mcp"
KANNA_CMD    = "kanna"
KANNA_PORT   = 3210
UPDATE_URL   = "https://raw.githubusercontent.com/dirkpetersen/maude/main/light/maude.py"
UPDATE_STAMP = Path.home() / ".maude" / "tui-last-update"
OLD_UPDATE_STAMP = Path.home() / ".maude-tui-last-update"  # previous location
UPDATE_HOUR  = 12  # local-time hour (noon) after which the daily refresh fires

MODEL_AUTO    = "auto"          # built-in first model of every agent: pass no model flag at all
# Default model when nothing is saved: Claude Code opus (what it always was; "auto" there means the
# ~/bin/claude wrapper's own default, which is haiku), every other agent auto.
DEFAULT_MODEL = "opus"
CLAUDE_ALIASES = ("fable", "opus", "sonnet", "haiku")  # Claude Code model aliases
STATE_DIR     = Path.home() / ".maude"
# ~/.maude/maude-model is CLAUDE CODE ONLY: "<claude model>[,<effort>]" ("opus", "opus,high"; "" or no file = opus;
# an EMPTY model field, "," or ",high", is Claude Code "auto": no model word, the wrapper's own default. An old
# maude.exe (OPEN_SH) rejects the empty field and runs opus, so it never gets "claude auto". The effort is shared by
# all agents that have one. Other agents keep their model in agent-models.json.
MODEL_FILE    = STATE_DIR / "maude-model"
OLD_MODEL_FILE = Path.home() / ".maude-model"  # previous location, migrated on first read
# The Agent column, in display order. AI_TOOLS is the old name of the same tuple.
AGENTS        = ("Antigravity", "Claude Code", "Codex", "Crush", "GitHub Copilot CLI",
                 "Grok CLI", "Kiro CLI", "OpenCode", "Perplexity CLI")  # alphabetical by display name
AI_TOOLS      = AGENTS
# Display-only names for the Agent column (the internal names above are persistent keys: files, models json, dicts).
AGENT_DISPLAY = {"Grok CLI": "Grok", "GitHub Copilot CLI": "GH Copilot",
                 "Perplexity CLI": "Perplexity"}


def agent_display(name: str) -> str:
    """The label shown in the Agent column for an internal agent name."""
    return AGENT_DISPLAY.get(name, name)
DEFAULT_TOOL  = "Claude Code"
PPLX_AGENT = "Perplexity CLI"   # a chat TUI of Maude's own (light/perplexity-tui.py), not a vendor binary
PPLX_SCRIPT = "perplexity-tui.py"
# Agent -> the command it runs (the vendors' names come from AGENT_BINARIES, shared with the installers).
AGENT_BIN = {"Claude Code": "claude", "Codex": AGENT_BINARIES["codex"], "Antigravity": AGENT_BINARIES["antigravity"],
             "Grok CLI": AGENT_BINARIES["grok"], "Kiro CLI": "kiro-cli", "GitHub Copilot CLI": AGENT_BINARIES["copilot"],
             "OpenCode": "opencode", "Crush": "crush", PPLX_AGENT: PPLX_SCRIPT}
# Agent -> its label in maude_exe.TOOL_INSTALL (the Windows installers), where that differs from the agent name.
INSTALL_LABEL = {"Grok CLI": "Grok", "GitHub Copilot CLI": "Copilot CLI"}
TOOL_FILE     = STATE_DIR / "maude-tool"      # the saved agent (file name kept for compatibility)
OLD_TOOL_FILE = Path.home() / ".maude-tool"
AGENT_UPDATES_FILE = STATE_DIR / "agent-updates.json"  # {"<agent>": <epoch seconds of its last update check>}
AGENT_UPDATE_SECS = 7 * 86400  # a non-Claude agent is offered an update at most once per 7 days, when it is opened
AGENT_MODELS_FILE = STATE_DIR / "agent-models.json"  # {"<agent>": "<model id>"}: the model last used per agent
SETTINGS_FILE = STATE_DIR / "settings.json"
SETTINGS_DEFAULTS = {"native_only_approved": True, "claude_bypass": False, "kiro_allow_all": False, "kiro_device_flow": False, "foundry_older_models": True}  # claude_bypass: sandbox only; native_only_approved is no longer used (kept so an old file loads)
# Settings > Work/Home: which agents and AI platforms may be used for Home and for Work projects. Stored in
# settings.json as "usage": {"agents": {name: {"home": bool, "work": bool}}, "platforms": {id: {...}}}.
# Not enforced yet. (key, label) rows in table order.
USAGE_MODES = ("home", "work")
USAGE_AGENTS = (("Antigravity", "Antigravity"), ("Claude Code", "Claude Code"), ("Codex", "Codex"), ("Crush", "Crush"),
                ("GitHub Copilot CLI", "GitHub Copilot"), ("Grok CLI", "Grok"), ("Kiro CLI", "Kiro CLI"),
                ("OpenCode", "OpenCode"), ("Perplexity CLI", "Perplexity CLI"))
USAGE_PLATFORMS = (("anthropic", "Anthropic"), ("bedrock", "AWS Bedrock"), ("kiro", "AWS Kiro"), ("foundry", "Azure Foundry"),
                   ("fireworks", "Fireworks"), ("google", "Google"), ("openai", "OpenAI"), ("openrouter", "OpenRouter"),
                   ("perplexity", "Perplexity"), ("xai", "xAI"), ("custom", "Custom"))
# Ticked for Work by default (Claude Code and Codex for Home too); every other row is ticked for Home only.
USAGE_WORK_BY_DEFAULT = {"agents": ("Claude Code", "Kiro CLI", "GitHub Copilot CLI", "Perplexity CLI", "Codex"), "platforms": ("bedrock", "foundry", "perplexity", "kiro")}
USAGE_HOME_TOO = {"agents": ("Claude Code", "Codex"), "platforms": ()}  # ticked for Work AND Home by default
USAGE_OFF_BY_DEFAULT = {"agents": ("Antigravity",), "platforms": ("google",)}  # ticked for neither by default (saved ticks are never changed)
KEY_ONLY_PLATFORMS = ("fireworks", "google", "openai", "openrouter", "perplexity", "xai")  # one API key each, ~/.maude/keys/<id>
KEY_PLATFORMS = ("anthropic", "bedrock", "kiro", "foundry") + KEY_ONLY_PLATFORMS  # the Keys/Auth tab ("custom" has its own); kiro shows a note, no key
CUSTOM_TYPES = ("openai", "anthropic")  # Settings > Custom: OpenAI-compatible or Anthropic-compatible
# Thinking level: Maude never passes an effort flag. An old ",<effort>" suffix in maude-model is still read (and ignored).
EFFORTS       = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = ""
# Agents whose resume flag fails when there is nothing to resume: retry once without it.
RESUME_FALLBACK_AGENTS = ("Codex", "Antigravity", "Grok CLI", "Kiro CLI", "GitHub Copilot CLI")
MODEL_ID_RE   = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+#-]{0,79}")  # used with fullmatch: nothing odd reaches a command line
CLAUDE_ID_RE  = re.compile(r"claude-[A-Za-z0-9][A-Za-z0-9._-]{0,70}")   # a full Claude model id (fullmatch)
LABEL_MAX     = 9               # label width that fits the Model column (longer labels are cut)
CONFIG_VERSION = 1              # "version" of maude-models.json this code understands
MODEL_SLOTS   = 13              # radio buttons in the Model column (auto + up to 12 configured models)
MODELS_URL    = UPDATE_URL.rsplit("/", 1)[0] + "/maude-models.json"
MODELS_DEFAULT_FILE = STATE_DIR / "models-default.json"  # daily copy of light/maude-models.json
MODELS_USER_FILE    = STATE_DIR / "models.json"          # optional user overrides / additions
MODELS_STAMP  = STATE_DIR / "models-last-update"          # YYYY-MM-DD of the last successful refresh
VERSION_FILE  = Path.home() / ".local" / "share" / "maude" / "version"

LOGO = (
    "  __  __                 _      \n"
    " |  \\/  | __ _ _   _  __| | ___ \n"
    " | |\\/| |/ _` | | | |/ _` |/ _ \\\n"
    " | |  | | (_| | |_| | (_| |  __/\n"
    " |_|  |_|\\__,_|\\__,_|\\__,_|\\___|"
)

# Truecolor gradient: each row of the logo gets its own hex colour,
# sweeping from bright spring-green at the top to deep teal at the bottom.
_LOGO_GRADIENT = [
    "#7de8b0",  # row 0 — bright spring green
    "#5ccda2",  # row 1
    "#3fb294",  # row 2
    "#249886",  # row 3
    "#148177",  # row 4 — deep teal (brighter than #0a8880 for contrast)
]

_LOGO_GRADIENT_WIN = ["#ff9a9a", "#f27474", "#e05252", "#c93a3a", "#a82a2a"]  # reds: outside the sandbox
WIN_CAPTION = "running outside the sandbox"
# Windows only: is the Maude WSL distro installed? The red logo is always used on Windows, but the
# caption only makes sense when there is a sandbox to be outside of. Unknown counts as installed.
# macOS has no sandbox at all: red logo, no caption (like Windows without the WSL distro).
HAS_SANDBOX = mx.has_sandbox() if IS_WIN else not IS_MAC

def make_gradient_logo() -> Text:
    grad = _LOGO_GRADIENT_WIN if (IS_WIN or IS_MAC) else _LOGO_GRADIENT
    text = Text()
    for i, line in enumerate(LOGO.splitlines()):
        colour = grad[i] if i < len(grad) else grad[-1]
        text.append(line + "\n", style=f"bold {colour}")
    if IS_WIN and HAS_SANDBOX:
        text.append(" " + WIN_CAPTION + "\n", style="dim #e05252")
    return text


# ── Helpers ────────────────────────────────────────────────────────────────

def get_maude_version() -> str:
    """Return the current maude version string.

    Priority: git describe (dev machines) → VERSION_FILE stamp written by
    'maude update' → 'dev'.
    """
    import subprocess as _sp
    if IS_WIN:
        return mx.VERSION
    try:
        v = _sp.check_output(
            [git_exe(), "-C", str(Path(__file__).parent), "describe", "--tags", "--always"],
            stderr=_sp.DEVNULL, text=True, timeout=2,
        ).strip()
        if v:
            return v
    except Exception:
        pass
    try:
        v = VERSION_FILE.read_text().strip()
        if v:
            return v
    except OSError:
        pass
    return "dev"


def valid_update(data: bytes, filename: str) -> bool:
    """Sanity-check a downloaded maude.py before it replaces the running copy.
    Static, pure checks only (size, shebang, markers, syntax); the real import
    check is import_check_update()."""
    try:
        if len(data) < 10_000:
            return False
        # NOTE: the shebang, the `def maybe_self_update` marker and the
        # `__main__` guard below are also what already-installed older copies
        # (and light/maude's _validate_maude_py) look for -- do not rename or
        # remove them without keeping the old markers.
        if not data.startswith(b"#!/usr/bin/env python3"):
            return False
        if b"def maybe_self_update" not in data:
            return False
        # Anchored at line start so this very line does not satisfy the check.
        if not re.search(rb'(?m)^if __name__ == "__main__":', data):
            return False
        compile(data, filename, "exec")
        return True
    except Exception:
        return False


_IMPORT_CHECK_CODE = (
    "import importlib.machinery, importlib.util, sys\n"
    "sys.dont_write_bytecode = True\n"
    "p = sys.argv[1]\n"
    "ldr = importlib.machinery.SourceFileLoader('maude_update_check', p)\n"
    "spec = importlib.util.spec_from_file_location('maude_update_check', p, loader=ldr)\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "ldr.exec_module(mod)\n"
)


def import_check_update(path: str, timeout: int = 30) -> str:
    """Import the downloaded file as a non-main module in a subprocess (runs its
    module-level code, so bad imports / missing dependencies / NameErrors show
    up, but the TUI never starts). Returns "" on success, else a short reason.
    Not isolated (-I) on purpose: user-site packages such as textual must be visible."""
    try:
        # `-c` puts the cwd first on sys.path, so a stray json.py etc. in the
        # caller's cwd would shadow stdlib: run from the file's own directory
        # (and add -P where supported) instead.
        path = os.path.abspath(path)
        cmd = [sys.executable]
        if sys.version_info >= (3, 11):
            cmd.append("-P")
        cmd += ["-c", _IMPORT_CHECK_CODE, path]
        r = subprocess.run(
            cmd, cwd=os.path.dirname(path),
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"import check timed out after {timeout}s"
    except Exception as err:
        return f"import check could not run ({err})"
    if r.returncode != 0:
        lines = (r.stderr or "").strip().splitlines()
        return lines[-1] if lines else f"import check exited {r.returncode}"
    return ""


def updates_off() -> bool:
    """Update switch: MAUDE_NO_UPDATE=1 (non-empty, not 0), else the file ~/.maude/no-update (or the old
    ~/.maude-no-update); 0 overrides the file.
    Only the automatic updates ask it; a hand-started update (`maude update`, Update Maude button) ignores it."""
    v = os.environ.get("MAUDE_NO_UPDATE", "")
    return v != "0" if v else flag_on(NOUPDATE_FLAGS)


def migrate_update_stamp() -> None:
    """Move the old update stamp into ~/.maude, so the move costs no extra download."""
    try:
        old = OLD_UPDATE_STAMP.read_bytes()
        UPDATE_STAMP.parent.mkdir(mode=0o700, exist_ok=True)
        if not UPDATE_STAMP.exists():
            UPDATE_STAMP.write_bytes(old)
        OLD_UPDATE_STAMP.unlink()
    except OSError:
        pass


def maybe_self_update() -> None:
    """Refresh maude.py from GitHub once per day, at or after noon local time.
    The new version takes effect on the next launch."""
    migrate_update_stamp()
    now = datetime.now()
    if now.hour < UPDATE_HOUR or updates_off():
        return
    today = now.date().isoformat()
    try:
        if UPDATE_STAMP.read_text().strip() == today:
            return
    except OSError:
        pass

    target = Path(__file__).resolve()
    # Cache-bust the URL — raw.githubusercontent.com sits behind a CDN
    # whose stale copies have hit us before.
    bust_url = f"{UPDATE_URL}?cache={int(time.time())}"
    try:
        with urllib.request.urlopen(bust_url, timeout=10) as resp:
            new_bytes = resp.read()
        if not valid_update(new_bytes, str(target)):
            print("maude: downloaded update failed validation; keeping current version",
                  file=sys.stderr)
            return
        tmp = target.with_name(target.name + ".new")
        try:
            tmp.write_bytes(new_bytes)
            why = import_check_update(str(tmp))
            if why:
                print("maude: downloaded update failed validation; keeping current version"
                      f" ({why})", file=sys.stderr)
                return
            tmp.replace(target)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        pplx = target.with_name(PPLX_SCRIPT)  # keep the Perplexity CLI in step with maude.py
        if pplx.is_file() and not FROZEN:
            fetch_pplx_tui(pplx, say=lambda m: None)
        UPDATE_STAMP.parent.mkdir(mode=0o700, exist_ok=True)
        UPDATE_STAMP.write_text(today)
    except Exception as err:
        print(f"maude: update check failed ({err}); using cached version",
              file=sys.stderr)


def kill_port(port: int) -> None:
    """Forcefully kill anything listening on the given TCP port (best-effort)."""
    subprocess.run(
        ["fuser", "-k", "-KILL", f"{port}/tcp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )


def stop_kanna(proc: subprocess.Popen | None, free_port: bool = True) -> None:
    """Kill kanna and the rest of its process group, then free the port (unless free_port is False)."""
    if proc is not None and proc.poll() is None:
        try:
            pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            pgid = None
        if pgid is not None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pgid, sig)
                except ProcessLookupError:
                    break
                try:
                    proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    continue
    if free_port:
        kill_port(KANNA_PORT)


def kanna_env() -> dict[str, str]:
    """Build the environment for kanna: point it at the real Claude Code binary (never the ~/bin/claude wrapper).
    The backend env (login, Foundry, Bedrock, Anthropic key, model ids) comes from _child_env() at the call site."""
    extra: dict[str, str] = {"KANNA_DISABLE_SELF_UPDATE": "1"}  # pinned; self-update fails (no bun in its PATH)
    real = plat_real_claude()
    if os.access(real, os.X_OK):
        extra["CLAUDE_EXECUTABLE"] = real
    return extra


def have_claude_login() -> bool:
    """Return True if a valid native claude.ai OAuth login exists.

    Mirrors _is_claude_logged_in() in the dok claude-wrapper: a non-empty
    claudeAiOauth.accessToken in ~/.claude/.credentials.json whose expiresAt
    (ms epoch) is in the future. A missing/malformed expiresAt means "can't
    tell", not "expired".
    """
    creds = Path.home() / ".claude" / ".credentials.json"
    try:
        data = json.loads(creds.read_text())
    except (OSError, ValueError):
        return False
    oauth = data.get("claudeAiOauth") or {}
    if not oauth.get("accessToken"):
        return False
    expires_ms = oauth.get("expiresAt")
    # type() not isinstance(): bool is a subclass of int, and a JSON `true`
    # here must mean "can't tell", not "expired at 1ms epoch".
    if type(expires_ms) in (int, float) and expires_ms > 0:
        now_ms = time.time() * 1000
        if expires_ms > now_ms:
            return True
        # The access token is short-lived and lapses several times a day; Claude Code refreshes it
        # silently while the refresh token is valid (same rule as the wrapper's _is_claude_logged_in).
        if not oauth.get("refreshToken"):
            return False
        refresh_exp = oauth.get("refreshTokenExpiresAt")
        if type(refresh_exp) in (int, float) and refresh_exp > 0:
            return refresh_exp > now_ms
        return True
    return True


NATIVE_CRED_ENV = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_VERTEX",
                   "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")  # also count as configured on Windows/macOS


def credentials_configured() -> bool:
    """True if any non-login credentials are configured (env vars, ~/.aws/credentials, clauderc)."""
    # Azure AI Foundry
    if os.environ.get("ANTHROPIC_FOUNDRY_API_KEY"):
        return True
    # Anthropic direct
    if os.environ.get("ANTHROPIC_API_KEY"):
        return True
    if is_native() and any(os.environ.get(k) for k in NATIVE_CRED_ENV):
        return True
    # AWS Bedrock
    aws_creds = Path.home() / ".aws" / "credentials"
    if aws_creds.exists() and aws_creds.stat().st_size > 0:
        return True
    # clauderc (sandbox: ~/.azure/clauderc, Windows/macOS: ~/.maude/clauderc)
    rc = clauderc_path()
    if rc.exists() and rc.stat().st_size > 0:
        return True
    return bool(active_anthropic_key())  # Windows/macOS: Settings > Keys/Auth > Anthropic keeps the key in ~/.maude/anthropic-key


def check_credentials() -> bool:
    """Return True if Claude Code credentials are configured."""
    # Native claude.ai login (claude /login)
    if have_claude_login():
        return True
    return credentials_configured()


_LOGIN_OK = [False]  # a True answer of `claude auth status` is remembered for the session


def claude_login_status(timeout: float = 10.0) -> bool | None:
    """Fallback when ~/.claude/.credentials.json does not show a login (macOS keeps the token in the Keychain, newer
    Claude Code has sealed stores; the sandbox runs ~/.local/bin/claude): `claude auth status` (JSON, verified in `claude auth --help`). True/False
    when claude answered, None when it could not be asked (missing, timeout, unparseable)."""
    try:
        env = scrub_env(os.environ, set())  # the answer is about the claude.ai login, not a key or a cloud backend
        if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):  # a token login is a login
            env["CLAUDE_CODE_OAUTH_TOKEN"] = os.environ["CLAUDE_CODE_OAUTH_TOKEN"]
        r = subprocess.run([plat_real_claude(), "auth", "status", "--json"], capture_output=True, text=True, env=env,
                           timeout=timeout, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        data = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    flag = data.get("loggedIn") if isinstance(data, dict) else None
    if flag is True:
        _LOGIN_OK[0] = True
    return flag if isinstance(flag, bool) else None


def creds_gate_decision(native: bool, login_file: bool, configured: bool, status) -> bool:
    """True = the credential gate (CredsEntryScreen) shows before a project opens.
    Every platform: never on a login file, configured credentials or a status that says logged in; and
    not when the status could not be determined (None): only when claude itself answered "not logged in".
    Even then the screen can be cancelled and the project still opens (see _on_creds_for_project)."""
    if login_file or configured or status is True:
        return False
    return status is False


def creds_gate_precheck():
    """The cheap part of the gate (no process spawned): False = no gate, True = show the gate,
    None = only `claude auth status` can tell (ask it off the UI thread)."""
    if have_claude_login() or credentials_configured() or _LOGIN_OK[0]:
        return False
    return None


def creds_gate_blocks() -> bool:
    """Blocking variant (tests, scripts): the precheck, then `claude auth status` when needed."""
    pre = creds_gate_precheck()
    if pre is not None:
        return pre
    return creds_gate_decision(True, False, False, claude_login_status())


_GIT_SECTION = re.compile(r'^\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\]|\\.)*)")?\s*\](.*)$')


def _git_config_value(raw: str) -> str | None:
    """Value part of a git config line (after '='): handles quotes, escapes and #/; comments.
    None for constructs we do not handle (line continuation)."""
    out, quoted, i = [], False, 0
    raw = raw.strip()
    while i < len(raw):
        c = raw[i]
        if c == "\\":
            if i + 1 >= len(raw):
                return None  # line continuation
            out.append({"n": "\n", "t": "\t", "b": "\b"}.get(raw[i + 1], raw[i + 1]))
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif not quoted and c in "#;":
            break
        else:
            out.append(c)
        i += 1
    return "".join(out).strip() if not quoted else None


def parse_git_origin_url(text: str) -> str | None:
    """remote.origin.url from the text of a git config file ('' if none). The last url wins, like
    `git config --get`. None when the file uses [include]/[includeIf] or something we cannot parse
    (the caller then asks git itself)."""
    # Only the repo config (.git/config) is read: not config.worktree, ~/.gitconfig or /etc/gitconfig.
    in_origin, url = False, ""
    if "\x00" in text:
        return None
    lines = text.lstrip("\ufeff").split("\n")  # git breaks lines on \n only
    if any(ln.rstrip().endswith("\\") for ln in lines):
        return None  # a line continuation anywhere: let git parse the file
    for line in lines:
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        rest = s
        if s[0] == "[":
            m = _GIT_SECTION.match(s)
            if not m:
                return None
            name, sub, rest = m.group(1).lower(), m.group(2), m.group(3).strip()
            if name in ("include", "includeif"):
                return None
            in_origin = (name == "remote" and sub == "origin") or name == "remote.origin"
            if not rest or rest[0] in "#;":
                continue
        if in_origin:
            key, eq, val = rest.partition("=")
            if key.strip().lower() == "url":
                if not eq:
                    return None  # `url` without a value
                v = _git_config_value(val)
                if v is None:
                    return None
                url = v
    return url


def _win_local(path: Path, root: Path, depth: int = 0) -> bool:
    """Windows: False if opening `path` could reach a network share or a device (which sends the user's login hash
    there): a drive or \\\\server root other than that of `root`, directly or through a symlink. Only lstat/readlink,
    from the top down, so nothing is followed before it is checked. `root` and its parents are not looked at (the
    share may sit behind a junction, a link or OneDrive; the sandbox cannot write there)."""
    def drive(s):
        return ntpath.splitdrive(s)[0].lower()
    full = os.path.normpath(str(path))
    if drive(full) != drive(str(root)):
        return False
    p = Path(full)
    top = Path(os.path.normpath(str(root)))
    for part in [*reversed(p.parents), p]:
        if part == top or part in top.parents:
            continue
        try:
            st = os.lstat(part)
        except (FileNotFoundError, NotADirectoryError):
            return True
        except (OSError, ValueError):
            return False
        if stat.S_ISLNK(st.st_mode):
            if depth >= 8:
                return False
            target = os.readlink(part)
            if target.startswith("\\\\?\\") and target[5:6] == ":":
                target = target[4:]
            return _win_local(Path(os.path.join(part.parent, target)) / p.relative_to(part), root, depth + 1)
    return True


def _git_config_path(project_path: Path) -> Path | None:
    """Path of the config file git reads for the project: <p>/.git/config, or for a `.git` FILE
    (worktree/submodule: `gitdir: <path>`) the target dir's config (worktrees: its commondir's)."""
    def ok(p):  # these files are writable by a sandbox agent: check each path before it is touched
        return not IS_WIN or _win_local(p, project_path)
    dotgit = project_path / ".git"
    if not ok(dotgit):
        return None
    if stat.S_ISDIR(os.stat(dotgit).st_mode):
        return dotgit / "config" if ok(dotgit / "config") else None
    text = _read_small(dotgit)
    first = text.split("\n")[0].strip() if text else ""
    if not first.lower().startswith("gitdir:"):
        return None
    gitdir = Path(first[7:].strip())
    if not gitdir.is_absolute():
        gitdir = project_path / gitdir
    cd = gitdir / "commondir"
    if not ok(cd):
        return None
    if os.path.lexists(cd):
        ctext = _read_small(cd)
        if not ctext or not ctext.strip():
            return None
        common = Path(ctext.strip())
        gitdir = common if common.is_absolute() else gitdir / common
    return gitdir / "config" if ok(gitdir / "config") else None


_SMALL_FILE_MAX = 1 << 20  # 1 MB: git config/.git/commondir files are tiny


def _read_small(path: Path) -> str | None:
    """Text of a regular file of at most 1 MB (BOM dropped); None for FIFOs, devices, big files.
    The file is opened first (O_NONBLOCK, so a FIFO swapped in at any time cannot block) and the
    checks run on the open handle, so there is no stat/open race."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _SMALL_FILE_MAX:
            return None
        data = b""
        while len(data) <= _SMALL_FILE_MAX:
            chunk = os.read(fd, _SMALL_FILE_MAX + 1 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    return None if len(data) > _SMALL_FILE_MAX else data.decode("utf-8-sig", errors="replace")


def git_origin_from_config(project_path: Path) -> str | None:
    """Fast pure-Python read of remote.origin.url (no subprocess). None = could not tell (any
    problem at all: the caller then asks git itself, so this can never break startup)."""
    try:
        cfg = _git_config_path(project_path)
        if cfg is None:
            return None
        text = _read_small(cfg)
        return None if text is None else parse_git_origin_url(text)
    except Exception:
        return None


def git_remote_origin_url(project_path: Path) -> str:
    """Return `git config --get remote.origin.url` for the project, or ''.
    Reads .git/config directly (a git subprocess costs ~100 ms each on Windows); asks git only
    when that cannot be parsed. Windows: nothing is opened that could reach a network path (_win_local), and
    git reads only that one config file, without includes."""
    if IS_WIN and not _win_local(project_path / ".git", project_path):
        return ""
    if not (project_path / ".git").exists():
        return ""
    fast = git_origin_from_config(project_path)
    if fast is not None:
        return fast
    cmd, cwd = [git_exe(), "-C", str(project_path), "config", "--get", "remote.origin.url"], None
    if IS_WIN:
        try:
            cfg = _git_config_path(project_path)
        except Exception:
            cfg = None
        if cfg is None:
            return ""
        # not `-C <project>`: git would follow .git/commondir/include.path itself
        cmd = [git_exe(), "config", "--file", str(cfg), "--no-includes", "--get", "remote.origin.url"]
        cwd = str(Path.home())
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5, cwd=cwd)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def is_github_remote(url: str) -> bool:
    """True for git@github.com:… or https://github.com/… style remotes."""
    if not url:
        return False
    return "github.com" in url


def parse_github_owner_repo(url: str) -> tuple[str, str] | None:
    """Extract (owner, repo) from a GitHub remote URL, or None.

    Handles git@github.com:owner/repo(.git) and
    https://github.com/owner/repo(.git).
    """
    m = re.match(r"^git@github\.com:([^/]+)/(.+?)(?:\.git)?$", url)
    if not m:
        m = re.match(r"^https?://github\.com/([^/]+)/(.+?)(?:\.git)?/?$", url)
    if not m:
        return None
    return m.group(1), m.group(2)


def gh_user_login() -> str:
    """Return the authed GitHub username, or empty string."""
    gh = gh_exe()
    if not gh:
        return ""
    try:
        r = subprocess.run(
            [gh, "api", "user", "--jq", ".login"],
            capture_output=True, text=True, timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""
    if r.returncode != 0:
        return ""
    return r.stdout.strip()


REG_ORIG: dict[str, str] = {}  # Windows/macOS: resolved registered project path -> path as stored


def _pkey(folder: str) -> str:
    """Comparison key for a project folder (case-insensitive on Windows and macOS)."""
    if IS_WIN:
        return mx.project_key(folder)
    k = os.path.normpath(folder)
    return unicodedata.normalize("NFC", k).casefold() if IS_MAC else k  # macOS names may come NFD or NFC


def plat_banner_text(folder: str) -> str:
    """The red warning bar text (Windows: maude_exe's wording; macOS: the same, for macOS)."""
    if IS_WIN:
        return mx.banner_text(folder, HAS_SANDBOX)
    return (f"Maude: running on macOS in {folder}. "
            "Maude's AI agents have your full macOS user rights here.")


def _outside_share(folder: str, share: str) -> bool:
    """True if folder (realpath()ed) is not the share or inside it."""
    if IS_WIN:
        return mx.folder_mode(folder, share) == "windows"
    f, s = _pkey(folder), _pkey(share)
    return not (f == s or f.startswith(s.rstrip(os.sep) + os.sep))


_MTIMES = {}  # path -> last content_mtime(), loaded from DATES_FILE and filled by MaudeApp's walker thread
DATES_FILE = STATE_DIR / "project-dates.json"  # {path: mtime}: a cache, so a restart shows the found dates
_DATES_LOCK = threading.Lock()
_WALK_LOCK = threading.Lock()   # one walk at a time


def content_mtime(folder, stopped=lambda: False) -> float:
    """Newest mtime of the folder, its direct children and every subdirectory. .git is ignored, dependency
    folders are not entered, links and junctions are not followed. 0.0 if the folder is unreadable.
    Slow on drvfs: never call it on the UI thread. A true stopped() ends the walk early."""
    isjunction = getattr(os.path, "isjunction", lambda p: False)  # Python 3.12+
    try:
        newest = os.stat(folder).st_mtime
        todo = [(os.fspath(folder), list(os.scandir(folder)))]
    except OSError:
        return 0.0
    top = todo[0][0]
    while todo and not stopped():
        parent, entries = todo.pop()
        for e in entries:
            if e.name == ".git":
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
                if not is_dir and parent != top:
                    continue
                # lstat for folders: NTFS keeps a stale folder time in the parent's listing
                st = os.lstat(e.path) if is_dir else e.stat(follow_symlinks=False)
                newest = max(newest, st.st_mtime)
                if is_dir and e.name not in ("node_modules", ".venv", "venv", "__pycache__") and not isjunction(e.path):
                    with os.scandir(e.path) as it:
                        todo.append((e.path, list(it)))
            except OSError:
                pass
    return newest


def _read_dates() -> dict:
    """The usable entries of DATES_FILE; a date in the future is capped at now."""
    data, now = _read_json(DATES_FILE), time.time()
    if not isinstance(data, dict):
        return {}
    return {k: min(v, now) for k, v in data.items() if type(v) in (int, float) and 0 < v < float("inf")}


def save_dates(found: dict, drop: tuple = (), prune: bool = False) -> None:
    """Merge `found` into DATES_FILE (another Maude window's entries stay). prune drops folders that are gone."""
    # before the lock: isdir on an offline network folder is slow, and the UI thread takes the lock too
    gone = {k for k in _read_dates() if not os.path.isdir(k)} if prune else ()
    with _DATES_LOCK:
        old = _read_dates()
        data = {k: v for k, v in {**old, **found}.items() if k not in drop and k not in gone}
        if data != old:
            try:
                maude_dir()
                _write_private(DATES_FILE, json.dumps(data).encode())
            except OSError:
                pass


def move_date(old, new=None) -> None:
    """Carry the date of a renamed folder to `new`; without `new` (deleted) just drop it."""
    old = str(old)
    t = _MTIMES.pop(old, None) or _read_dates().get(old)
    found = {str(new): t} if new and t else {}
    _MTIMES.update(found)
    save_dates(found, drop=(old,))


def list_projects(extra: tuple = ()) -> list[dict]:
    """Return projects sorted by last-modified time, newest first.

    Windows: outside-sandbox projects (registry) first, then share projects, each group sorted
    by mtime. Missing registry folders are hidden.

    Never walks a project: the date is the last content_mtime() the walker found, or the folder's own mtime."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    projects = []
    # Windows: an entry that is a link to a network path is dropped before anything (is_dir, realpath) follows it
    dirs = [(p, False) for p in PROJECTS_DIR.iterdir() if not IS_WIN or _win_local(p, PROJECTS_DIR)]
    if IS_WIN or IS_MAC:
        # A registry entry must not duplicate a share row: compare fully resolved paths
        # (realpath expands 8.3 short names and drops trailing separators).
        have = {_pkey(os.path.realpath(p)) for p, _ in dirs}
        share = os.path.realpath(PROJECTS_DIR.parent)
        for r in plat_outside_projects() + [str(e) for e in extra]:  # extra: shown even if the registry write failed
            rp = os.path.realpath(r)
            if _pkey(rp) not in have and _outside_share(rp, share):
                dirs.append((Path(rp), True))
                REG_ORIG[rp] = r  # Delete must remove the value as stored, not the resolved path
                have.add(_pkey(rp))  # two values for one folder (short/long name, junction) -> one row
    for p, outside in dirs:
        if p.is_dir() and (outside or not p.name.startswith(".")):
            try:
                mtime = p.stat().st_mtime
            except OSError:
                mtime = 0.0
            mtime = max(min(mtime, time.time()), _MTIMES.get(str(p), 0.0))  # a date in the future counts as now
            modified = (datetime.fromtimestamp(mtime).strftime("%b %d, %Y")
                        if mtime else "unknown")
            origin = git_remote_origin_url(p)
            projects.append({
                "name":     p.name,
                "modified": modified,
                "path":     p,
                "mtime":    mtime,
                "origin":   origin,
                "github":   is_github_remote(origin),
                "outside":  outside,
                "label":    p.name,
            })
    if IS_WIN:
        return mx.merge_projects([d for d in projects if d["outside"]],
                                 [d for d in projects if not d["outside"]])
    if IS_MAC:  # outside projects first, then share projects, each newest first
        return sorted(projects, key=lambda d: (not d["outside"], -d["mtime"]))
    projects.sort(key=lambda d: d["mtime"], reverse=True)
    return projects


def slugify(name: str) -> str:
    """Replace spaces with hyphens; keep letters, digits, dots, dashes, underscores."""
    name = name.replace(" ", "-")
    name = re.sub(r"[^a-zA-Z0-9._-]", "", name)
    return name.strip("-")


def _has_claude_sessions(path: Path) -> bool:
    """True if Claude Code has saved sessions for `path` (the current dir).

    Sessions live in ~/.claude/projects/<resolved cwd, non-alphanumerics
    -> '-'>/*.jsonl. Needed because `--resume` with no sessions opens an
    empty picker that blocks until Esc.
    """
    try:
        enc = re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
        return any((Path.home() / ".claude" / "projects" / enc).glob("*.jsonl"))
    except OSError:
        return False


def _mac_has_claude_sessions(path: Path, env: dict | None = None) -> bool:
    """macOS gate for `--continue`: True if Claude may have saved sessions for `path`. Conservative like
    maude_exe.has_claude_sessions (maude_exe is not loaded on macOS): config dir from CLAUDE_CONFIG_DIR in `env`
    (what the child gets; None = os.environ), else ~/.claude; an encoded name over 200 characters, a character
    above U+FFFF, CLAUDE_CODE_PROJECT_DIR_NAME (Claude then picks the dir name itself) or any error says True, so a
    resume is never lost; NFC/NFD forms are tried and the name is matched case-insensitively."""
    try:
        e = env if env is not None else os.environ
        if e.get("CLAUDE_CODE_PROJECT_DIR_NAME"):  # Claude names the project dir itself then: not predictable
            return True
        proj = Path(e.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "projects"
        names = []
        for f in (os.path.abspath(path), os.path.realpath(path)):
            if any(ord(c) > 0xFFFF for c in f):
                return True
            for g in (f, unicodedata.normalize("NFC", f), unicodedata.normalize("NFD", f)):
                n = re.sub(r"[^A-Za-z0-9]", "-", g)
                if len(n) > 200:
                    return True
                if n not in names:
                    names.append(n)
        if not proj.is_dir():
            return False
        entries = os.listdir(proj)
        low = {x.lower(): x for x in entries}
        for n in names:
            x = n if n in entries else low.get(n.lower())
            if x and any(y.endswith(".jsonl") for y in os.listdir(proj / x)):
                return True
        return False
    except Exception:
        return True


def _claude_mcp(*args: str, capture: bool = False):
    """Run `claude mcp ...`. Capture mode is for status checks; otherwise the
    child inherits the terminal so the user can follow the sign-in link.

    Uses the real Claude Code binary: the ~/bin/claude wrapper treats `mcp` as a
    model/prompt word and injects --model, which breaks `mcp add --transport`."""
    exe = plat_real_claude()
    env = scrub_env(dict(os.environ), set(), aws_files=False)  # `claude mcp` needs no API key or cloud setting
    if capture:
        return subprocess.run([exe, "mcp", *args], capture_output=True,
                              text=True, timeout=60, env=env)
    return subprocess.run([exe, "mcp", *args], check=False, env=env)


def sync_perplexity() -> None:
    """Add + sign in to the user-scope Perplexity MCP connector when the Perplexity flag is set.

    Never raises: the project must open even if this fails. Removal happens only
    when the box is unticked (remove_perplexity), so a connector the user added
    by hand is not touched while the box has never been ticked.
    """
    try:
        if not flag_on(PERPLEXITY_FLAGS):
            return
        r = _claude_mcp("get", PERPLEXITY_NAME, capture=True)
        exists = r.returncode == 0
        connected = exists and "Connected" in (r.stdout or "")
        if not connected:
            if not exists:
                print("Setting up the Perplexity connector...")
                _claude_mcp("add", "--transport", "http", "--scope", "user",
                            PERPLEXITY_NAME, PERPLEXITY_URL)
            print("Sign in to Perplexity if asked...")
            _claude_mcp("login", PERPLEXITY_NAME)
    except KeyboardInterrupt:
        print("Perplexity sign-in skipped.")
    except Exception as e:
        print(f"Warning: Perplexity connector step failed ({e}); continuing.")


def remove_perplexity() -> None:
    """Remove the user-scope Perplexity connector (best effort, never raises)."""
    try:
        _claude_mcp("remove", "--scope", "user", PERPLEXITY_NAME, capture=True)
    except Exception:
        pass


def valid_model_id(model: str) -> bool:
    """Syntactically safe model id (fullmatch: "opus\\n" is rejected)."""
    return isinstance(model, str) and bool(MODEL_ID_RE.fullmatch(model))


def claude_model_ok(model: str) -> bool:
    """What Claude Code may be given as model word: an alias or a full claude-* id, so that a config entry
    like "update" or "default" can never become a subcommand of the ~/bin/claude wrapper. "auto" is not a
    model (it means no word at all)."""
    return isinstance(model, str) and (model in CLAUDE_ALIASES or bool(CLAUDE_ID_RE.fullmatch(model)))


def model_ok(agent: str, model: str) -> bool:
    """Is `model` an acceptable id for this agent (auto always is)?"""
    if model == MODEL_AUTO:
        return True
    return claude_model_ok(model) if agent == DEFAULT_TOOL else valid_model_id(model)


def default_model(agent: str) -> str:
    """The model of an agent when nothing is saved: opus for Claude Code, auto for the rest."""
    return DEFAULT_MODEL if agent == DEFAULT_TOOL else MODEL_AUTO


def tool_command(tool: str, model: str, fresh: bool, trust_all: bool = False) -> list[str]:
    """Command line of an agent. model "auto" (or anything not acceptable for the agent) passes no model, so the
    agent starts on its own default. `fresh` starts without resuming the previous session. The binary names come
    from AGENT_BIN. Flags: Claude Code `claude [model] --continue`; Codex `codex -m M [resume
    --last]`; Antigravity `agy --model M -c`; Grok `grok -m M -c`; Kiro `kiro-cli chat [--trust-all-tools,
    sandbox always, native only with the Settings box (trust_all)] --model M --resume`; Copilot `copilot --model M --continue`; OpenCode `opencode --model P/M --continue`;
    Crush `crush --model P/M --continue`. Claude Code is started by claude_launch, not from here."""
    m = model if (model != MODEL_AUTO and model_ok(tool, model)) else ""
    cont = [] if fresh else ["--continue"]
    exe = AGENT_BIN[tool]
    def opt(flag: str) -> list[str]:
        return [flag, m] if m else []
    if tool == "Claude Code":
        return [exe, *([m] if m else []), *cont]
    if tool == "Codex":
        return [exe, *opt("-m"), *([] if fresh else ["resume", "--last"])]
    if tool == "Antigravity":
        return [exe, *opt("--model"), *([] if fresh else ["-c"])]
    if tool == "Grok CLI":
        return [exe, *opt("-m"), *([] if fresh else ["-c"])]
    if tool == "Kiro CLI":
        # Owner policy: no permission questions in the sandbox. On Windows/macOS only with the Settings box.
        return [exe, "chat", *(["--trust-all-tools"] if (not is_native() or trust_all) else []), *opt("--model"),
                *([] if fresh else ["--resume"])]
    return [exe, *opt("--model"), *cont]  # GitHub Copilot CLI, OpenCode, Crush


# Exit codes that are a deliberate quit, not a failure: 0, 130 (128+SIGINT), a negative signal number for SIGINT or
# SIGTERM (POSIX subprocess), and Windows STATUS_CONTROL_C_EXIT 0xC000013A (unsigned and signed).
NORMAL_QUIT_CODES = frozenset({0, 130, -2, -15, 0xC000013A, 0xC000013A - 2**32})


def agent_quit_normally(ret: int) -> bool:
    return ret in NORMAL_QUIT_CODES


def agent_retry_fresh(tool: str, fresh: bool, ret: int) -> bool:
    """After an agent exited with `ret`: start it once more without the resume flag? Only when it was started
    with a resume flag (not fresh), did not just quit normally (agent_quit_normally), and resume can fail for
    want of a session (RESUME_FALLBACK_AGENTS). Whether a model was passed does not matter: the fresh run keeps
    it, and only if that fails too is the error shown."""
    return not agent_quit_normally(ret) and not fresh and tool in RESUME_FALLBACK_AGENTS


def tool_model_passed(tool: str, model: str) -> bool:
    return model != MODEL_AUTO and model_ok(tool, model)


def agent_exit_note(tool: str, model: str, ret: int) -> str:
    """Text to show (and wait on) when an agent failed (also after the retry without resume), so a wrong model id
    is not repainted over."""
    s = f"{tool} exited with code {ret}."
    if tool_model_passed(tool, model):
        s += f" A model ({model}) was passed: if that is the problem, try Model: auto."
    return s + " Press Enter to go back. "


def parse_model_pref(raw: str) -> tuple[str, str]:
    """Content of maude-model -> (Claude model, effort). Nothing saved ("") = opus. An EMPTY model field ("," or
    ",high") = "auto" (Claude Code without a model word). A legacy "auto" also means auto. A model that Claude
    Code may not get (not an alias or claude-* id) falls back to opus; an unknown effort to the default."""
    raw = raw.strip()
    m, comma, e = raw.partition(",")
    m, e = m.strip(), e.strip().lower()
    e = e if e in EFFORTS else DEFAULT_EFFORT
    if not raw:
        return DEFAULT_MODEL, DEFAULT_EFFORT
    if comma and not m:
        return MODEL_AUTO, e
    return (m if (m == MODEL_AUTO or claude_model_ok(m)) else DEFAULT_MODEL), e


def format_model_pref(model: str, effort: str) -> str:
    """(Claude model, effort) -> maude-model content. auto is written as an empty model field (",high")."""
    eff = effort if effort in EFFORTS else ""
    if model == MODEL_AUTO:
        return "," + eff
    return f"{model},{eff}" if eff else model


# ── Model lists per agent (maude-models.json) ──────────────────────────────

# Built-in fallback: identical to light/maude-models.json (tests/test-models-config.sh checks that). Used
# when neither ~/.maude/models-default.json nor ~/.maude/models.json is usable, e.g. maude.exe offline.
MODELS_FALLBACK_JSON = r'''{
  "version": 1,
  "agents": {
    "Claude Code": {"models": [
      {"label": "fable", "id": "fable"},
      {"label": "opus", "id": "opus"},
      {"label": "sonnet", "id": "sonnet"},
      {"label": "haiku", "id": "haiku"}
    ]},
    "Codex": {"models": [
      {"label": "6.3 astra", "id": "gpt-6.3-astra"},
      {"label": "6.2 astra", "id": "gpt-6.2-astra"},
      {"label": "6.2 sol", "id": "gpt-6.2-sol"},
      {"label": "6.1 sol", "id": "gpt-6.1-sol"},
      {"label": "6.1 terra", "id": "gpt-6.1-terra"},
      {"label": "6 luna", "id": "gpt-6-luna"}
    ],
    "providers": {
        "bedrock": [
          {"label": "6.3 astra", "id": "global.openai.gpt-6.3-astra"},
          {"label": "6 astra", "id": "global.openai.gpt-6-astra"},
          {"label": "6 sol", "id": "global.openai.gpt-6-sol"},
          {"label": "6 luna", "id": "global.openai.gpt-6-luna"},
          {"label": "5.6 sol", "id": "global.openai.gpt-5.6-sol"}
        ],
        "foundry": [
          {"label": "6.3 astra", "id": "gpt-6.3-astra"},
          {"label": "6.2 astra", "id": "gpt-6.2-astra"},
          {"label": "6.2 sol", "id": "gpt-6.2-sol"},
          {"label": "6.1 terra", "id": "gpt-6.1-terra"},
          {"label": "6.1 sol", "id": "gpt-6.1-sol"},
          {"label": "6 luna", "id": "gpt-6-luna"}
        ],
        "openai": [
          {"label": "6.3 astra", "id": "gpt-6.3-astra"},
          {"label": "6.2 astra", "id": "gpt-6.2-astra"},
          {"label": "6.2 sol", "id": "gpt-6.2-sol"},
          {"label": "6.1 terra", "id": "gpt-6.1-terra"},
          {"label": "6.1 sol", "id": "gpt-6.1-sol"},
          {"label": "6 luna", "id": "gpt-6-luna"}
        ]
    }},
    "Antigravity": {"models": [
      {"label": "hydrogen", "id": "gemini-4-hydrogen-high"},
      {"label": "3.8 flash", "id": "gemini-3.8-flash-high"}
    ]},
    "Grok CLI": {"models": [
      {"label": "grok 4.7", "id": "grok-4.7"},
      {"label": "grok 4.6", "id": "grok-4.6"},
      {"label": "grok 4.5", "id": "grok-4.5"}
    ],
    "providers": {
        "xai": [
          {"label": "grok 4.7", "id": "grok-4.7"},
          {"label": "grok 4.6", "id": "grok-4.6"},
          {"label": "grok 4.5", "id": "grok-4.5"}
        ]
    }},
    "Kiro CLI": {"models": [
      {"label": "fable", "id": "claude-fable-5.1"},
      {"label": "opus", "id": "claude-opus-5.5"},
      {"label": "opus 5.6", "id": "claude-opus-5.6"},
      {"label": "sonnet", "id": "claude-sonnet-5.5"},
      {"label": "son 5.6", "id": "claude-sonnet-5.6"},
      {"label": "haiku", "id": "claude-haiku-5.5"},
      {"label": "6.2 astra", "id": "gpt-6.2-astra"},
      {"label": "grok 4.7", "id": "grok-4.7"}
    ]},
    "GitHub Copilot CLI": {"models": [
      {"label": "fable", "id": "claude-fable-5.2"},
      {"label": "opus", "id": "claude-opus-5.6"},
      {"label": "opus 5.5", "id": "claude-opus-5.5"},
      {"label": "sonnet", "id": "claude-sonnet-5.6"},
      {"label": "son 5.5", "id": "claude-sonnet-5.5"},
      {"label": "haiku", "id": "claude-haiku-5.5"},
      {"label": "6.2 sol", "id": "gpt-6.2-sol"},
      {"label": "6.2 astra", "id": "gpt-6.2-astra"},
      {"label": "6.1 terra", "id": "gpt-6.1-terra"},
      {"label": "5.6 sol", "id": "gpt-5.6-sol"}
    ]},
    "OpenCode": {"models": [
      {"label": "fable", "id": "anthropic/claude-fable-5-2"},
      {"label": "opus", "id": "anthropic/claude-opus-5-6"},
      {"label": "opus 5.5", "id": "anthropic/claude-opus-5-5"},
      {"label": "sonnet", "id": "anthropic/claude-sonnet-5-6"},
      {"label": "son 5.5", "id": "anthropic/claude-sonnet-5-5"},
      {"label": "haiku", "id": "anthropic/claude-haiku-5-5"}
    ],
    "providers": {
        "anthropic": [
          {"label": "fable", "id": "claude-fable-5-2"},
          {"label": "opus", "id": "claude-opus-5-6"},
          {"label": "opus 5.5", "id": "claude-opus-5-5"},
          {"label": "sonnet", "id": "claude-sonnet-5-6"},
          {"label": "son 5.5", "id": "claude-sonnet-5-5"},
          {"label": "haiku", "id": "claude-haiku-5-5"}
        ],
        "openai": [
          {"label": "6.3 astra", "id": "gpt-6.3-astra"},
          {"label": "6.2 astra", "id": "gpt-6.2-astra"},
          {"label": "6.2 sol", "id": "gpt-6.2-sol"},
          {"label": "6.1 terra", "id": "gpt-6.1-terra"},
          {"label": "6.1 sol", "id": "gpt-6.1-sol"},
          {"label": "6 luna", "id": "gpt-6-luna"}
        ],
        "openrouter": [
          {"label": "opus", "id": "anthropic/claude-opus-5.6"},
          {"label": "opus 5.5", "id": "anthropic/claude-opus-5.5"},
          {"label": "sonnet", "id": "anthropic/claude-sonnet-5.6"},
          {"label": "son 5.5", "id": "anthropic/claude-sonnet-5.5"},
          {"label": "fable", "id": "anthropic/claude-fable-5.2"},
          {"label": "haiku", "id": "anthropic/claude-haiku-5.5"},
          {"label": "gpt 6.2", "id": "openai/gpt-6.2-sol"},
          {"label": "grok 4.7", "id": "x-ai/grok-4.7"},
          {"label": "kimi k3.1", "id": "moonshotai/kimi-k3.1-pro"},
          {"label": "glm 5.4", "id": "z-ai/glm-5.4"},
          {"label": "deepseek", "id": "deepseek/deepseek-v4.1-flash"},
          {"label": "qwen4 max", "id": "qwen/qwen4-max"}
        ],
        "fireworks": [
          {"label": "kimi k3.1", "id": "accounts/fireworks/models/kimi-k3p1-pro"},
          {"label": "glm 5.3", "id": "accounts/fireworks/models/glm-5p3"},
          {"label": "kimi k3", "id": "accounts/fireworks/models/kimi-k3"},
          {"label": "minimax", "id": "accounts/fireworks/models/minimax-m3"},
          {"label": "qwen3.8", "id": "accounts/fireworks/models/qwen3p8-max"},
          {"label": "deepseek", "id": "accounts/fireworks/models/deepseek-v4p1-flash"}
        ],
        "google": [
          {"label": "4 argon", "id": "gemini-4-argon"},
          {"label": "3.8 flash", "id": "gemini-3.8-flash"},
          {"label": "3.5 flash", "id": "gemini-3.5-flash"},
          {"label": "3.5 lite", "id": "gemini-3.5-flash-lite"}
        ],
        "xai": [
          {"label": "grok 4.7", "id": "grok-4.7"},
          {"label": "grok 4.6", "id": "grok-4.6"},
          {"label": "grok 4.5", "id": "grok-4.5"},
          {"label": "grok 4.3", "id": "grok-4.3"}
        ]
    }},
    "Crush": {"models": [],
    "providers": {
        "anthropic": [
          {"label": "fable", "id": "claude-fable-5-2"},
          {"label": "opus", "id": "claude-opus-5-6"},
          {"label": "opus 5.5", "id": "claude-opus-5-5"},
          {"label": "sonnet", "id": "claude-sonnet-5-6"},
          {"label": "son 5.5", "id": "claude-sonnet-5-5"},
          {"label": "haiku", "id": "claude-haiku-5-5"}
        ],
        "openai": [
          {"label": "6.3 astra", "id": "gpt-6.3-astra"},
          {"label": "6.2 astra", "id": "gpt-6.2-astra"},
          {"label": "6.2 sol", "id": "gpt-6.2-sol"},
          {"label": "6.1 terra", "id": "gpt-6.1-terra"},
          {"label": "6.1 sol", "id": "gpt-6.1-sol"},
          {"label": "6 luna", "id": "gpt-6-luna"}
        ],
        "openrouter": [
          {"label": "opus", "id": "anthropic/claude-opus-5.6"},
          {"label": "opus 5.5", "id": "anthropic/claude-opus-5.5"},
          {"label": "sonnet", "id": "anthropic/claude-sonnet-5.6"},
          {"label": "son 5.5", "id": "anthropic/claude-sonnet-5.5"},
          {"label": "fable", "id": "anthropic/claude-fable-5.2"},
          {"label": "haiku", "id": "anthropic/claude-haiku-5.5"},
          {"label": "gpt 6.2", "id": "openai/gpt-6.2-sol"},
          {"label": "grok 4.7", "id": "x-ai/grok-4.7"},
          {"label": "kimi k3.1", "id": "moonshotai/kimi-k3.1-pro"},
          {"label": "glm 5.4", "id": "z-ai/glm-5.4"},
          {"label": "deepseek", "id": "deepseek/deepseek-v4.1-flash"},
          {"label": "qwen4 max", "id": "qwen/qwen4-max"}
        ],
        "fireworks": [
          {"label": "kimi k3.1", "id": "accounts/fireworks/models/kimi-k3p1-pro"},
          {"label": "glm 5.3", "id": "accounts/fireworks/models/glm-5p3"},
          {"label": "kimi k3", "id": "accounts/fireworks/models/kimi-k3"},
          {"label": "minimax", "id": "accounts/fireworks/models/minimax-m3"},
          {"label": "qwen3.8", "id": "accounts/fireworks/models/qwen3p8-max"},
          {"label": "deepseek", "id": "accounts/fireworks/models/deepseek-v4p1-flash"}
        ],
        "google": [
          {"label": "4 argon", "id": "gemini-4-argon"},
          {"label": "3.8 flash", "id": "gemini-3.8-flash"},
          {"label": "3.5 flash", "id": "gemini-3.5-flash"},
          {"label": "3.5 lite", "id": "gemini-3.5-flash-lite"}
        ],
        "xai": [
          {"label": "grok 4.7", "id": "grok-4.7"},
          {"label": "grok 4.6", "id": "grok-4.6"},
          {"label": "grok 4.5", "id": "grok-4.5"},
          {"label": "grok 4.3", "id": "grok-4.3"}
        ]
    }},
    "Perplexity CLI": {"models": [
      {"label": "sonar", "id": "sonar"},
      {"label": "sonar pro", "id": "sonar-pro"},
      {"label": "reasoning", "id": "sonar-reasoning-pro"},
      {"label": "deep res", "id": "sonar-deep-research"}
    ]}
  }
}'''


def _clean_label(label) -> str:
    """A label that is safe to show: printable, no markup brackets, cut to LABEL_MAX. "" = rejected."""
    if not isinstance(label, str):
        return ""
    label = label.strip()
    if not label or not label.isprintable() or "[" in label or "]" in label:
        return ""
    return label[:LABEL_MAX]


def _model_entries(raw, agent: str = "") -> list[tuple[str, str]]:
    """Valid (label, id) pairs of a JSON list: a clean label (_clean_label), an id that the agent accepts
    (model_ok), no duplicates, and never "auto" (that one is built in)."""
    out, seen = [], {MODEL_AUTO}
    for e in raw if isinstance(raw, list) else []:
        if not isinstance(e, dict):
            continue
        label, mid = _clean_label(e.get("label")), e.get("id")
        if not label or not isinstance(mid, str):
            continue
        mid = mid.strip()
        if mid in seen or not model_ok(agent, mid):
            continue
        seen.add(mid)
        out.append((label, mid))
    return out


def parse_models_config(obj) -> dict | None:
    """Validate one config document: {"version": 1, "agents": {"<agent>": {"models": [...], "extra": [...]}}}.
    "models" replaces an agent's list ([] = the agent has auto only), "extra" appends to it. Returns
    {agent: {"models": list | None, "extra": list}} (models None = the key is absent) for the known agents, or
    None when the schema is not met: not an object, no "agents" object, a "version" that is not CONFIG_VERSION,
    or no known agent at all."""
    if not isinstance(obj, dict) or not isinstance(obj.get("agents"), dict):
        return None
    if "version" in obj and (type(obj["version"]) is not int or obj["version"] != CONFIG_VERSION):
        return None
    out = {}
    for agent, d in obj["agents"].items():
        if agent not in AGENTS or not isinstance(d, dict):
            continue
        models = _model_entries(d["models"], agent) if isinstance(d.get("models"), list) else None
        out[agent] = {"models": models, "extra": _model_entries(d.get("extra"), agent)}
    return out or None


def validate_models_bytes(data: bytes) -> bool:
    """A downloaded maude-models.json is acceptable: parses, schema and version ok, and EVERY known agent has a
    "models" list (which may be empty: auto only), so a truncated or half-edited file can never replace a good
    one and a bad id can be removed by the daily refresh."""
    try:
        parsed = parse_models_config(json.loads(_decode_state(data)))
    except (ValueError, TypeError):
        return False
    return bool(parsed) and all(a in parsed and parsed[a]["models"] is not None for a in AGENTS)


def _read_json(path: Path):
    try:
        return json.loads(_decode_state(path.read_bytes()))
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def load_models_config() -> dict:
    """{agent: [(label, id), ...]} without the built-in auto entry: embedded fallback, then the daily
    ~/.maude/models-default.json, then the user's ~/.maude/models.json (a corrupt or invalid file is skipped)."""
    cfg = {a: d["models"] or [] for a, d in (parse_models_config(json.loads(MODELS_FALLBACK_JSON)) or {}).items()}
    for path in (MODELS_DEFAULT_FILE, MODELS_USER_FILE):
        parsed = parse_models_config(_read_json(path))
        for agent, d in (parsed or {}).items():
            if d["models"] is not None:
                cfg[agent] = d["models"]
            if d["extra"]:
                have = {i for _, i in cfg.get(agent, [])}
                cfg[agent] = cfg.get(agent, []) + [e for e in d["extra"] if e[1] not in have]
    return cfg


PROVIDER_MODEL_AGENTS = ("OpenCode", "Crush", "Codex", "Grok CLI")  # their Model column follows the Provider column


def agent_models(agent: str, cfg: dict | None = None, provider: str = "", custom_model: str = "") -> list[tuple[str, str]]:
    """The Model column of an agent: auto first (always, once), then its configured models. For OpenCode, Crush,
    Codex and Grok with a provider, the models of that provider (custom: the custom endpoint's model) when there
    are any, else the agent's own list."""
    cfg = load_models_config() if cfg is None else cfg
    keyless = (agent, provider) in (("Codex", "openai"), ("Grok CLI", "xai")) and not read_secret(platform_key_file(provider))
    if agent in PROVIDER_MODEL_AGENTS and provider and provider != "login" and not keyless:  # no key = own login = the agent's own list
        if provider == "custom":
            m = custom_model
            extra = [(_clean_label(m), m)] if m and valid_model_id(m) and m != MODEL_AUTO else []
        else:
            extra = provider_models(agent, provider)
        if extra or agent in ("OpenCode", "Crush"):  # these two never use another provider's list
            return [(MODEL_AUTO, MODEL_AUTO)] + extra[:MODEL_SLOTS - 1]
    return [(MODEL_AUTO, MODEL_AUTO)] + list(cfg.get(agent, []))[:MODEL_SLOTS - 1]


def resolve_model(agent: str, model: str, remembered: str = "", cfg: dict | None = None, provider: str = "",
                  custom_model: str = "") -> str:
    """The model to select for an agent: `remembered` (the one used last with this agent) if it is still in
    the list, else `model` (the current one) if it is, else the agent's default (opus for Claude Code, auto
    for the rest), else the first entry."""
    ids = [i for _, i in agent_models(agent, cfg, provider, custom_model)]
    for cand in (remembered, model, default_model(agent)):
        if cand in ids:
            return cand
    return ids[0]


def initial_selection(saved_tool: str, claude_model: str, remembered: dict, cfg: dict | None = None) -> tuple[str, str]:
    """(agent, model) to start with: the saved agent and its model. Claude Code's model is `claude_model` (from
    maude-model), every other agent's is in `remembered` (agent-models.json); anything not in the agent's
    list becomes its default."""
    tool = saved_tool if saved_tool in AGENTS else DEFAULT_TOOL
    cand = claude_model if tool == DEFAULT_TOOL else remembered.get(tool, "")
    return tool, resolve_model(tool, cand, cfg=cfg)


def maybe_update_models(fetch=None, now=None) -> bool:
    """Refresh ~/.maude/models-default.json from GitHub once per day, at or after noon local time (like
    maybe_self_update). Downloads are validated (validate_models_bytes), written to a temp file in the same
    folder and moved into place; the stamp is only set on success. Never raises. Runs on a worker thread,
    never at UI mount. True if a new file was written."""
    try:
        now = now or datetime.now()
        if now.hour < UPDATE_HOUR or updates_off():
            return False
        today = now.date().isoformat()
        try:
            if MODELS_STAMP.read_text().strip() == today:
                return False
        except OSError:
            pass
        if fetch is None:
            def fetch() -> bytes:
                with urllib.request.urlopen(f"{MODELS_URL}?cache={int(time.time())}", timeout=10) as resp:
                    return resp.read(1_000_000)
        data = fetch()
        if not validate_models_bytes(data):
            return False
        maude_dir()
        fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".models-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, MODELS_DEFAULT_FILE)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        MODELS_STAMP.write_text(today)
        return True
    except Exception:
        return False


def start_models_refresh(on_done=None) -> None:
    """Fire-and-forget daily refresh of the model lists on a daemon thread (no network on the UI thread).
    on_done() is called on that thread after a new file was written. MAUDE_MODELS_REFRESH=0 turns it off."""
    if os.environ.get("MAUDE_MODELS_REFRESH") == "0":
        return
    import threading

    def work() -> None:
        if maybe_update_models() and on_done is not None:
            try:
                on_done()
            except Exception:
                pass
    threading.Thread(target=work, name="maude-models", daemon=True).start()


# ── Settings (~/.maude/settings.json) and the restriction outside the sandbox ───

def _parse_settings(raw: bytes) -> dict | None:
    try:
        obj = json.loads(_decode_state(raw))
    except Exception:  # not JSON, wrong type, or nested so deep that json raises RecursionError: load_settings never raises
        return None
    return obj if isinstance(obj, dict) else None


def load_settings() -> dict:
    """~/.maude/settings.json merged over SETTINGS_DEFAULTS. A missing or corrupt file (not JSON, or not an
    object) gives the defaults; reading never changes the file (save_settings backs a corrupt one up before it
    writes). A value of the wrong type for a known key falls back to its default. Unknown keys are kept. Never
    raises."""
    d = dict(SETTINGS_DEFAULTS)
    try:
        obj = _parse_settings(SETTINGS_FILE.read_bytes())
    except OSError:
        return d
    for k, v in (obj or {}).items():
        if k in SETTINGS_DEFAULTS and not isinstance(v, type(SETTINGS_DEFAULTS[k])):
            continue
        d[k] = v
    return d


def save_settings(d: dict) -> bool:
    """Write the settings atomically (temp file in ~/.maude, mode 0600, os.replace). A corrupt existing file is
    first kept as settings.json.bak. True on success."""
    try:
        maude_dir()
        try:
            if _parse_settings(SETTINGS_FILE.read_bytes()) is None:
                replace_retry(SETTINGS_FILE, SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".bak"))
        except OSError:
            pass
        fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".settings-", suffix=".tmp")  # created 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2, sort_keys=True)
                f.write("\n")
            replace_retry(tmp, SETTINGS_FILE)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except OSError:
        return False


def usage_defaults() -> dict:
    """The default ticks per section, plus "split" (Home and Work separate), off."""
    return {"split": False, **{section: {key: {"home": key not in USAGE_OFF_BY_DEFAULT[section]
                            and (key not in USAGE_WORK_BY_DEFAULT[section] or key in USAGE_HOME_TOO[section]),
                            "work": key not in USAGE_OFF_BY_DEFAULT[section] and key in USAGE_WORK_BY_DEFAULT[section]}
                        for key, _ in rows}
            for section, rows in (("agents", USAGE_AGENTS), ("platforms", USAGE_PLATFORMS))}}


SHARE_DIR = ".maude"
USAGE_SHARE = "usage.json"
TAGS_SHARE = "tags.json"


def _share_dir_linked(f: Path) -> bool:
    """True when the file sits in a <share>/.maude that is a link: a sandbox agent could point it elsewhere."""
    return f.parent.name == SHARE_DIR and f.parent.is_symlink()


def usage_share_file(name: str = USAGE_SHARE) -> Path | None:
    """<share root>/.maude/usage.json (the Work/Home ticks) or, with name=TAGS_SHARE, tags.json (the project tags):
    shared by the sandbox and maude.exe (never a key). None on macOS (no share) and when the share folder does not
    exist (it is never created here; <share>/.maude is created only by a move or a write). An old
    <share>/.maude-<name> is moved into place once; if that fails the old path is returned, so nothing is lost."""
    if IS_MAC:
        return None
    root = PROJECTS_DIR.parent
    if not root.is_dir():
        return None
    d = root / SHARE_DIR
    new, old = d / name, root / (".maude-" + name)
    if d.is_symlink() or os.path.lexists(new) or old.is_symlink() or not old.is_file():
        return new
    try:
        d.mkdir(exist_ok=True)
        os.replace(old, new)  # one try: the next call tries again
    except FileNotFoundError:
        pass  # the other side moved it at the same moment
    except OSError:
        return old
    return new


def _read_share_json(name: str):
    """The parsed shared file, or None when it is missing, unreadable or invalid JSON."""
    try:
        f = usage_share_file(name)
        # a sandbox agent can write the share: a regular file of at most 64 KiB only (a link to /dev/zero would hang the start)
        if f and not _share_dir_linked(f) and f.is_file() and not f.is_symlink() and f.stat().st_size <= 65536:
            return json.loads(f.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError, MemoryError):
        pass
    return None


def write_usage_share(usage: dict, name: str = USAGE_SHARE) -> bool:
    """Write a shared file atomically. True when written or when there is no share; False on an error."""
    f = usage_share_file(name)
    if f is None:
        return True
    if _share_dir_linked(f):
        return False
    try:
        if f.parent.name == SHARE_DIR:
            f.parent.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(f.parent), prefix=".share-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(usage, fh, indent=2, sort_keys=True)
                fh.write("\n")
            replace_retry(tmp, f)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except OSError:
        return False


def seed_share(settings: dict) -> None:
    """Start-up of the TUI and --open: on Windows make the share folder (so the shared files are there before any
    sandbox exists), then seed both shared files. Not on macOS (no share); in the sandbox ~/Maude is a mount: never made."""
    if IS_WIN:
        try:
            PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    seed_usage_share(settings)
    seed_tags_share()


def seed_usage_share(settings: dict) -> None:
    """Share exists, shared file missing, local settings.json has "usage": copy it once. Never overwrites."""
    f = usage_share_file()
    if f is not None and not f.exists() and isinstance(settings.get("usage"), dict):
        write_usage_share(settings["usage"])


def load_usage(settings: dict | None = None) -> dict:
    """The shared <share>/.maude/usage.json when it is a JSON object, else settings.json "usage", merged over
    usage_defaults(). Anything unknown or not a bool gives the default. Never raises."""
    usage = usage_defaults()
    saved = _read_share_json(USAGE_SHARE)
    local = None
    if not isinstance(saved, dict):
        saved = (load_settings() if settings is None else settings).get("usage")
    elif not isinstance(saved.get("split"), bool):  # an older maude rewrote the shared file without it: the local value stands
        local = (load_settings() if settings is None else settings).get("usage")
        saved = {**saved, "split": local.get("split") if isinstance(local, dict) else None}
    for section in ("agents", "platforms"):
        rows = usage[section]
        got = saved.get(section) if isinstance(saved, dict) else None
        for key, modes in rows.items():
            row = got.get(key) if isinstance(got, dict) else None
            for mode in USAGE_MODES:
                if isinstance(row, dict) and isinstance(row.get(mode), bool):
                    modes[mode] = row[mode]
    if isinstance(saved, dict) and isinstance(saved.get("split"), bool):  # missing (old files) = off
        usage["split"] = saved["split"]
    return usage


def split_on(usage: dict) -> bool:
    """True when Home and Work are separate (Settings > Work/Home, off by default). Off: no project is asked, tagged
    or shown as Home or Work; every launch uses what Home or Work allow together (the stored tags stay untouched)."""
    return usage.get("split") is True


def eff_tag(tag: str | None, usage: dict) -> str | None:
    """The tag that decides what is allowed: the stored one when split is on, else None (= Home and Work together)."""
    return tag if split_on(usage) and tag in USAGE_MODES else None


def agent_allowed_in(mode: str, agent: str, usage: dict) -> bool:
    """True if the agent (internal name) is ticked for mode "home" or "work". Unknown names: False."""
    return usage["agents"].get(agent, {}).get(mode) is True


def platform_allowed_in(mode: str, platform: str, usage: dict) -> bool:
    """The same for a platform id."""
    return usage["platforms"].get(platform, {}).get(mode) is True


# ── Work/Home: project tags, provider matrix, key scrub (pure helpers; the UI and launch code use them) ─────────

PROJECTS_FILE = STATE_DIR / "project-tags.json"  # not projects.json: macOS keeps its outside-folder list there
PROJECT_FIELDS = ("tag", "agent", "provider", "model")
WORK_ONLY_AGENTS = ("Kiro CLI", "GitHub Copilot CLI")  # the migration never ticks them for Home
# Provider ids per agent. "login" = the agent's own sign-in. "custom" only fits the endpoint type in CUSTOM_FIT.
AGENT_PROVIDERS = {
    # Alphabetical by long name (Anthropic, AWS Bedrock, AWS Kiro, Azure Foundry, ...), Custom, then Own login last.
    "Claude Code": ("anthropic", "bedrock", "kiro", "foundry", "custom"),
    "Codex": ("bedrock", "foundry", "openai", "custom"),
    "Antigravity": ("login",), "Kiro CLI": ("login",), "GitHub Copilot CLI": ("login",),
    "Grok CLI": ("xai",),
    "OpenCode": ("anthropic", "fireworks", "google", "openai", "openrouter", "xai", "custom"),
    "Crush": ("anthropic", "fireworks", "google", "openai", "openrouter", "xai", "custom"),
    "Perplexity CLI": ("perplexity",)}
LOGIN_PLATFORM = {"Claude Code": "anthropic", "Codex": "openai", "Antigravity": "google", "Grok CLI": "xai"}  # the others: agent tick only
# Agents with more than one backend have no Own login entry: their platform entry means "saved key first, else the
# agent's own login". An old record with provider "login" is read as the platform (norm_provider).
PLATFORM_LOGIN = {"Claude Code": "anthropic", "Codex": "openai", "Grok CLI": "xai"}


def norm_provider(agent: str, provider: str) -> str:
    return PLATFORM_LOGIN.get(agent, provider) if provider == "login" else provider


CUSTOM_FIT = {"Claude Code": "anthropic", "Codex": "openai"}  # the endpoint type these two need
# Variables of each platform: (exact names, name prefixes).
PLATFORM_ENV = {
    "anthropic": (("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
                   "CLAUDE_CODE_OAUTH_TOKEN"), ()),
    "bedrock": (("CLAUDE_CODE_USE_BEDROCK",), ("AWS_",)),
    # the kiro-gateway settings (see KG_CONFIG_ENV); exact names only, so a Kiro CLI launch keeps its own KIRO_* variables
    "kiro": (("KIRO_GATEWAY_API_KEY", "ACP_TRUST_TOOLS", "MCP_DISCOVERY", "TIKTOKEN_CACHE_DIR", "KIRO_MCP_SERVERS"), ()),
    "foundry": (("CLAUDE_CODE_USE_FOUNDRY",), ("ANTHROPIC_FOUNDRY_", "AZURE_")),
    "openai": (("CODEX_API_KEY",), ("OPENAI_",)),
    "openrouter": (("OPENROUTER_API_KEY",), ()),
    "fireworks": (("FIREWORKS_API_KEY",), ()),
    "google": (("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY"), ()),
    "xai": (("XAI_API_KEY",), ()),
    "perplexity": (("PERPLEXITY_API_KEY",), ()),
    "custom": (("MAUDE_CUSTOM_KEY",), ())}
# Secrets with no Maude platform: always scrubbed, never kept.
# shortcut: ZHIPU_API_KEY is not scrubbed because lib/opencode.sh uses it, add a platform for it if it must follow Home/Work
ALWAYS_SCRUB_ENV = (("CLAUDE_CODE_USE_VERTEX", "CLOUD_ML_REGION", "GOOGLE_APPLICATION_CREDENTIALS"),
                    ("ANTHROPIC_VERTEX_",))


def _project_record(raw) -> dict:
    """The valid fields of one stored record: tag home|work, the rest short one-line strings."""
    rec = {}
    for k in PROJECT_FIELDS:
        v = raw.get(k) if isinstance(raw, dict) else None
        if isinstance(v, str) and len(v) <= 200 and "\n" not in v and (k != "tag" or v in USAGE_MODES):
            rec[k] = v
    if rec.get("provider") == "login" and rec.get("agent") in PLATFORM_LOGIN:  # the one place old records are read as the platform
        rec["provider"] = PLATFORM_LOGIN[rec["agent"]]
    return rec


def _project_key(path) -> str:
    return _pkey(os.path.realpath(str(path)))


def _share_key(base: str, name: str) -> str:
    return _pkey(os.path.join(base, name))


def _share_tags() -> dict | None:
    """{folder name: "home"|"work"} from <share>/.maude/tags.json, or None when the file is missing or not an object
    (then the local records are the truth). Bad entries are dropped."""
    obj = _read_share_json(TAGS_SHARE)
    if not isinstance(obj, dict):
        return None
    return {n: t for n, t in obj.items() if isinstance(n, str) and n not in ("", ".", "..") and t in USAGE_MODES
            and not any(c in n for c in "/\\\0")}


def load_projects() -> dict:
    """{project key: {"tag", "agent", "provider", "model"}}. The tag of a project directly in the share's Projects
    folder comes from the shared <share>/.maude/tags.json when that file is valid (no entry = untagged); everything
    else from ~/.maude/project-tags.json. A missing or corrupt file, or a bad record, gives nothing. Never raises."""
    projects = _load_local_projects()
    shared = _share_tags()
    if shared is None:
        return projects
    base = os.path.realpath(PROJECTS_DIR)
    by_key = {_share_key(base, n): t for n, t in shared.items()}
    pbase = _pkey(base)
    for k in list(projects):
        if _pkey(os.path.dirname(k)) == pbase:
            projects[k].pop("tag", None)
            if not projects[k]:
                del projects[k]
    for k, t in by_key.items():
        projects.setdefault(k, {})["tag"] = t
    return projects


# Set by every store: False when the last write of the shared tags failed (the TUI then tells the user).
SHARE_TAGS_OK = True


def _sync_share_tags(projects: dict) -> None:
    """Write the tags of the projects directly in the share's Projects folder to <share>/.maude/tags.json (by folder
    name), only when they changed. Outside folders are never written. A failure only sets SHARE_TAGS_OK."""
    global SHARE_TAGS_OK
    SHARE_TAGS_OK = True
    if usage_share_file(TAGS_SHARE) is None:
        return
    try:
        base = os.path.realpath(PROJECTS_DIR)
        old = _share_tags()
        names = {}
        for n in [*os.listdir(base), *(old or {})]:  # real folder names (the key may be case-folded)
            names.setdefault(_share_key(base, n), n)
        pbase = _pkey(base)
        new = {names[k]: r["tag"] for k, r in projects.items()
               if r.get("tag") in USAGE_MODES and _pkey(os.path.dirname(k)) == pbase and k in names}
        if new != old and (old is not None or new):  # never publish {} into a missing file: it would hide the other side's tags
            SHARE_TAGS_OK = write_usage_share(new, TAGS_SHARE)
    except OSError:
        SHARE_TAGS_OK = False


def seed_tags_share() -> None:
    """Once per machine (marker "tags_seeded" in the local settings.json), when the share exists: add the local
    home/work tags of share projects to <share>/.maude/tags.json, only for projects the file does not list yet. The
    file is created only when there is something to add. A tag cleared later cannot come back: no second merge."""
    st = load_settings()
    f = usage_share_file(TAGS_SHARE)
    if f is None or st.get("tags_seeded") == 1 or (f.exists() and _share_tags() is None):
        return
    merged = load_projects()
    base = os.path.realpath(PROJECTS_DIR)
    pbase = _pkey(base)
    listed = {_share_key(base, n) for n in (_share_tags() or {})}
    added = False
    for k, r in _load_local_projects().items():
        if r.get("tag") in USAGE_MODES and _pkey(os.path.dirname(k)) == pbase and k not in listed:
            merged.setdefault(k, {})["tag"] = r["tag"]
            added = True
    if added:
        _sync_share_tags(merged)
        if not SHARE_TAGS_OK:
            return
    save_settings({**st, "tags_seeded": 1})


def _load_local_projects() -> dict:
    """The records of ~/.maude/project-tags.json only."""
    try:
        obj = _parse_settings(PROJECTS_FILE.read_bytes())
    except OSError:
        return {}
    projects = obj.get("projects") if obj else None
    if not isinstance(projects, dict):
        return {}
    return {k: _project_record(v) for k, v in projects.items() if isinstance(k, str)}


def _store_projects(projects: dict) -> bool:
    """Atomic 0600 write; a corrupt existing file is first kept as project-tags.json.bak. True on success."""
    try:
        maude_dir()
        try:
            if _parse_settings(PROJECTS_FILE.read_bytes()) is None:
                replace_retry(PROJECTS_FILE, PROJECTS_FILE.with_name(PROJECTS_FILE.name + ".bak"))
        except OSError:
            pass
        _write_private(PROJECTS_FILE, (json.dumps({"version": 1, "projects": projects}, indent=2, sort_keys=True)
                                       + "\n").encode("utf-8"))
    except OSError:
        return False
    _sync_share_tags(projects)
    return True


def save_project(path, **fields) -> bool:
    """Merge tag/agent/provider/model into the record of the folder `path`. Unknown or invalid fields are ignored."""
    projects = load_projects()
    key = _project_key(path)
    projects[key] = {**projects.get(key, {}), **_project_record(fields)}
    return _store_projects(projects)


def forget_project(path) -> bool:
    """Drop the record of the folder `path` (no record: nothing to do) and its date."""
    move_date(path)
    projects = load_projects()
    if projects.pop(_project_key(path), None) is None:
        return True
    return _store_projects(projects)


def project_tag(path) -> str | None:
    """"home", "work" or None (untagged)."""
    return load_projects().get(_project_key(path), {}).get("tag")


def clear_project_tag(path) -> bool:
    """Make the folder untagged: drop only the tag. Agent, provider and model stay (an untagged project still shows
    them); a record that holds nothing else is removed."""
    projects = load_projects()
    key = _project_key(path)
    rec = projects.get(key)
    if rec is None or "tag" not in rec:
        return True
    rec.pop("tag")
    if rec:
        projects[key] = rec
    else:
        del projects[key]
    return _store_projects(projects)


# ── Rename a project ───────────────────────────────────────────────────────
# Per-folder state is keyed by the folder PATH: Claude Code's history dir, Maude's project-tags.json record and the
# Perplexity CLI chat file. A rename moves these three. Other agents (Codex, Grok, Kiro, ...) keep their history
# inside their own files; those are never rewritten.

def claude_projects_dir(env: dict | None = None) -> Path:
    e = env if env is not None else os.environ
    return Path(e.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "projects"


def claude_history_names(path, env: dict | None = None) -> list:
    """Dir names Claude Code uses under <config>/projects for the folder `path`: every character that is not A-Z, a-z
    or 0-9 becomes "-", for the plain and for the resolved path. [] when the name is not predictable (over 200
    characters, a character above U+FFFF, CLAUDE_CODE_PROJECT_DIR_NAME set). Same encoding as _has_claude_sessions.
    shortcut: no NFC/NFD variants (macOS decomposed names); project names are ASCII slugs, so not needed."""
    e = env if env is not None else os.environ
    if e.get("CLAUDE_CODE_PROJECT_DIR_NAME"):
        return []
    names = []
    for f in (os.path.abspath(path), os.path.realpath(path)):
        if any(ord(c) > 0xFFFF for c in f):
            return []
        n = re.sub(r"[^A-Za-z0-9]", "-", f)
        if len(n) > 200:
            return []
        if n not in names:
            names.append(n)
    return names


def move_claude_history(old_names: list, new_names: list, env: dict | None = None, extra: tuple = ()) -> str:
    """Move Claude Code's session dir old -> new, name by name (plus the (src, dst) Path pairs in `extra`). Never
    overwrites. Returns "moved", "clash" (a target exists: both are kept), "partial" (one moved, another clashed),
    "none" (nothing to move) or "unknown" (names not predictable or a move failed). A target that is the same
    directory as the source (case-only rename on a case-insensitive file system) is not a clash."""
    base = claude_projects_dir(env)
    pairs = [(base / o, base / n) for o, n in zip(old_names, new_names)] + list(extra)
    if (not old_names or len(old_names) != len(new_names)) and not extra:
        return "unknown"
    moved = clash = failed = False
    for src, dst in pairs:
        if src == dst or not os.path.lexists(src):
            continue
        if os.path.lexists(dst):
            try:
                if os.path.samefile(src, dst):
                    continue
            except OSError:
                pass
            clash = True
            continue
        try:
            os.rename(src, dst)
            moved = True
        except OSError:
            failed = True
    return "unknown" if failed else "partial" if clash and moved else "clash" if clash else "moved" if moved else "none"


def move_project_record(old_key: str, new_key: str) -> bool:
    """Move the project-tags.json record (tag, agent, provider, model) to the new path key. True on success."""
    projects = load_projects()
    rec = projects.pop(old_key, None)
    if rec is None:
        return True
    projects[new_key] = rec
    return _store_projects(projects)


def pplx_history_file(path, base: Path | None = None) -> Path:
    """The Perplexity CLI chat file of a folder (same name as light/perplexity-tui.py history_file)."""
    return (base or STATE_DIR / "perplexity") / (hashlib.sha256(os.path.realpath(path).encode()).hexdigest()[:16] + ".json")


def move_pplx_history(old_path, new_path, base: Path | None = None) -> bool:
    """Move the chat file of the old folder to the name of the new one. Never overwrites. False only on a failure."""
    src, dst = pplx_history_file(old_path, base), pplx_history_file(new_path, base)
    if src == dst or not os.path.lexists(src):
        return True
    if os.path.lexists(dst):
        return False
    try:
        os.rename(src, dst)
        return True
    except OSError:
        return False


# The share is NTFS: these device names (with any extension) cannot be folders there, on any platform.
WIN_RESERVED_RE = re.compile(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?")


def valid_project_name(raw: str, parent, current: str = "") -> tuple:
    """(name, "") or ("", reason). Same rules as New project: spaces become hyphens, other odd characters are
    dropped (slugify); in addition no path separator, no leading dot, not the current name, no clash with another
    entry of `parent` (compared case-insensitively; a change of case only is allowed)."""
    raw = raw.strip()
    if "/" in raw or "\\" in raw:
        return "", "A name cannot contain / or \\."
    name = slugify(raw)
    if not name:
        return "", "Enter a name (letters, digits, dot, dash, underscore)."
    if name.startswith("."):
        return "", "A name cannot start with a dot."
    if name.endswith((".", " ")):
        return "", "A name cannot end with a dot or a space."
    if WIN_RESERVED_RE.fullmatch(name):
        return "", "'%s' is a reserved name on Windows." % name
    if name == current:
        return "", "That is the current name."
    try:
        for e in os.listdir(parent):
            if e.lower() == name.lower() and not (current and e == current and name != current):
                return "", "'%s' exists already." % e
    except OSError as err:
        return "", "Cannot read the folder: %s" % err
    return name, ""


WSL_MOVE_TIMEOUT = 20
# Fixed program, no shell: the names come as separate arguments (only A-Z, a-z, 0-9 and "-", checked before). Exit 0 = moved or nothing
# there, 2 = a folder for the new name exists (both kept).
WSL_MOVE_CODE = ("import glob,os,sys;b=os.path.expanduser('~/.claude/projects');o,n=sys.argv[1:3];"
                 "s=[(x,x[:len(x)-len(o)]+n) for x in glob.glob(os.path.join(b,'-home-*-Maude-Projects-'+o))];"
                 "c=[x for x in s if os.path.lexists(x[1])];[os.rename(*x) for x in s if x not in c];sys.exit(2 if c else 0)")


def wsl_move_history(old_enc: str, new_enc: str, run=subprocess.run) -> str:
    """Windows: move the Claude Code history folder of a renamed project inside the sandbox (~/.claude/projects, link or local).
    "moved", "clash" or "failed" (wsl.exe missing, no answer in WSL_MOVE_TIMEOUT s, error)."""
    if not (re.fullmatch(r"[A-Za-z0-9-]+", old_enc) and re.fullmatch(r"[A-Za-z0-9-]+", new_enc)):
        return "failed"
    try:
        r = run(["wsl.exe", "-d", "Maude", "-e", "python3", "-I", "-c", WSL_MOVE_CODE, old_enc, new_enc], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=WSL_MOVE_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return "failed"
    return "moved" if r.returncode == 0 else "clash" if r.returncode == 2 else "failed"


def rename_project(path, raw_name: str, projects_dir=None) -> tuple:
    """Rename a share project folder and move its path-keyed state. Returns (new Path, message) or (None, reason).
    Refused: a folder outside the Projects folder, a git worktree (its .git is a file). A running agent is not
    detected: Maude suspends its own TUI while an agent runs, so only a second Maude window could race."""
    path = Path(path)
    base = Path(projects_dir) if projects_dir is not None else PROJECTS_DIR
    if os.path.realpath(path.parent) != os.path.realpath(base):
        return None, "Only projects in the Maude Projects folder can be renamed."
    if (path / ".git").is_file():
        return None, "This folder is a git worktree (.git is a file). Rename it with git."
    name, err = valid_project_name(raw_name, path.parent, path.name)
    if err:
        return None, err
    new = path.parent / name
    old_names, old_key = claude_history_names(path), _project_key(path)
    _leave_cwd(path)
    try:
        os.rename(path, new)
    except PermissionError as e:
        return None, ("Could not rename: %s. A program still has the folder open (Explorer, an editor, a terminal "
                      "in that folder, a running agent). Close it and try again." % e)
    except OSError as e:
        return None, "Could not rename: %s" % e
    move_date(path, new)
    notes = []
    if IS_WIN and HAS_SANDBOX:  # sandbox-side history of the same folder: inside the sandbox, whether ~/.claude is a link or local
        w = wsl_move_history(re.sub(r"[^A-Za-z0-9]", "-", path.name), re.sub(r"[^A-Za-z0-9]", "-", name))
        if w == "clash":
            notes.append("Claude Code history in the sandbox was not moved: a history folder for the new name exists already (both kept).")
        elif w == "failed":
            notes.append("Claude Code history in the sandbox was not moved (the sandbox did not answer in %d seconds or refused). The project is renamed; "
                         "rename its folder in ~/.claude/projects in the sandbox by hand." % WSL_MOVE_TIMEOUT)
    st = move_claude_history(old_names, claude_history_names(new))
    if st == "clash":
        notes.append("Claude Code history was not moved: a history folder for the new name exists already (both kept).")
    elif st == "partial":
        notes.append("Part of the Claude Code history was not moved (a folder for the new name exists; both kept).")
    elif st == "unknown":
        notes.append("Claude Code history could not be moved.")
    if not move_project_record(old_key, _project_key(new)):
        notes.append("The Home/Work choice could not be moved: set it again.")
    if not move_pplx_history(path, new):
        notes.append("The Perplexity chat history was not moved.")
    notes.append("Other agents start a new session in the renamed folder." if notes else
                 "Claude Code keeps its history. Other agents start a new session in the renamed folder.")
    notes.append("Claude Code may ask to trust the renamed folder again, and its up-arrow prompt history starts fresh.")
    return new, "Renamed to '%s'. %s" % (name, " ".join(notes))


def provider_block(agent: str, provider: str, tag: str | None, usage: dict, custom: dict | None) -> str:
    """"" if the agent may use the provider in the tag, else a short reason. tag None (untagged): allowed when it is
    allowed in Home or in Work. `custom` = load_custom()."""
    provider = norm_provider(agent, provider)
    tag = eff_tag(tag, usage)
    if provider not in AGENT_PROVIDERS.get(agent, ()):
        return "%s cannot use %s." % (agent, provider)
    need = CUSTOM_FIT.get(agent)
    if provider == "custom" and need and (custom or {}).get("type") != need:
        return "%s needs an %s type Custom endpoint." % (agent, "Anthropic" if need == "anthropic" else "OpenAI")
    platform = LOGIN_PLATFORM.get(agent) if provider == "login" else provider
    if not split_on(usage):  # one column: agent and platform each only need a tick in Home or Work
        if not any(agent_allowed_in(m, agent, usage) for m in USAGE_MODES):
            return "%s is not allowed." % agent
        if platform and not any(platform_allowed_in(m, platform, usage) for m in USAGE_MODES):
            return "%s is not allowed." % platform
        return ""
    reasons = []
    for mode in ((tag,) if tag in USAGE_MODES else USAGE_MODES):
        name = mode.capitalize()
        if not agent_allowed_in(mode, agent, usage):
            reasons.append("%s is not allowed for %s." % (agent, name))
        elif platform and not platform_allowed_in(mode, platform, usage):
            reasons.append("%s is not allowed for %s." % (platform, name))
        else:
            return ""
    return reasons[0]


def allowed_providers(agent: str, tag: str | None, usage: dict, custom: dict | None) -> tuple:
    return tuple(p for p in AGENT_PROVIDERS.get(agent, ()) if not provider_block(agent, p, tag, usage, custom))


def tick_warning(agent: str, mode: str, usage: dict, custom: dict | None) -> str:
    """One line when the agent is ticked for mode but none of its providers is allowed there, else "". Names the
    platforms (Settings labels) the agent can use; Own login follows LOGIN_PLATFORM, so it adds no name of its own."""
    if not agent_allowed_in(mode, agent, usage) or allowed_providers(agent, mode, usage, custom):
        return ""
    labels, names = dict(USAGE_PLATFORMS), []
    for p in AGENT_PROVIDERS.get(agent, ()):
        plat = LOGIN_PLATFORM.get(agent) if p == "login" else p
        fit = CUSTOM_FIT.get(agent)
        if plat and labels.get(plat, plat) not in names and not (p == "custom" and fit and (custom or {}).get("type") != fit):
            names.append(labels.get(plat, plat))
    if not names:
        return ""
    return "%s is ticked for %s, but none of its platforms are: tick %s for %s." % (
        dict(USAGE_AGENTS).get(agent, agent), mode.capitalize(),
        " or ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names), mode.capitalize())


def tick_warnings(usage: dict, custom: dict | None) -> list:
    if not split_on(usage):  # one column: no "for Home" or "for Work" in the text, one line per agent
        return list(dict.fromkeys(w.replace(" for Home", "").replace(" for Work", "") for a in AGENTS
                                  for m in USAGE_MODES for w in [tick_warning(a, m, usage, custom)] if w))
    return [w for a in AGENTS for m in USAGE_MODES for w in [tick_warning(a, m, usage, custom)] if w]


def allowed_agents(tag: str | None, usage: dict, custom: dict | None = None) -> tuple:
    """Agents (in AGENTS order) with at least one allowed provider."""
    return tuple(a for a in AGENTS if allowed_providers(a, tag, usage, custom))


def valid_choice(tag: str | None, agent: str, provider: str, usage: dict, custom: dict | None, prefer: str = "") -> tuple:
    """(agent, provider) unchanged when allowed, else the agent with its first allowed provider, else the first
    allowed agent with its first provider. Nothing allowed: unchanged. `prefer` (the detected Claude backend) is taken
    instead of the first provider when the snapped agent allows it, else Own login when it is allowed (no key needed), so a Foundry or Bedrock user never lands on AWS Kiro."""
    provider = norm_provider(agent, provider)
    prefer = "anthropic" if prefer == "login" else prefer
    if not provider_block(agent, provider, tag, usage, custom):
        return agent, provider
    for a in (agent,) + tuple(x for x in AGENTS if x != agent):
        provs = allowed_providers(a, tag, usage, custom)
        if provs:
            return a, (prefer if prefer in provs else PLATFORM_LOGIN.get(a) if PLATFORM_LOGIN.get(a) in provs else "login" if "login" in provs else provs[0])
    return agent, provider


def scrub_env(env: dict, keep_platforms, aws_files: bool = True) -> dict:
    """A new env without any variable of a platform not in keep_platforms (names case-insensitive on Windows).
    When bedrock is not kept and aws_files is true, the AWS shared files point at the null device so an SDK finds no
    profile (Kiro passes False: its own login may need ~/.aws/config)."""
    out = {}
    drop = [PLATFORM_ENV[p] for p in PLATFORM_ENV if p not in keep_platforms] + [ALWAYS_SCRUB_ENV]
    for k, v in env.items():
        n = k.upper() if IS_WIN else k
        if not any(n in names or n.startswith(prefixes) for names, prefixes in drop):
            out[k] = v
    if aws_files and "bedrock" not in keep_platforms:
        out["AWS_SHARED_CREDENTIALS_FILE"] = out["AWS_CONFIG_FILE"] = os.devnull
    return out


def detect_claude_backend(rc: dict, logged_in: bool, environ=None,
                          anthropic_key: bool = False, aws_config: str = "") -> str | None:
    """"foundry", "bedrock", "login", "anthropic" or None, in the order the backend is chosen (claude_env_from):
    an active Anthropic key (wins natively), custom base URL, claude.ai login, Foundry, Bedrock, then a plain key.
    `rc` = read_clauderc(), `logged_in` = have_claude_login(), `anthropic_key` = a saved Anthropic key is in use,
    `aws_config` = text of ~/.aws/config (the sandbox wrapper picks Bedrock from a bedrock profile alone)."""
    m = {**(environ or {}), **rc}
    if anthropic_key:
        return "anthropic"
    if m.get("ANTHROPIC_BASE_URL"):
        return "anthropic"
    if logged_in:
        return "login"
    if m.get("CLAUDE_CODE_USE_FOUNDRY") == "1" and m.get("ANTHROPIC_FOUNDRY_BASE_URL"):
        return "foundry"
    if m.get("CLAUDE_CODE_USE_BEDROCK") == "1" or (not NATIVE and _BEDROCK_PROFILE_RE.search(aws_config)):
        return "bedrock"
    return "anthropic" if m.get("ANTHROPIC_API_KEY") or m.get("ANTHROPIC_AUTH_TOKEN") else None


def migrate_tags(projects: dict, backend: str | None) -> dict:
    """A new dict where every record without a tag gets "work" (backend foundry or bedrock) or "home" (login or
    anthropic). Unknown backend: unchanged. The caller adds an empty record for each existing project folder."""
    tag = {"foundry": "work", "bedrock": "work", "login": "home", "anthropic": "home"}.get(backend)
    return {k: ({**r, "tag": tag} if tag and r.get("tag") not in USAGE_MODES else dict(r)) for k, r in projects.items()}


# ── Work/Home: what a launch gets (pure; launch_spec is the one place that builds an agent's argv and env) ──────

PROVIDER_LABELS = {"anthropic": "Anthropic", "bedrock": "Bedrock", "kiro": "AWS Kiro", "foundry": "Foundry",
                   "fireworks": "Fireworks", "google": "Google", "openai": "OpenAI", "openrouter": "OpenRouter", "perplexity": "Perplexity",
                   "xai": "xAI", "custom": "Custom", "login": "Own login"}
PROVIDER_IDS = tuple(PROVIDER_LABELS)  # the fixed pool of the Provider column
KEY_VAR = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
           "fireworks": "FIREWORKS_API_KEY", "google": "GEMINI_API_KEY", "xai": "XAI_API_KEY", "perplexity": "PERPLEXITY_API_KEY"}


def launch_keep(provider: str, tag: str | None, usage: dict, agent: str = "") -> set:
    """The platforms whose variables a launch may keep: the provider's own (an own login keeps none: it is the
    agent's own sign-in) and perplexity when the tag allows it. Perplexity reaches the other agents only in the
    sandbox (`pplx` is a tool there); natively only the Perplexity CLI agent gets it."""
    keep = {provider} - {"login"}
    tag = eff_tag(tag, usage)  # split off: Perplexity is kept when Home or Work allows it
    if (platform_allowed_in(tag, "perplexity", usage) if tag in USAGE_MODES else
            not split_on(usage) and any(platform_allowed_in(m, "perplexity", usage) for m in USAGE_MODES)) and (agent == PPLX_AGENT or not is_native()):
        keep.add("perplexity")
    return keep


def launch_keys() -> dict:
    """The saved key of each platform (impure: reads ~/.maude/keys/*, anthropic-key and the custom key)."""
    keys = {p: read_secret(platform_key_file(p)) for p in KEY_ONLY_PLATFORMS}
    keys["anthropic"] = read_secret(anthropic_key_file())
    keys["custom"] = read_secret(custom_key_file(load_custom().get("type", "")))
    return keys


def claude_key(ctx: dict) -> str:
    """The Anthropic key Claude Code may use: the saved key only when "Use this API key" is ticked (ctx["claude_key"];
    a pure ctx without it takes the saved key). OpenCode and Crush read ctx["keys"] and need no tick."""
    return ctx["claude_key"] if "claude_key" in ctx else ctx["keys"].get("anthropic", "")


def anthropic_key_ok(key: str, rc: dict) -> bool:
    """A usable Anthropic key: the ticked saved key, or a key, token or base URL (custom endpoint, may need no key) in
    clauderc. A key only in the user's shell does not count."""
    return bool(key or rc.get("ANTHROPIC_API_KEY") or rc.get("ANTHROPIC_AUTH_TOKEN")
                or rc.get("ANTHROPIC_BASE_URL"))


def effective_provider(agent: str, provider: str, ctx: dict) -> str:
    """The provider a launch really uses: "login" (the agent's own sign-in) when the platform entry of Claude Code,
    Codex or Grok has no key to use. Claude Code: no usable key (a login Maude cannot see, such as a Keychain or sealed
    store, must never block). Codex openai and Grok xai: no saved key, the agent asks for the sign-in itself."""
    provider = norm_provider(agent, provider)
    if agent == DEFAULT_TOOL and provider == "anthropic":
        if not anthropic_key_ok(claude_key(ctx), (ctx.get("claude") or {}).get("rc", {})):
            return "login"  # every platform: Claude Code asks for /login itself when it is really signed out
    elif (agent, provider) in (("Codex", "openai"), ("Grok CLI", "xai")) and not ctx["keys"].get(provider):
        return "login"
    return provider


def provider_missing(agent: str, provider: str, ctx: dict, model: str = MODEL_AUTO) -> str:
    """"" when the provider has what it needs, else the Settings page to open (a platform id or "custom")."""
    keys, custom = ctx["keys"], ctx["custom"]
    provider = effective_provider(agent, provider, ctx)
    if agent in PROVIDER_LAUNCH_AGENTS and provider != "login":
        # OpenCode, Crush, Codex, Grok: a saved key, and a config the builder accepts (it is built here to check it)
        pid = "custom" if provider == "custom" else provider
        # a keyless custom endpoint works only with Crush; Codex Bedrock/Foundry take the Claude setup, _provider_launch checks it
        need_key = (provider != "custom" or agent != "Crush") and provider not in CODEX_CLOUD
        if need_key and not keys.get(pid):
            return pid
        try:
            _provider_launch(agent, provider, model, ctx, Path(os.devnull))
        except ValueError:
            return pid
        return ""
    cl = ctx.get("claude") or {}
    rc = cl.get("rc", {})
    if provider == "login":
        return ""
    if provider == "custom":
        return "" if custom.get("url") else "custom"
    if agent == DEFAULT_TOOL:
        merged = {**cl.get("environ", {}), **rc}  # the same merge detect_claude_backend uses: Windows env vars count
        if provider == "foundry":
            ok = (merged.get("CLAUDE_CODE_USE_FOUNDRY") == "1" and merged.get("ANTHROPIC_FOUNDRY_BASE_URL")
                  and merged.get("ANTHROPIC_FOUNDRY_API_KEY"))
            return "" if ok else "foundry"
        if provider == "bedrock":
            if cl.get("platform", "linux-sandbox") == "linux-sandbox":
                ok = rc.get("CLAUDE_CODE_USE_BEDROCK") == "1" or _BEDROCK_PROFILE_RE.search(cl.get("aws", ""))
            else:  # natively an ambient [profile bedrock] alone selects nothing (claude_backend): the flag is needed
                ok = merged.get("CLAUDE_CODE_USE_BEDROCK") == "1"
            return "" if ok else "bedrock"
        if provider == "anthropic":
            ok = anthropic_key_ok(claude_key(ctx), rc)  # no key and no login: the Anthropic page
            return "" if ok else "anthropic"
    if provider in KEY_VAR:
        return "" if keys.get(provider) else provider
    return ""


def launch_block(agent: str, provider: str, tag: str | None, ctx: dict, model: str = MODEL_AUTO) -> tuple:
    """(message, Settings page) when the launch must not start: blocked by the Work/Home ticks, or a key is
    missing. ("", "") = go."""
    why = provider_block(agent, provider, tag, ctx["usage"], ctx["custom"])
    if why:
        return why + " Change it in Settings > Work/Home.", "workhome"
    if provider == "kiro" and ctx.get("kiro_allow_all"):  # Kiro's own tools would run with no questions under `kiro-cli acp`
        return "AWS Kiro for Claude Code needs 'Kiro: allow all actions' off in Settings.", "workhome"
    if provider == "kiro" and ctx.get("platform", "linux-sandbox") != "linux-sandbox":  # kiro_prepare would refuse after the TUI suspends
        return "AWS Kiro works only in the Maude sandbox.", "workhome"
    page = provider_missing(agent, provider, ctx, model)
    if page:
        return "%s has no saved key or login for %s yet." % (agent, PROVIDER_LABELS.get(provider, provider)), page
    return "", ""


def default_choice(tag: str | None, usage: dict, custom: dict | None, platform: str = "") -> tuple:
    """(agent, provider) for a project that has no stored agent. No detected backend, no saved key test.
    1. The Home/Work ticks are the built-in defaults (effective values) and the tag allows Claude Code with Azure
       Foundry (Work, untagged): Claude Code + Foundry.
    2. Otherwise the first agent of the Agent column (AGENTS order) that the ticks of the tag allow with at least one
       provider, with its first allowed provider of the Provider column (PROVIDER_IDS order).
    AWS Kiro is skipped outside the sandbox (it cannot run there). Nothing allowed at all: Claude Code with Anthropic,
    as valid_choice leaves it. Never the global last agent. (Anthropic without a key starts with the claude.ai login.)"""
    if all(usage.get(k) == v for k, v in usage_defaults().items() if k != "split") and "foundry" in allowed_providers(DEFAULT_TOOL, tag, usage, custom):
        return DEFAULT_TOOL, "foundry"
    sandbox = (platform or current_platform()) == "linux-sandbox"
    for a in AGENTS:
        allowed = allowed_providers(a, tag, usage, custom)
        for p in PROVIDER_IDS:
            if p in allowed and (sandbox or p != "kiro"):
                return a, p
    return valid_choice(tag, DEFAULT_TOOL, "anthropic", usage, custom)


def claude_provider_state(provider: str, base: dict, keep: set, keys: dict, custom: dict, kiro: dict | None = None) -> dict:
    """Pure. A claude_state() `base` narrowed to one provider: the environment and the clauderc lose every variable
    of a platform that is not kept, the backend is forced (login: the claude.ai login; foundry, bedrock, anthropic:
    that one; custom: the Anthropic type endpoint, its URL and token are added after the scrub in claude_env_extra)."""
    st = dict(base)
    st["environ"] = scrub_env(base["environ"], keep)
    st["rc"] = scrub_env(base["rc"], keep, aws_files=False)
    if provider == "login" and base["rc"] and not st["rc"]:
        # A saved Foundry/Bedrock clauderc must still count as "something saved" natively, or claude_backend would take
        # its nothing-saved branch and drop the pinned model ids the user had before (no change for existing users).
        # The marker holds only 0 flags, never a key.
        st["rc"] = {k: "0" for k in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY") if k in base["rc"]} \
            or {"CLAUDE_CODE_USE_BEDROCK": "0"}
    st["logged_in"] = provider == "login"
    st["key"] = keys.get("anthropic", "") if provider == "anthropic" else ""
    st["custom"] = ({"url": custom.get("url", ""), "key": keys.get("custom", ""), "model": custom.get("model", "")}
                    if provider == "custom" else None)
    if provider == "kiro":  # the local gateway Maude started (url + token); launch_spec refuses it when it is missing
        st["kiro"] = {"url": kiro["url"], "token": kiro["token"]}
    if provider == "login" and base["environ"].get("CLAUDE_CODE_OAUTH_TOKEN"):  # a token login is the own login
        st["environ"]["CLAUDE_CODE_OAUTH_TOKEN"] = base["environ"]["CLAUDE_CODE_OAUTH_TOKEN"]
    return st


def launch_spec(agent: str, provider: str, model: str, tag: str | None, fresh: bool, ctx: dict,
                resume: str = "") -> tuple:
    """Pure. (argv, env) for one launch of `agent` with `provider` in a project tagged `tag`. ctx = {"environ",
    "usage", "custom", "keys", "bypass", "platform", "claude": claude_state()}. The env starts from the scrub of
    ctx["environ"] (only the provider's platform and, if the tag allows it, perplexity are kept), then the
    provider's own variables are added after the scrub. Claude Code: claude_launch (resume = "continue", "resume" or
    ""); the other agents: tool_command plus the provider's key variable. Never an effort flag."""
    provider = effective_provider(agent, provider, ctx)  # the stored choice stays; a keyless platform entry starts the own login
    keys = dict(ctx["keys"], anthropic=claude_key(ctx)) if agent == DEFAULT_TOOL else ctx["keys"]
    keep = launch_keep(provider, tag, ctx["usage"], agent)
    if agent == DEFAULT_TOOL:
        if provider == "kiro" and not ctx.get("kiro"):
            raise ValueError("the AWS Kiro gateway is not running")
        st = claude_provider_state(provider, ctx["claude"], keep, keys, ctx["custom"], ctx.get("kiro"))
        argv, env = claude_launch(st, model, resume)
    else:
        if agent == "Codex" and provider in CODEX_CLOUD and model == MODEL_AUTO:  # Codex's own default model is not on these platforms
            model = auto_model("Codex", provider) or MODEL_AUTO
            if provider == "foundry":  # the newest gpt-*-astra that a clear check found (it ran before the launch)
                cs = ctx.get("claude") or {}
                model = foundry_ids(cs.get("fcache"), {**ctx["environ"], **(cs.get("rc") or {})}).get("CODEX", model)
        argv = tool_command(agent, MODEL_AUTO if agent in ("OpenCode", "Crush") else model, fresh,
                           ctx.get("kiro_allow_all") is True)
        env = scrub_env(ctx["environ"], keep, aws_files=(agent != "Kiro CLI"))
        if provider == "google":  # three variable names read the same key: only the saved one is added below
            for var in PLATFORM_ENV["google"][0]:
                env.pop(var, None)
        if agent in PROVIDER_LAUNCH_AGENTS and provider != "login":
            extra_argv, extra_env, _ = _provider_launch(agent, provider, model, ctx, crush_dir(provider))
            argv = [argv[0], *extra_argv, *argv[1:]]
            kv = keys.get("custom" if provider == "custom" else provider, "")
            for var, val in extra_env.items():  # None = the saved key of this provider, added after the scrub
                if val is not None:
                    env[var] = val
                elif kv:
                    env[var] = kv
        elif provider in KEY_VAR and keys.get(provider):
            env[KEY_VAR[provider]] = keys[provider]
        elif provider == "custom" and keys.get("custom"):
            env["MAUDE_CUSTOM_KEY"] = keys["custom"]
    if "perplexity" in keep and keys.get("perplexity"):
        env["PERPLEXITY_API_KEY"] = keys["perplexity"]
    return argv, env


# ── AWS Kiro provider (Claude Code through the third-party kiro-gateway, sandbox only) ──────────────────────────
# The gateway (pinned in lib/kiro-gateway.sh, AGPL-3.0, run as a separate process) is a local /v1/messages server that
# talks to `kiro-cli acp`. Claude Code's own tools do NOT run through it: Kiro answers, ACP_TRUST_TOOLS=false keeps
# Kiro's own agent from acting on the host. Env names checked in the pinned source (kiro/config.py, main.py).
KG_DIR = Path.home() / ".local" / "share" / "maude" / "kiro-gateway"
KG_STATE = STATE_DIR / "kiro-gateway.json"   # {"pid", "port", "token"}, mode 0600
KG_LOG = STATE_DIR / "kiro-gateway.log"      # mode 0600, truncated at each start
KG_WORKDIR = STATE_DIR / "kiro-gateway-ws"   # an empty folder: the gateway's own working directory
KG_AUTO_MODEL = "claude-auto"                # the gateway lists it (the Anthropic-shaped name of Kiro's "auto")
KG_START_TIMEOUT = 60
# Every setting the gateway reads from the environment (from the pinned source): all removed, then ours are set.
KG_CONFIG_ENV = ("ACP_ENABLED", "ACP_STDIO_MAX_BYTES", "ACP_SURFACE_THINKING", "ACP_SURFACE_TOOL_CALLS", "ACP_TIMEOUT",
                 "ACP_TOOL_ALLOW", "ACP_TOOL_DENY", "ACP_TRUST_TOOLS", "ACP_WORKSPACE_DIR", "ANTHROPIC_SHIM_ENABLED",
                 "COMPLIANCE_MODE", "DEBUG", "DEFAULT_MAX_INPUT_TOKENS", "DEFAULT_MAX_TOKENS", "DEFAULT_MODEL",
                 "ENFORCE_MAX_TOKENS", "HIDDEN_MODELS", "HOST", "KIRO_ACP_AGENT", "KIRO_ACP_EFFORT", "KIRO_ACP_ENGINE",
                 "KIRO_ACP_EXTRA_ARGS", "KIRO_ACP_MODE", "KIRO_ACP_MODEL", "KIRO_CLI_COMMAND", "KIRO_CLI_PATH",
                 "KIRO_GATEWAY_API_KEY", "KIRO_MCP_CONFIG", "KIRO_MCP_SERVERS", "LOG_LEVEL", "MCP_DISCOVERY",
                 "MCP_INIT_TIMEOUT", "MODEL_ALIASES", "MODEL_VALIDATION", "OPENAI_SHIM_ENABLED", "PORT",
                 "SANITIZE_SYSTEM_PROMPTS", "SERVER_HOST", "SERVER_PORT", "SSE_KEEPALIVE_INTERVAL", "TIKTOKEN_CACHE_DIR")
KIRO_TERMS_URL = "https://kiro.dev/faq/"


def kiro_model_id(model: str) -> str:
    """Pure. The model id Claude Code gets with provider AWS Kiro: only a full claude-* id (models.json) is passed
    through, everything else (auto, opus, ...) is the gateway's auto model."""
    # shortcut: Kiro's real model list is only known after a login, so aliases map to auto; map them when the list is checked
    return model if model.startswith("claude-") and valid_model_id(model) else KG_AUTO_MODEL


def kiro_gateway_installed() -> bool:
    """True when lib/kiro-gateway.sh finished (marker file) and the venv python exists."""
    return (KG_DIR / ".maude-ok").is_file() and (KG_DIR / ".venv" / "bin" / "python").exists()


def kiro_gateway_env(environ: dict, token: str, kiro_exe: str) -> dict:
    """Pure. The environment of the gateway process: the scrub of `environ` (no other platform's key; the AWS shared files
    stay, kiro-cli's login may need ~/.aws/config), every gateway setting removed, then ours: the token, no tool
    auto-approval, no MCP discovery (it would make kiro-cli start servers from ~/.claude/settings.json and the project's
    .mcp.json), the pre-seeded tiktoken cache (no download), and kiro-cli by full path."""
    env = {k: v for k, v in scrub_env(environ, set(), aws_files=False).items() if k not in KG_CONFIG_ENV}
    env.update({"KIRO_GATEWAY_API_KEY": token, "ACP_TRUST_TOOLS": "false", "MCP_DISCOVERY": "off",
                "TIKTOKEN_CACHE_DIR": str(KG_DIR / "tiktoken-cache"), "KIRO_CLI_PATH": kiro_exe,
                "ACP_WORKSPACE_DIR": str(KG_WORKDIR), "PYTHONDONTWRITEBYTECODE": "1"})
    return env


def kiro_gateway_argv(port: int) -> list:
    return [str(KG_DIR / ".venv" / "bin" / "python"), "main.py", "--host", "127.0.0.1", "--port", str(port)]


def kiro_probe(port: int, token: str, timeout: float = 3.0) -> bool:
    """True when a gateway answers on 127.0.0.1:port AND accepts the token. /health and /v1/models need no token, so the
    token is checked with count_tokens (local, no Kiro call)."""
    base = "http://127.0.0.1:%d" % port
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(base + "/health", timeout=timeout) as r:
            if r.status != 200:
                return False
        body = json.dumps({"model": KG_AUTO_MODEL, "messages": [{"role": "user", "content": "hi"}]}).encode()
        req = urllib.request.Request(base + "/v1/messages/count_tokens", data=body, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json", "anthropic-version": "2023-06-01"})
        with opener.open(req, timeout=timeout) as r:
            return r.status == 200
    except (OSError, ValueError):  # URLError, HTTPError (401), timeouts, bad JSON are all subclasses
        return False


def _kg_read_state() -> dict:
    try:
        d = json.loads(KG_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    ok = (isinstance(d, dict) and isinstance(d.get("pid"), int) and isinstance(d.get("port"), int)
          and isinstance(d.get("token"), str) and d["token"])
    return d if ok else {}


def _pid_cmdline(pid: int) -> list:
    """argv of a running process from /proc ([] when it is gone or unreadable). Linux only, which is all the gateway supports."""
    try:
        return Path("/proc/%d/cmdline" % pid).read_bytes().rstrip(b"\0").decode("utf-8", "replace").split("\0")
    except OSError:
        return []


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def kiro_gateway_ensure(environ: dict, kiro_exe: str, say=print, probe=kiro_probe, sleep=time.sleep,
                        timeout: float = KG_START_TIMEOUT) -> dict | None:
    """Start the gateway if it is not running, return {"url", "token"} or None (the reason was said). A running one is
    reused when the pid in ~/.maude/kiro-gateway.json is alive and /health and the token answer. It is left running
    between launches on purpose: its start takes seconds (kiro-cli handshake) and Claude Code sessions can overlap; it
    only listens on 127.0.0.1 and wants the token, which only the 0600 state file and Claude's environment hold.
    shortcut: a gateway whose pid is alive but does not answer is not killed (the pid may be recycled); stop it by hand."""
    st = _kg_read_state()
    # the pid must still be OUR gateway (a recycled pid must never get the token): its command line is exactly ours
    if st and _pid_cmdline(st["pid"]) == kiro_gateway_argv(st["port"]) and probe(st["port"], st["token"]):
        return {"url": "http://127.0.0.1:%d" % st["port"], "token": st["token"]}
    import secrets
    token, port = secrets.token_urlsafe(32), _free_port()
    try:
        maude_dir()
        KG_WORKDIR.mkdir(mode=0o700, exist_ok=True)
        if not (KG_DIR / ".env").exists():  # an empty .env stops the gateway's load_dotenv() walk up the folders
            os.close(os.open(str(KG_DIR / ".env"), os.O_WRONLY + os.O_CREAT, 0o600))
        fd = os.open(str(KG_LOG), os.O_WRONLY + os.O_CREAT + os.O_TRUNC, 0o600)
        os.chmod(str(KG_LOG), 0o600)
        with os.fdopen(fd, "wb") as log:
            proc = subprocess.Popen(kiro_gateway_argv(port), cwd=str(KG_DIR), env=kiro_gateway_env(environ, token, kiro_exe),
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        _write_private(KG_STATE, json.dumps({"pid": proc.pid, "port": port, "token": token}).encode("utf-8"))
    except OSError as err:
        say("Could not start the AWS Kiro gateway: %s" % err)
        return None
    say("Starting the AWS Kiro gateway...")
    waited = 0.0
    while waited < timeout:
        if probe(port, token):
            return {"url": "http://127.0.0.1:%d" % port, "token": token}
        if proc.poll() is not None:
            break
        sleep(0.5)
        waited += 0.5
    say("The AWS Kiro gateway did not become ready. See %s" % KG_LOG)
    return None


KIRO_WSL_URL = "https://raw.githubusercontent.com/dirkpetersen/Kiro/a5840df2af68fa9bf1c0f43d7486e28e5fd7f325/contrib/kiro-wsl"
KIRO_WSL_SHA256 = "9d71882449bf9e24f2942f0e6740f3f8ac11d8a567175f317ddca0e4d61e86cf"


def kiro_wsl_script(home: Path, urlopen=urllib.request.urlopen) -> str:
    """The path of kiro-wsl: an executable ~/.local/bin/kiro-wsl (installed by hand), else Maude's copy of the
    pinned download (named by its hash, so a new pin is fetched), written only when the SHA-256 matches.
    Raises OSError/ValueError."""
    hand = home / ".local" / "bin" / "kiro-wsl"
    if hand.is_file() and os.access(hand, os.X_OK):
        return str(hand)
    target = home / ".local" / "lib" / "maude" / ("kiro-wsl-" + KIRO_WSL_SHA256[:8])
    if target.is_file() and os.access(target, os.X_OK):
        return str(target)
    with urlopen(KIRO_WSL_URL, timeout=20) as resp:
        data = resp.read()
    if hashlib.sha256(data).hexdigest() != KIRO_WSL_SHA256:
        raise ValueError("the downloaded kiro-wsl has the wrong SHA-256")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".kiro-wsl-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o755)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return str(target)


def kiro_login(exe: str, env: dict, say=print, run=subprocess.run, which=shutil.which,
               urlopen=urllib.request.urlopen, binfmt=Path("/proc/sys/fs/binfmt_misc"), home=None, drives=None,
               device_flow=None) -> None:
    """Log kiro-cli in. Sandbox: browser sign-in with kiro-wsl (the browser on Windows reaches the WSL localhost callback;
    our wslview shim prints the link and, when rundll32.exe is reachable, opens it too). The Settings box "device code"
    (kiro_device_flow), a failed or cancelled kiro-wsl, and Windows/macOS: the device code flow. The caller checks `whoami`."""
    if device_flow is None:
        device_flow = load_settings().get("kiro_device_flow") is True
    def interactive(argv, env):
        # Ctrl+C must end only the login. From the TUI, asyncio's SIGINT handler would quit Maude. A no-op handler,
        # not SIG_IGN: the child would inherit an ignored signal and could not be stopped.
        old = signal.signal(signal.SIGINT, lambda *a: None)
        try:
            return run(argv, check=False, env=env)
        finally:
            signal.signal(signal.SIGINT, old)
    # rundll32.exe opens the browser: on PATH, else the drive mounted for this user (~/mnt/c) or /mnt/c. Interop
    # without a reachable drive (the sandbox: automount off) cannot open one, so the device flow comes at once.
    rundll = which("rundll32.exe") or next((str(p) for p in (Path(d) / "Windows" / "System32" / "rundll32.exe" for d in
              (drives if drives is not None else [(home or Path.home()) / "mnt" / "c", Path("/mnt/c")]))
              if os.access(p, os.X_OK)), None)
    interop = any((binfmt / n).exists() for n in ("WSLInterop", "WSLInterop-late"))
    if not is_native() and not device_flow:
        try:
            script = kiro_wsl_script(home or Path.home(), urlopen)
            with tempfile.TemporaryDirectory() as shim:
                # Our own wslview first, on the rundll32.exe found above: a wslview already on PATH may point at a
                # drive this user cannot reach (/usr/local/bin/wslview with /mnt/c in the sandbox).
                f = Path(shim) / "wslview"
                # Never fails (kiro-wsl runs it under set -e): the link is printed (printable ASCII only, printf %s), then
                # rundll32.exe is tried only with interop on, else the browser bridge (~/bin/wslview, only Maude's own);
                # any error is ignored.
                bridge = (home or Path.home()) / "bin" / "wslview"
                try:
                    with bridge.open("rb") as fh:
                        ours = b"\n# maude-bridge" in fh.read(200)
                except OSError:
                    ours = False
                f.write_text("#!/bin/sh\n"
                    "u=$(printf %s \"$1\" | LC_ALL=C tr -cd '!-~')\n"
                    "say() { printf 'Open this link in your Windows browser: %s\\n' \"$u\"\n"
                    "  printf 'If the page cannot connect, press Ctrl+C for a device code.\\n'; }\n"
                    "{ say > /dev/tty; } 2>/dev/null || say >&2\n"
                    + ('%s url.dll,FileProtocolHandler "$u" >/dev/null 2>&1 || :\n' % shlex.quote(rundll) if rundll and interop
                       else 'MAUDE_BRIDGE_QUIET=1 %s "$u" >/dev/null 2>&1 || :\n' % shlex.quote(str(bridge)) if ours else "")
                    + "exit 0\n")
                f.chmod(0o755)
                dirs = [shim, os.path.dirname(exe)]  # the script calls kiro-cli by name
                path = os.pathsep.join(dirs + [env.get("PATH", os.defpath)])
                say("Signing in with the browser. Press Ctrl+C to use the device code instead.")
                ok = interactive([script, "login"], {**env, "PATH": path}).returncode == 0
            if ok and run([exe, "whoami"], capture_output=True, env=env).returncode == 0:
                return
            say("The browser sign-in did not work. Using the device code flow.")
        except (Exception, KeyboardInterrupt) as err:  # Ctrl+C: the way out when no browser opens
            say("The browser sign-in did not work (%s). Using the device code flow." % (str(err) or "cancelled"))
    interactive([exe, "login", "--use-device-flow"], env)


def kiro_prepare(ctx: dict, ask=input, say=print, install=None, ensure=kiro_gateway_ensure) -> bool:
    """Before Claude Code starts with provider AWS Kiro: sandbox only; the gateway installed (offer the install);
    kiro-cli installed and logged in (kiro_login, as for the Kiro agent); the gateway running. Sets ctx["kiro"].
    False = refused (the reason was said)."""
    if is_native():
        say("AWS Kiro is not supported on Windows or macOS yet. Choose another provider.")
        return False
    if not kiro_gateway_installed():
        try:
            yes = ask("The AWS Kiro gateway is not installed. Install it now? [Y/n] ").strip().lower() in ("", "y", "yes")
        except (EOFError, KeyboardInterrupt):
            yes = False
        if not yes or not (install or sandbox_kiro_gateway_install)(say) or not kiro_gateway_installed():
            say("The AWS Kiro gateway is not installed, so Claude Code cannot use AWS Kiro.")
            return False
    exe = _agent_exe("Kiro CLI", False)  # offers the kiro-cli install; never the weekly update question
    if not exe:
        return False
    env = scrub_env(ctx["environ"], set(), aws_files=False)
    if subprocess.run([exe, "whoami"], capture_output=True, env=env).returncode != 0:
        kiro_login(exe, env, say)
        if subprocess.run([exe, "whoami"], capture_output=True, env=env).returncode != 0:
            say("You are not logged in to Kiro. Run kiro-cli login --use-device-flow and try again.")
            return False
    gw = ensure(ctx["environ"], exe, say=say)
    if not gw:
        return False
    ctx["kiro"] = gw
    return True


def sandbox_kiro_gateway_install(say=print, run=subprocess.run) -> bool:
    """Run update_kiro_gateway from ~/.local/lib/maude/kiro-gateway.sh (the time limit is inside the lib). True = ok."""
    lib = Path.home() / ".local" / "lib" / "maude" / "kiro-gateway.sh"
    if not lib.is_file():
        say("%s is missing; run 'maude update' once." % lib)
        return False
    say("Installing the AWS Kiro gateway (a few minutes the first time)...")
    try:
        r = run(["bash", "-c", '. "%s" && update_kiro_gateway' % lib], stdout=subprocess.PIPE, text=True)
    except OSError as err:
        say("Could not run the installer: %s" % err)
        return False
    for line in (r.stdout or "").splitlines():
        if line.strip():
            say("  " + line.strip())
    return r.returncode == 0


# ── Per-provider launch config (pure builders; the wiring into launch_spec comes later) ─────────────────────────
# Inputs: provider id, model, the custom dict ({"type", "url", "model"}), key-file paths, a target dir. Outputs: argv
# additions, env additions and {path: content} for files the caller writes. An env value of None = "the caller fills
# in the saved key of this provider" (the builders never read keys or the environment). Bad input raises ValueError.
OC_PROVIDER_ID = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openrouter", "fireworks": "fireworks-ai",
                  "google": "google", "xai": "xai"}  # Maude id -> OpenCode id (models.dev); Crush uses the Maude ids
CUSTOM_PROVIDER_ID = "maude-custom"
CUSTOM_KEY_VAR = "MAUDE_CUSTOM_KEY"
CRUSH_BASE_URL = {"anthropic": "https://api.anthropic.com/v1", "openai": "https://api.openai.com/v1",
                  "openrouter": "https://openrouter.ai/api/v1", "fireworks": "https://api.fireworks.ai/inference/v1",
                  "google": "https://generativelanguage.googleapis.com/v1beta/openai", "xai": "https://api.x.ai/v1"}
# shortcut: google = the OpenAI-compatible endpoint (catwalk lists gemini as type "completions"; Crush 0.105 has no "gemini" type); not run against a live key
# shortcut: legacy Crush type names (openai-compat, anthropic, openai) are migrated by Crush 0.105 and still work on
# older builds; switch to completions/messages/responses when older Crush need not be supported
CRUSH_TYPE = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openai-compat",
              "fireworks": "openai-compat", "google": "openai-compat", "xai": "openai-compat"}


def _custom_parts(custom: dict, model: str) -> tuple[str, str, str]:
    """(type, checked url, model) of a custom endpoint; the model argument wins over custom["model"]; "" = none."""
    custom = custom or {}
    kind = custom.get("type")
    if kind not in CUSTOM_TYPES:
        raise ValueError("custom endpoint type must be openai or anthropic")
    url = custom.get("url") or ""
    err = opencode_url_error(url)
    if err:
        raise ValueError(err)
    m = model if model and model != MODEL_AUTO else (custom.get("model") or "")
    if m and not valid_model_id(m):
        raise ValueError("bad model id")
    return kind, url, m


def _anthropic_base(url: str) -> str:
    """The Anthropic SDKs append /messages, so the base must end in /v1."""
    # shortcut: only a trailing /v1 is added; a gateway with another prefix must be entered with its full /v1 path
    url = url.rstrip("/")
    return url if url.endswith("/v1") else url + "/v1"


def _model_pick(model: str) -> str:
    """The model id to pass ("" = none): auto and empty give "", a bad id raises."""
    if not model or model == MODEL_AUTO:
        return ""
    if not valid_model_id(model):
        raise ValueError("bad model id")
    return model


def opencode_launch(provider: str, model: str, custom: dict | None, key_file) -> tuple[list, dict]:
    """(argv_extra, env_extra) for OpenCode with exactly one provider. env OPENCODE_CONFIG_CONTENT is the inline
    config (merged last; enabled_providers filters env, auth.json and user config; disabled_providers [] undoes a
    user's list). `model` is the bare id (without provider prefix). Built-in providers: env_extra also has the
    provider's key variable with value None (caller fills it). custom: the key is referenced as {file:<key_file>}."""
    if provider == "custom":
        kind, url, m = _custom_parts(custom, model)
        if not m:
            raise ValueError("custom endpoint needs a model")
        kf = str(key_file) if key_file else ""
        if not kf or re.search(r"[\x00-\x1f}]", kf):
            raise ValueError("bad key file path")
        pid = CUSTOM_PROVIDER_ID
        block = {"npm": "@ai-sdk/anthropic" if kind == "anthropic" else "@ai-sdk/openai-compatible",
                 "name": "Custom endpoint",
                 "options": {"baseURL": _anthropic_base(url) if kind == "anthropic" else url, "apiKey": "{file:%s}" % kf},
                 "models": {m: {"name": m}}}
        cfg = {"enabled_providers": [pid], "disabled_providers": [], "provider": {pid: block}}
        env = {}
    elif provider in OC_PROVIDER_ID:
        m, pid = _model_pick(model), OC_PROVIDER_ID[provider]
        cfg = {"enabled_providers": [pid], "disabled_providers": []}
        env = {KEY_VAR[provider]: None}
    else:
        raise ValueError("unknown OpenCode provider: %r" % (provider,))
    # shortcut: V2 (@opencode/cli, Windows) reads the same V1 config per its source only (not run); its native form is `policies`
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(cfg, separators=(",", ":"))
    return (["--model", "%s/%s" % (pid, m)] if m else []), env


def crush_launch(provider: str, model: str, custom: dict | None, dir) -> tuple[list, dict, dict]:
    """(argv_extra, env_extra, files) for Crush with exactly one provider. files = {<dir>/crush.json: content}: the
    caller creates `dir` (0700) and writes it. Interactive crush has no --model flag, so the model goes into
    models.large and a model is required (the caller picks the first of provider_models for "auto"). The file holds
    "$VAR", never a key: env_extra has that variable with None (caller fills it; custom: MAUDE_CUSTOM_KEY)."""
    if provider == "custom":
        kind, url, m = _custom_parts(custom, model)
        pid, ptype, var = CUSTOM_PROVIDER_ID, ("anthropic" if kind == "anthropic" else "openai-compat"), CUSTOM_KEY_VAR
        base = _anthropic_base(url) if kind == "anthropic" else url
    elif provider in CRUSH_TYPE:
        m, pid, ptype, base, var = _model_pick(model), provider, CRUSH_TYPE[provider], CRUSH_BASE_URL[provider], KEY_VAR[provider]
    else:
        raise ValueError("unknown Crush provider: %r" % (provider,))
    if not m:
        raise ValueError("Crush needs a model")
    # shortcut: context_window and default_max_tokens are generic guesses (Crush wants them in a model entry)
    cfg = {"options": {"disable_default_providers": True, "disable_provider_auto_update": True},
           "providers": {pid: {"type": ptype, "base_url": base, "api_key": "$" + var,
                               "models": [{"id": m, "name": m, "context_window": 200000, "default_max_tokens": 8000}]}},
           "models": {"large": {"provider": pid, "model": m}, "small": {"provider": pid, "model": m}}}
    d = Path(dir)
    env = {"CRUSH_GLOBAL_CONFIG": str(d), "CRUSH_GLOBAL_DATA": str(d / "data"),
           "CRUSH_DISABLE_PROVIDER_AUTO_UPDATE": "1", var: None}
    return [], env, {str(d / "crush.json"): json.dumps(cfg, indent=2) + "\n"}


def _toml_str(s: str) -> str:
    """A TOML basic string; control characters are refused, quote and backslash are escaped."""
    if not isinstance(s, str) or re.search(r"[\x00-\x1f\x7f  ]", s):
        raise ValueError("control character in a config value")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


CODEX_CLOUD = ("bedrock", "foundry")  # Codex providers that take their credentials from Maude's Bedrock/Foundry setup
CODEX_BEDROCK_ID = "amazon-bedrock-runtime"  # built-in Codex provider (SigV4 through the AWS SDK chain, no key file)
CODEX_FOUNDRY_KEY_VAR = "AZURE_OPENAI_API_KEY"


def foundry_openai_url(url: str) -> str:
    """Pure. The OpenAI v1 endpoint of the Foundry resource that Claude Code uses (ANTHROPIC_FOUNDRY_BASE_URL, e.g.
    https://<res>.services.ai.azure.com/anthropic): a trailing /anthropic becomes /openai/v1, a bare host gets
    /openai/v1, a URL that already ends in /openai/v1 stays. Anything else: ValueError (Codex needs the /openai/v1 path)."""
    u = (url or "").strip().rstrip("/")
    err = opencode_url_error(u)
    if err:
        raise ValueError(err)
    path = urllib.parse.urlsplit(u).path
    if path == "":
        return u + "/openai/v1"
    if path.endswith("/openai/v1"):
        return u
    if path.endswith("/anthropic"):  # also a gateway that serves each provider under its own path
        return u[:-len("/anthropic")] + "/openai/v1"
    raise ValueError("Foundry URL: cannot derive the OpenAI endpoint (expected .../anthropic or .../openai/v1)")


def codex_launch(provider: str, model: str, custom: dict | None, cloud: dict | None = None) -> tuple[list, dict]:
    """(argv_extra, env_extra) for Codex. login: nothing. openai: provider maude-openai, key variable OPENAI_API_KEY
    (None = caller fills). custom (OpenAI type only; Codex speaks /v1/responses only): provider maude-custom, key
    variable MAUDE_CUSTOM_KEY. bedrock: the built-in amazon-bedrock-runtime provider with the `bedrock` AWS profile
    and the region as -c overrides; credentials come from the AWS SDK chain (the AWS_* values of this launch, ~/.aws),
    nothing secret in argv. foundry: provider maude-foundry on the OpenAI v1 endpoint of the Foundry resource, the key in
    AZURE_OPENAI_API_KEY (sent as Bearer through env_key and as api-key through env_http_headers). `cloud` = {"rc":
    parsed clauderc, "environ": ambient env, "aws": text of ~/.aws/config} for these two. The model flag (-m) is
    tool_command's job, `model` is unused."""
    # shortcut: -c dotted keys with TOML string values follow the docs, not run (codex is not installed here)
    if provider == "login":
        return [], {}
    if provider in CODEX_CLOUD:
        cl = cloud or {}
        rc = cl.get("rc") or {}
        merged = {**(cl.get("environ") or {}), **rc}
    if provider == "openai":
        pid, name, url, var = "maude-openai", "OpenAI", "https://api.openai.com/v1", KEY_VAR["openai"]
        env = {var: None}
    elif provider == "custom":
        if (custom or {}).get("type") != "openai":
            raise ValueError("Codex needs an OpenAI-compatible custom endpoint")
        url = custom.get("url") or ""
        err = opencode_url_error(url)
        if err:
            raise ValueError(err)
        pid, name, var = "maude-custom", "Custom endpoint", CUSTOM_KEY_VAR
        env = {var: None}
    elif provider == "bedrock":
        profile = _BEDROCK_PROFILE_RE.search(cl.get("aws") or "")
        if not profile and not (merged.get("AWS_ACCESS_KEY_ID") and merged.get("AWS_SECRET_ACCESS_KEY")):
            raise ValueError("no AWS Bedrock credentials saved")
        region = merged.get("AWS_REGION") or merged.get("AWS_DEFAULT_REGION") or "us-west-2"
        if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
            raise ValueError("bad AWS region")
        argv = ["-c", "model_provider=%s" % _toml_str(CODEX_BEDROCK_ID)]
        if profile:
            argv += ["-c", "model_providers.%s.aws.profile=%s" % (CODEX_BEDROCK_ID, _toml_str("bedrock"))]
        argv += ["-c", "model_providers.%s.aws.region=%s" % (CODEX_BEDROCK_ID, _toml_str(region))]
        env = {k: v for k, v in rc.items() if k.startswith("AWS_") and isinstance(v, str)}  # clauderc values are not in the ambient env
        env["AWS_REGION"] = region
        if profile:
            env["AWS_PROFILE"] = "bedrock"
        return argv, env
    elif provider == "foundry":
        key = merged.get("ANTHROPIC_FOUNDRY_API_KEY") or ""
        if not key or not merged.get("ANTHROPIC_FOUNDRY_BASE_URL"):
            raise ValueError("no Azure Foundry key or URL saved")
        url = foundry_openai_url(merged["ANTHROPIC_FOUNDRY_BASE_URL"])
        pid, name, var = "maude-foundry", "Azure Foundry", CODEX_FOUNDRY_KEY_VAR
        env = {var: key}
    else:
        raise ValueError("unknown Codex provider: %r" % (provider,))
    argv = []
    for k, v in (("model_provider", pid), ("model_providers.%s.name" % pid, name),
                 ("model_providers.%s.base_url" % pid, url), ("model_providers.%s.env_key" % pid, var),
                 ("model_providers.%s.wire_api" % pid, "responses")):
        argv += ["-c", "%s=%s" % (k, _toml_str(v))]
    if provider == "foundry":  # Azure takes the key as an api-key header too; the value comes from the env var at run time
        argv += ["-c", "model_providers.%s.env_http_headers={ api-key = %s }" % (pid, _toml_str(var))]
    return argv, env


def grok_launch(provider: str, model: str) -> tuple[list, dict]:
    """(argv_extra, env_extra) for Grok. login: nothing. xai: XAI_API_KEY (None = caller fills). `model` is
    tool_command's job (-m), unused here."""
    # shortcut: a stored grok login beats XAI_API_KEY; forcing the key needs a per-model env_key entry in config.toml
    # (as lib/grok.sh writes for azure/aws) or `grok logout` first
    if provider == "login":
        return [], {}
    if provider == "xai":
        return [], {KEY_VAR["xai"]: None}
    raise ValueError("unknown Grok provider: %r" % (provider,))


def auto_model(agent: str, provider: str) -> str:
    """The model for picker value auto: the first model of the provider list, except gpt-6.3-astra, which is only used
    after a clear Foundry check or an explicit pick (auto keeps what it started before)."""
    return next((i for _, i in provider_models(agent, provider) if i != "gpt-6.3-astra"), "")


def provider_models(agent: str, provider: str, cfg: dict | None = None) -> list[tuple[str, str]]:
    """[(label, bare id)] of one provider for an agent, from the optional "providers" map of maude-models.json
    (embedded fallback < ~/.maude/models-default.json < ~/.maude/models.json; a later file replaces the provider's
    list). `cfg` = one already parsed document (tests). No auto entry; [] when unknown."""
    docs = [cfg] if cfg is not None else [json.loads(MODELS_FALLBACK_JSON), _read_json(MODELS_DEFAULT_FILE),
                                          _read_json(MODELS_USER_FILE)]
    out = []
    for doc in docs:
        if isinstance(doc, dict) and "version" in doc and (type(doc["version"]) is not int or doc["version"] != CONFIG_VERSION):
            continue
        try:
            raw = doc["agents"][agent]["providers"][provider]
        except (KeyError, TypeError):
            continue
        out = _model_entries(raw, agent)
    return out[:MODEL_SLOTS - 1]


PROVIDER_LAUNCH_AGENTS = ("OpenCode", "Crush", "Codex", "Grok CLI")


def crush_dir(provider: str) -> Path:
    """Maude-owned Crush config + data folder of one provider (never the user's ~/.config/crush)."""
    return STATE_DIR / "crush" / provider


def _provider_launch(agent: str, provider: str, model: str, ctx: dict, cdir: Path) -> tuple[list, dict, dict]:
    """(argv_extra, env_extra, files) of one OpenCode/Crush/Codex/Grok launch with one provider (the builders; a None
    env value = the saved key). `model` is the picker value; Crush with auto takes the first model of the provider
    (custom: the custom model). Raises ValueError when the config is not valid."""
    custom = ctx["custom"]
    if agent == "OpenCode":
        a, e = opencode_launch(provider, model, custom, custom_key_file(custom.get("type", "")).as_posix())
        return a, e, {}
    if agent == "Crush":
        m = model
        if not m or m == MODEL_AUTO:
            m = custom.get("model", "") if provider == "custom" else auto_model("Crush", provider)
        a, e, f = crush_launch(provider, m, custom, cdir)
        return a, e, f
    if agent == "Codex":
        cl = ctx.get("claude") or {}
        a, e = codex_launch(provider, model, custom, {"rc": cl.get("rc"), "environ": ctx.get("environ"), "aws": cl.get("aws")})
        return a, e, {}
    a, e = grok_launch(provider, model)
    return a, e, {}


def write_launch_files(agent: str, provider: str, model: str, ctx: dict) -> None:
    """Write the config files of this launch (today only Crush's crush.json: folders 0700, file 0600, atomic).
    The file holds "$VAR", never a key. Raises OSError / ValueError; nothing else is touched."""
    d = crush_dir(provider)
    _, _, files = _provider_launch(agent, provider, model, ctx, d)
    for path, content in files.items():
        for folder in (Path(path).parent, Path(path).parent / "data"):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
        fd, tmp = tempfile.mkstemp(dir=str(Path(path).parent), prefix=".crush-", suffix=".tmp")  # created 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            replace_retry(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def claude_hint() -> str:
    """The Claude backend in use today ("foundry", "bedrock", "login" or "anthropic"; "login" when none is found)."""
    try:
        cs = claude_state()
        return detect_claude_backend(cs["rc"], cs["logged_in"], cs["environ"], bool(cs["key"]), cs["aws"]) or "login"
    except Exception:
        return "login"


def launch_context() -> dict:
    """The impure inputs of launch_spec for this machine."""
    cs = claude_state()
    return {"environ": dict(os.environ), "usage": load_usage(), "custom": load_custom(), "keys": launch_keys(),
            "bypass": claude_bypass_on(), "platform": current_platform(), "claude": cs,
            "claude_login": bool(cs["logged_in"] or cs["environ"].get("CLAUDE_CODE_OAUTH_TOKEN")),
            "claude_key": cs["key"],
            "kiro_allow_all": load_settings().get("kiro_allow_all") is True}


BACKEND_WORDS = {"foundry": "Azure Foundry", "bedrock": "AWS Bedrock", "login": "your Claude login",
                 "anthropic": "your Anthropic API key"}


def migrate_workhome(folders, state: dict | None = None) -> dict | None:
    """Once (marker "projects_migrated" in settings.json), on the first start after the update: every existing project
    that has no tag gets one from the Claude backend in use today (migrate_tags: Foundry or Bedrock = work, login or
    Anthropic key = home), with agent Claude Code (not the last global agent), the saved Claude model and the provider = that backend, so
    nothing changes for the user and nobody is asked. `folders` = project folders, or a function that returns them
    (called only when the migration runs). `state` = claude_state() (tests). Returns None when already done or when
    nothing could be saved (retried next start), else {"backend", "tag", "count"}. Never raises."""
    try:
        st = load_settings()
        if st.get("projects_migrated") == 1 or not split_on(load_usage(st)):  # split off: no tags are made; it runs when split is turned on
            return None
        folders = folders() if callable(folders) else folders
        cs = state if state is not None else claude_state()
        backend = detect_claude_backend(cs["rc"], cs["logged_in"], cs["environ"], bool(cs["key"]), cs["aws"])
        if backend is None and is_native():  # a macOS Keychain login is invisible here: do not mark done, retry next start
            return None
        projects = load_projects()
        todo = {_project_key(f): dict(projects.get(_project_key(f), {})) for f in folders
                if projects.get(_project_key(f), {}).get("tag") not in USAGE_MODES}
        # The agent of a project is Claude Code (a record that has one keeps it): the one global last-used agent
        # (maude-tool) says nothing about a project. The tag comes from the Claude backend only.
        tagged = {k: r for k, r in migrate_tags(todo, backend).items() if r.get("tag") in USAGE_MODES}
        model = read_model()
        new = {}
        for k, r in tagged.items():
            a = r.get("agent") if r.get("agent") in AGENTS else DEFAULT_TOOL
            prov = backend if (a == DEFAULT_TOOL and backend in AGENT_PROVIDERS[a]) else (PLATFORM_LOGIN.get(a) or ("login" if "login" in AGENT_PROVIDERS[a] else AGENT_PROVIDERS[a][0]))
            new[k] = {**r, "agent": a, "provider": r.get("provider") or prov}
            if a == DEFAULT_TOOL and model and not r.get("model"):
                new[k]["model"] = model
        if new and not _store_projects({**projects, **new}):
            return None
        st = dict(st)
        usage = load_usage(st)  # the ticks must allow what the projects have used so far, or an existing user is blocked
        raised = []
        for r in new.values():
            t, a, prov = r["tag"], r["agent"], r["provider"]
            for sec, key in (("agents", a), ("platforms", LOGIN_PLATFORM.get(a) if prov == "login" else prov)):
                if a in WORK_ONLY_AGENTS and t == "home":  # a Home tick is never raised for these two
                    continue
                if key in usage[sec] and usage[sec][key][t] is not True:  # never lower a tick
                    usage[sec][key][t] = True
                    raised.append((sec, key, t))
        if raised:
            st["usage"] = usage
            write_usage_share(usage)  # a failure here never breaks the migration
        tag = next(iter(tagged.values()))["tag"] if tagged else ""
        res = {"backend": backend or "", "tag": tag, "count": len(new),
               "raised": [[sec, key, t] for sec, key, t in raised]}
        st["workhome_migration"] = res  # for the notice, which may be shown by a later TUI start
        st["projects_migrated"] = 1
        if not save_settings(st):
            return None
        return res
    except Exception:
        return None


def workhome_notice_text(result: dict | None) -> str:
    """The one-time message about Home and Work (plain English). `result` = migrate_workhome(), or None."""
    t = ("Every project is now Home or Work. Home and Work decide which AI agents and which AI platforms "
         "(Anthropic, AWS Bedrock, Azure Foundry and others) you can use in a project. You set what each one allows in "
         "Settings > Work/Home.")
    if isinstance(result, dict) and result.get("count") and result.get("tag") in USAGE_MODES:
        n = result["count"]
        t += ("\n\nYour %d existing project%s got the tag %s because you use %s. The same agent, "
              "model and sign-in are used, and you are not asked." % (
                  n, "" if n == 1 else "s", result["tag"].capitalize(), BACKEND_WORDS.get(result.get("backend"), "your setup")))
        names = dict(USAGE_AGENTS)
        names.update(dict(USAGE_PLATFORMS))
        raised = []
        for item in result.get("raised") or []:
            if isinstance(item, (list, tuple)) and len(item) == 3 and item[2] == result["tag"] and names.get(item[1]):
                raised.append(names[item[1]])
        if raised:
            t += (" In Settings > Work/Home, %s %s now ticked for %s so your projects keep working." % (
                ", ".join(raised[:-1]) + (" and " if len(raised) > 1 else "") + raised[-1],
                "is" if len(raised) == 1 else "are", result["tag"].capitalize()))
    return t + "\n\nTo change the tag of a project, select it and press t. New projects ask Home or Work."


@contextlib.contextmanager
def console_sigint():
    """Inside App.suspend(): asyncio's SIGINT handler would swallow the first Ctrl+C and quit the TUI
    later; the default handler raises KeyboardInterrupt here. Children still get Ctrl+C from the tty."""
    try:
        old = signal.signal(signal.SIGINT, signal.default_int_handler)
    except (ValueError, OSError):  # not the main thread
        old = None
    try:
        yield
    finally:
        if old is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGINT, old)


def _pause(msg: str) -> None:
    """Wait for Enter with a message (the TUI is suspended). Never raises."""
    try:
        input(msg)
    except (EOFError, KeyboardInterrupt):
        pass


def _after_agent(tool: str, model: str, fresh: bool, ret: int, rerun) -> None:
    """The agent exited with `ret`. A normal quit (0, Ctrl+C: agent_quit_normally) is done. Otherwise start it once
    more without the resume flag if one was used (agent_retry_fresh), and if that also fails, stop and show the exit
    code (with "try Model: auto" when a model was passed), so the error stays readable instead of being painted
    over by the TUI. rerun() starts the agent again without the resume flag and returns its exit code."""
    if agent_quit_normally(ret):
        return
    if agent_retry_fresh(tool, fresh, ret):
        ret = rerun()
        if agent_quit_normally(ret):
            return
    _pause(agent_exit_note(tool, model, ret))


def _spawn(argv: list, env: dict, cwd) -> int:
    """Run an agent and wait. Windows: through mx._run (Ctrl+C belongs to the child). `env` is always the full,
    scrubbed environment (never None = inherit)."""
    if IS_WIN:
        return mx._run(argv, cwd=str(cwd), env=env)
    return run_child(argv, check=False, env=env, cwd=str(cwd)).returncode


def run_child(argv, **kw):
    """subprocess.run for an interactive child (an agent, /login): Ctrl+C belongs to the child, so Maude ignores it
    meanwhile (a no-op handler, not SIG_IGN: the child must not inherit an ignored signal). Main thread only."""
    try:
        old = signal.signal(signal.SIGINT, lambda *a: None)
    except ValueError:  # not the main thread
        return subprocess.run(argv, **kw)
    try:
        return subprocess.run(argv, **kw)
    finally:
        signal.signal(signal.SIGINT, old)


def _timed(label: str):
    """MAUDE_STEP_TIMING=1 step timer; maude.exe's mx.timed when it has one (an older maude.exe does not)."""
    f = getattr(mx, "timed", None) if IS_WIN else None  # mx exists only on Windows
    return f(label) if f else contextlib.nullcontext()


# Agents whose sandbox updater itself writes ~/.local/bin/<binary> (opencode and crush link into bun/npm, so they use PATH).
LOCAL_BIN_AGENTS = ("codex", "agy", "grok", "kiro-cli", "copilot")
NPM_PACKAGES = {"codex": "@openai/codex"}


def sandbox_agent_path(binary: str, home=None, which=shutil.which):
    """The file Maude runs in the sandbox: ~/.local/bin/<binary> for an agent the updater manages there, else PATH."""
    if binary in LOCAL_BIN_AGENTS:
        p = Path(home or Path.home()) / ".local" / "bin" / binary
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return which(binary)


_SHADOW_SAID = set()  # binaries already noted by _warn_shadow


def _warn_shadow(binary: str, exe: str, which=shutil.which, home=None) -> None:
    """Say once per Maude process and binary when another copy comes first on PATH (a hand-typed command runs that
    one). A copy in ~/bin is a user wrapper that Maude bypasses on purpose: no note."""
    other = which(binary)
    if binary in _SHADOW_SAID or not other or not exe or os.path.realpath(other) == os.path.realpath(exe):
        return
    if Path(other).parent == Path(home or Path.home()) / "bin":
        return
    _SHADOW_SAID.add(binary)
    pkg = NPM_PACKAGES.get(binary)
    hint = (f"for npm: npm uninstall -g {pkg}" if pkg and any(m in other for m in ("/node_modules/", ".nvm", "npm"))
            else "")
    print(f"Note: another {binary} at {other} comes first on your PATH. Maude runs {exe}. Remove the other copy"
          + (f" ({hint})" if hint else "") + f" so a hand-typed '{binary}' is the same version.")


def _agent_exe_raw(tool: str, update_answer: bool | None) -> str:
    """Make sure the agent's binary exists (offer the install, maybe the weekly update) and return what to run,
    or "" when the user declined or it failed (the caller then waits for Enter). Not for Claude Code."""
    if tool == PPLX_AGENT:
        return ensure_pplx_tui()
    binary = AGENT_BIN[tool]
    if IS_WIN:
        label = INSTALL_LABEL.get(tool, tool)
        if label in getattr(mx, "TOOL_INSTALL", {}):  # found on the PATH or the installer folders, else offered
            was = mx.find_tool(binary)
            with _timed("ensure_tool " + label):
                exe = mx.ensure_tool(label, mx.find_tool, refresh=mx.refresh_path)
            if exe and was:  # already installed: maybe offer an update
                offer_agent_update(tool, lambda t: mx.ensure_tool(label, mx.find_tool, refresh=mx.refresh_path, force=True),
                                   answer=update_answer)
            elif exe:  # just installed counts as checked
                record_agent_update(tool)
            return exe or ""
        with _timed("find_tool " + binary):  # no installer known for it: only a hint, when it is truly missing
            exe = mx.find_tool(binary)
        if not exe:
            print(f"{tool} is not installed and Maude cannot install it on Windows; install it yourself and make "
                  f"sure '{binary}' is on the PATH.")
        return exe or ""
    if IS_MAC:  # offer the install (y/N, never sudo); the TUI is suspended here
        was = _mac_find(binary)
        exe = mac_ensure_tool(binary)
        if not exe:  # mac_ensure_tool said why (declined, no installer, failed)
            return ""
        if was:  # already installed: maybe offer an update (a fresh install counts as just checked)
            offer_agent_update(tool, lambda t: mac_ensure_tool(binary, force=True), answer=update_answer)
        else:
            record_agent_update(tool)
        return exe
    if not sandbox_agent_path(binary):
        if not sandbox_install_agent(tool) or not sandbox_agent_path(binary):
            return ""
    else:
        offer_agent_update(tool, sandbox_agent_run, answer=update_answer)
    exe = sandbox_agent_path(binary) or binary
    if binary in LOCAL_BIN_AGENTS:
        _warn_shadow(binary, exe)
    return exe


# Kiro CLI older than this cannot sign in with a work email. Same value in light/lib/cli-tools.sh (tests/test-kiro-min.sh).
KIRO_MIN_VERSION = "3.12.0"


def kiro_version(exe: str, run=subprocess.run):
    """(major, minor, patch) from `<exe> --version` ("kiro-cli 3.8.2"), or None when unknown or unparsable."""
    try:
        r = run([exe, "--version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        m = re.fullmatch(r"kiro-cli (\d+)\.(\d+)\.(\d+)", (r.stdout or "").strip())
    except (OSError, subprocess.SubprocessError):
        return None
    return tuple(int(x) for x in m.groups()) if m else None


def kiro_min_check(exe: str, upgrade, ask=input, say=print, run=subprocess.run) -> None:
    """Ask to update a Kiro CLI older than KIRO_MIN_VERSION; upgrade() runs the installer. Never blocks, never
    touches the weekly update stamp. Unknown version: nothing."""
    v = kiro_version(exe, run)
    need = tuple(int(x) for x in KIRO_MIN_VERSION.split("."))
    if v is None or v >= need:
        return
    old = ".".join(map(str, v))
    try:
        yes = ask(f"Kiro CLI {old} is too old (Maude needs {KIRO_MIN_VERSION} or newer, for sign-in with your work email). "
                  "Update it now? [Y/n] ").strip().lower() in ("", "y", "yes")
    except (EOFError, KeyboardInterrupt):
        yes = False
    if yes:
        try:
            upgrade()
        except Exception as err:  # a failed update never stops Kiro from starting
            say(f"The Kiro CLI update failed: {err}")
    if kiro_version(exe, run) is None or kiro_version(exe, run) < need:
        say(f"Sign-in with a work email needs Kiro CLI {KIRO_MIN_VERSION} or newer.")


def _agent_exe(tool: str, update_answer: bool | None) -> str:
    """_agent_exe_raw, plus the Kiro CLI minimum version check on every platform."""
    exe = _agent_exe_raw(tool, update_answer)
    if tool == "Kiro CLI" and exe:
        if IS_WIN:
            up = lambda: mx.ensure_tool("Kiro CLI", mx.find_tool, refresh=mx.refresh_path, force=True)
        elif IS_MAC:
            up = lambda: mac_ensure_tool(AGENT_BIN[tool], force=True)
        else:
            up = lambda: sandbox_agent_run(tool)
        kiro_min_check(exe, up)
    return exe


def _claude_exe(ctx: dict) -> str:
    """The real Claude Code binary (offering the install when it is missing), or "" when it cannot be run."""
    exe = ctx["claude"]["exe"]
    if IS_WIN:
        with _timed("find_claude"):
            found = mx.find_claude(os.environ["USERPROFILE"])
        if not found:  # offer the install
            with _timed("ensure_tool"):
                if not mx.ensure_tool(DEFAULT_TOOL, mx.find_tool, refresh=mx.refresh_path):
                    return ""
            found = mx.find_claude(os.environ["USERPROFILE"])
        return found or ""
    if not os.access(exe, os.X_OK) and not shutil.which(exe):  # not installed: offer the installer
        if not ensure_claude(exe):
            return ""
    return exe


def _open_claude(path: Path, model: str, fresh: bool, provider: str, tag: str | None, ctx: dict) -> None:
    exe = _claude_exe(ctx)
    if not exe:
        _pause("Press Enter to go back. ")
        return
    ctx["claude"]["exe"] = exe
    if provider == "kiro" and not kiro_prepare(ctx):
        _pause("Press Enter to go back. ")
        return
    if not tag or platform_allowed_in(tag, "perplexity", ctx["usage"]):
        with _timed("sync_perplexity"):
            sync_perplexity()

    def run(mode: str) -> int:
        argv, env = launch_spec(DEFAULT_TOOL, provider, model, tag, fresh, ctx, mode)
        if effective_provider(DEFAULT_TOOL, provider, ctx) == "anthropic" and ctx.get("claude_login"):  # Claude Code warns too
            print("Using the Anthropic API key from %s, not your Claude login." % (
                "Maude's Settings" if claude_key(ctx) else "clauderc"))
        elif provider == "anthropic" and ctx["environ"].get("ANTHROPIC_API_KEY") and "ANTHROPIC_API_KEY" not in env:
            print("ANTHROPIC_API_KEY from your shell is not used, Claude Code starts with its own login. "
                  "To use the key, save it in Settings > Keys/Auth > Anthropic.")
        own = env.get("ANTHROPIC_API_KEY")  # pre-approve only keys Maude itself supplies, never one from the shell
        if own and (own == _DUMMY_API_KEY or (provider == "anthropic" and own == claude_key(ctx))):
            seed_claude_json({"ANTHROPIC_API_KEY": own})
        if os.environ.get("MAUDE_STEP_TIMING") == "1":
            print(f"Maude timing: starting {argv[0]} at {time.strftime('%H:%M:%S')}", file=sys.stderr)
        return _spawn(argv, env, path)

    first = "continue"
    if fresh:
        first = ""
    elif IS_WIN:  # --continue only when there is a session: otherwise it fails and Claude starts twice
        with _timed("session check"):
            first = "continue" if mx.has_claude_sessions(str(path), launch_spec(DEFAULT_TOOL, provider, model, tag, fresh, ctx)[1]) else ""
    elif IS_MAC and not _mac_has_claude_sessions(path, launch_spec(DEFAULT_TOOL, provider, model, tag, fresh, ctx)[1]):
        first = ""  # no session, so --continue would only fail and start claude twice
    approve_external_imports(path)
    ret = run(first)
    if first == "continue" and not agent_quit_normally(ret):  # Ctrl+C / Ctrl+Break is a quit, not a failure
        if not IS_WIN and _has_claude_sessions(path):
            ret = run("resume")
        if not agent_quit_normally(ret):
            ret = run("")
    if not agent_quit_normally(ret):  # keep Claude's last error readable
        _pause(agent_exit_note(DEFAULT_TOOL, model, ret))


def _open_other(path: Path, tool: str, model: str, fresh: bool, provider: str, tag: str | None, ctx: dict,
                update_answer: bool | None) -> None:
    exe = _agent_exe(tool, update_answer)
    if not exe:  # _agent_exe said why (declined, failed, not found)
        _pause("Press Enter to go back. ")
        return
    try:
        write_launch_files(tool, provider, model, ctx)
        argv, env = launch_spec(tool, provider, model, tag, fresh, ctx)
    except (OSError, ValueError) as err:
        print("Could not prepare %s: %s" % (tool, err))
        _pause("Press Enter to go back. ")
        return
    pre = pplx_prefix() if tool == PPLX_AGENT else [exe]
    argv = [*pre, *argv[1:]]
    if tool == "Kiro CLI" and not IS_WIN and subprocess.run([exe, "whoami"], capture_output=True, env=env).returncode != 0:
        kiro_login(exe, env)
    if IS_WIN:
        print(mx.banner_text(str(path), HAS_SANDBOX))
    if os.environ.get("MAUDE_STEP_TIMING") == "1":
        print(f"Maude timing: starting {exe} at {time.strftime('%H:%M:%S')}", file=sys.stderr)
    ret = _spawn(argv, env, path)
    _after_agent(tool, model, fresh, ret,
                 lambda: _spawn([*pre, *launch_spec(tool, provider, model, tag, True, ctx)[0][1:]], env, path))


BACKUP_TOOL = Path.home() / ".local" / "bin" / "maude-backup.py"
BACKUP_MARKER = Path("/mnt/maude-backup/.maude-backup-root")


def finish_claude_swap(run=subprocess.run) -> None:
    """Sandbox only. A move of ~/.claude that was killed between its two renames (only where renameat2 is missing)
    leaves ~/.claude missing and a link in ~/.claude.link-old; the tool finishes it. Normal case: two lstat calls."""
    h = Path.home()
    if current_platform() != "linux-sandbox" or os.path.lexists(h / ".claude") or not (h / ".claude.link-old").is_symlink() or not BACKUP_TOOL.is_file():
        return
    try:
        run([sys.executable, str(BACKUP_TOOL), "finish-swap"], stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def backup_after_agent(popen=subprocess.Popen) -> None:
    """Sandbox only: save the settings and history once an agent has closed. Best effort, 40 s limit, Ctrl+C skips it.
    Nothing happens (no output) when the backup mount is not enabled. The child runs in its own session and is
    killed on a timeout or Ctrl+C without waiting (a hung drvfs call can ignore SIGKILL for a long time)."""
    if current_platform() != "linux-sandbox":
        return
    p = None
    try:
        if not (BACKUP_MARKER.is_file() and BACKUP_TOOL.is_file()):
            return
        print("Saving backup... (Ctrl+C skips)", flush=True)
        p = popen([sys.executable, str(BACKUP_TOOL), "save", "--budget", "20", "--quiet"], stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, start_new_session=True)
        _, err = p.communicate(timeout=40)
        line = (err or "").strip().splitlines()
        if line or p.returncode:               # a warning also shows when the exit code is 0
            print("\033[33m" + (line[0] if line else "Backup did not finish (maude backup status)")[:200] + "\033[0m")
    except BaseException as e:  # never break the normal start; Ctrl+C or a timeout skips the save
        if p is not None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        if not isinstance(e, (Exception, KeyboardInterrupt)):
            raise
        print("\033[33mBackup skipped (maude backup status)\033[0m")


def open_project(project_path: Path, model: str, *, fresh: bool = False, tool: str = DEFAULT_TOOL,
                 provider: str = "login", tag: str | None = None, update_answer: bool | None = None) -> str:
    """Launch the selected AI tool for a project. Returns "" when it started (or the user went back), else the
    Settings page to open ("workhome", a platform id or "custom") because the launch was refused: the project has
    no tag, the Work/Home ticks do not allow the agent or provider for the tag, or a key is missing. This check is
    done here again, whatever the caller checked.

    The environment of the child is built by launch_spec: scrub_env of ours, so only the provider's platform (and
    perplexity when the tag allows it) keeps its variables.

    Claude Code: `--continue` first (resume the previous session), then, only if the project has saved sessions,
    `--resume`, and finally a fresh launch. fresh=True skips `--continue`.

    The project record (agent, provider, model) is saved as soon as the launch checks pass, before the binary is
    looked for: a missing binary or a declined install still leaves it saved. macOS: `--continue` only when
    `_mac_has_claude_sessions()` says there may be sessions. Windows: `mx.has_claude_sessions()`, and a failed
    `--continue` is retried once without it."""
    provider = norm_provider(tool, provider)
    ctx = launch_context()
    if split_on(ctx["usage"]) and tag not in USAGE_MODES:
        msg, page = "This project is not Home or Work yet. Choose one first.", ""
    else:
        msg, page = launch_block(tool, provider, tag, ctx, model)
    if msg:
        print(msg)
        _pause("Press Enter to go back. ")
        return page
    # The one place every route passes (TUI, --open, Explorer, --windows): the record holds what was LAST LAUNCHED.
    save_project(project_path, agent=tool, provider=provider, model=model or "auto")
    if IS_WIN:  # no chdir: the TUI must not hold the folder (delete would fail); children get cwd=
        clear = getattr(mx, "clear_screen", None)
        if clear:  # a clean screen for this open (no-op unless a real console)
            clear()
        with _timed("offer_git"):
            mx.offer_git()
        with _timed("offer_gh"):
            mx.offer_gh()
        if tool == DEFAULT_TOOL:
            print(mx.banner_text(str(project_path), HAS_SANDBOX))
    else:
        os.chdir(project_path)
        if IS_MAC:
            mac_offer("git")
            mac_offer("gh")
    try:
        foundry_prepare(tool, provider, model, ctx)
        if tool == DEFAULT_TOOL:
            _open_claude(project_path, model, fresh, provider, tag, ctx)
        else:
            _open_other(project_path, tool, model, fresh, provider, tag, ctx, update_answer)
    finally:
        if not IS_WIN:  # leave the folder: on the drvfs share a held cwd makes Rename and Delete fail (EACCES)
            try:
                os.chdir(Path.home())
            except OSError:
                pass
            backup_after_agent()
    return ""


SANDBOX_CLAUDE_INSTALL = "set -o pipefail; curl -fsSL https://claude.ai/install.sh | bash"


def ensure_claude(exe: str, ask=input, say=print, run=subprocess.run) -> bool:
    """Claude Code is missing at `exe`: offer the official per-user installer (it puts the binary in
    ~/.local/bin). True = installed now. Windows has mx.ensure_tool; macOS mac_ensure_tool; the sandbox asks here."""
    if IS_MAC:
        return bool(mac_ensure_tool("claude"))
    try:
        yes = ask("Claude Code is not installed. Install it now? [Y/n] ").strip().lower() in ("", "y", "yes")
    except (EOFError, KeyboardInterrupt):
        yes = False
    if not yes:
        return False
    try:
        rc = run(["bash", "-c", SANDBOX_CLAUDE_INSTALL], check=False).returncode
    except (OSError, KeyboardInterrupt) as err:
        say(f"Could not run the Claude Code installer: {err}")
        return False
    if rc or not os.access(exe, os.X_OK):
        say(f"The Claude Code install failed (exit code {rc}).")
        return False
    return True


def migrate_default_mode(home: Path | None = None, settings: dict | None = None, platform: str | None = None) -> bool:
    """Sandbox only, once (marker "default_mode_migrated" in ~/.maude/settings.json). Old bootstraps wrote
    permissions.defaultMode "bypassPermissions" into ~/.claude/settings.json, which the Web UI would keep following
    while the Settings box shows unticked. When claude_bypass is not on and defaultMode is exactly that, set it to
    "auto" (set_claude_default_mode touches only that key). Never touches ~/.claude/yolo-mode or the wrapper env.
    True = the marker was written. Never raises; a failure leaves the marker unset (retried next start)."""
    try:
        if (platform or current_platform()) != "linux-sandbox":
            return False
        st = load_settings() if settings is None else settings
        if st.get("default_mode_migrated") == 1:
            return False
        if st.get("claude_bypass") is not True:
            path = (home or Path.home()) / ".claude" / "settings.json"
            try:
                data = json.loads(_decode_state(path.read_bytes()))
            except FileNotFoundError:
                data = {}  # nothing to migrate: the marker is fine
            except (OSError, ValueError):
                return False  # corrupt or unreadable: retry next start, no marker
            perms = data.get("permissions") if isinstance(data, dict) else None
            if isinstance(perms, dict) and perms.get("defaultMode") == "bypassPermissions":
                set_claude_default_mode("auto", home)
        st = dict(st)
        st["default_mode_migrated"] = 1
        return save_settings(st)
    except Exception:
        return False


def set_claude_default_mode(mode: str, home: Path | None = None) -> None:
    """Sandbox: merge permissions.defaultMode ("auto" or "bypassPermissions") into ~/.claude/settings.json and
    touch no other key (so the Web UI and a hand-run claude follow the Settings checkbox). Atomic write. A missing
    file is created; a file that is not a JSON object is left alone (OSError says so)."""
    path = (home or Path.home()) / ".claude" / "settings.json"
    try:
        data = json.loads(_decode_state(path.read_bytes()))
    except FileNotFoundError:
        data = {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise OSError(f"{path} is not a JSON object; left unchanged")
    perms = data.get("permissions")
    if not isinstance(perms, dict):
        perms = {}
    perms["defaultMode"] = mode
    data["permissions"] = perms
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        replace_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def maude_dir() -> Path:
    """~/.maude (Path.home(): %USERPROFILE% on Windows), created with mode 0700 if missing.
    Shared by the model/tool state; credentials can move here too. Same on Linux, macOS and Windows."""
    d = STATE_DIR
    d.mkdir(mode=0o700, parents=True, exist_ok=True)  # the mode has no effect on Windows
    return d


def _decode_state(raw: bytes) -> str:
    """Tolerant text decode for state files: a UTF-16 BOM (PowerShell 5.1 `>`) is honoured, a UTF-8
    BOM is dropped, and undecodable bytes are replaced (the value then simply fails validation)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def _migrate_state(new: Path, old: Path) -> None:
    """Move the legacy ~/.maude-model|tool into ~/.maude/ (only if the new file is missing)."""
    try:
        if not new.exists() and old.exists():
            val = _decode_state(old.read_bytes())
            maude_dir()
            new.write_text(val, encoding="utf-8")
            old.unlink()
    except (OSError, ValueError):
        pass


def _read_state(path: Path, old: Path) -> str:
    _migrate_state(path, old)
    try:
        return _decode_state(path.read_bytes())
    except (OSError, ValueError):
        return ""


def _write_state(path: Path, text: str) -> None:
    try:
        maude_dir()
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass


def read_model_effort() -> tuple[str, str]:
    """Saved (model, effort) from ~/.maude/maude-model ("<model>[,<effort>]")."""
    return parse_model_pref(_read_state(MODEL_FILE, OLD_MODEL_FILE))


def _save_model_effort(model: str, effort: str) -> None:
    _write_state(MODEL_FILE, format_model_pref(model, effort))


def read_model() -> str:
    """Claude Code's saved model (maude-model): opus when nothing is saved, "auto" for an empty model field."""
    return read_model_effort()[0]


def read_agent_models() -> dict:
    """{agent: model id} last used per agent EXCEPT Claude Code (its model is in maude-model), from
    ~/.maude/agent-models.json. Corrupt file or entries -> skipped."""
    obj = _read_json(AGENT_MODELS_FILE)
    if not isinstance(obj, dict):
        return {}
    return {k: v for k, v in obj.items() if k in AGENTS and k != DEFAULT_TOOL and isinstance(v, str) and model_ok(k, v)}


def save_agent_model(agent: str, model: str) -> None:
    """Remember the model of a non-Claude agent in agent-models.json (atomic, best effort)."""
    if agent not in AGENTS or agent == DEFAULT_TOOL or not isinstance(model, str) or not model_ok(agent, model):
        return
    d = read_agent_models()
    d[agent] = model
    try:
        maude_dir()
        fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".agent-models-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2, sort_keys=True)
            replace_retry(tmp, AGENT_MODELS_FILE)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass

# ── Agents are installed and updated when the user opens them (Claude Code is updated by `maude update`) ──

def agent_update_due(stamp, now: float) -> bool:
    """Pure. True when the agent's last update check (epoch seconds, None = never) is 7 days or more ago.
    A stamp that is not a number, or lies in the future (clock change), counts as due."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp > now:
        return True
    return now - stamp >= AGENT_UPDATE_SECS


def agent_update_prompt(tool: str, stamp, now: float) -> str:
    """Pure. The question shown before an update check."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp > now:
        when = "never checked"
    else:
        n = int((now - stamp) // 86400)
        when = f"last checked {n} day{'' if n == 1 else 's'} ago"
    return f"Check for a {agent_display(tool)} update? ({when}) [Y/n] "


def read_agent_updates() -> dict:
    """~/.maude/agent-updates.json as {agent: epoch seconds}; {} when missing or corrupt."""
    try:
        d = json.loads(_decode_state(AGENT_UPDATES_FILE.read_bytes()))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(k, str)} if isinstance(d, dict) else {}


def record_agent_update(tool: str, now: float | None = None) -> None:
    """Remember that `tool` was checked now (atomic write, best effort)."""
    d = read_agent_updates()
    d[tool] = int(time.time() if now is None else now)
    try:
        maude_dir()
        fd, tmp = tempfile.mkstemp(dir=str(STATE_DIR), prefix=".agent-updates-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2, sort_keys=True)
            replace_retry(tmp, AGENT_UPDATES_FILE)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass


def agent_update_question(tool: str, now: float | None = None, installed=None) -> str | None:
    """The TUI asks the weekly update question in a dialog before it suspends. Returns the question (the
    console prompt without " [Y/n] ") when `tool` is an installed non-Claude agent whose check is due, else None.
    The lookup is the one the open path uses (sandbox which, macOS _mac_find, Windows mx.find_tool + installer
    entry). Unsure or any error: None, and the console prompt in offer_agent_update decides later."""
    if tool in (DEFAULT_TOOL, PPLX_AGENT) or updates_off():  # Perplexity CLI is part of Maude: `maude update` refreshes it
        return None
    try:
        binary = AGENT_BIN[tool]
        if installed is None:
            if IS_WIN:
                installed = INSTALL_LABEL.get(tool, tool) in getattr(mx, "TOOL_INSTALL", {}) and bool(mx.find_tool(binary))
            elif IS_MAC:
                installed = bool(_mac_find(binary))
            else:
                installed = bool(sandbox_agent_path(binary))
        now = time.time() if now is None else now
        stamp = read_agent_updates().get(tool)
        if not installed or not agent_update_due(stamp, now):
            return None
        return agent_update_prompt(tool, stamp, now).removesuffix(" [Y/n] ")
    except Exception:
        return None


def offer_agent_update(tool: str, upgrade, ask=input, say=print, now: float | None = None,
                       answer: bool | None = None) -> None:
    """Called when an installed non-Claude agent is about to start. If its last check is 7+ days ago (or never),
    ask; the time is recorded first, so a yes, a no, a failure and Ctrl+C all count as "checked" and the
    question comes back after 7 days. upgrade(tool) does the update; nothing here ever blocks opening the project.
    answer: the TUI already asked in a dialog (and recorded the time): True runs the update, False does nothing;
    None (Explorer route, --windows, old callers) keeps the console question."""
    if tool == DEFAULT_TOOL:  # Claude Code is updated by `maude update`
        return
    now = time.time() if now is None else now
    if answer is None:
        if updates_off():
            return
        stamp = read_agent_updates().get(tool)
        if not agent_update_due(stamp, now):
            return
        try:
            yes = ask(agent_update_prompt(tool, stamp, now)).strip().lower() in ("", "y", "yes")
        except (EOFError, KeyboardInterrupt):
            yes = False
        record_agent_update(tool, now)
    else:
        yes = answer
    if not yes:
        return
    try:
        upgrade(tool)
    except KeyboardInterrupt:
        say(f"{agent_display(tool)} update cancelled.")
    except Exception as err:  # backstop: a failed update never stops the project from opening
        say(f"The {agent_display(tool)} update failed: {err}")


# Sandbox: agent -> (lib file, function). The functions install the agent (and refresh its skill/config); with
# MAUDE_AGENT_UPGRADE=1 the install-if-missing ones also run again when the binary exists (an update in place).
AGENT_LIB = {"Codex": ("codex.sh", "update_codex"), "Antigravity": ("cli-tools.sh", "update_antigravity"),
             "Grok CLI": ("grok.sh", "update_grok"), "Kiro CLI": ("cli-tools.sh", "update_kiro"),
             "GitHub Copilot CLI": ("cli-tools.sh", "update_copilot"), "OpenCode": ("opencode.sh", "update_opencode"),
             "Crush": ("cli-tools.sh", "update_crush")}


def sandbox_agent_run(tool: str, say=print, run=subprocess.run) -> bool:
    """Install or update one agent inside the sandbox with its lib function, same time limit as `maude update`
    (MAUDE_PKG_TIMEOUT, default 300 s). True = the function succeeded. Prints why on failure."""
    lib, fn = AGENT_LIB[tool]
    libdir = Path.home() / ".local" / "lib" / "maude"
    if not (libdir / lib).is_file():
        say(f"{agent_display(tool)}: {libdir / lib} is missing; run 'maude update' once.")
        return False
    script = f'. "{libdir}/llm-mode.sh" 2>/dev/null; . "{libdir}/{lib}" && {fn}'
    try:
        limit = int(os.environ.get("MAUDE_PKG_TIMEOUT", "300"))
    except ValueError:
        limit = 300
    env = {**os.environ, "MAUDE_AGENT_UPGRADE": "1"}
    say(f"Working on {agent_display(tool)} (up to {limit} s)...")
    try:
        r = run(["timeout", "-k", "10", str(limit), "bash", "-c", script], env=env, stdout=subprocess.PIPE, text=True)
    except OSError as err:
        say(f"Could not run the {agent_display(tool)} installer: {err}")
        return False
    for line in (r.stdout or "").splitlines():
        if line.strip():
            say("  " + line.strip())
    if r.returncode in (124, 137):
        say(f"The {agent_display(tool)} install timed out after {limit} s.")
    elif r.returncode:
        say(f"The {agent_display(tool)} install or update failed (exit code {r.returncode}).")
    return r.returncode == 0


def sandbox_install_agent(tool: str, ask=input, say=print, run=sandbox_agent_run) -> bool:
    """The agent's command is missing in the sandbox: offer to install it. True = installed (and counted as
    just checked). False = declined or failed (the reason was printed)."""
    try:
        yes = ask(f"{agent_display(tool)} is not installed. Install it now? [Y/n] ").strip().lower() in ("", "y", "yes")
    except (EOFError, KeyboardInterrupt):
        yes = False
    if not yes:
        return False
    if not run(tool, say=say):
        return False
    record_agent_update(tool)
    return True


# ── Perplexity CLI: light/perplexity-tui.py, Maude's own chat TUI ──
# It lives next to maude.py (sandbox ~/.local/bin, macOS wherever maude.py is), `maude update` and a first use
# fetch it, and maude.exe bundles it (it is run by the exe itself: `maude.exe --perplexity-tui`).
PPLX_URL = UPDATE_URL.rsplit("/", 1)[0] + "/" + PPLX_SCRIPT


def pplx_tui_path() -> Path:
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", "")) / PPLX_SCRIPT
    return Path(__file__).resolve().parent / PPLX_SCRIPT


def pplx_prefix() -> list[str]:
    """The command that runs the chat TUI with the same Python that runs maude.py (the exe itself when frozen)."""
    return [sys.executable, "--perplexity-tui"] if FROZEN else [sys.executable, str(pplx_tui_path())]


def valid_pplx_tui(data: bytes, filename: str) -> bool:
    try:
        if len(data) < 2_000 or not data.startswith(b"#!/usr/bin/env python3") or b"def main" not in data:
            return False
        compile(data, filename, "exec")
        return True
    except Exception:
        return False


def fetch_pplx_tui(target: Path, say=print, urlopen=urllib.request.urlopen, validate=None) -> bool:
    """Download perplexity-tui.py to target: validated (static checks, then a subprocess import), then moved into
    place; a failure keeps the old file. True = the file is there and valid."""
    validate = validate or import_check_update
    tmp = target.with_name(target.name + ".new")
    try:
        with urlopen(f"{PPLX_URL}?cache={int(time.time())}", timeout=20) as resp:
            data = resp.read()
        if not valid_pplx_tui(data, str(target)):
            say("The downloaded perplexity-tui.py failed validation; keeping the current version.")
            return False
        tmp.write_bytes(data)
        why = validate(str(tmp))
        if why:
            say(f"The downloaded perplexity-tui.py failed validation ({why}); keeping the current version.")
            return False
        tmp.replace(target)
        return True
    except Exception as err:
        say(f"Could not fetch perplexity-tui.py: {err}")
        return False
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def ensure_pplx_tui(say=print) -> str:
    """The path of the chat TUI, fetching it when missing; "" (with the reason said) when it cannot be run."""
    path = pplx_tui_path()
    if path.is_file():
        return str(path)
    if FROZEN:
        say("This maude.exe has no Perplexity CLI inside. Update Maude (Settings > Update Maude) and try again.")
        return ""
    say("Fetching the Perplexity CLI...")
    return str(path) if fetch_pplx_tui(path, say) and path.is_file() else ""


def recall_model(agent: str) -> str:
    """The model last chosen for an agent ("" = none): Claude Code's from maude-model, the others' from
    agent-models.json."""
    return read_model() if agent == DEFAULT_TOOL else read_agent_models().get(agent, "")


def remember_model(agent: str, model: str) -> None:
    """Persist the user's model choice for an agent (the right file for it)."""
    if agent == DEFAULT_TOOL:
        save_model(model)
    else:
        save_agent_model(agent, model)


def save_model(name: str) -> None:
    """Save Claude Code's model (maude-model): an alias, a claude-* id or auto. Other agents: save_agent_model."""
    if name == MODEL_AUTO or claude_model_ok(name):
        _save_model_effort(name, "")  # an old ",<effort>" suffix is dropped


def read_tool() -> str:
    """Return the user's saved AI tool, or the default."""
    t = _read_state(TOOL_FILE, OLD_TOOL_FILE).strip()
    return t if t in AI_TOOLS else DEFAULT_TOOL


def save_tool(name: str) -> None:
    if name in AI_TOOLS:
        _write_state(TOOL_FILE, name)


def feature_cell(feats: str, tag: str | None, split: bool = True) -> str:
    """Features column text: the project's features plus its tag as one more feature (Work shows nothing, Home shows
    Home, no tag shows Untagged so the user sees it still needs a choice), joined with ", "."""
    extra = {"home": "Home", "work": ""}.get(tag, "Untagged") if split else ""
    return ", ".join(x for x in (feats, extra) if x)


def features(github: bool, outside: bool) -> str:
    return mx.features(github, outside and HAS_SANDBOX) if IS_WIN else "GitHub" if github else ""


def _leave_cwd(path: Path) -> None:
    """Our own cwd inside `path` blocks a rename or move on drvfs/NTFS (EACCES): go home first."""
    try:
        if Path.cwd().resolve().is_relative_to(path.resolve()):
            os.chdir(Path.home())
    except OSError:
        pass


def soft_delete(project_path: Path) -> Path:
    """Move project to .deleted/ and forget its Home/Work record. An older deleted copy is never touched: the new
    one then gets a time stamp in its name. Returns where the folder went."""
    if DELETED_DIR.is_symlink() or getattr(os.path, "isjunction", lambda p: False)(DELETED_DIR):
        raise OSError(f"{DELETED_DIR} is a link. Remove the link, then delete again.")
    _leave_cwd(project_path)
    DELETED_DIR.mkdir(parents=True, exist_ok=True)
    dest = DELETED_DIR / project_path.name
    if os.path.lexists(dest):
        stamped = f"{project_path.name}.{time.strftime('%Y%m%d-%H%M%S')}"
        dest, n = DELETED_DIR / stamped, 1
        while os.path.lexists(dest):
            n += 1
            dest = DELETED_DIR / f"{stamped}-{n}"
    shutil.move(str(project_path), dest)
    forget_project(project_path)
    return dest


# ── Git Setup Wizard helpers ──────────────────────────────────────────────

SSH_KEY_PATH = Path.home() / ".ssh" / "id_ed25519"

# ── Native (Windows/macOS) Git, SSH and commit-signing helpers ─────────────
# ONE SSH stack per native platform, never mixed: the OS's own OpenSSH. Windows: C:\Windows\System32\
# OpenSSH (ssh, ssh-keygen, ssh-add; its ssh-agent is a Windows service we only detect, never
# start: enabling it needs admin). macOS: /usr/bin (Apple's agent + keychain). MinGit ships no
# ssh-keygen and its MSYS ssh-agent cannot talk to Windows OpenSSH, so it is not used for keys.
# Commit signing is SSH signing (gpg.format ssh), never gpg, on Windows/macOS; the sandbox keeps gpg.

MAC_NO_GIT = "/nonexistent/git"  # subprocess raises FileNotFoundError, like a missing git on Windows


def git_exe() -> str:
    """git binary for subprocess calls: the offered/installed one natively, plain "git" in the sandbox."""
    if not is_native():
        return "git"
    found = plat_tool("git")
    if IS_MAC and not found:  # never the bare name: that would run Apple's stub (install dialog)
        return MAC_NO_GIT
    return found or "git"


def gh_exe() -> str | None:
    """gh binary, or None when it is not installed."""
    return plat_tool("gh") if is_native() else shutil.which("gh")


def ssh_tool(name: str, platform: str | None = None, env=None, exists=os.path.exists) -> str:
    """Path of an OpenSSH tool ("ssh", "ssh-keygen", "ssh-add", "ssh-agent") for the platform's
    one SSH stack. Sandbox: the bare name (unchanged behaviour)."""
    import ntpath
    platform = platform or current_platform()
    env = os.environ if env is None else env
    if platform == "windows":
        root = env.get("SystemRoot") or env.get("windir") or "C:\\Windows"
        p = ntpath.join(root, "System32", "OpenSSH", name + ".exe")
        return p  # always the System32 path: never fall back to a bare name that PATH could resolve to an MSYS tool
    if platform == "macos":
        p = "/usr/bin/" + name
        return p if exists(p) else name
    return name


def _fwd(p: str) -> str:
    """Forward-slash form: git runs GIT_SSH_COMMAND through sh and reads config values itself."""
    return p.replace("\\", "/")


def git_ssh_command(platform: str | None = None, ssh: str | None = None) -> str:
    """GIT_SSH_COMMAND for pushes: batch mode, so a bad SSH state fails fast instead of prompting."""
    platform = platform or current_platform()
    opts = "-o BatchMode=yes -o StrictHostKeyChecking=accept-new"
    if platform == "linux-sandbox":
        return "ssh " + opts
    exe = _fwd(ssh or ssh_tool("ssh", platform))
    if " " in exe:
        exe = f'"{exe}"'
    return f"{exe} {opts}"


ASKPASS_ENV_VAR = "MAUDE_ASKPASS_PW"


def askpass_script(platform: str | None = None) -> tuple[str, str]:
    """(file suffix, text) of a static SSH_ASKPASS helper that prints $MAUDE_ASKPASS_PW. The
    passphrase travels in the child's environment only, never on disk. Windows: a .cmd with delayed
    expansion, so &, |, %, ^ in the passphrase are not interpreted by cmd."""
    if (platform or current_platform()) == "windows":
        return ".cmd", "@echo off\r\nsetlocal EnableDelayedExpansion\r\necho(!" + ASKPASS_ENV_VAR + "!\r\n"
    return ".sh", "#!/bin/sh\nprintf '%s' \"$" + ASKPASS_ENV_VAR + "\"\n"


def askpass_env(script_path: str, passphrase: str, base_env=None) -> dict:
    """Environment that makes ssh/ssh-add read the passphrase from the askpass helper."""
    env = dict(os.environ if base_env is None else base_env)
    env["SSH_ASKPASS"] = script_path
    env["SSH_ASKPASS_REQUIRE"] = "force"     # OpenSSH 8.4+
    env.setdefault("DISPLAY", ":0")          # older OpenSSH still wants it
    env[ASKPASS_ENV_VAR] = passphrase
    return env


def make_askpass(platform: str | None = None) -> str:
    """Write the static askpass helper to a temp file and return its path (caller unlinks it)."""
    suffix, text = askpass_script(platform)
    fd, path = tempfile.mkstemp(prefix="maude-askpass-", suffix=suffix)
    with os.fdopen(fd, "w", newline="") as f:
        f.write(text)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def ssh_add_args(key_path: str, platform: str | None = None, ssh_add: str | None = None) -> list:
    """ssh-add command line. macOS also stores the passphrase in the login keychain."""
    platform = platform or current_platform()
    cmd = [ssh_add or ssh_tool("ssh-add", platform)]
    if platform == "macos":
        cmd.append("--apple-use-keychain")
    return cmd + [str(key_path)]


def ssh_signing_config(pub_path: str, platform: str | None = None, env=None, exists=os.path.exists) -> list:
    """(key, value) pairs for `git config --global`: SSH commit signing with the key's .pub file
    (ssh-keygen falls back to the matching private key file when the agent does not have it).
    gpg.ssh.program pins ssh-keygen to the platform's one stack: git would otherwise pick
    whatever ssh-keygen is first on PATH (MinGit has none, Git for Windows has an MSYS one)."""
    platform = platform or current_platform()
    pairs = [("gpg.format", "ssh"), ("user.signingkey", _fwd(str(pub_path))), ("commit.gpgsign", "true")]
    keygen = ssh_tool("ssh-keygen", platform, env, exists)
    if keygen != "ssh-keygen":
        pairs.append(("gpg.ssh.program", _fwd(keygen)))
    return pairs


def signing_conflict(pub_path: str, get=None) -> str:
    """Reason why an existing signing setup must be left alone, or "". Never overwrite another
    key, another format, or signing with a default GPG key."""
    get = get or git_config_get
    ours = _fwd(str(pub_path))
    fmt, key, gs = get("gpg.format"), get("user.signingkey"), get("commit.gpgsign").lower()
    if key and fmt not in ("", "ssh"):
        return f"user.signingkey is already set ({key}) with gpg.format {fmt}"
    if key and key != ours:
        return f"user.signingkey is already set to another key ({key})"
    if not key and gs == "true":
        return "commit.gpgsign is already on with your default signing key"
    return ""


def apply_ssh_signing(pub_path: str, get=None, set_=None, platform: str | None = None, env=None,
                      exists=os.path.exists) -> list:
    """Set the SSH signing config unless the user already has a different signing setup (then
    nothing is touched and [] is returned; see signing_conflict). Returns the pairs that were set."""
    get = get or git_config_get
    set_ = set_ or git_config_set
    if signing_conflict(pub_path, get):
        return []
    pairs = ssh_signing_config(pub_path, platform, env, exists)
    for k, v in pairs:
        set_(k, v)
    return pairs


def ssh_command_pair(get=None, platform: str | None = None, env=None, git_path: str = "", exists=os.path.exists):
    """(core.sshCommand, value) for Windows or None. Needed only with MinGit (it would use its own
    MSYS ssh, which cannot reach the Windows agent). Skipped when the user has core.sshCommand, when
    GIT_SSH / GIT_SSH_COMMAND is set, or when git is not MinGit (Git for Windows brings its own ssh)."""
    get = get or git_config_get
    platform = platform or current_platform()
    env = os.environ if env is None else env
    if platform != "windows" or get("core.sshCommand") or env.get("GIT_SSH") or env.get("GIT_SSH_COMMAND"):
        return None
    if "mingit" not in git_path.lower():
        return None
    ssh = _fwd(ssh_tool("ssh", platform, env, exists))
    return ("core.sshCommand", f'"{ssh}"' if " " in ssh else ssh)


def apply_ssh_command(get=None, set_=None, platform: str | None = None, env=None, git_path: str = "",
                      exists=os.path.exists):
    """Set core.sshCommand when ssh_command_pair says so. Independent of commit signing."""
    pair = ssh_command_pair(get, platform, env, git_path, exists)
    if pair:
        (set_ or git_config_set)(*pair)
    return pair


def parse_ssh_version(text: str):
    """(major, minor) from `ssh -V` output ("OpenSSH_for_Windows_9.5p2, ..." / "OpenSSH_9.6p1 ..."), or None."""
    m = re.search(r"OpenSSH_(?:for_Windows_)?(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


OPENSSH_MISSING_MSG = ("The OpenSSH client is not installed. Install the OpenSSH Client optional feature "
                       "(Settings > System > Optional features), then try again.")


def openssh_available(platform: str | None = None, env=None, exists=os.path.exists) -> bool:
    """True when the platform's one SSH stack (ssh-keygen, ssh, ssh-add) is there. Sandbox: always."""
    platform = platform or current_platform()
    if platform == "linux-sandbox":
        return True
    return all(exists(ssh_tool(n, platform, env, exists)) for n in ("ssh-keygen", "ssh", "ssh-add"))


def askpass_unsupported_reason(version) -> str:
    """Message when this OpenSSH cannot take a passphrase through SSH_ASKPASS_REQUIRE (needs 8.4+), else ""."""
    if version and version < (8, 4):
        return (f"OpenSSH {version[0]}.{version[1]} is older than 8.4 and cannot take a passphrase "
                "non-interactively. Update OpenSSH (Windows: Settings > System > Optional features) "
                "or use a key without a passphrase.")
    return ""


def ssh_version_now() -> tuple | None:
    """Installed OpenSSH (major, minor) via `ssh -V`, or None when unknown."""
    try:
        r = subprocess.run([ssh_tool("ssh"), "-V"], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return parse_ssh_version(r.stderr + r.stdout)


def kill_proc_tree(p) -> None:
    """Kill a process and its children (Windows: taskkill /T from System32, as maude_exe does; POSIX:
    the whole process group, so the child must have been started with start_new_session=True)."""
    if os.name != "nt":
        try:
            os.killpg(p.pid, 9)
        except Exception:
            pass
    else:
        try:
            tk = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
            subprocess.run([tk, "/T", "/F", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
    try:
        p.kill()
    except Exception:
        pass


def run_capture(cmd: list, timeout: float, env=None):
    """Run cmd with stdin closed and stdout/stderr in temp files (a pipe held by a grandchild would
    block us). On timeout the whole process tree is killed. Returns (returncode or None, output)."""
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                             start_new_session=(os.name != "nt"))
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_proc_tree(p)
            try:
                p.wait(timeout=5)
            except Exception:
                pass
            rc = None
        out.seek(0)
        return rc, out.read().decode("utf-8", "replace").strip()


def signing_roundtrip(pub_path: str, timeout: float = 8, platform: str | None = None) -> tuple[bool, str]:
    """Sign a temp file exactly as git will (`ssh-keygen -Y sign -n git -f <pub>`), without any prompt:
    stdin closed, an askpass that answers with an empty passphrase (so an encrypted key that no agent
    holds fails at once instead of hanging every `git commit`), a short timeout that kills the tree."""
    platform = platform or current_platform()
    keygen = ssh_tool("ssh-keygen", platform)
    if not os.path.exists(keygen):
        return False, OPENSSH_MISSING_MSG if platform == "windows" else "ssh-keygen was not found."
    d = tempfile.mkdtemp(prefix="maude-sign-")
    askpass = None
    try:
        data = os.path.join(d, "data.txt")
        with open(data, "w") as f:
            f.write("maude signing test\n")
        askpass = make_askpass(platform)
        env = askpass_env(askpass, "")
        rc, out = run_capture([keygen, "-Y", "sign", "-n", "git", "-f", str(pub_path), data], timeout, env)
        if rc is None:
            return False, "signing did not finish (the key probably needs a passphrase that no agent holds)"
        if rc == 0 and os.path.exists(data + ".sig"):
            return True, "signing works"
        low = out.lower()
        if "passphrase" in low or "incorrect" in low or "agent" in low:
            return False, "the key has a passphrase and no ssh-agent holds it"
        return False, (out.splitlines()[-1] if out else f"ssh-keygen exited with {rc}")
    except OSError as err:
        return False, str(err)
    finally:
        if askpass:
            try:
                os.unlink(askpass)
            except OSError:
                pass
        shutil.rmtree(d, ignore_errors=True)


def active_ssh_key() -> Path:
    """The key actually in use: ~/.ssh/id_ed25519, else id_rsa when only that exists."""
    found = existing_ssh_key()
    return Path(found) if found else SSH_KEY_PATH


def push_guard_key() -> Path:
    """Key the push guard checks: the sandbox keeps id_ed25519 exactly as before (its unlock screen
    only handles that file); natively the key actually in use, id_rsa included."""
    return active_ssh_key() if is_native() else SSH_KEY_PATH


def _norm_cmd(s: str) -> str:
    """Comparable form of a command path: no quotes, forward slashes, lower case."""
    return s.strip().strip('"').replace("\\", "/").lower()


def push_ssh_env(env=None, core_ssh_command: str = "", platform: str | None = None, exists=os.path.exists) -> dict:
    """GIT_SSH_COMMAND to force for a push. Sandbox: always (unchanged). Native: not when the user set
    GIT_SSH / GIT_SSH_COMMAND or has a core.sshCommand of their own. A core.sshCommand that is just
    our own (the plain System32 ssh written by apply_ssh_command) does not count as the user's: it
    would drop BatchMode/accept-new and an unknown host key would hang the push, so it is still forced."""
    platform = platform or current_platform()
    env = os.environ if env is None else env
    if platform != "linux-sandbox":
        own = _norm_cmd(ssh_tool("ssh", platform, env, exists))
        theirs = core_ssh_command and _norm_cmd(core_ssh_command) != own
        if env.get("GIT_SSH") or env.get("GIT_SSH_COMMAND") or theirs:
            return {}
    return {"GIT_SSH_COMMAND": git_ssh_command(platform)}


def git_config_effective(project: str, key: str) -> str:
    """`git -C <project> config --get <key>`: the value git really uses (local, global, system)."""
    try:
        r = subprocess.run([git_exe(), "-C", str(project), "config", "--get", key],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (subprocess.TimeoutExpired, OSError):
        return ""

def mac_load_keychain() -> None:
    """macOS: load keys stored in the login keychain into the agent (after a restart the agent is empty)."""
    if not IS_MAC:
        return
    try:
        subprocess.run([ssh_tool("ssh-add"), "--apple-load-keychain"], capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        pass

GH_SIGNING_SCOPE = "admin:ssh_signing_key"   # needed by `gh ssh-key add --type signing`


def gh_login_scopes(platform: str | None = None) -> str:
    """Extra OAuth scope the wizard asks gh for: GPG key upload in the sandbox, SSH signing key natively."""
    return "write:gpg_key" if (platform or current_platform()) == "linux-sandbox" else GH_SIGNING_SCOPE


def gh_login_cmd(gh: str, platform: str | None = None) -> list:
    platform = platform or current_platform()
    cmd = [gh, "auth", "login", "--hostname", "github.com", "--git-protocol", "ssh", "--web",
           "--scopes", gh_login_scopes(platform)]
    if platform != "linux-sandbox":
        cmd.append("--skip-ssh-key")  # step 2 handles the auth key; no pub-file shuffling needed
    return cmd


def gh_refresh_cmd(gh: str) -> list:
    """Add the signing-key scope to an already authenticated gh (no new login needed)."""
    return [gh, "auth", "refresh", "-h", "github.com", "-s", GH_SIGNING_SCOPE]


MAC_SSH_CONFIG_BLOCK = (
    "\n# Added by Maude: keep the key in the macOS agent and keychain\n"
    "Host *\n"
    "    IgnoreUnknown UseKeychain\n"
    "    AddKeysToAgent yes\n"
    "    UseKeychain yes\n"
)


def ensure_mac_ssh_config(config_path: Path) -> bool:
    """Append AddKeysToAgent/UseKeychain to ~/.ssh/config unless the file already sets either.
    Returns True when the file was changed."""
    try:
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    except (OSError, UnicodeDecodeError):
        return False
    low = text.lower()
    if "usekeychain" in low or "addkeystoagent" in low:
        return False
    try:
        config_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(config_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(MAC_SSH_CONFIG_BLOCK if text else MAC_SSH_CONFIG_BLOCK.lstrip("\n"))
        os.chmod(config_path, 0o600)
    except OSError:
        return False
    return True


def git_config_get(key: str) -> str:
    """Return `git config --global <key>` or empty string."""
    try:
        r = subprocess.run(
            [git_exe(), "config", "--global", key],
            capture_output=True, text=True, timeout=5,
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def git_config_set(key: str, value: str) -> None:
    """Set `git config --global <key> <value>`. Silent on failure."""
    try:
        subprocess.run(
            [git_exe(), "config", "--global", key, value],
            check=False, timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass


def fetch_github_user(username: str, timeout: int = 8) -> dict | None:
    """Fetch a user's public profile from the GitHub API.

    Returns dict with keys: login, name, email, html_url. Returns None
    on 404 or any other error.
    """
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", username):
        return None
    url = f"https://api.github.com/users/{username}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        login = data.get("login", username)
        # GitHub may hide the email; fall back to the GitHub-recommended
        # noreply form so the user always gets a usable git author email.
        if data.get("email"):
            email = data["email"]
        elif data.get("id"):
            email = f"{data['id']}+{login}@users.noreply.github.com"
        else:
            email = f"{login}@users.noreply.github.com"
        return {
            "login": login,
            "name":  data.get("name") or login,
            "email": email,
            "html_url": data.get("html_url", f"https://github.com/{login}"),
        }
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, json.JSONDecodeError):
        return None


def existing_ssh_key() -> str | None:
    """Return path to an existing SSH key (prefer ed25519), else None."""
    candidates = [
        Path.home() / ".ssh" / "id_ed25519",
        Path.home() / ".ssh" / "id_rsa",
    ]
    for p in candidates:
        if p.exists() and (p.with_suffix(".pub")).exists():
            return str(p)
    return None


def generate_ssh_key(passphrase: str, comment: str) -> tuple[bool, str]:
    """Generate an ed25519 SSH key at ~/.ssh/id_ed25519.

    Returns (ok, message). Refuses to overwrite if the key already exists.
    """
    if not openssh_available():
        return False, OPENSSH_MISSING_MSG
    SSH_KEY_PATH.parent.mkdir(mode=0o700, exist_ok=True)
    if SSH_KEY_PATH.exists():
        return False, f"{SSH_KEY_PATH} already exists; refusing to overwrite."
    try:
        subprocess.run(
            [ssh_tool("ssh-keygen"), "-t", "ed25519", "-C", comment,
             "-f", str(SSH_KEY_PATH), "-N", passphrase],
            check=True, capture_output=True, text=True, timeout=30,
        )
        try:  # no-op on Windows (ssh-keygen sets the ACL itself)
            SSH_KEY_PATH.chmod(0o600)
            SSH_KEY_PATH.with_suffix(".pub").chmod(0o644)
        except OSError:
            pass
        return True, "SSH key generated."
    except subprocess.CalledProcessError as err:
        return False, f"ssh-keygen failed: {err.stderr or err}"
    except (subprocess.TimeoutExpired, FileNotFoundError) as err:
        return False, str(err)


def read_ssh_pubkey(key_path: str) -> str:
    """Read the public key file matching `key_path`."""
    pub = Path(key_path).with_suffix(".pub")
    try:
        return pub.read_text().strip()
    except OSError:
        return ""


def verify_ssh_github(passphrase: str = "", timeout: int = 15) -> tuple[bool, str]:
    """Run `ssh -T git@github.com` and check for a successful auth line.

    If `passphrase` is provided, feeds it via SSH_ASKPASS so a
    passphrase-protected key can be unlocked without an interactive
    prompt (ssh would otherwise hang or — with BatchMode=yes — refuse
    to read the key and fall back to "Permission denied").
    """
    env = os.environ.copy()
    askpass_path: str | None = None

    if passphrase and is_native():
        why = askpass_unsupported_reason(ssh_version_now())
        if why:
            return False, why
        # Static helper script; the passphrase goes through the environment, never to disk.
        askpass_path = make_askpass()
        env = askpass_env(askpass_path, passphrase, env)
    elif passphrase:
        # Write a tiny shell script that prints the passphrase to stdout.
        fd, askpass_path = tempfile.mkstemp(prefix="maude-askpass-", suffix=".sh")
        with os.fdopen(fd, "w") as f:
            f.write("#!/bin/sh\n")
            f.write(f"printf '%s' {shlex.quote(passphrase)}\n")
        os.chmod(askpass_path, 0o700)
        env["SSH_ASKPASS"] = askpass_path
        env["SSH_ASKPASS_REQUIRE"] = "force"     # OpenSSH 8.4+
        env.setdefault("DISPLAY", ":0")          # older OpenSSH still needs this

    cmd = [ssh_tool("ssh"), "-T",
           "-o", "StrictHostKeyChecking=accept-new",
           "-o", "IdentitiesOnly=yes",
           "-i", str(SSH_KEY_PATH),
           "git@github.com"]
    if not passphrase:
        # Without a passphrase, fail fast instead of prompting.
        cmd[2:2] = ["-o", "BatchMode=yes"]

    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            env=env, stdin=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as err:
        return False, str(err)
    finally:
        if askpass_path:
            try:
                os.unlink(askpass_path)
            except OSError:
                pass

    output = (r.stdout + r.stderr).strip()
    # GitHub returns exit code 1 even on successful auth, with this message.
    if "successfully authenticated" in output.lower():
        return True, output
    return False, output or "no response from GitHub"


def ssh_key_has_passphrase(key_path: Path) -> bool:
    """True if the key file is encrypted (passphrase required to use)."""
    try:
        r = subprocess.run(
            [ssh_tool("ssh-keygen"), "-y", "-f", str(key_path), "-P", ""],
            capture_output=True, text=True, timeout=5,
        )
    except FileNotFoundError:
        return is_native()  # native: no ssh-keygen = cannot use the key; never report "unencrypted"
    except subprocess.TimeoutExpired:
        return False
    return r.returncode != 0


def ssh_key_in_agent(key_path: Path) -> bool:
    """True if the running ssh-agent already has this key loaded."""
    pub = key_path.with_suffix(".pub")
    try:
        key_blob = pub.read_text().strip().split()[1]
    except (OSError, IndexError):
        return False
    try:
        r = subprocess.run(
            [ssh_tool("ssh-add"), "-L"], capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return r.returncode == 0 and key_blob in r.stdout


def ssh_agent_running() -> bool:
    """True if SSH_AUTH_SOCK points at a usable agent (Windows: if the OpenSSH ssh-agent service answers)."""
    win = current_platform() == "windows"
    if not win and not os.environ.get("SSH_AUTH_SOCK"):
        return False  # Windows has no SSH_AUTH_SOCK: its agent is a named pipe
    try:
        r = subprocess.run(
            [ssh_tool("ssh-add"), "-l"], capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    if win:  # the service is disabled by default; the error text differs between builds
        low = (r.stdout + r.stderr).lower()
        if "error connecting" in low or "could not open a connection" in low:
            return False
    # Exit codes: 0 = keys loaded, 1 = no keys, 2 = no agent.
    return r.returncode != 2


def ensure_ssh_agent() -> bool:
    """Start an ssh-agent if none is running and import SSH_AUTH_SOCK /
    SSH_AGENT_PID into os.environ so subsequent ssh-add / git push
    can use it. No-op if an agent is already reachable. Returns True
    on success. Windows: only detects the OpenSSH ssh-agent service (starting it needs admin)."""
    if ssh_agent_running():
        return True
    if current_platform() == "windows":
        return False
    agent = ssh_tool("ssh-agent")
    if not (shutil.which(agent) or (os.path.isabs(agent) and os.path.exists(agent))):
        return False
    try:
        r = subprocess.run(
            [agent, "-s"], capture_output=True, text=True, timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    if r.returncode != 0:
        return False
    # ssh-agent -s prints lines like:
    #   SSH_AUTH_SOCK=/tmp/...; export SSH_AUTH_SOCK;
    #   SSH_AGENT_PID=12345; export SSH_AGENT_PID;
    for line in r.stdout.splitlines():
        m = re.match(r"^([A-Z_]+)=([^;]+);", line)
        if m:
            os.environ[m.group(1)] = m.group(2)
    return ssh_agent_running()


def ssh_add_with_passphrase(key_path: Path, passphrase: str) -> tuple[bool, str]:
    """Add the key to ssh-agent using SSH_ASKPASS to feed `passphrase`."""
    if not key_path.exists():
        return False, f"key not found: {key_path}"
    if is_native():
        if not openssh_available():
            return False, OPENSSH_MISSING_MSG
        if passphrase:
            why = askpass_unsupported_reason(ssh_version_now())
            if why:
                return False, why
        askpass = make_askpass()  # static helper; the passphrase is in the child's environment only
        try:
            env = askpass_env(askpass, passphrase)
            cmd = ssh_add_args(str(key_path))
            rc, out = run_capture(cmd, 5, env)  # 5 s: a wrong passphrase must not freeze the UI; kills the tree
            if rc not in (None, 0) and "--apple-use-keychain" in cmd and any(s in out.lower() for s in ("apple-use-keychain", "illegal option", "unknown option")):
                rc, out = run_capture([cmd[0], str(key_path)], 5, env)  # old macOS: no such flag
            if rc is None:
                return False, "ssh-add did not finish: wrong passphrase?"
            return rc == 0, out
        except OSError as err:
            return False, str(err)
        finally:
            try:
                os.unlink(askpass)
            except OSError:
                pass
    fd, askpass = tempfile.mkstemp(prefix="maude-askpass-", suffix=".sh")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("#!/bin/sh\n")
            f.write(f"printf '%s' {shlex.quote(passphrase)}\n")
        os.chmod(askpass, 0o700)
        env = os.environ.copy()
        env["SSH_ASKPASS"] = askpass
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env.setdefault("DISPLAY", ":0")
        r = subprocess.run(
            ["ssh-add", str(key_path)],
            env=env, capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=30,
        )
        ok = r.returncode == 0
        return ok, (r.stdout + r.stderr).strip()
    finally:
        try:
            os.unlink(askpass)
        except OSError:
            pass


def gh_is_authed() -> bool:
    """True if `gh auth status` reports a logged-in user."""
    gh = gh_exe()
    if not gh:
        return False
    try:
        r = subprocess.run(
            [gh, "auth", "status"], capture_output=True, text=True, timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return r.returncode == 0


def classify_gh_key_failure(kind: str, out: str) -> tuple[bool, str]:
    """(ok, message) for a failed `gh <kind> add`. GPG keys: unchanged ("already"/"duplicate" = ok).
    SSH keys: gh itself prints "already exists on your account" with exit 0, so a failure is never ok; GitHub's "key is already in use" means
    ANOTHER account holds the key, which is not a success."""
    low = out.lower()
    if kind == "gpg-key":
        if "already" in low or "duplicate" in low:
            return True, "already on GitHub"
        return False, out or "upload failed"
    if "in use" in low:
        return False, ("This SSH key is already registered on another GitHub account (a key can belong "
                       "to one account only). Generate a new key or remove it there first.")
    return False, out or "upload failed"


def gh_upload_key(kind: str, armored: str, title: str) -> tuple[bool, str]:
    """Upload an SSH or GPG public key via gh CLI.

    `kind` is "ssh-key", "gpg-key" or "ssh-signing-key" (an SSH key
    registered for commit signing; needs the admin:ssh_signing_key scope).
    Returns (ok, message). If the key is already on the account, that's
    treated as success.
    """
    gh = gh_exe()
    if not gh:
        return False, "gh is not installed"
    if kind == "ssh-signing-key":
        cmd = [gh, "ssh-key", "add", "-", "--type", "signing", "--title", title]
    else:
        cmd = [gh, kind, "add", "-", "--title", title]
    try:
        r = subprocess.run(
            cmd, input=armored, text=True, capture_output=True, timeout=20,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as err:
        return False, str(err)
    out = (r.stdout + r.stderr).strip()
    if r.returncode == 0:
        return True, out or "uploaded"
    return classify_gh_key_failure(kind, out)


def existing_gpg_key(email: str) -> str | None:
    """Return the long key-id of a secret GPG key matching `email`, or None."""
    if not email:
        return None
    try:
        r = subprocess.run(
            ["gpg", "--list-secret-keys", "--keyid-format=long", email],
            capture_output=True, text=True, timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.splitlines():
        line = line.strip()
        if line.startswith(("sec", "ssb")):
            # Format:  sec   ed25519/ABCD1234EF567890 2026-…
            parts = line.split()
            if len(parts) >= 2 and "/" in parts[1]:
                return parts[1].split("/", 1)[1]
    return None


def generate_gpg_key(name: str, email: str, passphrase: str) -> tuple[str | None, str]:
    """Generate an ed25519 GPG key (with cv25519 subkey) for signing.

    Returns (key_id, message). key_id is None on failure.
    """
    batch = (
        "%echo Generating Maude signing key\n"
        "Key-Type: EDDSA\n"
        "Key-Curve: ed25519\n"
        "Key-Usage: sign\n"
        "Subkey-Type: ECDH\n"
        "Subkey-Curve: cv25519\n"
        "Subkey-Usage: encrypt\n"
        f"Name-Real: {name}\n"
        f"Name-Email: {email}\n"
        "Expire-Date: 0\n"
        f"{'Passphrase: ' + passphrase if passphrase else '%no-protection'}\n"
        "%commit\n"
        "%echo done\n"
    )
    try:
        subprocess.run(
            ["gpg", "--batch", "--pinentry-mode", "loopback", "--gen-key"],
            input=batch, text=True, capture_output=True,
            check=True, timeout=120,
        )
    except subprocess.CalledProcessError as err:
        return None, f"gpg --gen-key failed: {err.stderr or err}"
    except (subprocess.TimeoutExpired, FileNotFoundError) as err:
        return None, str(err)
    key_id = existing_gpg_key(email)
    if not key_id:
        return None, "gpg succeeded but the new key was not found."
    return key_id, "GPG key generated."


def export_gpg_pubkey(key_id: str) -> str:
    """Return the ASCII-armored public key for `key_id`."""
    try:
        r = subprocess.run(
            ["gpg", "--armor", "--export", key_id],
            capture_output=True, text=True, timeout=10,
        )
        return r.stdout if r.returncode == 0 else ""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def verify_gpg_signing(key_id: str, passphrase: str) -> tuple[bool, str]:
    """Sign a temp string with `key_id` to confirm signing works end-to-end."""
    cmd = ["gpg", "--batch", "--pinentry-mode", "loopback", "-u", key_id,
           "--clearsign", "--output", "-"]
    if passphrase:
        cmd[3:3] = ["--passphrase", passphrase]
    try:
        r = subprocess.run(
            cmd, input="maude-git-setup-test\n", text=True,
            capture_output=True, timeout=15,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as err:
        return False, str(err)
    if r.returncode == 0 and "BEGIN PGP SIGNATURE" in r.stdout:
        return True, "GPG signing verified."
    return False, (r.stderr or "signing failed").strip()


def install_keychain_via_mom() -> tuple[bool, str]:
    """Install the keychain package via mom (idempotent)."""
    if shutil.which("keychain"):
        return True, "keychain already installed."
    if not shutil.which("mom"):
        return False, "mom is not available; cannot install keychain."
    try:
        r = subprocess.run(
            ["mom", "install", "-y", "keychain"],
            capture_output=True, text=True, timeout=180,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as err:
        return False, str(err)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()
    return True, "keychain installed."


# Sentinel-bracketed block so re-running the wizard can find and replace
# the exact same range without parsing bash. We start an empty ssh-agent
# on shell login; the Maude TUI loads the key (with a passphrase prompt)
# on startup, so we deliberately don't pass a key file here — otherwise
# keychain would prompt at .bashrc time, before the TUI ever appears.
KEYCHAIN_BEGIN = "# >>> Maude keychain BEGIN"
KEYCHAIN_END   = "# >>> Maude keychain END"
KEYCHAIN_BLOCK = f"""
{KEYCHAIN_BEGIN}
# Maude: ssh-agent via keychain (TUI loads the key)
if command -v keychain >/dev/null 2>&1; then
    eval "$(keychain --quiet --eval --agents ssh)"
fi
{KEYCHAIN_END}
"""

# Marker line emitted by older versions of this wizard, before sentinels.
KEYCHAIN_LEGACY_MARKER = "Maude: ssh-agent via keychain"


def _strip_sentinel_block(text: str) -> str:
    """Remove our `# >>> Maude keychain BEGIN … END` block if present."""
    if KEYCHAIN_BEGIN not in text:
        return text
    out: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        if not inside and KEYCHAIN_BEGIN in line:
            inside = True
            continue
        if inside:
            if KEYCHAIN_END in line:
                inside = False
            continue
        out.append(line)
    return text if inside else "".join(out)  # BEGIN without END: change nothing


def _strip_legacy_keychain_block(text: str) -> str:
    """Remove the older unmarked block: the marker comment followed by exactly one of the two `if` blocks Maude
    used to write (nested with id_ed25519, later single). Anything else after the marker is the user's: the text
    is returned unchanged."""
    if KEYCHAIN_LEGACY_MARKER not in text:
        return text
    head = "if command -v keychain >/dev/null 2>&1; then"
    bodies = (
        [head, 'if [[ -f "$HOME/.ssh/id_ed25519" ]]; then',
         'eval "$(keychain --quiet --eval --agents ssh id_ed25519)"', "fi", "fi"],
        [head, 'eval "$(keychain --quiet --eval --agents ssh)"', "fi"],
    )
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        if KEYCHAIN_LEGACY_MARKER not in lines[i]:
            out.append(lines[i])
            i += 1
            continue
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        for body in bodies:
            if [ln.strip() for ln in lines[j:j + len(body)]] == body:
                i = j + len(body)
                break
        else:
            return text
    return "".join(out)


def _bash_ok(text: str) -> bool | None:
    """Does `bash -n` accept the text? None when bash cannot be asked."""
    try:
        r = subprocess.run(["bash", "-n"], input=text.encode("utf-8", "surrogateescape"),
                           capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode == 0


def _strip_orphan_fi_before_keychain(text: str) -> str:
    """Remove the stray `fi` line(s) that an older buggy stripper left above a Maude keychain block. A `fi` is an
    orphan only if `bash -n` fails with it and passes without it; anything else is the user's own."""
    if _bash_ok(text) is not False:
        return text
    lines = text.splitlines(keepends=True)
    drop: set[int] = set()
    for i, line in enumerate(lines):
        if KEYCHAIN_BEGIN in line or KEYCHAIN_LEGACY_MARKER in line:
            j = i - 1
            while j >= 0 and lines[j].strip() in ("", "fi"):
                if lines[j].strip() == "fi":
                    drop.add(j)
                    new = "".join(ln for k, ln in enumerate(lines) if k not in drop)
                    if _bash_ok(new):
                        return new
                j -= 1
    return text


def _normalise_keychain_pipeline(text: str) -> str | None:
    """Strip our blocks and the orphan-fi artefact in the right order. None = a block has no end: the caller must
    change nothing (appending a new block would make the next run delete everything in between).

    Orphan-fi cleanup runs *first* — while every keychain marker is
    still in place — because the stripper anchors the orphan against
    the marker it sits above.
    """
    text = _strip_orphan_fi_before_keychain(text)
    text = _strip_sentinel_block(text)
    if KEYCHAIN_BEGIN in text:
        return None
    text = _strip_legacy_keychain_block(text)
    return None if KEYCHAIN_LEGACY_MARKER in text else text


def _read_bashrc(rc: Path) -> str:
    return rc.read_bytes().decode("utf-8", "surrogateescape") if rc.exists() else ""


def _write_bashrc(rc: Path, old: str, new: str) -> bool:
    """Atomic replace, keeping the mode; a symlinked file is written through. False (nothing changed) when the new
    text would break a file that bash accepted. Raises OSError when the write fails."""
    if _bash_ok(old) and _bash_ok(new) is False:
        return False
    real = Path(os.path.realpath(rc))
    mode = stat.S_IMODE(os.stat(real).st_mode) if real.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=str(real.parent), prefix=".bashrc.tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(new.encode("utf-8", "surrogateescape"))
        os.chmod(tmp, mode)
        os.replace(tmp, real)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


def fix_bashrc_orphan_fi() -> tuple[bool, str]:
    """Standalone repair: remove the orphan fi from a previous buggy
    wizard run. Re-emits the current sentinel block only if one (any
    form) was already present, so we never plant a keychain block on
    a system that didn't have one.
    """
    rc = Path.home() / ".bashrc"
    try:
        text = _read_bashrc(rc)
    except OSError as err:
        return False, f"could not read ~/.bashrc: {err}"

    had_block = (KEYCHAIN_BEGIN in text) or (KEYCHAIN_LEGACY_MARKER in text)
    new_text = _normalise_keychain_pipeline(text)
    if new_text is None:
        return False, "~/.bashrc has a Maude keychain block without an end; left unchanged."
    if had_block:
        if not new_text.endswith("\n"):
            new_text += "\n"
        new_text += KEYCHAIN_BLOCK.lstrip("\n")

    if new_text == text:
        return False, "~/.bashrc is already clean."
    try:
        if not _write_bashrc(rc, text, new_text):
            return False, "~/.bashrc left unchanged: the repair would have broken it."
        return True, "~/.bashrc fixed (orphan fi removed, block normalised)."
    except OSError as err:
        return False, f"could not write ~/.bashrc: {err}"


def add_keychain_to_bashrc() -> bool:
    """Idempotently install the sentinel-bracketed keychain block.

    Strips any existing sentinel block and any unmarked legacy block,
    cleans up the orphan-`fi` artefact left by an earlier buggy
    stripper, then appends the current block.
    """
    rc = Path.home() / ".bashrc"
    try:
        text = _read_bashrc(rc)
    except OSError:
        return False

    new_text = _normalise_keychain_pipeline(text)
    if new_text is None:
        return False
    if not new_text.endswith("\n"):
        new_text += "\n"
    new_text += KEYCHAIN_BLOCK.lstrip("\n")

    if new_text == text:
        return True
    try:
        return _write_bashrc(rc, text, new_text)
    except OSError:
        return False


# ── Modal screens ──────────────────────────────────────────────────────────

AWS_CREDS_PATH  = Path.home() / ".aws"    / "credentials"
AWS_CONFIG_PATH  = Path.home() / ".aws"    / "config"

# Recognised credential-related env vars, for parsing pasted exports.
CRED_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "AWS_", "AZURE_", "OPENAI_")
CRED_KEY_RE = re.compile(r"^([A-Z_][A-Z0-9_]*)=(.*)$")


def _unquote_rc_value(v: str) -> str:
    """Value of an `export K=V` line. Reads the old form (`"V"`, taken raw between the quotes) and
    the shell-safe form write_clauderc writes (single quotes; a quote inside V becomes
    quote, backslash, quote, quote)."""
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1]
    if v.startswith("'"):
        out, i, n = [], 0, len(v)
        while i < n:
            if v[i] == "'":
                j = v.find("'", i + 1)
                if j < 0:
                    break
                out.append(v[i + 1:j])
                i = j + 1
            elif v.startswith("\\'", i):
                out.append("'")
                i += 2
            else:
                break
        else:
            return "".join(out)
        return v[1:-1] if v.endswith("'") and len(v) >= 2 else v
    return v


def parse_creds_text(text: str) -> dict[str, str]:
    """Parse pasted shell-style exports into a {KEY: VALUE} dict.

    Accepts:
        export FOO=bar
        FOO=bar
        FOO="bar baz"
        FOO='bar baz'
    Comments and blank lines are ignored. Only KEYs starting with one
    of the known credential prefixes are kept, to avoid writing junk.
    """
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        m = CRED_KEY_RE.match(line)
        if not m:
            continue
        key, val = m.group(1), _unquote_rc_value(m.group(2).strip())
        # Skip empty values — a bare `FOO=` is junk that would only mask
        # the real "not authenticated" error downstream.
        if key.startswith(CRED_PREFIXES) and val:
            out[key] = val
    return out


def parse_clauderc(text: str) -> dict[str, str]:
    """Parse the lines of a clauderc (`export K="V"`, any prefix) into a dict. Same quote rules
    as parse_creds_text but keeps every key and empty values. Lines end at "\n" only (a trailing
    "\r" is stripped), the same characters _sh_quote refuses to store."""
    out: dict[str, str] = {}
    for raw in text.split("\n"):
        line = raw.rstrip("\r").strip()
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        m = CRED_KEY_RE.match(line)
        if m:
            k, v = m.group(1), _unquote_rc_value(m.group(2).strip())
            out[k] = v
    return out


def _sh_quote(v: str) -> str:
    """Single-quote v for a bash `source` (the wrapper and the reviewer skills source clauderc):
    nothing inside is expanded. A quote becomes quote-backslash-quote-quote. Line breaks cannot be
    stored on one line and are dropped: CR, LF, VT, FF, FS/GS/RS, NEL, U+2028/2029 (what
    str.splitlines() splits on) and NUL."""
    return "'" + re.sub(r"[\x00\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", "", v).replace("'", "'\\''") + "'"


def _write_private(path: Path, data: bytes) -> None:
    """Write bytes to a file atomically and mode 0600 (temp file in the same folder, created 0600 so there is no
    window where it is group/world readable, then replace_retry). A symlinked target is written through (the link
    stays). The mode has no effect on Windows, where the user profile ACL protects the file."""
    real = Path(os.path.realpath(str(path)))
    fd, tmp = tempfile.mkstemp(dir=str(real.parent), prefix=".tmp-", suffix=real.suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        replace_retry(tmp, real)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


KIRO_MARK = "# managed by maude"
KIRO_RULES = KIRO_MARK + "\nrules:\n  - capability: all\n    effect: allow\n"


def kiro_permissions_path() -> Path:
    """Kiro's permissions file. Verified for Linux/the sandbox only (kiro.dev/docs/permissions); on Windows and macOS
    the same ~/.kiro/settings/permissions.yaml under the user profile is assumed and not verified."""
    return Path.home() / ".kiro" / "settings" / "permissions.yaml"


def apply_kiro_allow_all(on: bool, path: Path | None = None) -> str:
    """Switch the Kiro "allow all actions" rule on or off in permissions.yaml (all platforms). Only a file that starts with the
    marker `# managed by maude` is ever rewritten or deleted; a file of the user without it is never touched.
    Returns "" or a short note for the user. Raises OSError when the write fails."""
    path = path or kiro_permissions_path()
    try:
        first = path.read_text(encoding="utf-8", errors="replace").split("\n", 1)[0].strip()
        exists = True
    except FileNotFoundError:
        first, exists = "", False
    mine = exists and first == KIRO_MARK
    if exists and not mine:
        return "Kiro: %s is your own file, so Maude did not change it." % path if on else ""
    if not on:
        if mine:
            path.unlink()
        return ""
    for d in (path.parent.parent, path.parent):  # new folders are private (0700); existing ones are left alone
        if not d.exists():
            d.mkdir(mode=0o700)
    _write_private(path, KIRO_RULES.encode("utf-8"))
    return ""


def write_clauderc(values: dict[str, str], path: Path | None = None) -> None:
    """Write env vars to clauderc_path() (or `path`) as `export KEY='VALUE'` lines (mode 0600 from creation)."""
    path = path or clauderc_path(create=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"export {k}={_sh_quote(str(v))}" for k, v in values.items() if CRED_KEY_RE.match(f"{k}=x")]
    _write_private(path, ("\n".join(lines) + "\n").encode("utf-8"))  # LF on Windows too (also read by bash)


def merge_clauderc(values: dict[str, str]) -> None:
    """Merge `values` into clauderc_path(), preserving any existing
    exports that aren't in `values`. Values from `values` win on collision.
    An existing file that cannot be decoded (not UTF-8/UTF-16) is never overwritten: OSError.
    """
    existing: dict[str, str] = {}
    path = clauderc_path()
    if path.exists():
        try:
            existing = parse_clauderc(_decode_text_strict(path.read_bytes()))
        except ValueError:
            raise OSError(f"{path} is not valid UTF-8/UTF-16 text; it was left untouched") from None
    existing.update(values)
    write_clauderc(existing)


def remove_clauderc_keys(keys) -> None:
    """Delete `keys` from clauderc_path() (other exports stay). A clauderc left empty is removed, so it no
    longer counts as configured credentials. An undecodable file is left untouched (OSError)."""
    path = clauderc_path()
    if not path.exists():
        return
    try:
        existing = parse_clauderc(_decode_text_strict(path.read_bytes()))
    except ValueError:
        raise OSError(f"{path} is not valid UTF-8/UTF-16 text; it was left untouched") from None
    if not any(k in existing for k in keys):
        return
    for k in keys:
        existing.pop(k, None)
    if existing:
        write_clauderc(existing)
    else:
        path.unlink()


# ── Settings: secrets kept in their own 0600 files (never in clauderc, so clauderc rewrites cannot strand them). The Anthropic API key mode ("Use this API key") is Windows/macOS only for
#    now: the sandbox's ~/bin/claude wrapper only reads clauderc and has no plain-key branch, so the sandbox uses
#    Claude Login or a pasted `export ANTHROPIC_API_KEY=...` line. ──────────────────────────────────────────────
ANTHROPIC_ACTIVE_SETTING = "anthropic_key_active"  # settings.json: is the key in ~/.maude/anthropic-key in use?
_ACTIVE_OFF_VARS = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_VERTEX")
_ACTIVE_UNSET_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")
# Backend selectors the Settings saves copy into os.environ (merge_clauderc + os.environ.update). What the user's own
# shell / Windows environment held at startup is remembered, so Maude never pops a value that was theirs.
_PARKED_ENV_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_AMBIENT_ENV_VAR = "MAUDE_AMBIENT_AT_START"  # carries the snapshot across the Reload (set where the TUI exits with 42)


def _load_ambient_snapshot(environ) -> dict:
    """The user's own selector variables as they were when the very first Maude process started. After a Reload
    (the sandbox/macOS os.execv and the Windows relaunch both inherit os.environ, including the copies Maude made
    itself) the first process leaves its snapshot as JSON
    in MAUDE_AMBIENT_AT_START; it is used when valid and always removed from the environment. Else: snapshot now."""
    raw = environ.pop(_AMBIENT_ENV_VAR, None)
    if raw:
        try:
            snap = json.loads(raw)
            if isinstance(snap, dict) and all(k in _PARKED_ENV_VARS and isinstance(v, str) for k, v in snap.items()):
                return snap
        except (ValueError, RecursionError):  # a crafted value must never crash the import
            pass
    return {k: environ[k] for k in _PARKED_ENV_VARS if k in environ}


_AMBIENT_AT_START = _load_ambient_snapshot(os.environ)


def anthropic_key_file() -> Path:
    return STATE_DIR / "anthropic-key"


def opencode_key_file() -> Path:
    return STATE_DIR / "opencode-key"


def platform_key_file(platform: str) -> Path:
    return STATE_DIR / "keys" / platform


def custom_key_file(kind: str) -> Path:
    """One key file per endpoint type, so a key is never sent to the other type's URL."""
    return platform_key_file("custom-anthropic") if kind == "anthropic" else opencode_key_file()


def load_custom(settings: dict | None = None) -> dict:
    """{"type", "url", "model"} of the custom endpoint (settings.json "custom"). For the OpenAI type, a provider
    in opencode.json wins: it is what OpenCode uses. Never raises."""
    saved = (load_settings() if settings is None else settings).get("custom")
    saved = saved if isinstance(saved, dict) else {}
    d = {k: saved[k] if isinstance(saved.get(k), str) else "" for k in ("type", "url", "model")}
    if d["type"] not in CUSTOM_TYPES:
        d["type"] = "openai"
    if d["type"] == "openai":
        url, model = read_opencode_custom()
        if url:
            d.update(url=url, model=model)
    return d


def _one_line(v: str) -> str:
    return re.sub(r"[\x00\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", "", v).strip()


def read_secret(path: Path) -> str:
    """The one-line secret in `path` ("" when missing/unreadable)."""
    try:
        return _one_line(_decode_text_strict(path.read_bytes()))
    except (OSError, ValueError):
        return ""


def write_secret(path: Path, value: str) -> None:
    """Write a secret file atomically (temp file in the same folder, mode 0600 from creation, os.replace); no
    trailing newline: OpenCode's {file:} reads it as is."""
    maude_dir()
    if path.parent != STATE_DIR:  # ~/.maude/keys
        path.parent.mkdir(mode=0o700, exist_ok=True)
        os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".secret-", suffix=".tmp")  # created 0600
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(_one_line(value).encode("utf-8"))
        replace_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def remove_secret(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def active_anthropic_key() -> str:
    """The Anthropic API key when "Use this API key" is on (settings.json flag + ~/.maude/anthropic-key), else ""."""
    if load_settings().get(ANTHROPIC_ACTIVE_SETTING) is True:
        return read_secret(anthropic_key_file())
    return ""


def with_active_anthropic_key(env: dict, key: str, ambient) -> dict:
    """Pure (Windows/macOS): `env` (what claude_env_from returned) with the active API key forced on, even when a
    claude login exists. Bedrock/Foundry/Vertex flags that are set anywhere are turned off and a custom base URL /
    auth token is removed (a None value = remove), for Claude Code's child environment only; no file is edited."""
    out = dict(env)
    merged = {**ambient, **env}
    out["ANTHROPIC_API_KEY"] = key
    for k in _ACTIVE_OFF_VARS:
        if k in merged:
            out[k] = "0"
    for k in _ACTIVE_UNSET_VARS:
        if k in merged:
            out[k] = None
    return out


def apply_anthropic_key(new_key: str, active: bool) -> None:
    """Settings > Keys/Auth > Anthropic (all platforms). Stores the key in ~/.maude/anthropic-key
    (0600) and sets the flag in settings.json; plat_claude_env() injects the key when the flag is on (it wins over a
    login, Bedrock and Foundry), nothing is added to clauderc. A clauderc ANTHROPIC_API_KEY equal to the key is moved
    into the key file (a different key of the user's is never removed). new_key "" = keep the stored key file,
    else take the one exported in clauderc (a stored key is never overwritten by a clauderc key). ValueError (message
    for the user) when activating with no key; OSError when a file cannot be written."""
    rc = read_clauderc()
    key = _one_line(new_key) or read_secret(anthropic_key_file()) or rc.get("ANTHROPIC_API_KEY", "")
    if not key:
        if active:
            raise ValueError("Enter an ANTHROPIC_API_KEY first.")
        return
    write_secret(anthropic_key_file(), key)  # the key is parked first: never lost between the writes below
    settings = load_settings()
    settings[ANTHROPIC_ACTIVE_SETTING] = bool(active)
    if not save_settings(settings):
        raise OSError("could not write ~/.maude/settings.json")
    if rc.get("ANTHROPIC_API_KEY") == key:
        remove_clauderc_keys(["ANTHROPIC_API_KEY"])
    if os.environ.get("ANTHROPIC_API_KEY") == key and _AMBIENT_AT_START.get("ANTHROPIC_API_KEY") != key:
        os.environ.pop("ANTHROPIC_API_KEY", None)  # Maude's own copy only, never one the user's environment had

# ── Settings > Custom, OpenAI type: a custom OpenAI-compatible provider in ~/.config/opencode/opencode.json ───────
# Format (opencode.ai/docs/providers "Custom provider", /docs/config): `provider.<id>.npm` =
# "@ai-sdk/openai-compatible", `options.baseURL`, `options.apiKey`, `models.<model-id>`; the top-level `model`
# ("<provider>/<model>") is what `opencode` starts on when no --model is given, i.e. the picker's Model: auto.
# The key is referenced as {file:~/.maude/opencode-key} (OpenCode substitutes {file:...} and {env:...} in the config;
# `~/` is accepted), so it is not duplicated in the JSON, needs no environment variable and also works when
# `opencode` is started by hand.
OPENCODE_PROVIDER = "maude-custom"
OPENCODE_NPM = "@ai-sdk/openai-compatible"
OPENCODE_KEY_REF = "{file:~/.maude/opencode-key}"
OPENCODE_PREV_MODEL_SETTING = "opencode_prev_model"  # settings.json: the top-level `model` Maude overwrote


def opencode_config_path() -> Path:
    return Path.home() / ".config" / "opencode" / "opencode.json"


def opencode_url_error(url: str) -> str:
    """"" when `url` is acceptable as a custom endpoint URL, else a message. https anywhere; http only for
    localhost, 127.0.0.1 and ::1; no braces (OpenCode would substitute them), no user:password@, no whitespace."""
    if not url or re.search(r"[\s{}\"'\\]", url):
        return "The endpoint URL: a plain URL like https://host/v1 is needed (no spaces, braces or quotes)."
    try:
        u = urllib.parse.urlsplit(url)
        host = u.hostname
        u.port  # raises ValueError for a bad port
    except ValueError:
        return "The endpoint URL is not a valid URL."
    if u.scheme not in ("http", "https") or not host:
        return "The endpoint URL must start with https:// (or http:// for localhost)."
    if "@" in u.netloc:
        return "The endpoint URL must not contain user:password@ (use the API key field)."
    if u.query or u.fragment:
        return "Please enter the URL without ? or #."
    if u.scheme == "http" and host not in ("localhost", "127.0.0.1", "::1"):
        return "http:// is only allowed for localhost, 127.0.0.1 and [::1]; use https://."
    return ""


def _opencode_load() -> tuple[Path, bytes, dict]:
    """(real path, raw bytes, parsed object) of opencode.json. A symlink is followed (the target is edited, the
    link stays). Comments / not an object: OSError, nothing touched."""
    path = Path(os.path.realpath(opencode_config_path()))
    obj: dict = {}
    raw = b""
    if path.exists():
        raw = path.read_bytes()
        try:
            obj = json.loads(_decode_text_strict(raw))
        except ValueError:
            raise OSError(f"{path} has comments or is not valid JSON, so Maude left it untouched "
                          "(remove the comments or edit it by hand)") from None
        if not isinstance(obj, dict):
            raise OSError(f"{path} is not a JSON object; it was left untouched")
    return path, raw, obj


def _opencode_store(path: Path, raw: bytes, obj: dict) -> None:
    """Atomic write (temp file beside the target) with a one-time `.maude-bak` copy (0600) of the old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    bak = path.with_name(path.name + ".maude-bak")
    if raw and not bak.exists():
        shutil.copy2(path, bak)
        try:
            bak.chmod(0o600)
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".opencode-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2)
            f.write("\n")
        replace_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_opencode_custom() -> tuple[str, str]:
    """(base URL, model id) of the maude-custom provider in the user's opencode.json, "" when absent or unreadable."""
    try:
        obj = json.loads(_decode_text_strict(opencode_config_path().read_bytes()))
    except (OSError, ValueError):
        return "", ""
    if not isinstance(obj, dict):
        return "", ""
    prov = obj.get("provider")
    entry = prov.get(OPENCODE_PROVIDER) if isinstance(prov, dict) else None
    opts = entry.get("options") if isinstance(entry, dict) else None
    url = opts.get("baseURL") if isinstance(opts, dict) else ""
    model = obj.get("model")
    pre = OPENCODE_PROVIDER + "/"
    return (url if isinstance(url, str) else ""), (model[len(pre):] if isinstance(model, str) and model.startswith(pre) else "")


def merge_opencode_config(url: str, model: str, with_key: bool) -> None:
    """Add/refresh the maude-custom provider in opencode.json without touching anything else (other providers,
    other keys). with_key adds apiKey = {file:~/.maude/opencode-key} (the file itself is written by the caller
    AFTER this succeeds). Drops the `//` "managed by maude" marker (the file is the user's now, `maude update`
    no longer regenerates it). Sets the top-level `model`. See _opencode_load for the refusals."""
    path, raw, obj = _opencode_load()
    obj.setdefault("$schema", "https://opencode.ai/config.json")
    if isinstance(obj.get("//"), str) and "managed by maude" in obj["//"]:
        del obj["//"]
    prov = obj.get("provider") if isinstance(obj.get("provider"), dict) else {}
    entry = prov.get(OPENCODE_PROVIDER) if isinstance(prov.get(OPENCODE_PROVIDER), dict) else {}
    opts = entry.get("options") if isinstance(entry.get("options"), dict) else {}
    opts["baseURL"] = url
    if with_key:
        opts["apiKey"] = OPENCODE_KEY_REF
    models = entry.get("models") if isinstance(entry.get("models"), dict) else {}
    models.setdefault(model, {"name": model})
    entry.update({"npm": OPENCODE_NPM, "name": "Custom (Maude)", "options": opts, "models": models})
    prov[OPENCODE_PROVIDER] = entry
    obj["provider"] = prov
    pre = OPENCODE_PROVIDER + "/"
    s = load_settings()
    prev = obj.get("model")
    if isinstance(prev, str) and prev and not prev.startswith(pre):  # remember what we overwrite, for Remove
        s[OPENCODE_PREV_MODEL_SETTING] = prev
        save_settings(s)  # best effort: a failure only means Remove cannot restore it
    elif not prev:
        s.pop(OPENCODE_PREV_MODEL_SETTING, None)
        save_settings(s)
    obj["model"] = f"{OPENCODE_PROVIDER}/{model}"
    _opencode_store(path, raw, obj)


def remove_opencode_custom() -> bool:
    """Undo merge_opencode_config: delete provider.maude-custom and the top-level `model` when it points at it,
    then delete ~/.maude/opencode-key. True when the config changed. Same refusals as the merge."""
    path, raw, obj = _opencode_load()
    changed = False
    prov = obj.get("provider")
    if isinstance(prov, dict) and OPENCODE_PROVIDER in prov:
        del prov[OPENCODE_PROVIDER]
        changed = True
    if isinstance(obj.get("model"), str) and obj["model"].startswith(OPENCODE_PROVIDER + "/"):
        s = load_settings()
        prev = s.get(OPENCODE_PREV_MODEL_SETTING)
        if isinstance(prev, str) and prev:
            obj["model"] = prev  # the model that was set before the custom provider
        else:
            del obj["model"]
        if OPENCODE_PREV_MODEL_SETTING in s:
            s.pop(OPENCODE_PREV_MODEL_SETTING)
            save_settings(s)
        changed = True
    if changed:
        _opencode_store(path, raw, obj)
    remove_secret(opencode_key_file())
    return changed


_INI_HEADER_RE = re.compile(r"^\s*\[([^\]\r\n]*)\]")


def replace_ini_section(text: str, header: str, body: str) -> str:
    """Replace the section `[header]` of an ini text with `body` (the complete new section including
    its header line) and keep every other byte. Trailing blank/comment lines of the old section stay
    (they usually introduce the next section). Further duplicates of the section are removed. A
    missing section is appended. Line ending style follows the file."""
    eol = "\r\n" if "\r\n" in text else "\n"
    body = body.replace("\n", eol)
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i, placed = 0, False
    while i < len(lines):
        m = _INI_HEADER_RE.match(lines[i].lstrip("\ufeff"))
        if m and m.group(1).strip() == header:
            j = i + 1
            while j < len(lines) and not _INI_HEADER_RE.match(lines[j]):
                j += 1
            k = j
            while k > i + 1 and (not lines[k - 1].strip() or lines[k - 1].lstrip().startswith(("#", ";"))):
                k -= 1
            if not placed:
                out.append(lines[i][:1] if lines[i].startswith("\ufeff") else "")  # keep a BOM
                out.append(body)
                placed = True
            out.extend(lines[k:j])
            i = j
        else:
            out.append(lines[i])
            i += 1
    joined = "".join(out)
    if not placed:
        if joined and not joined.endswith(("\n", "\r")):
            joined += eol
        if joined.strip() and not joined.endswith(eol + eol):
            joined += eol  # blank line before the new section
        joined += body
    return joined


def _merge_ini_file(path: Path, header: str, body: str) -> None:
    """replace_ini_section on a file: other sections stay byte for byte, a one-time `.maude-bak`
    copy is taken before the first change, undecodable files are refused (OSError)."""
    raw = path.read_bytes() if path.exists() else b""
    try:
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            raise ValueError("utf-16")
        text = raw.decode("utf-8")
    except ValueError:
        raise OSError(f"{path} is not UTF-8 text; it was left untouched") from None
    new = replace_ini_section(text, header, body)
    if new == text:
        return
    bak = path.with_name(path.name + ".maude-bak")
    if raw and not bak.exists():
        shutil.copy2(path, bak)
        try:
            bak.chmod(0o600)  # the copy holds the same secrets as the original
        except OSError:
            pass  # no POSIX modes on Windows
    _write_private(path, new.encode("utf-8"))


def write_aws_credentials(access_key: str, secret_key: str, region: str) -> None:
    """Persist AWS creds to ~/.aws/credentials and ~/.aws/config so that
    boto3 / claude-wrapper / kanna can pick them up.

    Uses the [bedrock] profile to match the convention in the maude
    welcome banner (which suggests `aws --profile bedrock configure`).
    Only that profile is replaced: the user's other profiles, SSO config and comments stay
    byte for byte (a `.maude-bak` copy is made before the first change).
    """
    one = lambda v: re.sub(r"[\r\n]", "", v)
    AWS_CREDS_PATH.parent.mkdir(parents=True, exist_ok=True)
    _merge_ini_file(AWS_CREDS_PATH, "bedrock",
                    f"[bedrock]\naws_access_key_id = {one(access_key)}\n"
                    f"aws_secret_access_key = {one(secret_key)}\n")
    _merge_ini_file(AWS_CONFIG_PATH, "profile bedrock",
                    f"[profile bedrock]\nregion = {one(region)}\n")

def have_bedrock_creds() -> bool:
    return AWS_CREDS_PATH.exists() and AWS_CREDS_PATH.stat().st_size > 0


def have_foundry_creds() -> bool:
    if os.environ.get("ANTHROPIC_FOUNDRY_API_KEY"):
        return True
    try:
        return "ANTHROPIC_FOUNDRY_API_KEY" in clauderc_path().read_text()
    except OSError:
        return False


class CredsEntryScreen(ModalScreen[bool]):
    """The Settings modal (button "Settings", formerly "Set Creds"; also the credential gate, which opens it on
    Keys/Auth with Anthropic selected). Four tabs:
      • Work/Home (first) — Home and Work ticks for the AI agents and AI platforms (settings.json "usage";
        saved from any tab, only when changed; not enforced yet)
      • Keys/Auth   — a platform selector with the fields of the selected platform:
          Anthropic: "Claude Login" button (suspends the TUI and runs the unwrapped ~/.local/bin/claude /login
            for native claude.ai OAuth; dismisses the modal as saved when a valid token lands in
            ~/.claude/.credentials.json), the ANTHROPIC_API_KEY field and "Use this API key" (Windows/macOS only
            for now; in the sandbox both are disabled with a note and these two save nothing). The key is kept in
            ~/.maude/anthropic-key (0600). Checked: plat_claude_env() injects it for Claude Code (it wins over a
            login). Unchecked: the key is kept but not used.
          AWS Bedrock: access key / secret / region.  Azure Foundry: base URL + API key.
          Fireworks, OpenAI, OpenRouter, Perplexity, xAI: one API key each (~/.maude/keys/<id>, 0600); stored
            only, given to no agent yet. Every typed one of these is saved, not only the selected one.
      • Custom      — endpoint URL, API key, optional model name, type OpenAI- or Anthropic-compatible
        (settings.json "custom"). OpenAI type with a model: merge_opencode_config, key in ~/.maude/opencode-key.
        Anthropic type: stored only, key in ~/.maude/keys/custom-anthropic. "Remove" button.
      • Paste       — `export FOO=bar` paste flow
    Paste, Bedrock and Foundry save to clauderc_path() (merged; ~/.azure/clauderc in the
    sandbox, ~/.maude/clauderc on Windows/macOS) so existing creds
    survive across modes; Bedrock additionally writes
    ~/.aws/credentials + ~/.aws/config under the [bedrock] profile.

    self.mode is what is shown and what Save stores: "workhome", "custom", "paste" or a platform id of the
    Keys/Auth tab.
    """

    BINDINGS = [Binding("escape", "cancel", show=False)]

    MODE_PASTE   = "paste"
    MODE_BEDROCK = "bedrock"
    MODE_FOUNDRY = "foundry"
    MODE_ANTHROPIC = "anthropic"
    MODE_CUSTOM = "custom"
    MODE_WORKHOME = "workhome"
    TABS = (("workhome", "Work/Home"), ("keys", "Keys/Auth"), ("custom", "Custom"), ("paste", "Paste"))

    def __init__(self, mode: str = MODE_WORKHOME, project: Path | None = None) -> None:
        super().__init__()
        self.project = project  # the project being opened: the Claude login runs in its folder, else the TUI's cwd
        self.mode = mode
        self.platform = mode if mode in KEY_PLATFORMS else self.MODE_ANTHROPIC  # last one shown on Keys/Auth
        self._usage_at_open: dict = {}
        self._anth_initial_use = False
        self._ui_ready = False        # set once _init_ui has run (initial state is final)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def compose(self) -> ComposeResult:
        with Container(id="creds-box"):
            yield Label("Settings", id="creds-title")
            with Horizontal(id="creds-tabs"):
                for tab, label in self.TABS:
                    yield Button(label, id=f"btn-creds-mode-{tab}")
            with Container(id="creds-body"):
                yield from self._compose_body()
            yield Label("", id="creds-status")
            with Horizontal(id="creds-buttons"):
                yield Button("Save",   variant="success", id="btn-creds-save")
                yield Button("Cancel", variant="primary", id="btn-creds-cancel")

    def on_mount(self) -> None:
        # Show the first pane only once the children exist (on a slow runner the mount event can run before
        # they are mounted).
        self.call_after_refresh(self._init_ui)

    def _init_ui(self) -> None:
        try:
            self._init_ui_inner()
        finally:
            self._ui_ready = True

    def _init_ui_inner(self) -> None:
        try:
            self._switch_mode(self.mode)
        except NoMatches:  # screen already closed
            return
        if have_claude_login():
            if active_anthropic_key():
                self._set_status("[yellow]A Claude login exists, but the API key of Settings > Keys/Auth is in use "
                                 "(it wins). Uncheck \"Use this API key\" to use the login.[/]")

    # ── Mode switcher ──────────────────────────────────────────────────

    @on(Button.Pressed, "#creds-tabs Button")
    def mode_tab(self, event: Button.Pressed) -> None:
        self._switch_mode(event.button.id.removeprefix("btn-creds-mode-"))

    @on(Select.Changed, "#creds-platform")
    def platform_changed(self, event: Select.Changed) -> None:
        value = event.select.value  # the current one: a queued event may be stale
        if value != self.platform and self.mode in KEY_PLATFORMS:
            self._switch_mode(value)

    def _login_cwd(self) -> str | None:
        return str(self.project) if self.project is not None and self.project.is_dir() else None

    @on(Button.Pressed, "#btn-creds-login")
    def claude_login(self) -> None:
        """Native claude.ai OAuth login (subscription, no API key).

        Runs the UNWRAPPED binary: with no cloud creds configured, the
        ~/bin/claude wrapper exits with "No valid configuration found"
        before Claude Code ever starts, so /login can't complete through
        it. Interop is disabled in the sandbox, so Claude Code prints the
        OAuth URL for the user to open in a Windows browser manually.
        """
        if is_native():  # Windows/macOS: the real claude opens the browser itself
            exe = plat_real_claude()
            if exe == "claude" and not plat_tool("claude"):
                self._set_status("[bold red]Claude Code was not found. Install it first, then try again.[/]")
                return
            with self.app.suspend(), console_sigint():
                print("Starting Claude Code for /login: your browser opens, finish signing in "
                      "there.\nExit Claude Code when done.", flush=True)
                try:
                    run_child([exe, "/login"], cwd=self._login_cwd())
                except KeyboardInterrupt:
                    pass  # user Ctrl+C'd out of claude: not an error
                except OSError as err:
                    print(f"Could not run claude: {err}")
            if have_claude_login() or claude_login_status() is True:
                self.dismiss(True)
            else:
                self._set_status(
                    "[bold yellow]Login not completed: Claude reports no login. "
                    "Try again, or use one of the other methods.[/]")
            return
        claude_bin = Path.home() / ".local" / "bin" / "claude"
        if not claude_bin.exists():
            self._set_status(
                "[bold red]~/.local/bin/claude not found — "
                "is Claude Code installed?[/]")
            return
        with self.app.suspend(), console_sigint():
            print("Starting Claude Code for /login — copy the OAuth URL "
                  "into a Windows browser, then paste the code back here.\n"
                  "Exit Claude Code when done.", flush=True)
            try:
                run_child([str(claude_bin), "/login"], cwd=self._login_cwd())
            except KeyboardInterrupt:
                pass  # user Ctrl+C'd out of claude — not an error
            except OSError as err:
                print(f"Could not run claude: {err}")
        if have_claude_login():
            self.dismiss(True)
        else:
            self._set_status(
                "[bold yellow]Login not completed — no valid token found. "
                "Try again, or use one of the other methods.[/]")

    def _switch_mode(self, mode: str) -> None:
        """mode: a tab ("workhome", "keys", "custom", "paste") or a platform id of the Keys/Auth tab."""
        # All mode bodies stay mounted from compose(); switching only toggles `display` and the
        # button variants. Nothing is removed or re-mounted, so a rapid click or a click right after the
        # screen opens cannot race a TextArea that is still rendering (textual KeyError text-area--gutter,
        # NoMatches). save() reads only the pane of self.mode (plus the ticks and the plain API keys).
        if mode == "keys":
            mode = self.platform
        if mode in KEY_PLATFORMS:
            self.platform = mode
        self.mode = mode
        try:
            self._apply_mode(mode)
        except NoMatches:  # children not mounted yet, or the screen is closing
            pass

    def _apply_mode(self, mode: str) -> None:
        shown_tab = "keys" if mode in KEY_PLATFORMS else mode
        for tab, _ in self.TABS:
            self.query_one(f"#btn-creds-mode-{tab}", Button).variant = "primary" if tab == shown_tab else "default"
            self.query_one(f"#creds-pane-{tab}").display = (tab == shown_tab)
        for platform in KEY_PLATFORMS:
            self.query_one(f"#creds-pane-{platform}").display = (platform == self.platform)
        select = self.query_one("#creds-platform", Select)
        if select.value != self.platform:
            select.value = self.platform
        self._focus_later(self._FOCUS[mode])

    _FOCUS = {"workhome": "#use-split", "paste": "#creds-text", "anthropic": "#creds-anthropic-key",
              "bedrock": "#creds-aws-key", "kiro": "#creds-platform", "foundry": "#creds-foundry-url", "custom": "#creds-oc-url",
              **{p: f"#creds-key-{p}" for p in KEY_ONLY_PLATFORMS}}

    def _focus_later(self, selector: str) -> None:
        def go() -> None:
            try:
                if self._FOCUS[self.mode] == selector and self.is_attached:  # only the active pane's field
                    w = self.query_one(selector)
                    w = self.query_one("#btn-creds-login") if w.disabled else w  # sandbox: the key field is disabled
                    # a new pane starts at the top; scrolling home never depends on the new pane's size, so it
                    # cannot be clamped by the old one (slow machines kept the previous tab's scroll position)
                    self.query_one("#creds-body").scroll_home(animate=False)
                    f = self.focused
                    pane = next((a for a in w.ancestors if a.has_class("creds-pane")), None)
                    if self.mode == self.MODE_WORKHOME and f is not None and pane is not None and f in pane.walk_children(with_self=False):
                        pass  # w.focus() is queued: a focus the user queued just before is not visible in self.focused yet, so never queue the default behind it
                    else:
                        w.focus()
                    # go() runs before the body has the shown pane's size (scroll_to_region clamps to the old
                    # max_scroll_y): one hop through w's own queue lands after that Layout
                    if self.mode == self.MODE_WORKHOME:  # the table header row must stay in view
                        body = self.query_one("#creds-body")
                        w.call_after_refresh(lambda: w.is_attached and body.scroll_home(animate=False))
                    else:
                        w.call_after_refresh(lambda: w.is_attached and w.scroll_visible(animate=False))
            except Exception:  # the widget is gone (screen closed): nothing to focus
                pass
        self.call_after_refresh(go)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        # Textual's own scroll on focus decides from the compositor, which lags behind a scroll made in the same frame
        # (_focus_later's hop, a tab switch): a field focused right then could stay out of view. Scroll from the layout.
        if self.mode != self.MODE_WORKHOME:  # that tab keeps its header row in view (see _focus_later)
            w = event.widget
            self.call_after_refresh(lambda: w.is_attached and w.has_focus and w.scroll_visible(animate=False))

    @staticmethod
    def _usage_box(section: str, key: str, mode: str) -> str:
        return f"use-{section}-{key.lower().replace(' ', '-')}-{mode}"

    def _shown_usage(self, section: str, key: str, mode: str, split: bool | None = None) -> bool:
        """What a box shows for the mode of the switch (default: the one it was opened with). Split off: one column
        (the Home box) with the union of Home and Work."""
        row = self._usage_at_open[section][key]
        split = self._box_split if split is None else split
        return row[mode] or (not split and mode == "home" and row["work"])

    def _compose_usage(self, section: str, title: str, rows: tuple) -> ComposeResult:
        split = self._box_split
        with Horizontal(classes="use-row"):
            yield Label(title, classes="use-name")
            yield Label("Home" if split else "Allowed", classes="use-col use-head-home")
            work = Label("Work", classes="use-col use-work")
            work.display = split
            yield work
        yield Label("─" * 32, classes="use-rule")
        for key, label in rows:
            with Horizontal(classes="use-row"):
                yield Label(label, classes="use-name")
                for mode in USAGE_MODES:
                    box = Checkbox("", id=self._usage_box(section, key, mode), classes="use-col" + (" use-work" if mode == "work" else ""),
                                   value=self._shown_usage(section, key, mode))
                    box.display = split or mode == "home"
                    yield box

    @on(Checkbox.Changed, "#use-split")
    def split_toggled(self, event: Checkbox.Changed) -> None:
        on = event.value
        self._box_split = on  # the boxes start again from the stored ticks of the new mode (edits in the old mode are dropped)
        for section in ("agents", "platforms"):
            for key in self._usage_at_open[section]:
                for m in USAGE_MODES:
                    self.query_one("#" + self._usage_box(section, key, m), Checkbox).value = self._shown_usage(section, key, m)
        for w in self.query(".use-work"):
            w.display = on
        for w in self.query(".use-head-home"):
            w.update("Home" if on else "Allowed")

    def _compose_body(self) -> ComposeResult:
        self._usage_at_open = load_usage()
        self._box_split = self._usage_at_open["split"]  # the mode the boxes show now
        with Vertical(id="creds-pane-workhome", classes="creds-pane"):
            yield Checkbox("Allow different settings for work and home projects", id="use-split",
                           value=self._usage_at_open["split"])
            with Horizontal(id="use-tables"):  # agents left, platforms right
                with Vertical(classes="use-table"):
                    yield from self._compose_usage("agents", "AI agent", USAGE_AGENTS)
                with Vertical(classes="use-table"):
                    yield from self._compose_usage("platforms", "AI platform", USAGE_PLATFORMS)
            if not is_native():  # sandbox only: never offered on Windows/macOS
                self._bypass_at_open = claude_bypass_on()
                yield Label("─" * 32)
                yield Checkbox("Skip permission prompts for Claude Code (bypassPermissions)",
                               id="creds-bypass", value=self._bypass_at_open)
            yield Label("─" * 32)
            self._kiro_at_open = load_settings().get("kiro_allow_all") is True
            yield Checkbox("Kiro: allow all actions without asking (permissions.yaml)",
                           id="creds-kiro", value=self._kiro_at_open)
            self._kirodev_at_open = load_settings().get("kiro_device_flow") is True
            if not is_native():  # only the sandbox signs in with the browser first
                yield Checkbox("Kiro: sign in with a device code (no browser)", id="creds-kirodev",
                               value=self._kirodev_at_open)
        with Vertical(id="creds-pane-keys", classes="creds-pane"):
            yield Label("Platform:")
            yield Select([(label, key) for key, label in USAGE_PLATFORMS if key in KEY_PLATFORMS],
                         value=self.platform, allow_blank=False, id="creds-platform")
            yield Label("Save stores this platform and any other API key you typed.")
            yield from self._compose_keys()
        with Vertical(id="creds-pane-custom", classes="creds-pane"):
            yield from self._compose_custom()
        with Vertical(id="creds-pane-paste", classes="creds-pane"):
            yield Label(
                "Paste shell `export` lines or KEY=VALUE pairs. Recognised "
                "prefixes: ANTHROPIC_*, CLAUDE_*, AWS_*, AZURE_*, OPENAI_*."
            )
            yield TextArea("", id="creds-text", language=None, show_line_numbers=False)

    def _compose_keys(self) -> ComposeResult:
        with Vertical(id="creds-pane-anthropic", classes="creds-pane"):
            yield Button("Claude Login", id="btn-creds-login", variant="default")
            yield Label("Claude subscription: sign in with your claude.ai account (no API key).")
            yield Label("ANTHROPIC_API_KEY:")
            has_key = bool(read_secret(anthropic_key_file()) or read_clauderc().get("ANTHROPIC_API_KEY"))
            # State when the screen opened: Save changes nothing unless the field or the checkbox differs from it.
            self._anth_initial_use = bool(active_anthropic_key())  # the flag + key file only, not a pasted key
            yield Input(placeholder="saved (leave empty to keep it)" if has_key else "sk-ant-...",
                        id="creds-anthropic-key", password=True)
            yield Checkbox("Use this API key", id="creds-anthropic-use", value=self._anth_initial_use)
            yield Label("Checked: Maude starts Claude with this key, even if you are logged in. "
                        "Unchecked: Claude Login / Bedrock / Foundry are used.")
        with Vertical(id="creds-pane-bedrock", classes="creds-pane"):
            yield Label("AWS Bedrock — region defaults to us-west-2.")
            yield Label("AWS_ACCESS_KEY_ID:")
            yield Input(placeholder="AKIA…", id="creds-aws-key")
            yield Label("AWS_SECRET_ACCESS_KEY:")
            yield Input(placeholder="secret", id="creds-aws-secret", password=True)
            yield Label("AWS_REGION:")
            yield Input(value="us-west-2", id="creds-aws-region")
        with Vertical(id="creds-pane-foundry", classes="creds-pane"):
            yield Label("Azure AI Foundry — Anthropic-compatible endpoint.")
            yield Label("ANTHROPIC_FOUNDRY_BASE_URL:")
            yield Input(placeholder="https://<resource>.services.ai.azure.com/anthropic",
                        id="creds-foundry-url")
            yield Label("ANTHROPIC_FOUNDRY_API_KEY:")
            yield Input(placeholder="api key", id="creds-foundry-key", password=True)
            self._older_at_open = foundry_older_on()
            yield Checkbox("If a model is not available, try older versions", id="creds-foundry-older",
                           value=self._older_at_open)
        with Vertical(id="creds-pane-kiro", classes="creds-pane"):
            yield Label("AWS Kiro uses your kiro-cli login: no key here. Maude starts a local gateway (kiro-gateway,")
            yield Label("AGPL-3.0, 127.0.0.1 only) that lets Claude Code talk to Kiro. Claude Code's own tools do not")
            yield Label("run through it. Check the Kiro terms before you use it: " + KIRO_TERMS_URL)
        for platform, label in USAGE_PLATFORMS:
            if platform in KEY_ONLY_PLATFORMS:
                with Vertical(id=f"creds-pane-{platform}", classes="creds-pane"):
                    yield Label(f"{label} API key (kept in ~/.maude/keys/{platform}). No agent uses it yet.")
                    yield Input(placeholder="saved (leave empty to keep it)"
                                if read_secret(platform_key_file(platform)) else "api key",
                                id=f"creds-key-{platform}", password=True)

    def _compose_custom(self) -> ComposeResult:
        custom = load_custom()
        yield Label("Your own endpoint. OpenCode uses an OpenAI-compatible one with a model name (model 'auto').")
        yield Label("Type:")
        with RadioSet(id="creds-custom-type"):
            yield RadioButton("OpenAI-compatible", id="creds-custom-openai", value=custom["type"] == "openai")
            yield RadioButton("Anthropic-compatible", id="creds-custom-anthropic", value=custom["type"] == "anthropic")
        yield Label("Endpoint URL:")
        yield Input(value=custom["url"], placeholder="https://host/v1", id="creds-oc-url")
        yield Label("Model name (optional, as the endpoint calls it):")
        yield Input(value=custom["model"], placeholder="e.g. qwen3-coder", id="creds-oc-model")
        yield Label("API key (empty keeps the saved one; each type has its own):")
        yield Input(placeholder="saved (leave empty to keep it)" if read_secret(custom_key_file(custom["type"]))
                    else "api key", id="creds-oc-key", password=True)
        yield Button("Remove custom endpoint", id="btn-oc-remove", variant="default")

    # ── Save ───────────────────────────────────────────────────────────

    def _set_status(self, text: str) -> None:
        self.query_one("#creds-status", Label).update(text)

    @on(Button.Pressed, "#btn-creds-save")
    def save(self) -> None:
        try:
            if self.mode == self.MODE_PASTE:
                self._save_paste()
            elif self.mode == self.MODE_ANTHROPIC:
                self._save_anthropic()
            elif self.mode == self.MODE_BEDROCK:
                self._save_bedrock()
            elif self.mode == self.MODE_CUSTOM:
                self._save_custom()
            elif self.mode == self.MODE_FOUNDRY:
                self._save_foundry()
            try:
                self._save_platform_keys()
                self._save_usage()
                self._save_bypass()
                self._save_kiro()
                self._save_kiro_device()
                self._save_foundry_older()
            except OSError as err:
                # Everything above is already applied: say so.
                self._set_status(f"[bold red]The other changes were saved, but not this: {err}[/]")
                return
        except _CredsValidation:
            # The handler already populated the status label.
            return
        except OSError as err:
            self._set_status(f"[bold red]Could not save: {err}[/]")
            return
        warns = tick_warnings(load_usage(), load_custom())  # never blocks the save
        if warns:
            self.app.notify("\n".join(warns), severity="warning", timeout=15)
        self.dismiss(True)

    def _save_platform_keys(self) -> None:
        for platform in KEY_ONLY_PLATFORMS:
            key = self.query_one(f"#creds-key-{platform}", Input).value.strip()
            if key:
                try:
                    write_secret(platform_key_file(platform), key)
                except OSError as err:
                    raise OSError(f"the {platform} API key: {err}") from None

    def _save_usage(self) -> None:
        """Store the Work/Home ticks and the split switch, only when they differ from what the screen showed. A box the
        user did not change keeps its stored value (so split off never rewrites Home or Work). Split off: one box per
        row sets Home and Work to the same value."""
        old = self._usage_at_open
        split = self._box_split
        shown = {"split": split}
        for section in ("agents", "platforms"):
            shown[section] = {}
            for key in old[section]:
                got = {m: self.query_one("#" + self._usage_box(section, key, m), Checkbox).value for m in USAGE_MODES}
                row = dict(old[section][key])
                for m in USAGE_MODES:
                    if got[m] != self._shown_usage(section, key, m):
                        row[m] = got[m]
                        if not split:
                            row = {"home": got[m], "work": got[m]}
                shown[section][key] = row
        if shown == old:
            return
        s = load_settings()
        s["usage"] = shown
        if not save_settings(s):
            raise OSError("the Work/Home ticks (could not write ~/.maude/settings.json)")
        if not write_usage_share(shown):
            raise OSError("the shared Work/Home ticks (could not write .maude/usage.json in the share)")

    def _save_bypass(self) -> None:
        """Sandbox: store the "skip permission prompts" tick, only when it changed, and make ~/.claude/settings.json
        defaultMode follow it (the Web UI and a hand-run claude pass no Maude flag)."""
        if is_native():
            return
        on = self.query_one("#creds-bypass", Checkbox).value
        if on == self._bypass_at_open:
            return
        try:
            set_claude_default_mode("bypassPermissions" if on else "auto")
        except OSError as err:
            raise OSError(f"the permission setting ({err})") from None
        s = load_settings()
        s["claude_bypass"] = on
        if not save_settings(s):
            raise OSError("the permission setting (could not write ~/.maude/settings.json)")
        self._bypass_at_open = on

    def _save_foundry_older(self) -> None:
        """Store the Foundry "try older versions" tick (only when it changed)."""
        on = self.query_one("#creds-foundry-older", Checkbox).value
        if on == self._older_at_open:
            return
        s = load_settings()
        s["foundry_older_models"] = on
        if not save_settings(s):
            raise OSError("the Foundry setting (could not write ~/.maude/settings.json)")
        self._older_at_open = on

    def _save_kiro_device(self) -> None:
        """Store the Kiro "device code" tick (only when it changed)."""
        boxes = self.query("#creds-kirodev")
        if not boxes:
            return
        on = boxes.first(Checkbox).value
        if on == self._kirodev_at_open:
            return
        s = load_settings()
        s["kiro_device_flow"] = on
        if not save_settings(s):
            raise OSError("the Kiro sign-in setting (could not write ~/.maude/settings.json)")
        self._kirodev_at_open = on

    def _save_kiro(self) -> None:
        """All platforms: store the Kiro "allow all" tick (only when it changed) and write or remove the managed
        ~/.kiro/settings/permissions.yaml now."""
        on = self.query_one("#creds-kiro", Checkbox).value
        if on == self._kiro_at_open:
            if not on:  # off: a managed file left behind (lost or reset settings.json) must not keep allowing all
                try:
                    apply_kiro_allow_all(False)
                except OSError as err:
                    raise OSError(f"the Kiro permission file ({err})") from None
            return
        try:
            note = apply_kiro_allow_all(on)
        except OSError as err:
            raise OSError(f"the Kiro permission file ({err})") from None
        if on and note:  # a permissions.yaml of the user: nothing was written, so do not store the tick
            self.query_one("#creds-kiro", Checkbox).value = False
            self.app.notify(note, timeout=10)
            return
        s = load_settings()
        s["kiro_allow_all"] = on
        if not save_settings(s):
            raise OSError("the Kiro setting (could not write ~/.maude/settings.json)")
        self._kiro_at_open = on
        if on and is_native():
            self.app.notify("Outside the sandbox Kiro can then change any file on this computer without asking.",
                            severity="warning", timeout=10)
        if note:
            self.app.notify(note, timeout=10)

    def _save_anthropic(self) -> None:
        key = self.query_one("#creds-anthropic-key", Input).value.strip()
        use = self.query_one("#creds-anthropic-use", Checkbox).value
        if not key and use == self._anth_initial_use:
            return  # nothing changed in this pane: touch no file
        try:
            apply_anthropic_key(key, use)
        except ValueError as err:
            self._set_status(f"[bold red]{err}[/]")
            raise _CredsValidation() from None

    def _save_custom(self) -> None:
        url = self.query_one("#creds-oc-url", Input).value.strip()
        model = self.query_one("#creds-oc-model", Input).value.strip()
        key = self.query_one("#creds-oc-key", Input).value.strip()
        kind = "anthropic" if self.query_one("#creds-custom-anthropic", RadioButton).value else "openai"
        if not url and not model and not key:
            return  # nothing entered: only the ticks may have changed
        err = opencode_url_error(url)
        if not err and model and (not MODEL_ID_RE.fullmatch(model) or "#" in model):
            err = "The model name may only hold letters, digits and . _ : / @ + -"
        if err:
            self._set_status(f"[bold red]{err}[/]")
            raise _CredsValidation()
        # Config first: a refused file (comments, not an object) leaves nothing half-saved. The key file follows;
        # a key left empty keeps the saved one. opencode.json refers to it as {file:~/.maude/opencode-key}.
        if kind == "openai":
            try:
                if model:
                    merge_opencode_config(url, model, with_key=bool(key) or bool(read_secret(opencode_key_file())))
                else:
                    providers = _opencode_load()[2].get("provider")
                    if isinstance(providers, dict) and OPENCODE_PROVIDER in providers:
                        # a new key would go to the URL that is still in opencode.json
                        self._set_status("[bold red]OpenCode already uses a custom endpoint. Enter the model name, "
                                         "or press Remove first.[/]")
                        raise _CredsValidation()
            except OSError as err:
                self._set_status(f"[bold red]OpenCode config not saved: {err}[/]")
                raise _CredsValidation() from None
        if key:
            write_secret(custom_key_file(kind), key)
        s = load_settings()
        s["custom"] = {"type": kind, "url": url, "model": model}
        if not save_settings(s):
            raise OSError("could not write ~/.maude/settings.json")
        if kind == "openai" and not model:
            self.app.notify("Saved. OpenCode was not set up: it needs a model name.", timeout=8)
        elif kind == "openai" and not is_native():
            self.app.notify("maude update no longer manages ~/.config/opencode/opencode.json now that it holds your "
                            "custom provider.", timeout=8)

    @on(Button.Pressed, "#btn-oc-remove")
    def custom_remove(self) -> None:
        try:
            changed = remove_opencode_custom()  # also deletes ~/.maude/opencode-key
            remove_secret(custom_key_file("anthropic"))
            s = load_settings()
            if s.pop("custom", None) is not None:
                changed = True
                if not save_settings(s):
                    raise OSError("could not write ~/.maude/settings.json")
        except OSError as err:
            self._set_status(f"[bold red]Could not remove: {err}[/]")
            return
        for i in ("#creds-oc-url", "#creds-oc-model", "#creds-oc-key"):
            self.query_one(i, Input).value = ""
        self._set_status("Custom endpoint removed." if changed else "No custom endpoint was set up.")

    def _save_paste(self) -> None:
        text = self.query_one("#creds-text", TextArea).text
        # Empty textarea on the Paste tab is fine — the user may only
        # want to flip the routing checkbox at the bottom. Don't error.
        if not text.strip():
            return
        values = parse_creds_text(text)
        if not values:
            self._set_status("[bold red]No recognised credential lines found.[/]")
            raise _CredsValidation()
        merge_clauderc(values)
        os.environ.update(values)

    def _save_bedrock(self) -> None:
        ak = self.query_one("#creds-aws-key", Input).value.strip()
        sk = self.query_one("#creds-aws-secret", Input).value.strip()
        rg = self.query_one("#creds-aws-region", Input).value.strip() or "us-west-2"
        # If both auth fields are empty, the user is here just to flip
        # the routing checkbox — don't error, fall through to apply.
        if not ak and not sk:
            return
        if not ak or not sk:
            self._set_status(
                "[bold red]Access key id and secret are required.[/]"
            )
            raise _CredsValidation()
        write_aws_credentials(ak, sk, rg)
        # Also stash in clauderc so non-AWS consumers see env vars.
        env = {
            "AWS_ACCESS_KEY_ID":     ak,
            "AWS_SECRET_ACCESS_KEY": sk,
            "AWS_REGION":            rg,
            "AWS_PROFILE":           "bedrock",
            "CLAUDE_CODE_USE_BEDROCK": "1",
        }
        merge_clauderc(env)
        os.environ.update(env)

    def _save_foundry(self) -> None:
        url = self.query_one("#creds-foundry-url", Input).value.strip()
        key = self.query_one("#creds-foundry-key", Input).value.strip()
        # Same as Bedrock: empty form just means "flip routing only".
        if not url and not key:
            return
        if not url or not key:
            self._set_status(
                "[bold red]Both URL and API key are required.[/]"
            )
            raise _CredsValidation()
        env = {
            "ANTHROPIC_FOUNDRY_BASE_URL": url,
            "ANTHROPIC_FOUNDRY_API_KEY":  key,
            "CLAUDE_CODE_USE_FOUNDRY":    "1",
        }
        merge_clauderc(env)
        os.environ.update(env)

    @on(Button.Pressed, "#btn-creds-cancel")
    def cancel(self) -> None:
        self.dismiss(False)


class _CredsValidation(Exception):
    """Raised internally when a Save sub-handler has already set the
    status label and wants the outer Save to bail without dismissing."""
    pass


SEP_KEY = "__sep__"  # key of the rule row between no-sandbox and share projects (Windows)


class ProjectTable(DataTable):
    """The projects list. A right click moves the cursor to the row under the mouse and posts RightClicked (the
    plain DataTable would treat a click on the highlighted row as a selection, which opens the project)."""

    class RightClicked(Message):
        def __init__(self, x: int, y: int) -> None:
            super().__init__()
            self.x, self.y = x, y

    async def _on_click(self, event: events.Click) -> None:
        if event.button != 3:
            return  # the DataTable's own handler runs
        event.prevent_default()
        event.stop()
        row = event.style.meta.get("row", -1)
        if row >= 0:
            self.move_cursor(row=row)
            self.post_message(self.RightClicked(event.screen_x, event.screen_y))


class ConfirmDeleteScreen(ModalScreen[bool]):
    """Ask the user to confirm deletion."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def action_cancel(self) -> None:
        self.dismiss(False)

    def __init__(self, project_name: str, outside: bool = False) -> None:
        super().__init__()
        self.project_name = project_name
        self.outside = outside

    def compose(self) -> ComposeResult:
        with Container(id="confirm-box"):
            yield Label(f"Delete project '{self.project_name}'?", id="confirm-title")
            yield Label("Removed from the Maude list only. The folder is not deleted."
                        if self.outside else
                        "It will be moved to .deleted/  and can be recovered manually.",
                        id="confirm-sub")
            with Horizontal(id="confirm-buttons"):
                yield Button("Delete", variant="error",   id="btn-yes")
                yield Button("Cancel", variant="primary", id="btn-no")

    @on(Button.Pressed, "#btn-yes")
    def confirmed(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#btn-no")
    def cancelled(self) -> None:
        self.dismiss(False)


class AgentUpdateScreen(ModalScreen[bool]):
    """Weekly "Check for a <Agent> update?" question. Yes is focused (Enter = Yes); Escape = No."""

    AUTO_FOCUS = "#btn-yes"
    BINDINGS = [Binding("escape", "no", show=False)]

    def __init__(self, question: str) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Container(id="confirm-box"):
            yield Label(Text(self.question), id="confirm-title")
            with Horizontal(id="confirm-buttons"):
                yield Button("Yes", variant="primary", id="btn-yes")
                yield Button("No", id="btn-no")

    def action_no(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#btn-yes")
    def yes(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#btn-no")
    def no(self) -> None:
        self.dismiss(False)


class SSHKeyUnlockScreen(ModalScreen[None]):
    """Prompt for the SSH key passphrase and load it into ssh-agent.

    Triggered at TUI startup (sandbox; natively only when Maude started its own agent) or by To Github
    when ~/.ssh/id_ed25519 is encrypted but the running ssh-agent doesn't have it yet.
    """

    BINDINGS = [Binding("escape", "skip", show=False)]

    def action_skip(self) -> None:
        self.dismiss(None)

    def compose(self) -> ComposeResult:
        with Container(id="unlock-box"):
            yield Label("Unlock SSH key", id="unlock-title")
            yield Label(
                f"Your ~/.ssh/{active_ssh_key().name if is_native() else 'id_ed25519'} is passphrase-protected. Enter the\n"
                "passphrase to load it into ssh-agent so git push, gh, etc.\n"
                "work without prompting later."
                + ("\nIt is also stored in the macOS keychain." if IS_MAC else "")
                + ("\nThe Windows ssh-agent keeps the key loaded, even after a restart, until you run ssh-add -d." if IS_WIN else ""),
                id="unlock-help",
            )
            yield Input(placeholder="passphrase", id="unlock-pass", password=True)
            yield Label("", id="unlock-status")
            with Horizontal(id="unlock-buttons"):
                yield Button("Unlock", variant="success", id="btn-unlock-yes")
                yield Button("Skip",   variant="warning", id="btn-unlock-no")

    def on_mount(self) -> None:
        self.query_one("#unlock-pass", Input).focus()

    def _try_unlock(self) -> None:
        passphrase = self.query_one("#unlock-pass", Input).value
        if not passphrase:
            self.query_one("#unlock-status", Label).update(
                "[bold red]Enter a passphrase first.[/]"
            )
            return
        # Disable inputs and show a "working" message — ssh-add can take
        # a few seconds, especially if the agent has to be (re)started.
        # Run it in a worker thread so the UI stays responsive.
        for sel in ("#unlock-pass", "#btn-unlock-yes", "#btn-unlock-no"):
            try:
                self.query_one(sel).disabled = True
            except Exception:
                pass
        self.query_one("#unlock-status", Label).update("Adding key to agent…")
        self.run_worker(
            lambda: self._unlock_worker(passphrase),
            exclusive=True, thread=True,
        )

    def _unlock_worker(self, passphrase: str) -> None:
        ok, msg = ssh_add_with_passphrase(active_ssh_key() if is_native() else SSH_KEY_PATH, passphrase)
        # Hop back to the UI thread to update widgets / dismiss.
        self.app.call_from_thread(self._unlock_done, ok, msg)

    def _unlock_done(self, ok: bool, msg: str) -> None:
        if ok:
            self.app.notify("SSH key added to agent.")
            self.dismiss(None)
            return
        # Re-enable controls so the user can retry.
        for sel in ("#unlock-pass", "#btn-unlock-yes", "#btn-unlock-no"):
            try:
                self.query_one(sel).disabled = False
            except Exception:
                pass
        last = (msg.splitlines()[-1] if msg else "ssh-add failed").strip()
        self.query_one("#unlock-status", Label).update(
            f"[bold red]{last}[/]"
        )
        # Re-focus the passphrase field for retry.
        try:
            self.query_one("#unlock-pass", Input).focus()
        except Exception:
            pass

    @on(Button.Pressed, "#btn-unlock-yes")
    def on_unlock(self) -> None:
        self._try_unlock()

    @on(Input.Submitted, "#unlock-pass")
    def on_submit(self) -> None:
        self._try_unlock()

    @on(Button.Pressed, "#btn-unlock-no")
    def on_skip(self) -> None:
        self.dismiss(None)


class NewProjectScreen(ModalScreen[Optional[tuple]]):  # not `X | None`: evaluated at runtime, Python 3.9 fails
    """Prompt for a new project name and for Home or Work (nothing preselected, Create stays off until one is chosen).
    Dismisses with (name, "home" | "work"), or None."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def action_cancel(self) -> None:
        self.dismiss(None)

    def __init__(self, split: bool = True) -> None:
        super().__init__()
        self.split = split  # False: no Home/Work choice, Create is on at once

    def compose(self) -> ComposeResult:
        with Container(id="new-box"):
            yield Label("New Project", id="new-title")
            yield Label("Spaces are replaced with hyphens automatically.", id="new-sub")
            yield Input(placeholder="project-name", id="new-input")
            if self.split:
                yield Label("Is this project for Home or Work?", id="new-sub2")
                with RadioSet(id="new-tag"):
                    yield RadioButton("Home")
                    yield RadioButton("Work")
            with Horizontal(id="new-buttons"):
                yield Button("Create", variant="success", id="btn-create", disabled=self.split)
                yield Button("Cancel", variant="primary", id="btn-cancel")

    @on(RadioSet.Changed, "#new-tag")
    def tag_chosen(self) -> None:
        self.query_one("#btn-create", Button).disabled = False

    @on(Button.Pressed, "#btn-create")
    def create(self) -> None:
        idx = self.query_one("#new-tag", RadioSet).pressed_index if self.split else None
        if self.split and idx not in (0, 1):
            return
        name, why = valid_project_name(self.query_one("#new-input", Input).value, PROJECTS_DIR)
        if why:
            self.notify(why, severity="error")
        elif name:
            self.dismiss((name, USAGE_MODES[idx] if self.split else None))

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    def submitted(self) -> None:
        if not self.query_one("#btn-create", Button).disabled:
            self.create()


class HomeWorkScreen(ModalScreen[Optional[str]]):
    """Ask whether a project is Home or Work. Dismisses with "home", "work" or None (Cancel: nothing is stored, a
    project without a tag is asked again at the next open)."""

    AUTO_FOCUS = "#btn-home"
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, name: str, current: str | None = None) -> None:
        super().__init__()
        self.project_name = name
        self.current = current

    def action_cancel(self) -> None:
        self.dismiss(None)

    def compose(self) -> ComposeResult:
        with Container(id="confirm-box"):
            yield Label(Text("Is '%s' a Home or a Work project?" % self.project_name if not self.current else
                             "Change '%s' (now %s) to:" % (self.project_name, self.current.capitalize())),
                        id="confirm-title")
            yield Label("Home and Work allow different agents and platforms (Settings > Work/Home). "
                        "Press t on a project to change this later.", id="confirm-sub")
            with Horizontal(id="confirm-buttons"):
                yield Button("Home", variant="primary", id="btn-home")
                yield Button("Work", variant="primary", id="btn-work")
                yield Button("Cancel", id="btn-no")

    @on(Button.Pressed, "#btn-home")
    def home(self) -> None:
        self.dismiss("home")

    @on(Button.Pressed, "#btn-work")
    def work(self) -> None:
        self.dismiss("work")

    @on(Button.Pressed, "#btn-no")
    def no(self) -> None:
        self.dismiss(None)


class ProjectMenuScreen(ModalScreen[Optional[str]]):
    """Context menu of a project row (right click, or m / Shift+F10). Dismisses with the id of the chosen entry
    (open, home, work, unflag, rename, delete) or None. `pos` = (x, y) of the mouse, None = near the top left."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, name: str, tag: str | None, can_rename: bool, pos: tuple | None = None, split: bool = True) -> None:
        super().__init__()
        self.split = split  # False: no Home, Work or Remove flag entries
        self.project_name = name
        self.tag = tag
        self.can_rename = can_rename
        self.pos = pos

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _entries(self) -> list:
        mark = lambda t: " (now)" if self.tag == t else ""
        out = [("open", "Open")]
        if self.split:
            out += [("home", "Home" + mark("home")), ("work", "Work" + mark("work"))]
        if self.split and self.tag:
            out.append(("unflag", "Remove Home/Work flag"))
        if self.can_rename:
            out.append(("rename", "Rename\u2026"))
        out.append(("delete", "Delete"))
        return out

    def compose(self) -> ComposeResult:
        entries = self._entries()
        box = OptionList(*[Option(Text(label), id=oid) for oid, label in entries], id="pmenu")
        box.styles.height = len(entries) + 2
        yield box

    def on_mount(self) -> None:
        box = self.query_one("#pmenu", OptionList)
        w, h = self.app.size
        x, y = self.pos if self.pos else (4, 4)
        box.styles.offset = (max(0, min(x, w - 30)), max(0, min(y, h - (box.styles.height.value or 8))))
        box.focus()

    @on(OptionList.OptionSelected, "#pmenu")
    def chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def on_click(self, event: events.Click) -> None:
        """A click outside the menu closes it, like any context menu."""
        if event.widget is self:
            self.dismiss(None)


class RenameProjectScreen(ModalScreen[Optional[str]]):
    """Ask for the new name of a share project. Checks it with valid_project_name and stays open with the reason
    when it is not valid. Dismisses with the new name (slugified) or None."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def action_cancel(self) -> None:
        self.dismiss(None)

    def compose(self) -> ComposeResult:
        with Container(id="new-box"):
            yield Label(Text("Rename '%s'" % self.path.name), id="new-title")
            yield Label("Spaces are replaced with hyphens automatically.", id="new-sub")
            yield Input(value=self.path.name, id="new-input")
            yield Label("", id="rename-err")
            with Horizontal(id="new-buttons"):
                yield Button("Rename", variant="success", id="btn-rename")
                yield Button("Cancel", variant="primary", id="btn-cancel")

    def on_mount(self) -> None:
        self.query_one("#new-input", Input).focus()

    @on(Button.Pressed, "#btn-rename")
    def rename(self) -> None:
        name, err = valid_project_name(self.query_one("#new-input", Input).value, self.path.parent, self.path.name)
        if err:
            self.query_one("#rename-err", Label).update(Text(err))
            return
        self.dismiss(name)

    @on(Button.Pressed, "#btn-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    def submitted(self) -> None:
        self.rename()


class NoticeScreen(ModalScreen[None]):
    """A one-time message with an OK button."""

    AUTO_FOCUS = "#btn-ok"
    BINDINGS = [Binding("escape", "ok", show=False)]

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def compose(self) -> ComposeResult:
        with Container(id="confirm-box"):
            yield Label("Home and Work", id="confirm-title")
            yield Label(Text(self.text), id="confirm-sub")
            with Horizontal(id="confirm-buttons"):
                yield Button("OK", variant="primary", id="btn-ok")

    def action_ok(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-ok")
    def ok(self) -> None:
        self.dismiss(None)


class GitSetupWizard(ModalScreen[bool]):
    """Multi-step wizard that walks the user through Git/SSH/GPG setup.

    Steps:
        1. GitHub identity (username → fetch name + email)
        2. SSH key (generate or detect, then paste pubkey at github.com)
        3. Authenticate the gh CLI via web flow (TUI suspends).
           When gh auth succeeds, the wizard also silently generates an
           ed25519 GPG signing key (no passphrase) and uploads it via
           `gh gpg-key add` — no GPG step is shown to the user.
        4. Final config + keychain
    """

    BINDINGS = [Binding("escape", "cancel", show=False)]

    STEP_TITLES = (
        "Step 1 of 4 — GitHub Identity",
        "Step 2 of 4 — SSH Key",
        "Step 3 of 4 — Authenticate gh CLI",
        "Step 4 of 4 — Git Config & Keychain",
    )
    # Windows/macOS: SSH commit signing instead of GPG, no keychain package/.bashrc block.
    NATIVE_STEP_TITLES = (
        STEP_TITLES[0], STEP_TITLES[1], STEP_TITLES[2],
        "Step 4 of 4 — Git Config & Signing",
    )

    def _title(self, step: int) -> str:
        return (self.NATIVE_STEP_TITLES if is_native() else self.STEP_TITLES)[step]

    def __init__(self) -> None:
        super().__init__()
        self.step = 0
        self.signing_uploaded = False   # native: SSH signing key is registered on GitHub
        self._use_refresh = False       # native, already logged in: only add the signing scope
        self._need_scope = False        # the signing key upload failed for a missing scope
        # Carried across steps:
        self.username = ""
        self.full_name = git_config_get("user.name")
        self.email     = git_config_get("user.email")
        self.ssh_key_path: str | None = None
        self.ssh_passphrase = ""
        self.gpg_key_id: str | None = None
        self.gpg_passphrase = ""
        self.gpg_uploaded = False
        self._dismissed = False
        self._jobs = 0          # running background jobs
        self._held: list = []   # buttons they disabled

    # ── Top-level layout ────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        with Container(id="wiz-box"):
            yield Label(self._title(0), id="wiz-title")
            yield Container(id="wiz-body")
            yield Log(id="wiz-log", auto_scroll=True, max_lines=200)
            with Horizontal(id="wiz-buttons"):
                yield Button("Back",   id="wiz-back",   variant="default")
                yield Button("Skip",   id="wiz-skip",   variant="warning")
                yield Button("Next",   id="wiz-next",   variant="success")
                yield Button("Cancel", id="wiz-cancel", variant="error")

    async def on_mount(self) -> None:
        await self._render_step()
        if IS_WIN or IS_MAC:
            self.call_after_refresh(self._offer_missing_tools)

    def _offer_missing_tools(self) -> None:
        """Windows: offer MinGit / GitHub CLI (per-user, no admin) when missing. macOS: git via the
        Command Line Tools or Homebrew, gh via Homebrew (or the hint). The offers ask on the
        console, so the TUI is suspended; the user asked for Git setup, so ask again even if declined."""
        if IS_MAC:
            if _mac_find("git") and _mac_find("gh"):
                return
        elif plat_tool("git") and plat_tool("gh"):
            return
        try:
            with self.app.suspend(), console_sigint():
                try:
                    if IS_MAC:
                        mac_ensure_tool("git")
                        mac_ensure_tool("gh")
                        if not (_mac_find("git") and _mac_find("gh")):  # let the user read why
                            _pause("Press Enter to go back to Maude. ")
                    else:
                        mx.reset_offers()
                        mx.offer_git()
                        mx.offer_gh()
                        if not (plat_tool("git") and plat_tool("gh")):  # let the user read why
                            _pause("Press Enter to go back to Maude. ")
                except KeyboardInterrupt:  # Ctrl+C at a prompt: back to the wizard
                    pass
        except Exception as err:  # never take the wizard down
            self._log(f"Could not run the installer offer: {err}")
        self.app.call_after_refresh(self._rerender_current_step)

    def action_cancel(self) -> None:
        if not self._dismissed:
            self._dismissed = True
            self.dismiss(False)

    # ── Step rendering ──────────────────────────────────────────────

    def _set_buttons(self, *, back=True, skip=False, next_label="Next") -> None:
        self.query_one("#wiz-back",  Button).disabled = not back
        skip_btn = self.query_one("#wiz-skip", Button)
        skip_btn.display = skip
        self.query_one("#wiz-next",  Button).label = next_label

    def _run_bg(self, work, done, status: str = "") -> None:
        """Run `work(log)` in a thread with the buttons disabled, then `done(result)` on the UI thread. The result is
        ignored if the wizard was closed meanwhile; an exception becomes a log line."""
        if not self._jobs:
            self._held = [b for b in self.query(Button) if not b.disabled]
            for b in self._held:
                b.disabled = True
        self._jobs += 1
        if status:
            self._log(status)

        def finish(result, error) -> None:
            self._jobs -= 1
            if self not in self.app.screen_stack:
                return
            if not self._jobs:
                for b in self._held:
                    b.disabled = False
            if error:
                self._log(f"  ! unexpected error: {error}")
            else:
                done(result)

        def job() -> None:
            result = error = None
            try:
                result = work(lambda m: self.app.call_from_thread(self._log, m))
            except Exception as err:
                error = err
            self.app.call_from_thread(finish, result, error)

        self.run_worker(job, thread=True)

    def _log(self, msg: str) -> None:
        if not self.query("#wiz-log"):  # closed while a background job was still running
            return
        log = self.query_one("#wiz-log", Log)
        log.write_line(msg)
        # auto_scroll=True on the Log already calls scroll_end after each
        # write_line, but doing it explicitly here is belt-and-suspenders
        # for the case where writes come from a worker thread and the
        # widget hasn't measured yet.
        log.scroll_end(animate=False)

    async def _render_step(self) -> None:
        # IMPORTANT: remove_children() returns an AwaitRemove and only
        # actually detaches the old widgets when awaited. Without the
        # await, mounting fresh widgets with the same id would collide
        # with the still-mounted old ones (DuplicateIds at runtime).
        self.query_one("#wiz-title", Label).update(self._title(self.step))
        body = self.query_one("#wiz-body", Container)
        await body.remove_children()
        if self.step == 0:
            self._render_identity(body)
            self._set_buttons(back=False, skip=False, next_label="Next")
        elif self.step == 1:
            self._render_ssh(body)
            self._set_buttons(back=True, skip=True, next_label="Next")
        elif self.step == 2:
            self._set_buttons(back=True, skip=True, next_label="Next")
            self._render_gh_auth(body)  # last: it disables the buttons while it checks
        elif self.step == 3:
            self._render_final(body)
            self._set_buttons(back=True, skip=False, next_label="Finish")
        # Park focus on the most useful widget for the current step,
        # after mount has flushed.
        self.call_after_refresh(self._focus_step_default)

    def _focus_step_default(self) -> None:
        candidates = {
            0: ["#wiz-username"],
            1: ["#wiz-ssh-pass", "#wiz-ssh-pass-verify"],
            2: ["#wiz-gh-auth"],
            3: ["#wiz-next"],
        }
        for sel in candidates.get(self.step, []):
            try:
                self.query_one(sel).focus()
                return
            except Exception:
                continue

    @staticmethod
    def _link(url: str) -> Text:
        """Build a clickable URL fragment without going through the
        markup parser (which doesn't accept unquoted colons in values)."""
        return Text(url, style=f"link {url} #72c09a")

    # Step 1: GitHub identity
    def _render_identity(self, body: Container) -> None:
        msg = Text(
            "Enter your GitHub username and press Enter — we'll fetch your "
            "public name and email from github.com automatically.\n"
        )
        msg.append("No account yet? Sign up at ")
        msg.append_text(self._link("https://github.com/signup"))
        msg.append(" (Ctrl+click).")
        body.mount(Label(msg))
        body.mount(Input(placeholder="github-username", id="wiz-username",
                         value=self.username))
        body.mount(Button("Look up", id="wiz-lookup", variant="primary"))

        # Confirmation/override fields — hidden until the API lookup succeeds.
        # The user sees them only when there's something to confirm.
        already_have = bool(self.full_name and self.email)
        name_label = Label("Full name:", id="wiz-name-label")
        name_input = Input(placeholder="Your Name", id="wiz-name",
                           value=self.full_name)
        email_label = Label("Email:", id="wiz-email-label")
        email_input = Input(placeholder="you@example.com", id="wiz-email",
                            value=self.email)
        for w in (name_label, name_input, email_label, email_input):
            w.display = already_have
        body.mount(name_label)
        body.mount(name_input)
        body.mount(email_label)
        body.mount(email_input)

    # Step 2: SSH key
    def _render_ssh(self, body: Container) -> None:
        existing = existing_ssh_key()
        self.ssh_key_path = existing
        if is_native() and not openssh_available():
            body.mount(Label(Text(OPENSSH_MISSING_MSG + "\nOr click Skip.")))
            return
        if existing:
            pub = read_ssh_pubkey(existing)
            body.mount(Label(Text.from_markup(
                f"Found existing SSH key: [bold]{existing}[/]\n"
                "Public key (already on disk — copy this if you haven't yet "
                "added it to GitHub):"
            )))
            body.mount(TextArea(pub, id="wiz-ssh-pub", read_only=True,
                                show_line_numbers=False))
            paste_msg = Text("Paste the public key at ")
            paste_msg.append_text(self._link("https://github.com/settings/ssh/new"))
            paste_msg.append_text(Text.from_markup(
                " (Ctrl+click), then press [bold]Verify[/]."
            ))
            body.mount(Label(paste_msg))
            body.mount(Label("Passphrase (only if your key has one):"))
            body.mount(Input(placeholder="passphrase", id="wiz-ssh-pass-verify",
                             password=True, value=self.ssh_passphrase))
            body.mount(Horizontal(
                Button("Verify GitHub auth", id="wiz-ssh-verify", variant="primary"),
                id="wiz-ssh-actions",
            ))
        else:
            if is_native():
                body.mount(Label(Text(
                    "No SSH key found at ~/.ssh/id_ed25519.\n"
                    + ("Leave the passphrase blank for a key without one (recommended on Windows: the "
                       "OpenSSH ssh-agent service is off by default and enabling it needs an "
                       "administrator). With a passphrase, git asks for it unless that service runs."
                       if IS_WIN else
                       "A passphrase is stored in the macOS keychain, so you type it only once.")
                    + "\nThen click Generate ed25519 key."
                )))
            else:
                body.mount(Label("No SSH key found at ~/.ssh/id_ed25519."))
                body.mount(Label(
                    "Set a passphrase (strongly recommended), confirm it,"
                ))
                body.mount(Label("then click Generate ed25519 key."))
            body.mount(Label("Passphrase (leave blank for none):"))
            body.mount(Input(placeholder="passphrase", id="wiz-ssh-pass",
                             password=True))
            body.mount(Label("Confirm passphrase:"))
            body.mount(Input(placeholder="confirm",   id="wiz-ssh-pass2",
                             password=True))
            body.mount(Horizontal(
                Button("Generate ed25519 key", id="wiz-ssh-gen", variant="success"),
                id="wiz-ssh-actions",
            ))

    # Step 3: Authenticate the gh CLI
    def _render_gh_auth(self, body: Container) -> None:
        status = Label("Checking GitHub sign-in…")
        body.mount(status)

        def done(already: bool) -> None:
            if status.is_attached:  # not replaced by a newer render
                status.remove()
                self._fill_gh_auth(body, already)
                self._focus_step_default()

        self._run_bg(lambda log: gh_is_authed(), done)

    def _fill_gh_auth(self, body: Container, already: bool) -> None:
        if not gh_exe():
            if IS_WIN:
                hint = ("Close this wizard and open it again: Maude offers to install it for you "
                        "(no administrator needed), or get it from https://cli.github.com.")
            elif IS_MAC:
                hint = "Run [bold]brew install gh[/] in another terminal, then come back."
            else:
                hint = "Run [bold]mom install -y gh[/] in another terminal, then come back."
            body.mount(Label(Text.from_markup(
                "[yellow]gh CLI is not installed.[/]\n\n" + hint
                + " Or click [bold]Skip[/] to skip GitHub auth."
            )))
            return
        if already:
            body.mount(Label(Text.from_markup(
                "[green]✓ gh CLI is already authenticated.[/]\n\n"
                "Click [bold]Next[/] to move on. Use "
                "[bold]Re-authenticate[/] to switch accounts."
            )))
        elif is_native():
            body.mount(Label(Text(
                "We'll run `gh auth login --web`. Your browser opens by itself: "
                "enter the one-time code shown below and authorize GitHub CLI.\n\n"
                "Afterwards the wizard registers your SSH key on GitHub as a commit "
                "signing key (SSH signing, no GPG), so your commits show as Verified."
            )))
        else:
            tip = Text(
                "We'll run `gh auth login --web --skip-ssh-key`. The TUI will "
                "suspend; gh prints a URL and a one-time code in the terminal.\n"
                "Ctrl+click the URL to open it on the Windows side, paste the "
                "code, and return here.\n\n"
                "When you come back, the wizard will silently generate an "
                "ed25519 GPG signing key (no passphrase) and upload it via gh."
            )
            body.mount(Label(tip))
        body.mount(Horizontal(
            Button("Re-authenticate" if already else "Authenticate now",
                   id="wiz-gh-auth", variant="primary"),
            id="wiz-gh-actions",
        ))

    # Step 4: Final config + keychain
    def _render_final(self, body: Container) -> None:
        if is_native():
            extra = "  • Sign commits with your SSH key (gpg.format = ssh)\n"
            if IS_MAC:
                extra += "  • Keep the key in the macOS agent and keychain (~/.ssh/config)\n"
            body.mount(Label(
                "Finalise the setup:\n"
                f"  • git config user.name = [bold]{self.full_name}[/]\n"
                f"  • git config user.email = [bold]{self.email}[/]\n"
                "  • init.defaultBranch = [bold]main[/]\n"
                + extra + "\n"
                "Click [bold]Finish[/] to apply, or [bold]Back[/] to revisit a step."
            ))
            return
        body.mount(Label(
            "Finalise the setup:\n"
            f"  • git config user.name = [bold]{self.full_name}[/]\n"
            f"  • git config user.email = [bold]{self.email}[/]\n"
            "  • init.defaultBranch = [bold]main[/]\n"
            "  • Install [bold]keychain[/] via mom (if missing)\n"
            "  • Add a keychain block to ~/.bashrc\n\n"
            "Click [bold]Finish[/] to apply, or [bold]Back[/] to revisit a step."
        ))

    # ── Button dispatch ─────────────────────────────────────────────

    @on(Button.Pressed, "#wiz-cancel")
    def on_cancel(self) -> None:
        self.action_cancel()

    @on(Button.Pressed, "#wiz-back")
    async def on_back(self) -> None:
        if self.step > 0:
            self.step -= 1
            await self._render_step()

    @on(Button.Pressed, "#wiz-skip")
    async def on_skip(self) -> None:
        self._log(f"[skipped] {self._title(self.step)}")
        await self._advance()

    @on(Button.Pressed, "#wiz-next")
    async def on_next(self) -> None:
        if self.step == 0:
            await self._capture_identity_then_advance()
        elif self.step == 1:
            await self._advance_if_ssh_ready()
        elif self.step == 2:
            await self._advance_if_gh_authed()
        elif self.step == 3:
            self._finish()

    async def _advance(self) -> None:
        if self.step < 3:
            self.step += 1
            await self._render_step()

    # ── Step 1 actions ──────────────────────────────────────────────

    @on(Button.Pressed, "#wiz-lookup")
    def on_lookup_button(self) -> None:
        self._do_github_lookup()

    @on(Input.Submitted, "#wiz-username")
    def on_username_submitted(self) -> None:
        # Pressing Enter in the username input triggers the lookup.
        self._do_github_lookup()

    def _do_github_lookup(self) -> None:
        if self._jobs:
            return
        username = self.query_one("#wiz-username", Input).value.strip()
        if not username:
            self._log("Enter a GitHub username first.")
            return
        self._run_bg(lambda log: fetch_github_user(username), lambda info: self._show_github_user(username, info),
                     f"Looking up github.com/{username}…")

    def _show_github_user(self, username: str, info: dict | None) -> None:
        if info is None:
            self._log(f"User '{username}' not found. Create one at "
                      "https://github.com/signup")
            return
        self.username   = info["login"]
        self.full_name  = info["name"]
        self.email      = info["email"]
        # Reveal & populate the confirmation fields.
        for wid in ("#wiz-name-label", "#wiz-name",
                    "#wiz-email-label", "#wiz-email"):
            self.query_one(wid).display = True
        self.query_one("#wiz-name",  Input).value = info["name"]
        self.query_one("#wiz-email", Input).value = info["email"]
        noreply = "users.noreply.github.com" in info["email"]
        suffix = "  (email private — using GitHub noreply alias)" if noreply else ""
        self._log(f"Found: {info['name']} <{info['email']}>"
                  f"  →  {info['html_url']}{suffix}")

    async def _capture_identity_then_advance(self) -> None:
        self.username  = self.query_one("#wiz-username", Input).value.strip()
        self.full_name = self.query_one("#wiz-name",     Input).value.strip()
        self.email     = self.query_one("#wiz-email",    Input).value.strip()
        if not self.full_name or not self.email:
            self._log("Name and email are required to continue.")
            return
        await self._advance()

    # ── Step 2 actions ──────────────────────────────────────────────

    @on(Button.Pressed, "#wiz-ssh-gen")
    def on_ssh_gen(self) -> None:
        p1 = self.query_one("#wiz-ssh-pass",  Input).value
        p2 = self.query_one("#wiz-ssh-pass2", Input).value
        if p1 != p2:
            self._log("Passphrases do not match.")
            return
        comment = self.email or self.username or "maude"

        def done(result) -> None:
            ok, msg = result
            self._log(msg)
            if ok:
                self.ssh_key_path   = str(SSH_KEY_PATH)
                self.ssh_passphrase = p1   # carry over so Verify can unlock the key
                self._rerender_current_step()  # re-render to show the pubkey

        self._run_bg(lambda log: generate_ssh_key(p1, comment=comment), done, "Generating ed25519 SSH key…")

    @on(Button.Pressed, "#wiz-ssh-verify")
    def on_ssh_verify(self) -> None:
        # Pull the passphrase from the verify-time input so users with an
        # existing passphrase-protected key can also test.
        try:
            self.ssh_passphrase = self.query_one("#wiz-ssh-pass-verify", Input).value
        except Exception:
            pass
        def done(result) -> None:
            ok, msg = result
            self._log(msg)
            if ok:
                self._log("[green]✓ SSH auth to GitHub works.[/]")

        passphrase = self.ssh_passphrase
        self._run_bg(lambda log: verify_ssh_github(passphrase), done, "Running: ssh -T git@github.com …")

    async def _advance_if_ssh_ready(self) -> None:
        if not self.ssh_key_path:
            self._log("Generate an SSH key first, or click Skip.")
            return
        await self._advance()

    # ── Step 3 actions: gh CLI auth + silent GPG provisioning ──────

    @on(Button.Pressed, "#wiz-gh-auth")
    def on_gh_auth(self) -> None:
        if not gh_exe():
            self._log("gh CLI is not installed (Windows: reopen this wizard to install it; "
                      "macOS: brew install gh; sandbox: mom install -y gh)."
                      if is_native() else "gh CLI is not installed (try `mom install -y gh`).")
            return
        # Run gh in a worker thread and stream its stdout into the Log
        # widget. Suspending the TUI doesn't work reliably here — gh's
        # interactive "Press Enter" prompt closes immediately on EOF —
        # so we keep the TUI up, feed Enter on stdin ourselves, and let
        # the user Ctrl+click the URL straight from the wizard log.
        self.query_one("#wiz-gh-auth", Button).disabled = True
        # Only a missing scope is fixed with `gh auth refresh -s`; an explicit Re-authenticate is a full login
        # (refresh cannot switch accounts).
        self._use_refresh, self._need_scope = is_native() and self._need_scope, False  # worker checks the login
        self._log("─────────────── How this works ───────────────")
        if is_native():
            self._log("1. gh prints a one-time code below (e.g. ABCD-1234)")
            self._log("2. Your browser opens by itself (else open https://github.com/login/device)")
            self._log("3. Enter the code, then click 'Authorize GitHub CLI'")
            self._log("4. Come back here — gh detects the auth automatically")
        else:
            self._log("1. gh prints a one-time code below (e.g. ABCD-1234)")
            self._log("2. On your Windows host, open this URL (Ctrl+click):")
            self._log("     https://github.com/login/device")
            self._log("3. Paste the code, then click 'Authorize GitHub CLI'")
            self._log("4. Come back here — gh detects the auth automatically")
        self._log("─────────────────────────────────────────────")
        self.run_worker(self._gh_auth_worker, exclusive=True, thread=True)

    def _gh_auth_worker(self) -> None:
        """Spawn gh, stream output to the Log, and call back when it exits.

        Older gh versions don't support `--skip-ssh-key`. To suppress
        the "Upload your SSH public key?" prompt we temporarily move
        the .pub file aside while gh runs, then restore it. Step 2
        already uploaded it manually, so gh has nothing to do here
        beyond authenticating.
        """
        pub      = SSH_KEY_PATH.with_suffix(".pub")
        pub_tmp  = pub.with_suffix(".pub.maude-tmp")
        moved    = False
        self._use_refresh = self._use_refresh and gh_is_authed()
        native   = is_native()  # Windows/macOS: gh is recent (--skip-ssh-key) and opens a real browser
        if pub.exists() and not native:
            try:
                pub.rename(pub_tmp)
                moved = True
            except OSError:
                pass
        # Output we don't want cluttering the log: xdg-open / wslview etc.
        # exhausting their list of "browser not found" candidates.
        noise_substrings = (
            "xdg-open:",
            "x-www-browser",
            "www-browser",
            "firefox", "iceweasel", "seamonkey", "mozilla",
            "epiphany", "konqueror", "chromium", "google-chrome",
            "links2", "elinks", "links", "lynx", "w3m",
            "no method available for opening",
        )
        try:
            try:
                proc = subprocess.Popen(
                    # Scope needed to upload the signing key after auth completes
                    # (GPG key in the sandbox, SSH signing key natively).
                    (gh_refresh_cmd(gh_exe() or "gh") if self._use_refresh else gh_login_cmd(gh_exe() or "gh"))
                    if native else
                    ["gh", "auth", "login",
                     "--hostname", "github.com",
                     "--git-protocol", "ssh",
                     "--web",
                     "--scopes", "write:gpg_key"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True, bufsize=1,
                )
            except FileNotFoundError as err:
                self.app.call_from_thread(self._log, f"gh failed to launch: {err}")
                self.app.call_from_thread(self._gh_auth_done, 1, gh_is_authed())
                return
            # gh prints the one-time code, then "Press Enter to open browser".
            # Send a newline so it proceeds past that prompt to the polling
            # phase. xdg-open will fail (no browser inside WSL) but gh keeps
            # polling until the user completes auth in their Windows browser.
            if proc.stdin:
                try:
                    proc.stdin.write("\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.stdout:
                for line in iter(proc.stdout.readline, ""):
                    line = line.rstrip()
                    if not line:
                        continue
                    if not native and any(s in line for s in noise_substrings):
                        continue
                    self.app.call_from_thread(self._log, line)
            rc = proc.wait()
        finally:
            if moved:
                try:
                    pub_tmp.rename(pub)
                except OSError:
                    pass
        self.app.call_from_thread(self._gh_auth_done, rc, gh_is_authed())

    def _gh_auth_done(self, returncode: int, authed: bool) -> None:
        if self not in self.app.screen_stack:
            return
        try:
            self.query_one("#wiz-gh-auth", Button).disabled = False
        except Exception:
            pass
        # Refresh the step afterwards so the button label flips to "Re-authenticate".
        def refresh() -> None:
            self.app.call_after_refresh(self._rerender_current_step)

        if authed:
            self._log("[green]✓ gh CLI authenticated.[/]")
            self._run_bg(self._provision_signing, lambda _: refresh())
        else:
            self._log(f"gh auth did not complete (exit code: {returncode}).")
            refresh()

    def _rerender_current_step(self) -> None:
        # Schedule the async re-render from sync context.
        self.run_worker(self._render_step, exclusive=False)

    def _provision_signing(self, log) -> None:
        """Worker thread. Sandbox: silent GPG signing key. Windows/macOS: register the SSH key as a signing key."""
        if is_native():
            self._provision_ssh_signing_now(log)
        else:
            self._provision_gpg_now(log)

    def _provision_ssh_signing_now(self, log) -> None:
        """Windows/macOS: upload the SSH public key to GitHub as a signing key (no GPG)."""
        if not self.ssh_key_path:
            log("No SSH key chosen in step 2; skipping the signing key.")
            return
        pub = read_ssh_pubkey(self.ssh_key_path)
        if not pub:
            log(f"Could not read {self.ssh_key_path}.pub; skipping the signing key.")
            return
        log("Registering your SSH key on GitHub as a signing key…")
        ok, msg = gh_upload_key("ssh-signing-key", pub, "Maude (TUI) signing")
        if ok:
            log("✓ " + msg)
            self.signing_uploaded = True
        else:
            log("✗ " + msg)
            if "scope" in msg.lower():
                self._need_scope = True  # the next press only adds the scope (gh auth refresh)
                log("Click 'Re-authenticate' above — this adds the "
                          f"{GH_SIGNING_SCOPE} scope, which lets the upload succeed.")

    def _provision_gpg_now(self, log) -> None:
        """Silent ed25519 GPG signing key + auto-upload via gh."""
        if not shutil.which("gpg"):
            log("gpg is not installed; skipping signing key. "
                      "Install with `mom install -y gnupg` and re-run.")
            return
        if not self.gpg_key_id:
            existing_id = existing_gpg_key(self.email)
            if existing_id:
                log(f"Reusing existing GPG key for {self.email}: {existing_id}")
                self.gpg_key_id = existing_id
            else:
                log("Generating ed25519 GPG signing key (no passphrase)…")
                key_id, msg = generate_gpg_key(self.full_name, self.email, "")
                log(msg)
                if not key_id:
                    return
                self.gpg_key_id = key_id
        log("Uploading GPG public key via gh…")
        pub = export_gpg_pubkey(self.gpg_key_id)
        if not pub:
            log("Could not export GPG public key.")
            return
        ok, msg = gh_upload_key("gpg-key", pub, "Maude (TUI)")
        if ok:
            log("✓ " + msg)
            self.gpg_uploaded = True
        else:
            log("✗ " + msg)
            if "scope" in msg.lower() or "scopes" in msg.lower():
                log("Click 'Re-authenticate' above — the wizard now")
                log("requests write:gpg_key, which will let the upload succeed.")

    async def _advance_if_gh_authed(self) -> None:
        # If authed, ensure the GPG key is generated AND uploaded. Both
        # paths are idempotent, so it's safe to call again after a
        # re-auth that granted the missing scope.
        done = self.signing_uploaded if is_native() else (self.gpg_key_id and self.gpg_uploaded)
        if done:
            await self._advance()
            return

        def work(log) -> None:
            if gh_is_authed():
                self._provision_signing(log)

        self._run_bg(work, lambda _: self.run_worker(self._advance()), "Checking GitHub sign-in…")

    # ── Step 4: finalise ────────────────────────────────────────────

    def _finish(self) -> None:
        self._log("Applying git config…")
        if self.full_name: git_config_set("user.name",          self.full_name)
        if self.email:     git_config_set("user.email",         self.email)
        git_config_set("init.defaultBranch", "main")
        if is_native():
            self._finish_native()
            return
        if self.gpg_key_id:
            git_config_set("user.signingkey", self.gpg_key_id)
            git_config_set("commit.gpgsign",  "true")
            self._log(f"  user.signingkey = {self.gpg_key_id}, commit.gpgsign = true")

        def work(log) -> None:
            ok, msg = install_keychain_via_mom()
            log(msg)
            log("Wiring keychain into ~/.bashrc…")
            if add_keychain_to_bashrc():
                log("  ✓ ~/.bashrc updated.")
            else:
                log("  ! could not update ~/.bashrc (read-only, or an unfinished Maude block: left unchanged).")

        def done(_) -> None:
            self._log("[green]✓ Setup complete.[/]")
            self._dismissed = True
            self.dismiss(True)

        self._run_bg(work, done, "Installing keychain via mom (if missing)…")

    def _finish_native(self) -> None:
        """Windows/macOS tail of step 4. The slow parts (ssh-add, the signing test) run in a worker
        thread so the UI never freezes."""
        for sel in ("#wiz-next", "#wiz-back", "#wiz-cancel", "#wiz-skip"):
            try:
                self.query_one(sel).disabled = True
            except Exception:
                pass
        self._log("Checking SSH and signing…")
        self.run_worker(self._finish_native_work, thread=True)

    def _finish_native_work(self) -> None:
        def log(m: str) -> None:
            self.app.call_from_thread(self._log, m)
        try:
            self._finish_native_steps(log)
        except Exception as err:  # never leave the wizard stuck with disabled buttons
            log(f"  ! unexpected error: {err}")
        self.app.call_from_thread(self._finish_native_done)

    def _finish_native_done(self) -> None:
        if self not in self.app.screen_stack:
            return
        self._log("[green]✓ Setup complete.[/]")
        self._dismissed = True
        self.dismiss(True)

    def _finish_native_steps(self, log) -> None:
        git = plat_tool("git")
        if not git:
            log("! git is not installed, so nothing could be written to your git config. "
                "Reopen this wizard to install it.")
        key = Path(self.ssh_key_path) if self.ssh_key_path else None
        pub = key.with_suffix(".pub") if key else None
        ssh_ok = openssh_available()
        if not ssh_ok:
            log("! " + OPENSSH_MISSING_MSG)
        if git:
            pair = apply_ssh_command(git_path=git)  # MinGit only; independent of signing
            if pair:
                log(f"  {pair[0]} = {pair[1]}")
        if IS_MAC and ensure_mac_ssh_config(Path.home() / ".ssh" / "config"):
            log("  ✓ ~/.ssh/config: AddKeysToAgent + UseKeychain.")
        if ssh_ok and key and key.exists():
            if ensure_ssh_agent():
                mac_load_keychain()
                if not ssh_key_in_agent(key):
                    enc = ssh_key_has_passphrase(key)
                    # Encrypted: needs the passphrase from step 2. Unencrypted: not on Windows, where
                    # the agent keeps keys across reboots (registry) and the key needs no agent.
                    if (enc and self.ssh_passphrase) or (not enc and not IS_WIN):
                        ok, msg = ssh_add_with_passphrase(key, self.ssh_passphrase)
                        log("  ✓ key loaded into ssh-agent." if ok else
                            f"  ! ssh-add: {msg.splitlines()[-1] if msg else 'failed'}")
            elif IS_WIN:
                log("  (the Windows ssh-agent service is not running; an unencrypted key needs no agent)")
        if not (git and pub and pub.exists()):
            return
        if not self.signing_uploaded:
            log("  (commit signing not configured: the signing key is not on GitHub yet; "
                "run Setup Git(hub) again after re-authenticating)")
            return
        why = signing_conflict(str(pub))
        if why:
            log(f"  Your existing signing setup was left untouched: {why}.")
            return
        ok, msg = signing_roundtrip(str(pub))
        if not ok:
            log(f"  ! Commit signing was NOT enabled: {msg}.")
            log("    Use a key without a passphrase, or run the ssh-agent with the key loaded, "
                "then run Setup Git(hub) again. (A broken signing setup would hang every git commit.)")
            return
        for k, v in apply_ssh_signing(str(pub)):
            log(f"  {k} = {v}")
        if key and ssh_key_has_passphrase(key):  # the test passed only because an agent holds the key
            if IS_WIN:
                log("  Note: this key has a passphrase and signs through the ssh-agent service. If that service "
                    "is not running after a reboot, commits will fail to sign; start the ssh-agent service, then run ssh-add, or set "
                    "commit.gpgsign false.")
            else:
                log("  Note: this key has a passphrase and signs through the ssh-agent. Maude reloads it "
                    "from the macOS keychain at start; outside Maude run ssh-add if a commit fails to sign.")

class PushToGithubScreen(ModalScreen[bool]):
    """Modal that creates a GitHub repo + pushes the current project to it.

    Two states:
      - gh CLI not authed → show a hint pointing at "Setup Git(hub)" and only Cancel.
      - gh CLI authed     → input field pre-filled with
        `git@github.com:<login>/<project>.git`, plus Push and Cancel buttons.
    """

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, project_path: Path) -> None:
        super().__init__()
        self.project_path = project_path
        self.gh_authed: bool | None = None  # None = still checking (a worker asks gh)
        self.gh_login     = ""
        self.default_url  = ""
        self._busy = False

    def action_cancel(self) -> None:
        if not self._busy:
            self.dismiss(False)

    def compose(self) -> ComposeResult:
        with Container(id="push-box"):
            yield Label("Push project to GitHub", id="push-title")
            if self.gh_authed is None:
                yield Label("Checking GitHub sign-in…", id="push-help")
                yield Label("", id="push-status")
                with Horizontal(id="push-buttons"):
                    yield Button("Cancel", variant="primary", id="btn-push-cancel")
                return
            if not self.gh_authed:
                yield Label(
                    "gh CLI is not authenticated.\n\n"
                    "Click [bold]Setup Git(hub)[/] in the bottom bar to "
                    "authenticate first, then come back.",
                    id="push-help",
                )
                yield Label("", id="push-status")
                with Horizontal(id="push-buttons"):
                    yield Button("Close", variant="primary", id="btn-push-cancel")
                return
            existing = git_remote_origin_url(self.project_path)
            if existing:
                yield Label(Text.from_markup(
                    f"This project already has a remote: [cyan]{existing}[/]\n"
                    "Pushing again will [bold]git push -u origin HEAD[/]."
                ), id="push-help")
            else:
                yield Label(
                    f"Create a new GitHub repo for "
                    f"[bold]{self.project_path.name}[/] and push HEAD.",
                    id="push-help",
                )
            yield Label("Repository URL:")
            yield Input(value=self.default_url, id="push-url")
            yield Checkbox("Public repo (unchecked = private)",
                           id="push-public", value=False)
            yield Label("", id="push-status")
            with Horizontal(id="push-buttons"):
                yield Button("Push",   variant="success", id="btn-push-go")
                yield Button("Cancel", variant="primary", id="btn-push-cancel")

    def on_mount(self) -> None:
        self.run_worker(self._check_gh, thread=True)

    def _check_gh(self) -> None:
        try:
            authed = gh_is_authed()
            login = gh_user_login() if authed else ""
        except Exception as err:
            self.app.call_from_thread(self._set_status, Text(f"Could not ask gh: {err}"))
            return
        self.app.call_from_thread(self._gh_checked, authed, login)

    async def _gh_checked(self, authed: bool, login: str) -> None:
        if self not in self.app.screen_stack:
            return
        self.gh_authed, self.gh_login = authed, login
        self.default_url = f"git@github.com:{login or 'YOUR-USER'}/{self.project_path.name}.git"
        await self.recompose()
        if authed and self.query("#push-url"):
            self.query_one("#push-url", Input).focus()

    def _set_status(self, text) -> None:
        try:
            self.query_one("#push-status", Label).update(text)
        except Exception:
            pass

    @on(Button.Pressed, "#btn-push-cancel")
    def cancel(self) -> None:
        self.action_cancel()

    @on(Button.Pressed, "#btn-push-go")
    def go(self) -> None:
        if self._busy:
            return
        url = self.query_one("#push-url", Input).value.strip()
        owner_repo = parse_github_owner_repo(url)
        if not owner_repo:
            self._set_status(
                "[bold red]URL must be git@github.com:owner/repo.git[/]"
            )
            return
        owner, repo = owner_repo
        public = False
        try:
            public = self.query_one("#push-public", Checkbox).value
        except Exception:
            pass
        visibility = "public" if public else "private"
        self._busy = True
        for sel in ("#btn-push-go", "#btn-push-cancel", "#push-url"):
            try:
                self.query_one(sel).disabled = True
            except Exception:
                pass
        self._set_status("Pushing… (creating repo if needed)")
        self.run_worker(
            lambda: self._push_worker(owner, repo, url, visibility),
            exclusive=True, thread=True,
        )

    def _push_worker(self, owner: str, repo: str,
                     url: str, visibility: str) -> None:
        ok, msg = self._push_now(owner, repo, url, visibility)
        self.app.call_from_thread(self._push_done, ok, msg)

    def _push_now(self, owner: str, repo: str,
                  url: str, visibility: str) -> tuple[bool, str]:
        cwd = str(self.project_path)
        git, gh = git_exe(), gh_exe() or "gh"
        if is_native() and not plat_tool("git"):
            return False, "Git is not installed. Open Setup Git(hub): Maude offers to install it."
        # Guard against the SSH-key passphrase trap. If the user has an
        # encrypted SSH key but no agent has it loaded, both
        # `gh repo create --push` and `git push` will block forever
        # waiting for a passphrase prompt that no one can type. We
        # short-circuit with a clear error so the caller can pop the
        # unlock modal instead.
        key = push_guard_key()
        if is_native() and key.exists() and not openssh_available():
            return False, OPENSSH_MISSING_MSG
        if (key.exists()
                and (not ssh_agent_running()
                     or not ssh_key_in_agent(key))
                and ssh_key_has_passphrase(key)):
            if IS_WIN and not ssh_agent_running():
                # Nothing the unlock screen could load the key into (starting the service needs admin).
                return False, ("your SSH key has a passphrase and the Windows ssh-agent service is "
                               "not running. Enable that service (administrator) or create a key "
                               "without a passphrase in Setup Git(hub).")
            return False, ("ssh key needs to be unlocked first — "
                           "exit the TUI and %s again, or "
                           "click Setup Git(hub) to load the key." % ("restart Maude" if is_native() else "run `menu`"))
        # Force ssh into batch mode for *this* push so a misconfigured
        # state errors out fast (5–10s) instead of blocking on a
        # passphrase prompt for 60+s. Natively it is the platform's one OpenSSH.
        push_env = {
            **os.environ,
            **push_ssh_env(os.environ, git_config_effective(cwd, "core.sshCommand") if is_native() else ""),
        }
        if is_native():  # gh runs git from PATH: make sure the one we found is there
            push_env["PATH"] = os.path.dirname(git) + os.pathsep + push_env.get("PATH", "") \
                if os.path.isabs(git) else push_env.get("PATH", "")
        # If the project has no README.md (any case), seed one with the
        # repo name as the H1 so GitHub has something to render.
        readme_present = any(
            (self.project_path / name).exists()
            for name in ("README.md", "readme.md", "Readme.md", "README.MD")
        )
        if not readme_present:
            try:
                (self.project_path / "README.md").write_text(f"# {repo}\n")
            except OSError:
                pass  # not fatal — push will still work without it
        # Make sure the project has at least one commit, otherwise gh
        # repo create --push has nothing to send.
        log = subprocess.run(
            [git, "-C", cwd, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5,
        )
        if log.returncode != 0:
            # No commits yet — try to make an initial one from existing files.
            subprocess.run([git, "-C", cwd, "add", "-A"], capture_output=True)
            commit = subprocess.run(
                [git, "-C", cwd, "commit", "-m", "Initial commit",
                 "--allow-empty"],
                capture_output=True, text=True, timeout=15,
            )
            if commit.returncode != 0:
                return False, (commit.stderr or commit.stdout).strip() or \
                              "could not create initial commit"
        elif not readme_present:
            # Project already has commits but no README — stage and
            # commit the new file so the push includes it.
            subprocess.run(
                [git, "-C", cwd, "add", "README.md"],
                capture_output=True, text=True, timeout=5,
            )
            subprocess.run(
                [git, "-C", cwd, "commit", "-m", "Add README.md"],
                capture_output=True, text=True, timeout=15,
            )

        # Does the remote already exist on GitHub?
        check = subprocess.run(
            [gh, "repo", "view", f"{owner}/{repo}"],
            capture_output=True, text=True, timeout=15,
        )
        if check.returncode != 0:
            create = subprocess.run(
                [gh, "repo", "create", f"{owner}/{repo}",
                 f"--{visibility}", "--source", cwd, "--remote", "origin",
                 "--push"],
                capture_output=True, text=True, timeout=180, env=push_env,
            )
            if create.returncode != 0:
                return False, (create.stderr or create.stdout).strip() or \
                              "gh repo create failed"
            return True, f"Created {owner}/{repo} and pushed HEAD."
        # Repo exists. Make sure origin is wired up, then push.
        existing = git_remote_origin_url(self.project_path)
        if not existing:
            r = subprocess.run(
                [git, "-C", cwd, "remote", "add", "origin", url],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                return False, (r.stderr or r.stdout).strip()
        elif existing != url:
            r = subprocess.run(
                [git, "-C", cwd, "remote", "set-url", "origin", url],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                return False, (r.stderr or r.stdout).strip()
        push = subprocess.run(
            [git, "-C", cwd, "push", "-u", "origin", "HEAD"],
            capture_output=True, text=True, timeout=180, env=push_env,
        )
        if push.returncode != 0:
            return False, (push.stderr or push.stdout).strip()
        return True, f"Pushed to {owner}/{repo}."

    def _push_done(self, ok: bool, msg: str) -> None:
        self._busy = False
        if ok:
            self.app.notify(msg)
            self.dismiss(True)
            return
        # Re-enable controls for retry.
        for sel in ("#btn-push-go", "#btn-push-cancel", "#push-url"):
            try:
                self.query_one(sel).disabled = False
            except Exception:
                pass
        # If the failure was the SSH-key-not-loaded case, auto-pop the
        # unlock modal so the user can fix it without leaving the wizard.
        if "ssh key needs to be unlocked" in msg.lower():
            self._set_status("[yellow]SSH key not loaded — unlock first.[/]")
            ensure_ssh_agent()
            self.app.push_screen(SSHKeyUnlockScreen())
            return
        last = (msg.splitlines()[-1] if msg else "push failed").strip()
        self._set_status(f"[bold red]{last}[/]")


class DetachFromGithubScreen(ModalScreen[bool]):
    """Confirm and remove the local `origin` remote so this project
    stops pushing to GitHub. Does NOT delete the GitHub-side repo;
    that has to be done manually on github.com."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, project_path: Path) -> None:
        super().__init__()
        self.project_path = project_path
        self.origin_url   = git_remote_origin_url(project_path)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def compose(self) -> ComposeResult:
        with Container(id="detach-box"):
            yield Label("Stop pushing to GitHub?", id="detach-title")
            yield Label(Text.from_markup(
                f"This project's git remote points at:\n"
                f"  [cyan]{self.origin_url}[/]\n\n"
                "Confirming will remove the local [bold]origin[/] remote so "
                "future pushes won't reach GitHub.\n\n"
                "[bold yellow]The GitHub-side repository is NOT deleted by "
                "this action.[/]\n"
                "It becomes [bold]orphaned[/] — you have to delete it "
                "yourself at:\n"
                "  https://github.com/<owner>/<repo>/settings → 'Delete this "
                "repository'."
            ), id="detach-help")
            yield Label("", id="detach-status")
            with Horizontal(id="detach-buttons"):
                yield Button("Stop pushing", variant="error",   id="btn-detach-go")
                yield Button("Cancel",       variant="primary", id="btn-detach-cancel")

    @on(Button.Pressed, "#btn-detach-cancel")
    def cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#btn-detach-go")
    def go(self) -> None:
        cwd = str(self.project_path)
        if IS_MAC and not plat_tool("git"):
            self.query_one("#detach-status", Label).update(
                "[bold red]Git is not installed. Open Setup Git(hub): Maude offers to install it.[/]"
            )
            return
        try:
            r = subprocess.run(
                [git_exe(), "-C", cwd, "remote", "remove", "origin"],
                capture_output=True, text=True, timeout=10,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError) as err:
            self.query_one("#detach-status", Label).update(
                f"[bold red]{err}[/]"
            )
            return
        if r.returncode != 0 and "No such remote" not in r.stderr:
            last = (r.stderr or r.stdout).strip().splitlines()[-1]
            self.query_one("#detach-status", Label).update(
                f"[bold red]{last}[/]"
            )
            return
        self.app.notify(
            "origin removed. The GitHub repo is orphaned — delete it "
            "manually on github.com.",
            timeout=10,
        )
        self.dismiss(True)


# ── Update modal ───────────────────────────────────────────────────────────

# Update Maude on Windows and macOS (the sandbox runs `maude update`, see UpdateMaudeScreen) ──

def native_update_steps(platform: str, has_sandbox: bool, claude: str | None) -> list:
    """Steps of Update Maude outside the sandbox, as (kind, label, argv). kind: "exe" (replace
    maude.exe from the latest release), "macpy" (validated fetch of maude.py), "cmd" (run argv)."""
    steps = [("exe", "Updating maude.exe...", None)] if platform == "windows" \
        else [("macpy", "Updating maude.py...", None)]
    if claude:
        steps.append(("cmd", "Updating Claude Code...", [claude, "update"]))
    if platform == "windows" and has_sandbox:
        steps.append(("cmd", "Updating the Maude sandbox...", ["wsl.exe", "-d", "Maude", "--", "bash", "-lc", "maude update"]))
    return steps


def stream_cmd(cmd: list, say, env=None) -> int:
    """Run cmd and say() each output line (ANSI removed, stderr merged). Exit code, -1 if it cannot start."""
    ansi = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
    try:
        # CREATE_NO_WINDOW (Windows only): output is piped, so no console window must pop up
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, env=env,
                             creationflags=0x08000000 if sys.platform == "win32" else 0)
    except OSError as err:
        say(f"✗ could not start {cmd[0]}: {err}")
        return -1
    for raw in p.stdout:
        say(ansi.sub("", raw.decode("utf-8", "replace")).rstrip())
    return p.wait()


def fetch_maude_py(target: Path, say, urlopen=urllib.request.urlopen, validate=None) -> str:
    """macOS Update Maude: download maude.py and replace target, with the checks of maybe_self_update
    (static validation, then a subprocess import). Returns "updated", "current", "skipped" (inside a
    git checkout: git pull is the way there) or "failed"."""
    validate = validate or import_check_update
    try:
        for parent in target.resolve().parents:
            if (parent / ".git").exists():
                say(f"maude.py is inside a git checkout ({parent}): not replacing it. Use git pull there.")
                return "skipped"
        with urlopen(f"{UPDATE_URL}?cache={int(time.time())}", timeout=20) as resp:
            data = resp.read()
        if not valid_update(data, str(target)):
            say("✗ downloaded maude.py failed validation; keeping the current version")
            return "failed"
        if target.is_file() and target.read_bytes() == data:
            say("maude.py is up to date.")
            return "current"
        tmp = target.with_name(target.name + ".new")
        try:
            tmp.write_bytes(data)
            why = validate(str(tmp))
            if why:
                say(f"✗ downloaded maude.py failed validation; keeping the current version ({why})")
                return "failed"
            tmp.replace(target)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        say("✓ maude.py updated.")
        return "updated"
    except Exception as err:
        say(f"✗ maude.py update failed: {err}")
        return "failed"


def native_update(say, stream=stream_cmd) -> tuple:
    """Run Update Maude outside the sandbox, saying every line. Returns (failed steps, reload) where
    reload is "must" (a new maude.exe is staged: Close and Escape reload too),
    "ok" (maude.py was replaced: Reload offered) or "" (nothing to reload)."""
    errors, reload = 0, ""
    steps = native_update_steps(PLATFORM, HAS_SANDBOX, plat_tool("claude"))
    for kind, label, cmd in steps:
        say(label)
        if kind == "exe":
            st = mx.update_exe(say)
            errors += st == "failed"
            if st == "staged" or mx.staged_tag():
                reload = "must"
        elif kind == "macpy":
            st = fetch_maude_py(Path(__file__).resolve(), say)
            errors += st == "failed"
            if st == "updated":
                reload = "ok"
        else:
            env = _child_env()
            if cmd[0] == "wsl.exe":  # UTF-8 messages from wsl.exe itself (default is UTF-16)
                env = {**(env if env is not None else os.environ), "WSL_UTF8": "1"}
            rc = stream(cmd, say, env)
            if rc != 0:
                say(f"⚠ {cmd[0]} exited {rc}")
                errors += 1
    return errors, reload


class UpdateMaudeScreen(ModalScreen[None]):
    """Modal that runs 'maude update' and streams all output with backscroll."""

    BINDINGS = [Binding("escape", "close", "Close", show=False)]
    _busy = False         # native update running: ignore Escape
    _must_reload = False  # a new maude.exe is staged: closing means reloading
    _reload_ok = False    # native: something to reload (the sandbox always offers Reload)

    DEFAULT_CSS = """
    UpdateMaudeScreen {
        align: center middle;
    }
    #update-box {
        width: 90%;
        height: 85%;
        background: #1a1a1a;
        border: solid #b87878;
        padding: 1 2;
    }
    #update-title {
        color: #d4a0a0;
        text-style: bold;
        margin-bottom: 1;
    }
    #update-log {
        height: 1fr;
        background: #0e0e0e;
        border: solid #3a3a3a;
        padding: 0 1;
    }
    #update-status {
        color: #a09090;
        margin-top: 1;
        margin-bottom: 1;
    }
    #update-buttons {
        height: auto;
        margin-top: 1;
    }

    #update-buttons Button {
        margin-right: 2;
    }
    """

    def compose(self) -> ComposeResult:
        with Container(id="update-box"):
            yield Label("Update Maude", id="update-title")
            yield RichLog(id="update-log", auto_scroll=True, markup=True)
            yield Label("Running...", id="update-status")
            with Horizontal(id="update-buttons"):
                yield Button("Reload UI", id="btn-update-reload",
                             variant="success", disabled=True)
                yield Button("Close",     id="btn-update-close",
                             variant="primary", disabled=True)

    def on_mount(self) -> None:
        self.run_worker(self._run_update(), exclusive=True)

    @staticmethod
    def _colorize(line: str) -> Text:
        """Apply truecolor styling to a stripped update output line."""
        stripped = line.strip()
        if stripped.startswith("✓") or stripped.startswith("✓"):
            return Text(line, style="#72c09a")          # green — success
        if stripped.startswith("✗") or stripped.startswith("✗"):
            return Text(line, style="#e07070")          # red — failure
        if stripped.startswith("⚠") or stripped.startswith("WARNING"):
            return Text(line, style="#e8a040")          # amber — warning
        if stripped.startswith("maude version:"):
            return Text.assemble(
                (line.split(":")[0] + ": ", "#a09090"),
                (line.split(":", 1)[1].strip(), "bold #c8f0e0"),
            )
        # Section headers end with "..." and are bold
        if stripped.endswith("...") and len(stripped) < 60:
            return Text(line, style="bold #d4a0a0")
        # Note/info lines
        if stripped.startswith("Note:") or stripped.startswith("Running weekly"):
            return Text(line, style="#7090b0")
        return Text(line, style="#a8a8a8")

    async def _run_update(self) -> None:
        log = self.query_one("#update-log", RichLog)
        status = self.query_one("#update-status", Label)
        close_btn = self.query_one("#btn-update-close", Button)

        maude_bin = shutil.which("maude") or str(Path.home() / "bin" / "maude")
        ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

        try:
            if NATIVE:  # Windows / macOS: steps run in Python, see native_update()
                def say(line: str) -> None:
                    self.app.call_from_thread(log.write, self._colorize(line))
                self._busy = True
                try:
                    errors, reload = await asyncio.to_thread(native_update, say)
                finally:
                    self._busy = False
                self._reload_ok, self._must_reload = bool(reload), reload == "must"
                tail = " Press Reload UI to switch to the new version." if self._must_reload \
                    else " Reload to run the new version." if reload else ""
                if errors:
                    status.update(f"[#e07070]⚠ Update finished with {errors} error(s).{tail}[/#e07070]")
                else:
                    status.update(f"[#72c09a]✓ Update complete.{tail}[/#72c09a]")
                return
            proc = await asyncio.create_subprocess_exec(
                maude_bin, "update",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "TERM": "dumb"},
            )
            async for raw in proc.stdout:
                line = ansi_re.sub("", raw.decode(errors="replace")).rstrip()
                log.write(self._colorize(line))
            await proc.wait()
            rc = proc.returncode
            if rc == 0:
                status.update("[#72c09a]✓ Update complete. Reload to run the new version.[/#72c09a]")
            else:
                status.update(f"[#e07070]⚠ Update finished with errors (exit {rc}).[/#e07070]")
        except Exception as exc:
            log.write(Text(f"Error: {exc}", style="#e07070"))
            status.update("[#e07070]✗ Update failed.[/#e07070]")
        finally:
            reload_btn = self.query_one("#btn-update-reload", Button)
            close_btn.disabled = self._must_reload
            reload_btn.disabled = NATIVE and not self._reload_ok
            (close_btn if reload_btn.disabled else reload_btn).focus()

    def action_close(self) -> None:
        if not self._busy:
            self.dismiss(self._must_reload)  # a staged maude.exe: Escape reloads, there is no way back

    @on(Button.Pressed, "#btn-update-close")
    def close_pressed(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#btn-update-reload")
    def reload_pressed(self) -> None:
        self.dismiss(True)


# ── Main app ───────────────────────────────────────────────────────────────

class MaudeApp(App):
    """Maude TUI — project launcher for Claude Code."""

    def _fatal_error(self) -> None:
        """Textual's crash screen with show_locals=False: its locals hold API keys and the agent's environment."""
        import rich
        from rich.traceback import Traceback
        self.bell()
        self.panic(Traceback(show_locals=False, width=None, suppress=[rich]))

    CSS = """
    /* ── Claude Code style: light gray base, dusty rose accents ── */

    Screen {
        background: #1e1e1e;
    }

    Header {
        background: #2a2a2a;
        color: #d4a0a0;
    }

    Footer {
        background: #2a2a2a;
        color: #a09090;
    }

    #layout {
        height: 1fr;
    }

    #sidebar {
        width: 49;
        overflow-y: auto;            /* at 80x24 or 120x30 the pickers do not all fit: scroll, never clip */
        scrollbar-size-vertical: 1;
        padding: 0 1;
        background: #242424;
        border-right: solid #b87878;
    }

    #logo {
        height: 5;
        color: #72c09a;
        text-style: bold;
        margin-bottom: 0;
    }

    #divider {
        color: #6a5058;
        height: 1;
        margin-bottom: 0;
    }

    #pick-row {
        height: auto;
    }

    .opt-col {
        width: 1fr;
        height: auto;
    }

    /* three pickers share the sidebar width: agent | provider | model (label width + 4 each) */
    #pick-row #agent-col    { width: 17; }
    #pick-row #provider-col { width: 15; }
    #pick-row #model-col    { width: 13; }

    /* greyed-out choices: agents and providers that Home or Work do not allow */
    RadioButton:disabled, RadioSet:disabled > RadioButton {
        color: #5a5050;
        text-style: none;
    }
    RadioButton:disabled > .toggle--button {
        color: #4a4040;
    }

    /* Compact one-line toggles: box left of the label, no border/padding, all in one column. */
    #sidebar Checkbox {
        border: none;
        padding: 0;
        margin: 0;
        height: 1;
        width: 100%;
    }

    #sidebar Checkbox:focus {
        border: none;
    }

    #maude-version {
        color: #6a5058;
        margin-top: 0;
    }

    #divider2 {
        color: #6a5058;
        height: 1;
        margin-top: 0;
        margin-bottom: 0;
    }

    #tips-title {
        color: #d4a0a0;
        text-style: bold;
        margin-bottom: 0;
    }

    #tips {
        color: #a09090;
    }

    #divider3 {
        color: #6a5058;
        height: 1;
        margin-top: 0;
        margin-bottom: 0;
    }

    #agent-label, #provider-label, #model-label {
        color: #d4a0a0;
        text-style: bold;
        margin-bottom: 0;
    }

    #agent-select, #provider-select, #model-select {
        background: #242424;
        border: none;
        padding: 0;
        height: auto;
    }

    #agent-select:focus-within, #provider-select:focus-within, #model-select:focus-within {
        background: #2a2424;
    }

    /* Tame Textual's default blue toggle/focus accents → warm greys */
    Checkbox, RadioButton {
        background: #242424;
        color: #c09898;
    }

    Checkbox:focus, RadioButton:focus {
        background: #2a2424;
        color: #f0d0d0;
    }

    Checkbox > .toggle--button,
    RadioButton > .toggle--button {
        background: #3a3030;
        color: #d4a0a0;
    }

    /* An unticked checkbox is an empty box (its X in the box colour), never a light X that reads as ticked. */
    Checkbox > .toggle--button {
        color: #3a3030;
    }

    /* Focus: brighter, bold label; no blue block (Textual's block cursor) beside the box. */
    Checkbox:focus > .toggle--label,
    RadioButton:focus > .toggle--label {
        background: transparent;
        color: #f0d0d0;
        text-style: bold;
    }

    Checkbox.-on > .toggle--button {
        color: #72c09a;
    }

    RadioButton.-on > .toggle--button {
        color: #e8a040;
    }

    RadioButton.-on {
        color: #f8d090;
        text-style: bold;
    }

    /* Radio cursor: no Textual blue/green block, and none at all when the set is
       not focused (otherwise a stale cursor row looks like a second selection). */
    RadioSet:blur > RadioButton.-selected > .toggle--label,
    RadioButton:blur:hover > .toggle--label {
        background: transparent;
    }

    RadioSet:focus > RadioButton.-selected > .toggle--label {
        background: #3a3030;
        color: #f8d090;
        text-style: bold;
    }

    ScrollBar {
        color: #b87878;
        background: #1a1a1a;
    }

    ScrollBar:hover {
        color: #d4a0a0;
    }

    Input:focus, TextArea:focus {
        border: double #b87878;
    }

    #main {
        padding: 1 2;
    }

    #win-warning {
        height: auto;
        margin-bottom: 1;
        padding: 0 1;
        color: #ffffff;
        background: #a82a2a;
        text-style: bold;
    }

    #main-header {
        height: auto;
        margin-bottom: 1;
        align: left middle;
    }

    #section-title {
        color: #d4a0a0;
        text-style: bold;
        width: auto;
    }

    #projects-table {
        height: 1fr;
        border: solid #b87878;
    }

    DataTable > .datatable--header {
        color: #d4a0a0;
    }

    DataTable > .datatable--cursor {
        background: #3a2a10;
        color: #f8e8c0;
    }

    #bottom-bar {
        height: auto;
        min-height: 3;
        padding: 1 2;
        align: left middle;
        background: #242424;
        border-top: solid #b87878;
        margin-bottom: 1;
    }

    #bottom-bar Button {
        margin-right: 1;
        min-width: 14;
    }

    #btn-open   { color: #7de8b0; border: tall #3a6a50; }
    #btn-new    { color: #70c8e8; border: tall #305870; }
    #btn-web    { color: #c8b070; border: tall #605030; }
    #btn-update { color: #e8a040; border: tall #704818; }
    #btn-cli    { color: #908080; border: tall #504040; }
    #btn-github { color: #d0b8e8; border: tall #604878; }
    #btn-togithub { color: #b8d0e8; border: tall #486078; }
    #btn-creds  { color: #e8c8b0; border: tall #785840; }

    #kanna-url {
        color: #72c09a;
        width: 1fr;
        content-align: right middle;
        height: 1;
    }

    /* Modal: confirm delete */
    ConfirmDeleteScreen {
        align: center middle;
    }

    AgentUpdateScreen {
        align: center middle;
    }

    AgentUpdateScreen #confirm-box {
        border: solid #b87878;
    }

    /* Long notice text must wrap inside the box, not run past it. */
    NoticeScreen #confirm-box {
        width: 76;
        max-width: 95%;
    }

    NoticeScreen #confirm-sub {
        width: 100%;
    }

    AgentUpdateScreen #confirm-title {
        color: #72c09a;
    }

    #confirm-box {
        padding: 2 4;
        width: 60;
        height: auto;
        border: solid #c07070;
        background: $surface;
    }

    #confirm-title {
        text-style: bold;
        color: #e09090;
        margin-bottom: 1;
    }

    #confirm-sub {
        color: #c09898;
        margin-bottom: 2;
    }

    #confirm-buttons {
        height: auto;
        align: center middle;
    }

    #confirm-buttons Button {
        margin: 0 1;
    }

    /* Modal: new project, Home or Work, notice */
    NewProjectScreen, RenameProjectScreen, HomeWorkScreen, NoticeScreen {
        align: center middle;
    }

    #rename-err {
        color: #e09090;
        height: auto;
        margin-bottom: 1;
    }

    ProjectMenuScreen {
        align: left top;
        background: #1e1e1e 30%;  /* a context menu: the TUI stays visible behind it */
    }

    #pmenu {
        width: 30;
        border: solid #b87878;
        background: $surface;
    }

    #new-box {
        padding: 2 4;
        width: 60;
        height: auto;
        border: solid #b87878;
        background: $surface;
    }

    #new-title {
        text-style: bold;
        color: #72c09a;
        margin-bottom: 1;
    }

    #new-sub {
        color: #c09898;
        margin-bottom: 1;
    }

    #new-input {
        margin-bottom: 1;
    }

    #new-sub2 {
        color: #c09898;
    }

    #new-tag {
        margin-bottom: 2;
        height: auto;
        border: none;
        background: #242424;
    }

    #new-buttons {
        height: auto;
        align: center middle;
    }

    #new-buttons Button {
        margin: 0 1;
    }

    /* Modal: credential entry */
    CredsEntryScreen {
        align: center middle;
        background: #1e1e1e 90%;
    }

    #creds-box {
        padding: 1 3;
        width: 90;
        max-width: 100%;
        height: 42;
        max-height: 100%;
        border: heavy #b87878;
        background: #242424;
    }

    #creds-title {
        text-style: bold;
        color: #d4a0a0;
        margin-bottom: 1;
    }

    #creds-tabs {
        height: auto;
        align: left middle;
        margin-bottom: 1;
    }

    #creds-tabs Button {
        margin-right: 1;
        min-width: 0;
    }

    #creds-body {
        height: 1fr;
        overflow-y: auto;
    }

    #creds-body .creds-pane {
        height: auto;
        display: none;  /* _switch_mode shows the active ones */
    }

    #creds-body .use-row {
        height: 1;
    }

    #creds-body #use-tables {
        height: auto;
    }

    #creds-body .use-table {
        width: 32;
        height: auto;
        margin-right: 4;
    }

    #creds-body .use-name {
        width: 18;
    }

    #creds-body Label.use-col {
        width: 7;
    }

    #creds-box Checkbox {
        border: none;
        padding: 0;
        margin: 0;
        height: 1;
        width: 100%;
    }

    #creds-box Checkbox.use-col {
        width: 7;
    }

    /* The Home/Work switch: space below it, and a light box, so it is clear where to click (owner). */
    #creds-box #use-split {
        margin-bottom: 1;
        width: auto;
    }

    #creds-box #use-split > .toggle--button {
        background: #8a7070;
        color: #8a7070;
    }

    #creds-box #use-split.-on > .toggle--button {
        color: #72c09a;
        text-style: bold;
    }

    /* A table of boxes: an unticked one is empty, not an X in another colour. */
    #creds-box Checkbox.use-col {
        background: #242424;
    }

    /* Table cells: no box background, so stacked rows do not draw grey columns; an unticked cell is empty. */
    #creds-box Checkbox.use-col > .toggle--button {
        background: #242424;
        color: #242424;
    }

    #creds-box Checkbox.use-col.-on > .toggle--button {
        color: #72c09a;
    }

    /* No coloured block on the focused cell (owner): a focused ticked X is only brighter. */
    #creds-box Checkbox.use-col:focus > .toggle--button {
        background: #242424;
        color: #242424;
    }

    #creds-box Checkbox.use-col.-on:focus > .toggle--button {
        color: #ffffff;
        text-style: bold;
    }

    #creds-box Checkbox.use-col:focus {
        background-tint: transparent;
    }

    /* The table cells have an empty label: no hover or focus block beside the box (Textual paints the label area). */
    #creds-box Checkbox.use-col > .toggle--label,
    #creds-box Checkbox.use-col:hover > .toggle--label,
    #creds-box Checkbox.use-col:blur:hover > .toggle--label,
    #creds-box Checkbox.use-col:focus > .toggle--label {
        background: transparent;
    }

    #creds-platform, #creds-custom-type {
        margin-bottom: 1;
    }

    #creds-pane-anthropic #btn-creds-login {
        margin-bottom: 1;
    }

    #creds-body Label {
        width: 100%;  /* long notes wrap */
        color: #c09898;
        margin-top: 0;
        margin-bottom: 0;
    }

    #creds-body Input {
        margin-bottom: 1;
    }

    #creds-body TextArea {
        height: 10;
        border: solid #6a5058;
        background: #1e1e1e;
    }

    #creds-status {
        height: auto;
        max-height: 3;
        width: 100%;
        color: #c09898;
        margin-top: 0;
    }

    #creds-buttons {
        height: auto;
        align: center middle;
        margin-top: 1;
    }

    #creds-buttons Button {
        margin: 0 1;
    }

    /* Modal: SSH key unlock */
    SSHKeyUnlockScreen {
        align: center middle;
        background: #1e1e1e 90%;
    }

    #unlock-box {
        padding: 2 3;
        width: 70;
        height: auto;
        border: heavy #b87878;
        background: #242424;
    }

    #unlock-title {
        text-style: bold;
        color: #d4a0a0;
        margin-bottom: 1;
    }

    #unlock-help {
        color: #c09898;
        margin-bottom: 1;
    }

    #unlock-status {
        height: 1;
        color: #c09898;
        margin-top: 1;
    }

    #unlock-buttons {
        height: auto;
        align: center middle;
        margin-top: 1;
    }

    #unlock-buttons Button {
        margin: 0 1;
    }

    /* Modal: Push to GitHub */
    PushToGithubScreen {
        align: center middle;
        background: #1e1e1e 90%;
    }

    #push-box {
        padding: 2 3;
        width: 90;
        height: 22;
        border: heavy #b87878;
        background: #242424;
    }

    #push-title {
        text-style: bold;
        color: #d4a0a0;
        margin-bottom: 1;
    }

    #push-help {
        color: #c09898;
        margin-bottom: 1;
    }

    #push-box Label {
        color: #c09898;
        margin-top: 0;
        margin-bottom: 0;
    }

    #push-box Input {
        margin-bottom: 1;
    }

    #push-public {
        margin-top: 0;
        margin-bottom: 1;
    }

    #push-status {
        height: 1;
        color: #c09898;
        margin-top: 1;
    }

    #push-buttons {
        height: auto;
        align: center middle;
        margin-top: 1;
    }

    #push-buttons Button {
        margin: 0 1;
    }

    /* Modal: Detach from GitHub */
    DetachFromGithubScreen {
        align: center middle;
        background: #1e1e1e 90%;
    }

    #detach-box {
        padding: 2 3;
        width: 86;
        height: auto;
        border: heavy #c07070;
        background: #2a1818;
    }

    #detach-title {
        text-style: bold;
        color: #ff8080;
        margin-bottom: 1;
    }

    #detach-help {
        color: #d8b0b0;
        margin-bottom: 1;
    }

    #detach-status {
        height: 1;
        color: #c09898;
        margin-top: 1;
    }

    #detach-buttons {
        height: auto;
        align: center middle;
        margin-top: 1;
    }

    #detach-buttons Button {
        margin: 0 1;
    }

    /* Modal: Git Setup Wizard */
    GitSetupWizard {
        align: center middle;
        background: #1e1e1e 90%;
    }

    #wiz-box {
        padding: 1 2;
        width: 100;
        height: 44;
        border: heavy #b87878;
        background: #242424;
    }

    #wiz-title {
        text-style: bold;
        color: #d4a0a0;
        margin-bottom: 1;
    }

    #wiz-body {
        height: 1fr;
        overflow-y: auto;
    }

    #wiz-body Label {
        color: #c0a8a8;
        margin-bottom: 1;
    }

    #wiz-body Input {
        margin-bottom: 1;
    }

    #wiz-body TextArea {
        height: 8;
        border: solid #6a5058;
        background: #1e1e1e;
        margin-bottom: 1;
    }

    #wiz-log {
        height: 10;
        border: solid #6a5058;
        background: #1e1e1e;
        color: #a09090;
        margin-top: 1;
        margin-bottom: 1;
    }

    #wiz-buttons {
        height: auto;
        align: right middle;
    }

    #wiz-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        Binding("enter", "open_selected", "Open", show=True),
        Binding("n",     "new_project",   "New",  show=True),
        Binding("d",     "delete_selected","Delete",show=True),
        Binding("t",     "change_tag",    "Home/Work", show=True),
        Binding("m",     "project_menu",  "Menu", show=True),
        Binding("shift+f10", "project_menu", "Menu", show=False),
        Binding("q",     "quit_to_shell", "Quit", show=True),
    ]

    def __init__(self, select: str = "", model: str = "") -> None:
        """select: a folder to preselect in the list. Windows/macOS: a folder outside the share (listed even if it is not
        in the registry, with the outside-the-sandbox warning); sandbox: a project folder in the share.
        model: optional Claude Code model (alias, claude-* id or auto) to preselect with Claude Code (ignored when
        the model is not acceptable for it)."""
        super().__init__()
        self._select = os.path.realpath(select) if select else ""
        native = bool(IS_WIN or IS_MAC)
        self._extra: tuple = (self._select,) if (self._select and native) else ()
        self._bar_on = False  # the warning bar (#win-warning) is active
        self._settings = load_settings()
        seed_share(self._settings)
        self._usage = load_usage(self._settings)
        self._custom = load_custom(self._settings)
        self._tag: str | None = None  # Home/Work tag of the highlighted project (None = untagged or none)
        self._cfg = load_models_config()  # read once; again only when the daily refresh has written a new file
        saved_tool = read_tool()
        claude_model = read_model()
        if model and model in [i for _, i in agent_models(DEFAULT_TOOL, self._cfg)]:
            # `maude.exe --model X`: Claude Code with that model, remembered like a click
            self._tool, self._model = DEFAULT_TOOL, resolve_model(DEFAULT_TOOL, model, cfg=self._cfg)
            if self._model == model:
                save_tool(self._tool)
                save_model(self._model)
        else:
            self._tool, self._model = initial_selection(saved_tool, claude_model, read_agent_models(), cfg=self._cfg)
        hint = claude_hint()
        self._hint = hint  # the Claude backend in use: a stored choice that gets snapped keeps a Foundry/Bedrock user on it
        self._tool, self._provider = valid_choice(None, self._tool, hint if self._tool == DEFAULT_TOOL else "login",
                                                  self._usage, self._custom, prefer=hint)
        self._migration = migrate_workhome(lambda: [p["path"] for p in list_projects(self._extra)] + [f for f in plat_outside_projects() if os.path.isdir(f)])

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="layout"):
            with Vertical(id="sidebar"):
                yield Static(make_gradient_logo(), id="logo")
                yield Static("─" * 28, id="divider")
                yield Label("Tips", id="tips-title")
                yield Static(
                    "Screen split:  Alt+Shift+Plus | Minus\n"
                    + ("Paste image:   Alt+V\n" if IS_WIN else "Paste image:   Ctrl+V\n" if IS_MAC
                       else "Share image:   drop into ~/Maude\n") +
                    ("Voice dictate: Fn twice (macOS Dictation)" if IS_MAC else "Voice dictate: Win+H (Windows mic)"),
                    id="tips",
                )
                yield Static("─" * 28, id="divider2")
                with Horizontal(id="pick-row"):
                    with Vertical(classes="opt-col", id="agent-col"):
                        yield Label("Agent", id="agent-label")
                        ok_agents = allowed_agents(None, self._usage, self._custom)
                        with RadioSet(id="agent-select"):
                            for t in AGENTS:
                                yield RadioButton(agent_display(t), value=(t == self._tool), disabled=t not in ok_agents)
                    with Vertical(classes="opt-col", id="provider-col"):
                        yield Label("Provider", id="provider-label")
                        # A fixed pool, one button per provider id: shown, hidden or greyed out by _fill_providers.
                        with RadioSet(id="provider-select"):
                            for pid in PROVIDER_IDS:
                                yield RadioButton(PROVIDER_LABELS[pid], value=(pid == self._provider))
                    with Vertical(classes="opt-col", id="model-col"):
                        yield Label("Model", id="model-label")
                        # A fixed pool of buttons: relabelled (and hidden when unused) whenever the agent changes,
                        # so nothing is removed or mounted at runtime.
                        self._model_entries = agent_models(self._tool, self._cfg, self._provider, self._custom.get("model", ""))
                        with RadioSet(id="model-select"):
                            for n in range(MODEL_SLOTS):
                                if n < len(self._model_entries):
                                    lab, mid = self._model_entries[n]
                                    yield RadioButton(Text(lab), value=(mid == self._model))
                                else:
                                    yield RadioButton("-", disabled=True)
                yield Static("─" * 28, id="divider3")
                # One column of one-line checkboxes (box to the left of the label), boxes aligned.
                yield Checkbox("Clear History", value=False, id="fresh-context")
                yield Checkbox("Perplexity MCP", value=flag_on(PERPLEXITY_FLAGS), id="perplexity")
                yield Checkbox("Autostart", value=not flag_on(DISABLE_FLAGS), id="autostart")
                yield Static(
                    Text.assemble(
                        ("  maude ", "#505050"),
                        (f" {get_maude_version()} ", "bold #c8f0e0 on #1a3a2a"),
                    ),
                    id="maude-version",
                )
            with Vertical(id="main"):
                yield Static("", id="win-warning")  # shown only when started on a folder (Explorer menu)
                with Horizontal(id="main-header"):
                    yield Label("Projects", id="section-title")
                    yield Static("", id="kanna-url")
                yield ProjectTable(id="projects-table", cursor_type="row",
                                zebra_stripes=True)
        with Horizontal(id="bottom-bar"):
            yield Button("Open Project",    id="btn-open")
            yield Button("+ New",           id="btn-new")
            yield Button("Web UI",          id="btn-web")
            yield Button("To Github",       id="btn-togithub")
            yield Button("Setup Git(hub)",  id="btn-github")
            yield Button("Settings",        id="btn-creds")
            yield Button("Update Maude",   id="btn-update")
            yield Button("PowerShell" if IS_WIN else "Command Line", id="btn-cli")
        yield Footer()

    def on_mount(self) -> None:
        self._kanna_proc: subprocess.Popen | None = None
        self._dates_dirty = False
        migrate_update_stamp()
        if IS_WIN or IS_MAC:
            migrate_flags()
        migrate_parked_clauderc()  # before the first clauderc read; once in effect
        finish_claude_swap()
        migrate_default_mode()  # sandbox only, once
        for i in hidden_widgets():  # per-platform feature map (FEATURES)
            self.query_one(i).display = False
        if IS_WIN:
            if HAS_SANDBOX:
                self.query_one("#logo").styles.height = 6  # room for the caption line
        warn = self.query_one("#win-warning", Static)
        warn.display = False
        self._fill_models()  # hides the unused buttons of the Model pool
        self._fill_providers()  # hides the providers this agent cannot use, greys out the ones Home/Work forbid
        start_models_refresh(lambda: self.call_from_thread(self._reload_models))  # daily list refresh, on a thread
        _MTIMES.update(_read_dates())
        self._refresh_table()
        self._walk_dates()
        self.set_interval(1.0, self._show_walked_dates)
        if self._select and (IS_WIN or IS_MAC):
            self._bar_on = True
            warn.display = True
            found = self._select_project(Path(self._select))  # Enter sentence only if that row has the cursor
            self._update_bar(self._select if found else None)
        elif self._select:  # sandbox: an untagged folder opened from the shell or Explorer
            self._select_project(Path(self._select))
        self.query_one("#projects-table", DataTable).focus()
        # Sync the model RadioSet's keyboard cursor with the actually-
        # pressed (saved) model. Textual tracks the cursor and the
        # pressed index separately; without this they drift on first
        # render and arrow-key navigation starts at the top of the list
        # instead of the selected option.
        self.call_after_refresh(self._sync_model_cursor)
        # If the user has a passphrase-protected SSH key that hasn't been
        # added to the agent yet, prompt for it now (before any git/gh
        # operation needs it). Defer until after the first refresh so the
        # main UI is visible underneath.
        self.call_after_refresh(self._maybe_prompt_ssh_unlock)
        self.call_after_refresh(self._maybe_notice)

    def _maybe_notice(self) -> None:
        """The one-time Home/Work message (marker "workhome_notice" in settings.json), on every platform."""
        st = load_settings()
        if st.get("workhome_notice") == 1 or not split_on(self._usage):  # shown when split is first on
            return
        self.push_screen(NoticeScreen(workhome_notice_text(self._migration or st.get("workhome_migration"))))
        st = dict(st)
        st["workhome_notice"] = 1
        save_settings(st)

    def _sync_model_cursor(self) -> None:
        self._sync_cursor("#model-select", tuple(i for _, i in self._model_entries), self._model)
        self._sync_cursor("#agent-select", AGENTS, self._tool)
        self._sync_cursor("#provider-select", PROVIDER_IDS, self._provider)

    def _sync_cursor(self, sel: str, items: tuple, value: str) -> None:
        try:
            radioset = self.query_one(sel, RadioSet)
        except Exception:
            return
        try:
            idx = items.index(value)
        except ValueError:
            return
        # `_selected` is the keyboard-cursor index. Move it via the
        # public `action_move_selection` if available, otherwise fall
        # back to the private attribute (Textual exposes both across
        # versions).
        try:
            radioset._selected = idx           # type: ignore[attr-defined]
        except Exception:
            pass
        radioset.refresh()

    def _maybe_prompt_ssh_unlock(self) -> None:
        key = active_ssh_key() if is_native() else SSH_KEY_PATH  # native: id_rsa counts too
        if not key.exists():
            return
        if is_native() and not openssh_available():
            return  # Windows without the OpenSSH Client feature: nothing can load or use the key
        # Windows/macOS: ssh_tool() picks the one OpenSSH stack. No reachable agent (Windows: the
        # ssh-agent service is off by default) -> nothing to unlock into; skip cleanly.
        # Start an agent if one isn't already exposed in the env. On a
        # fresh terminal `keychain` may not have run yet (the .bashrc
        # block executes before `maude tui`, but the wizard's keychain
        # block was just appended and won't take effect until the next
        # login). Spinning up our own ssh-agent is cheap and keeps git
        # push from blocking on a passphrase prompt.
        if is_native() and ssh_agent_running():
            # Windows/macOS: the user's own agent (Windows ssh-agent service, macOS launchd agent)
            # is already in charge of the key; never prompt for its passphrase at startup.
            mac_load_keychain()  # macOS: no-op elsewhere; loads keychain-stored keys silently
            return
        if not ensure_ssh_agent():
            return
        mac_load_keychain()  # macOS: after a restart the agent is empty until the keychain is loaded
        if ssh_key_in_agent(key):
            return  # already loaded
        if not ssh_key_has_passphrase(key):
            # Unencrypted key — load silently with empty passphrase. Not on Windows: its agent
            # keeps keys across reboots (registry) and an unencrypted key needs no agent.
            if not IS_WIN:
                ssh_add_with_passphrase(key, "")
            return
        self.push_screen(SSHKeyUnlockScreen())

    def _refresh_table(self, show: bool = True) -> None:
        table = self.query_one("#projects-table", DataTable)
        # A rebuild is not a move to another project: no RowHighlighted while it runs, the cursor goes back to the
        # same project. Only when that project is gone (delete, first start) the row now under the cursor is shown at once.
        prev = None
        if table.row_count and 0 <= table.cursor_row < table.row_count:
            prev = table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
        with table.prevent(DataTable.RowHighlighted):
            self._fill_table(table)
            kept = False
            if prev is not None:
                try:
                    table.move_cursor(row=table.get_row_index(prev))
                    kept = True
                except Exception:  # RowDoesNotExist: the project is gone
                    pass
        keys = {_project_key(k.value) for k in table.rows}
        if getattr(self, "_picked", None) is not None and _project_key(str(self._picked)) not in keys:  # deleted, renamed away, or the table is empty
            self._picked = None
        if show and not kept and table.row_count:
            row = min(max(table.cursor_row, 0), table.row_count - 1)
            key = table.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value
            if key != SEP_KEY:
                self._update_bar(key)
                self._apply_project(key)  # now, not as a queued event: a caller may already have moved the cursor on
        self._last_row = table.cursor_row

    def _walk_dates(self, first: str | None = None) -> None:
        """Find the real "Last modified" dates in the background (at start and after an agent): `first` (the project
        just worked in), then newest first. Each result is saved at once, so quitting early keeps it. A daemon
        thread that never touches the app, so quitting and a suspended app need no care."""
        self._stop_walk()  # an older one; not on_unmount(), which also ends the Web UI
        self._walk_stop = stop = threading.Event()
        shown = dict(self._shown)
        order = sorted(shown, key=lambda p: (p == first, shown[p]), reverse=True)

        def walk() -> None:
            changed, shown_at = False, time.monotonic()
            with _WALK_LOCK:
                for path in order:
                    new = content_mtime(path, stop.is_set)
                    if stop.is_set():
                        return
                    if new:
                        new = min(new, time.time())  # a file dated in the future must not stick
                        _MTIMES[path] = new
                        save_dates({path: new})
                        changed = changed or new != shown[path]
                    # rows move under the user's mouse: at most every 5 s, at the end, and for `first`
                    if changed and (path == first or time.monotonic() - shown_at >= 5):
                        self._dates_dirty, changed, shown_at = True, False, time.monotonic()
                save_dates({}, prune=True)
            if changed:
                self._dates_dirty = True
        threading.Thread(target=walk, daemon=True).start()

    def _stop_walk(self) -> None:
        if (stop := getattr(self, "_walk_stop", None)) is not None:
            stop.set()

    def on_unmount(self) -> None:
        self._stop_walk()
        # Every exit (Quit, Command Line, Reload) ends the Web UI this TUI started. Only its own process group:
        # the port may belong to `maude web` or to another TUI by now.
        proc = getattr(self, "_kanna_proc", None)
        if proc is not None and proc.poll() is None:
            stop_kanna(proc, free_port=False)

    def _show_walked_dates(self) -> None:
        if self._dates_dirty and len(self.screen_stack) == 1:  # not under a dialog
            self._dates_dirty = False
            self._refresh_table()

    def _fill_table(self, table: DataTable) -> None:
        table.clear(columns=True)
        table.add_columns("  Project", "Last modified", "Features")
        now = time.time()
        projs = list_projects(self._extra)
        self._shown = {str(p["path"]): p["mtime"] for p in projs}
        tags = load_projects()
        split = split_on(self._usage)
        feat = lambda q: feature_cell(features(q["github"], q["outside"]), tags.get(_project_key(q["path"]), {}).get("tag"), split)
        # Windows: one rule row between the no-sandbox and the share group.
        sep_at = next((i for i in range(1, len(projs))
                       if projs[i - 1]["outside"] and not projs[i]["outside"]), None)
        for n, proj in enumerate(projs):
            if n == sep_at:
                w = [max(len(c) for c in col) for col in zip(
                    ("  Project", "Last modified", "Features"),
                    *((f"  {q['label']}", q["modified"], feat(q) or "·") for q in projs))]
                table.add_row(*(Text("─" * x, style="dim") for x in w), key=SEP_KEY)
            age = now - proj["mtime"] if proj["mtime"] else float("inf")
            if age < 86400:            # today
                name_style  = "bold #f0f0f0"
                time_style  = "#72c09a"
            elif age < 7 * 86400:      # this week
                name_style  = "#d8d0d0"
                time_style  = "#a0b898"
            elif age < 30 * 86400:     # this month
                name_style  = "#b0a8a8"
                time_style  = "#808880"
            else:                      # older — use dim+italic so text stays readable
                name_style  = "dim #a09090"
                time_style  = "italic #888080"
            feats = feat(proj)
            table.add_row(
                Text(f"  {proj['label']}", style=name_style),
                Text(proj["modified"],    style=time_style),
                Text(feats or "·", style="#c0a060" if "Untagged" in feats else "#72c09a" if feats else "#504040"),
                key=str(proj["path"]),
            )

    def _selected_project(self) -> Path | None:
        table = self.query_one("#projects-table", DataTable)
        if table.row_count == 0 or table.cursor_row < 0:
            return None
        key = table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
        if key == SEP_KEY:
            return None
        path = Path(key)
        return path if path.exists() else None

    @on(events.MouseDown, "#projects-table")
    def _table_mouse_down(self) -> None:
        self._clicked = True

    @on(DataTable.RowHighlighted, "#projects-table")
    def _skip_separator(self, event: DataTable.RowHighlighted) -> None:
        """The rule row is not selectable: step over it in the direction of travel."""
        row, last = event.cursor_row, getattr(self, "_last_row", -1)
        if event.row_key is None or event.row_key.value != SEP_KEY:
            self._last_row = row
            self._clicked = False  # a click on a normal row must not steer the next key press
            self._update_bar(event.row_key.value if event.row_key is not None else None)
            if event.row_key is not None:  # a repeated highlight of the same project keeps the user's pick (see _apply_project)
                self._apply_project(event.row_key.value)
            return
        down = getattr(self, "_clicked", False) or row >= last
        self._clicked = False
        self._last_row = row + 1 if down else row - 1
        event.data_table.move_cursor(row=self._last_row)

    @on(ProjectTable.RightClicked)
    def _table_right_click(self, event: "ProjectTable.RightClicked") -> None:
        self._open_project_menu((event.x, event.y))

    def action_project_menu(self) -> None:
        self._open_project_menu(None)

    def _open_project_menu(self, pos: tuple | None) -> None:
        path = self._selected_project()
        if not path:
            return
        self.push_screen(ProjectMenuScreen(path.name, project_tag(path), not self._is_outside(path), pos, split_on(self._usage)),
                         lambda c: self._on_project_menu(path, c))

    def _on_project_menu(self, path: Path, choice: str | None) -> None:
        if choice in USAGE_MODES:
            self._set_tag(path, choice)  # the same code path as `t`
        elif choice == "unflag":
            if not clear_project_tag(path):
                self.notify("Could not save the change.", severity="error")
            self._refresh_table()
            self._select_project(path)
            self._apply_project(str(path))
        elif choice == "rename":
            self.push_screen(RenameProjectScreen(path), lambda n: self._on_rename(path, n))
        elif choice == "open":
            self._launch_project(path)
        elif choice == "delete":
            self.action_delete_selected()

    def _on_rename(self, path: Path, name: str | None) -> None:
        if not name:
            return
        new, msg = rename_project(path, name)
        if new is None:
            self.notify(msg, severity="error", timeout=10)
            return
        self.notify(msg, timeout=12)
        was_picked = getattr(self, "_picked", None) == path
        self._refresh_table(show=False)  # the caller shows the renamed project below
        if was_picked:
            self._picked = new  # the pick moves with the folder
        self._select_project(new)
        self._apply_project(str(new))
        self._walk_dates(first=str(new))  # the running walk still has the old path

    def _is_outside(self, path: Path) -> bool:
        return (IS_WIN or IS_MAC) and path.parent != PROJECTS_DIR

    # ── Actions ───────────────────────────────────────────────────────

    def action_open_selected(self) -> None:
        path = self._selected_project()
        if path:
            self._launch_project(path)

    def action_new_project(self) -> None:
        self.push_screen(NewProjectScreen(split_on(self._usage)), self._on_new_project)

    def action_delete_selected(self) -> None:
        path = self._selected_project()
        if path:
            self.push_screen(ConfirmDeleteScreen(path.name, self._is_outside(path)), self._on_confirm_delete)

    def action_change_tag(self) -> None:
        path = self._selected_project()
        if path and not split_on(self._usage):
            self.notify("Home and Work are not separate. Turn it on in Settings > Work/Home.")
        elif path:
            tag = project_tag(path)
            self.push_screen(HomeWorkScreen(path.name, tag), lambda t: self._set_tag(path, t))

    def _set_tag(self, path: Path, tag: str | None) -> None:
        """Store a new tag (None = Cancel: nothing changes) and show the project's choice under it."""
        if tag not in USAGE_MODES:
            return
        save_project(path, tag=tag)
        if not SHARE_TAGS_OK:
            self.notify("The tag is saved here, but not in the shared .maude/tags.json (could not write it).", severity="warning")
        self._refresh_table()
        self._select_project(path)
        self._apply_project(str(path), notify_snap=True)
        self._save_snapped(path)

    def action_quit_to_shell(self) -> None:
        self.exit()

    # ── Button handlers ───────────────────────────────────────────────

    @on(Button.Pressed, "#btn-open")
    def btn_open(self) -> None:
        self.action_open_selected()

    @on(Button.Pressed, "#btn-new")
    def btn_new(self) -> None:
        self.action_new_project()

    @on(Button.Pressed, "#btn-web")
    def btn_web(self) -> None:
        btn = self.query_one("#btn-web", Button)
        # If kanna is (or appears to be) running, stop it forcefully.
        if self._kanna_proc is not None:
            stop_kanna(self._kanna_proc)
            self._kanna_proc = None
            btn.label = "Web UI"
            self.query_one("#kanna-url", Static).update("")
            return
        # Refuse to launch without credentials — pop the entry modal first.
        if not check_credentials():  # a login Maude cannot see in a file: ask claude (off the UI thread), only "not logged in" refuses
            def ask() -> None:
                try:
                    status = claude_login_status()
                except Exception:
                    status = None
                self.call_from_thread(self._web_login_checked, status)
            btn.disabled = True  # a second click during the check must not start a second kanna
            self.run_worker(ask, thread=True)
            return
        self._start_kanna()

    def _web_login_checked(self, status) -> None:
        self.query_one("#btn-web", Button).disabled = False
        if status is False:
            self.push_screen(CredsEntryScreen("anthropic"), self._on_creds_for_web)
        else:
            self._start_kanna()

    def _on_creds_for_web(self, saved: bool) -> None:
        if saved:
            self._start_kanna()

    def _start_kanna(self) -> None:
        src = '. "$HOME/.local/lib/maude/kanna.sh" 2>/dev/null && '
        try:
            needs_fix = subprocess.run(
                ["bash", "-c", src + "kanna_needs_fix"], check=False, timeout=5,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0
        except Exception:
            needs_fix = False
        try:
            if needs_fix:
                # Reinstall can take ~2 minutes: show the message and bun output.
                with self.suspend(), console_sigint():
                    try:
                        subprocess.run(["bash", "-c", src + "ensure_kanna_ready"], check=False)
                    except KeyboardInterrupt:
                        pass  # user Ctrl+C'd the reinstall; launch kanna anyway
            else:
                subprocess.run(
                    ["bash", "-c", src + "ensure_kanna_ready"],
                    check=False, timeout=10,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
        except Exception:
            pass
        # Make sure the port isn't held by a stale instance before launching.
        kill_port(KANNA_PORT)
        env = {**(_child_env() or os.environ), **kanna_env()}
        # Send kanna's output to a temp log so we can surface errors if it
        # dies on startup. start_new_session detaches kanna from the TUI's
        # controlling terminal: kanna 0.88 touches the tty, and as a background
        # process group of that tty the kernel stopped it (state T, never
        # listening). Its pgid equals its pid, so stop_kanna still kills the tree.
        fd, log_path = tempfile.mkstemp(prefix="maude-kanna-", suffix=".log")
        self._kanna_log = Path(log_path)
        try:
            self._kanna_proc = subprocess.Popen(
                [KANNA_CMD, "--no-open"], env=env,
                stdin=subprocess.DEVNULL,
                stdout=fd, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except FileNotFoundError as err:
            os.close(fd)
            self.notify(f"Could not launch kanna: {err}", severity="error",
                        timeout=10)
            return
        finally:
            os.close(fd)
        btn = self.query_one("#btn-web", Button)
        btn.label = "Stop Web UI"
        url = f"http://127.0.0.1:{KANNA_PORT}"
        label = Text("Web UI: ")
        label.append(url, style=f"link {url} #72c09a")
        label.append(" (Ctrl+Click)", style="#a09090")
        self.query_one("#kanna-url", Static).update(label)
        # Verify kanna is still alive after a moment; if it died, surface
        # the log instead of leaving the user with a dead "Stop Web UI".
        self.set_timer(1.5, self._check_kanna_started)

    def _check_kanna_started(self) -> None:
        if self._kanna_proc is None:
            return
        if self._kanna_proc.poll() is None:
            return  # still running, all good
        try:
            tail = self._kanna_log.read_text()[-1500:]
        except OSError:
            tail = "(log unavailable)"
        self._kanna_proc = None
        btn = self.query_one("#btn-web", Button)
        btn.label = "Web UI"
        self.query_one("#kanna-url", Static).update("")
        self.notify(
            f"kanna exited unexpectedly. Log tail:\n{tail}",
            severity="error", timeout=15,
        )

    @on(Button.Pressed, "#btn-creds")
    def btn_creds(self) -> None:
        self.push_screen(CredsEntryScreen(), self._on_creds_updated)

    def _on_creds_updated(self, saved: bool) -> None:
        if saved:
            self.notify("Credentials saved.")
        self.apply_policy()

    @on(Button.Pressed, "#btn-github")
    def btn_setup_git(self) -> None:
        self.push_screen(GitSetupWizard(), self._on_git_setup_done)

    def _on_git_setup_done(self, completed: bool) -> None:
        if completed:
            self.notify("Git setup complete.")
            # Brand-new key — the agent is empty in the current process.
            # Prompt now so subsequent `git push` in this session works.
            self.call_after_refresh(self._maybe_prompt_ssh_unlock)
        else:
            self.notify("Git setup cancelled.")

    @on(Button.Pressed, "#btn-togithub")
    def btn_togithub(self) -> None:
        path = self._selected_project()
        if path is None:
            self.notify("Select a project first.", severity="warning")
            return
        # If the project is already on GitHub, second click means "stop
        # pushing here". Otherwise it's the create/push flow.
        origin = git_remote_origin_url(path)
        if is_github_remote(origin):
            self.push_screen(DetachFromGithubScreen(path), self._on_detach_done)
        else:
            self.push_screen(PushToGithubScreen(path), self._on_push_done)

    def _on_push_done(self, pushed: bool) -> None:
        if pushed:
            self._refresh_table()

    def _on_detach_done(self, detached: bool) -> None:
        if detached:
            self._refresh_table()

    @on(Button.Pressed, "#btn-update")
    def btn_update(self) -> None:
        def _after_update(reload: bool) -> None:
            if reload:
                # The reloaded process (os.execv in the sandbox/macOS, the launcher's relaunch on Windows) inherits
                # os.environ, Maude's own copies of the selectors included: leave it the snapshot of the user's
                # own. Nothing else is started between this line and the exit.
                os.environ[_AMBIENT_ENV_VAR] = json.dumps(_AMBIENT_AT_START)
                self.exit(42)  # 42 = reload signal; launch_tui() in bash re-execs
        self.push_screen(UpdateMaudeScreen(), _after_update)

    @on(Button.Pressed, "#btn-cli")
    def btn_cli(self) -> None:
        if not IS_WIN:
            self.exit()  # back to the shell that started the TUI (bash)
            return
        # Windows: maude.exe may have been started from Explorer/a shortcut (no shell behind it),
        # so open PowerShell here and come back to the TUI when it exits.
        ps = find_powershell()
        if not ps:
            self.notify("Could not start PowerShell: powershell.exe not found.", severity="error")
            return
        sel = self._selected_project()
        cwd = str(sel) if sel is not None and sel.is_dir() else os.path.expanduser("~")
        err = ""
        # App.suspend() has no try/finally: nothing may raise inside the with block, or the
        # TUI driver is never resumed. So catch everything there and notify afterwards.
        with self.suspend():
            print("Type exit to return to Maude.", flush=True)
            # Textual runs under asyncio.run(), whose SIGINT handler cancels the main task, so
            # Ctrl+C inside PowerShell would end Maude: ignore it here, the child still gets it.
            try:
                old = signal.signal(signal.SIGINT, signal.SIG_IGN)
            except (ValueError, OSError):
                old = None
            try:
                # raw clauderc exports (like Kiro/OpenCode/Crush): claude and kiro-cli both work
                subprocess.run([ps, "-NoLogo"], cwd=cwd, env=_child_env(tools=True), check=False)
            except OSError as e:
                err = str(e)
            finally:
                if old is not None:
                    signal.signal(signal.SIGINT, old)
        if err:
            self.notify(f"Could not start PowerShell: {err}", severity="error")
        self._refresh_table()

    @on(DataTable.RowSelected)
    def row_selected(self, event: DataTable.RowSelected) -> None:
        """Double-click / Enter on a row opens the project."""
        if event.row_key.value == SEP_KEY:
            return
        path = Path(event.row_key.value)
        if path.exists():
            self._launch_project(path)

    @on(Checkbox.Changed, "#autostart")
    def autostart_toggled(self, event: Checkbox.Changed) -> None:
        if event.value:
            set_flag(DISABLE_FLAGS, False)
            self.notify("TUI will launch automatically with Maude")
        else:
            set_flag(DISABLE_FLAGS, True)
            self.notify("TUI auto-start disabled (text banner instead)")

    @on(Checkbox.Changed, "#perplexity")
    def perplexity_toggled(self, event: Checkbox.Changed) -> None:
        try:
            if event.value:
                set_flag(PERPLEXITY_FLAGS, True)
                self.notify("Perplexity connector will be set up when you open a project")
            else:
                set_flag(PERPLEXITY_FLAGS, False)
                remove_perplexity()
                self.notify("Perplexity connector removed")
        except OSError as e:
            self.notify(f"Could not save Perplexity setting: {e}", severity="error")

    @on(RadioSet.Changed, "#model-select")
    def model_changed(self, event: RadioSet.Changed) -> None:
        idx = event.radio_set.pressed_index
        if not 0 <= idx < len(self._model_entries):
            return
        new = self._model_entries[idx][1]
        if new == self._model:  # echo of a programmatic update
            return
        self._model = new
        remember_model(self._tool, new)  # Claude Code: maude-model; the other agents: agent-models.json
        self._save_selection()
        self.query_one("#projects-table", DataTable).focus()

    def _save_snapped(self, path: Path) -> None:
        """After a tag or tick change the nearest allowed choice is shown: store it, or every Open would say the saved
        choice is not allowed again (clicking the shown provider fires no change event). Only for a tagged project."""
        rec = load_projects().get(_project_key(path), {})
        if (rec.get("tag") in USAGE_MODES if split_on(self._usage) else rec.get("agent") in AGENTS) and getattr(self, "_picked", None) != path:  # an unlaunched pick is never written over the record
            save_project(path, agent=self._tool, provider=self._provider, model=self._model)

    def _save_selection(self) -> None:
        """A picker changed: not saved with the project (open_project stores what was launched). Remember that the
        shown choice is the user's, so Open launches it and does not reload the stored record over it."""
        self._picked = self._selected_project()

    def _reload_models(self) -> None:
        """The daily refresh wrote a new models-default.json: use it (the selection stays if it is still listed)."""
        self._cfg = load_models_config()
        self._model = resolve_model(self._tool, self._model, cfg=self._cfg, provider=self._provider, custom_model=self._custom.get("model", ""))
        self._fill_models()

    def _fill_models(self) -> None:
        """Show the model list of the current agent (auto first) in the fixed pool of Model buttons and select
        self._model (which must be in the list; else the agent's default). Nothing is saved here."""
        entries = agent_models(self._tool, self._cfg, self._provider, self._custom.get("model", ""))
        self._model_entries = entries
        ids = [i for _, i in entries]
        if self._model not in ids:
            self._model = resolve_model(self._tool, self._model, cfg=self._cfg, provider=self._provider, custom_model=self._custom.get("model", ""))
        idx = ids.index(self._model)
        rs = self.query_one("#model-select", RadioSet)
        buttons = list(rs.query(RadioButton))
        with rs.prevent(RadioButton.Changed):
            for i, b in enumerate(buttons):
                if i < len(entries):
                    b.label = Text(entries[i][0])  # Text: a label like "[/x]" is never parsed as markup
                    b.display, b.disabled, b.value = True, False, i == idx
                else:
                    b.label = Text("-")
                    b.display, b.disabled, b.value = False, True, False
        rs._pressed_button = buttons[idx]  # type: ignore[attr-defined]
        self._sync_cursor("#model-select", tuple(ids), self._model)

    def _fill_providers(self) -> None:
        """Show the providers of the current agent: the ones it cannot use are hidden, the ones Home or Work (the
        tag of the highlighted project; untagged = either) do not allow are greyed out. Nothing is saved here."""
        avail = AGENT_PROVIDERS.get(self._tool, ())
        rs = self.query_one("#provider-select", RadioSet)
        buttons = list(rs.query(RadioButton))
        with rs.prevent(RadioButton.Changed):
            for pid, b in zip(PROVIDER_IDS, buttons):
                b.display = pid in avail
                b.disabled = pid not in avail or bool(provider_block(self._tool, pid, self._tag, self._usage, self._custom))
                b.value = pid == self._provider
        if self._provider in PROVIDER_IDS:
            rs._pressed_button = buttons[PROVIDER_IDS.index(self._provider)]  # type: ignore[attr-defined]
        self._sync_cursor("#provider-select", PROVIDER_IDS, self._provider)

    def _fill_agents(self) -> None:
        """Grey out the agents that Home or Work do not allow."""
        ok = allowed_agents(self._tag, self._usage, self._custom)
        for a, b in zip(AGENTS, self.query_one("#agent-select", RadioSet).query(RadioButton)):
            b.disabled = a not in ok
            why = "" if a in ok else next((w for m in ((self._tag,) if self._tag in USAGE_MODES else USAGE_MODES)
                                          if (w := tick_warning(a, m, self._usage, self._custom))), "")
            b.tooltip = None if a in ok else (why or provider_block(a, AGENT_PROVIDERS[a][0], self._tag, self._usage, self._custom) or None)

    def _show_selection(self, agent: str, provider: str, model: str) -> None:
        """Show (agent, provider, model) in the three columns. Nothing is saved."""
        self._tool, self._provider = agent, provider
        self._model = resolve_model(agent, model, cfg=self._cfg, provider=provider, custom_model=self._custom.get("model", ""))
        self._press("#agent-select", AGENTS, agent)
        self._fill_agents()
        self._fill_providers()
        self._fill_models()

    def _apply_project(self, key: str, notify_snap: bool = False) -> bool:
        """The highlighted project sets the tag and shows its saved agent, provider and model (a choice that Home/Work no
        longer allow is shown as the nearest allowed one, never written back). A project without a stored agent shows
        default_choice. The user's own pick for THIS project (self._picked) stays shown instead; only the ticks can snap
        it. True when the shown choice was snapped (the caller must not launch without telling the user)."""
        if not self.query("#agent-select"):  # a late row event while the app is closing: nothing to show
            return False
        pick = getattr(self, "_picked", None)
        pick = pick if pick is not None and _project_key(str(pick)) == _project_key(key) else None
        self._picked = None
        rec = load_projects().get(_project_key(key), {})
        self._tag = eff_tag(rec.get("tag"), self._usage)
        if pick is not None:  # Settings closed, table rebuilt, a repeated highlight: the pick stays
            was = (self._tool, self._provider)
            a, p = valid_choice(self._tag, was[0], was[1], self._usage, self._custom, prefer=self._hint)
            self._show_selection(a, p, self._model if a == was[0] else recall_model(a))
            self._picked = pick
            if (a, p) != was and notify_snap:
                self._notify_snap(was, (a, p))
            return (a, p) != was
        if rec.get("agent") not in AGENTS:  # no stored agent: the first viable one, never the global last agent
            a, p = default_choice(self._tag, self._usage, self._custom)
            self._show_selection(a, p, recall_model(a))
            return False
        agent = rec["agent"]
        provider = norm_provider(agent, rec.get("provider") or (self._hint if agent == DEFAULT_TOOL else "login"))  # never the previous row's
        model = rec.get("model") or (self._model if agent == self._tool else recall_model(agent))
        a, p = valid_choice(self._tag, agent, provider, self._usage, self._custom, prefer=self._hint)
        snapped = (a, p) != (agent, provider) and bool(rec.get("agent") or rec.get("provider"))
        if a != agent:
            model = recall_model(a)
        self._show_selection(a, p, model)
        if snapped and notify_snap:
            self._notify_snap((agent, provider), (a, p))
        return snapped

    def _notify_snap(self, was: tuple, now: tuple) -> None:
        self.notify("%s with %s is not allowed for %s: showing %s with %s. Check it and press Open."
                    % (agent_display(was[0]), PROVIDER_LABELS.get(was[1], was[1]), self._tag.capitalize() if self._tag else "this project",
                       agent_display(now[0]), PROVIDER_LABELS.get(now[1], now[1])), severity="warning", timeout=10)

    def apply_policy(self) -> None:
        """Public: re-read the Work/Home ticks and the Custom endpoint (Settings changed them) and show the
        highlighted project's choice again."""
        self._settings = load_settings()
        was_split = split_on(self._usage)
        self._usage = load_usage(self._settings)
        self._custom = load_custom(self._settings)
        path = self._selected_project()
        if not was_split and split_on(self._usage):  # tags for the projects that have none, now, so Open never asks
            self._migration = migrate_workhome(lambda: [p["path"] for p in list_projects(self._extra)] + [f for f in plat_outside_projects() if os.path.isdir(f)])
            self.call_after_refresh(self._maybe_notice)
            self._settings = load_settings()  # the migration may have raised ticks: never snap against the old ones
            self._usage = load_usage(self._settings)
        if path and was_split != split_on(self._usage):  # the Features column shows or hides Home/Untagged
            self._refresh_table()
            self._select_project(path)
        if path:
            self._apply_project(str(path), notify_snap=True)
            self._save_snapped(path)
        else:
            self._tag = None
            self._show_selection(*valid_choice(None, self._tool, self._provider, self._usage, self._custom, prefer=self._hint), self._model)

    def _switch_agent(self, new: str, press: bool = True, persist: bool = True) -> None:
        """Select an agent and show its models and providers. The model is the one used last with it (Claude Code:
        maude-model), else the current one if the new agent lists it too, else its default. The provider stays when
        the new agent has it and Home/Work allow it, else the first allowed one."""
        self._tool = new
        if persist:
            save_tool(new)
        self._tool, self._provider = valid_choice(self._tag, new, self._provider, self._usage, self._custom, prefer=self._hint)
        self._model = resolve_model(new, self._model, recall_model(new), cfg=self._cfg, provider=self._provider, custom_model=self._custom.get("model", ""))
        if press:
            self._press("#agent-select", AGENTS, new)
        self._fill_providers()
        self._fill_models()

    @on(RadioSet.Changed, "#agent-select")
    def agent_changed(self, event: RadioSet.Changed) -> None:
        idx = event.index
        if not 0 <= idx < len(AGENTS):
            return
        new = AGENTS[idx]
        if new == self._tool:
            return
        if new not in allowed_agents(self._tag, self._usage, self._custom):  # greyed out: never accept it
            self._press("#agent-select", AGENTS, self._tool)
            return
        self._switch_agent(new, press=False)
        self._save_selection()
        self.query_one("#projects-table", DataTable).focus()

    @on(RadioSet.Changed, "#provider-select")
    def provider_changed(self, event: RadioSet.Changed) -> None:
        idx = event.index
        if not 0 <= idx < len(PROVIDER_IDS):
            return
        new = PROVIDER_IDS[idx]
        if new == self._provider:  # echo of a programmatic update
            return
        if provider_block(self._tool, new, self._tag, self._usage, self._custom) or new not in AGENT_PROVIDERS[self._tool]:
            self._press("#provider-select", PROVIDER_IDS, self._provider)  # greyed out: never accept it
            return
        self._provider = new
        self._model = resolve_model(self._tool, self._model, cfg=self._cfg, provider=new, custom_model=self._custom.get("model", ""))  # the list follows the provider
        self._fill_models()
        self._save_selection()
        self.query_one("#projects-table", DataTable).focus()

    def _press(self, sel: str, items: tuple, value: str) -> None:
        """Select a radio button in code. Set every button and the set's pressed button
        directly: this runs inside the other RadioSet's prevent(RadioButton.Changed), so the
        set never sees the change and would leave the old button on (two selected)."""
        rs = self.query_one(sel, RadioSet)
        buttons = list(rs.query(RadioButton))
        idx = items.index(value)
        with rs.prevent(RadioButton.Changed):
            for i, b in enumerate(buttons):
                b.value = i == idx
        rs._pressed_button = buttons[idx]  # type: ignore[attr-defined]
        self._sync_cursor(sel, items, value)

    # ── Callbacks ─────────────────────────────────────────────────────

    def _launch_project(self, path: Path, *, fresh: bool | None = None) -> None:
        # Gate on credentials so we don't drop the user into a Claude Code
        # session that immediately fails on first turn.
        # `fresh=None` means "read the sidebar checkbox"; callers that know
        # there is no history (e.g. a brand-new project) pass fresh=True so we
        # skip `claude --continue` — otherwise it errors ("No conversation to
        # continue"), flashes on screen, and only then falls back to a fresh
        # launch.
        tag = eff_tag(project_tag(path), self._usage)
        if tag is None and split_on(self._usage):  # untagged: ask Home or Work first (Cancel: do not open, ask again next time)
            self.push_screen(HomeWorkScreen(path.name), lambda t: self._after_tag(path, fresh, t))
            return
        # Pickers changed by the user for this project: launch what is shown (launch_block still checks it).
        # Otherwise show the stored record again; a stored choice that is not allowed is never launched silently.
        if getattr(self, "_picked", None) != path and self._apply_project(str(path)):
            self.notify("The saved choice is not allowed for %s any more. Check the agent and provider and press Open."
                        % (tag.capitalize() if tag else "this project"), severity="warning", timeout=10)
            self._save_snapped(path)  # so the next Open launches the shown choice, as the message says
            return
        ctx = launch_context()
        msg, page = launch_block(self._tool, self._provider, tag, ctx, self._model)
        if msg:  # blocked by Work/Home, or a key is missing: say why and open Settings on the right page
            self.notify(msg, severity="warning", timeout=10)
            self.push_screen(CredsEntryScreen(page, path), lambda _s: self.apply_policy())
            return
        pre = creds_gate_precheck()
        if self._tool != DEFAULT_TOOL or self._provider not in ("anthropic", "login"):
            pre = False  # the claude login says nothing about the other agents or backends; launch_block checked their keys
        if pre is None:  # Windows/macOS: `claude auth status` can take seconds, so ask it off the UI thread
            if getattr(self, "_checking_login", False):
                return
            self._checking_login = True
            self.notify("Checking sign-in...", timeout=3)

            def ask() -> None:
                try:
                    status = claude_login_status()
                except Exception:
                    status = None
                self.call_from_thread(self._after_login_check, path, fresh, status)
            self.run_worker(ask, thread=True)
            return
        self._gate_or_launch(path, fresh, bool(pre))

    def _after_tag(self, path: Path, fresh: bool | None, tag: str | None) -> None:
        """HomeWorkScreen answered for an untagged project. Cancel = do not open. The current choice is checked
        against the new tag; if it is not allowed the nearest allowed one is shown and nothing is launched."""
        if tag not in USAGE_MODES:
            return
        cur = (self._tool, self._provider)
        if load_projects().get(_project_key(path), {}).get("agent") in AGENTS or getattr(self, "_picked", None) == path:
            a, p = valid_choice(tag, cur[0], cur[1], self._usage, self._custom, prefer=self._hint)  # the shown (or stored) choice
        else:
            a, p = default_choice(tag, self._usage, self._custom)
            cur = (a, p)
        save_project(path, tag=tag, agent=a, provider=p,
                     model=resolve_model(a, self._model if a == cur[0] else recall_model(a), cfg=self._cfg, provider=p, custom_model=self._custom.get("model", "")))
        self._refresh_table()
        self._select_project(path)
        self._apply_project(str(path))
        if (a, p) != cur:
            self.notify("That choice is not allowed for %s. Check the agent and provider and press Open."
                        % tag.capitalize(), severity="warning", timeout=10)
            return
        self._launch_project(path, fresh=fresh)

    def _after_login_check(self, path: Path, fresh: bool | None, status) -> None:
        self._checking_login = False
        self._gate_or_launch(path, fresh, creds_gate_decision(True, False, False, status))

    def _gate_or_launch(self, path: Path, fresh: bool | None, gate: bool) -> None:
        if gate:  # Windows/macOS: only when claude itself says "not logged in" (see creds_gate_decision)
            self._pending_project = path
            self._pending_fresh = fresh
            self.push_screen(CredsEntryScreen("anthropic", path), self._on_creds_for_project)
            return
        self._launch_project_now(path, fresh=fresh)

    def _on_creds_for_project(self, saved: bool) -> None:
        path = getattr(self, "_pending_project", None)
        fresh = getattr(self, "_pending_fresh", None)
        self._pending_project = None
        self._pending_fresh = None
        # Cancel still opens (claude can sign in itself).
        if path is not None:
            self._launch_project_now(path, fresh=fresh)

    def _launch_project_now(self, path: Path, *, fresh: bool | None = None) -> None:
        # Honour the sidebar checkbox when the caller didn't force a value:
        # when checked, skip --continue so Claude starts with a clean
        # conversation.
        if fresh is None:
            try:
                fresh = self.query_one("#fresh-context", Checkbox).value
            except Exception:
                fresh = False
        self._register_selected(path)
        question = agent_update_question(self._tool)
        if question is None:
            self._run_project(path, fresh, None)
            return
        tool = self._tool

        def answered(yes: bool | None) -> None:
            record_agent_update(tool)  # yes, no and Escape all count as checked
            self._run_project(path, fresh, bool(yes))
        self.push_screen(AgentUpdateScreen(question), answered)

    def _run_project(self, path: Path, fresh: bool, update_answer: bool | None) -> None:
        with self.suspend(), console_sigint():
            try:
                page = open_project(path, self._model, fresh=fresh, tool=self._tool, provider=self._provider,
                                    tag=eff_tag(project_tag(path), self._usage), update_answer=update_answer)
            except KeyboardInterrupt:  # Ctrl+C while Maude itself waits (a prompt, a check): back to the list, no trace
                page = None
        if page:  # refused (Work/Home or a missing key): Settings on the page that fixes it
            self.push_screen(CredsEntryScreen(page, path), lambda _s: self.apply_policy())
        # Auto-clear the checkbox after use — fresh-context is a one-shot
        # exception; the default is always to resume with history.
        if fresh:
            try:
                self.query_one("#fresh-context", Checkbox).value = False
            except Exception:
                pass
        self._refresh_table()
        self._select_project(path)
        self._walk_dates(first=str(path))

    def _register_selected(self, path: Path) -> None:
        """Windows: the folder the app was started on (select=) is written to the registry only when
        it is really opened, not when the TUI starts. A registry error is ignored (_extra keeps the
        row listed for this session). A folder inside the share is never written to the Projects key
        (the share projects are listed anyway)."""
        if ((IS_WIN or IS_MAC) and self._select and _pkey(str(path)) == _pkey(self._select)
                and _outside_share(self._select, os.path.realpath(PROJECTS_DIR.parent))):
            try:
                plat_add_outside(self._select)
            except OSError:
                pass

    def _update_bar(self, key: str | None) -> None:
        """The "Press Enter" sentence only while the cursor is on the folder the bar is about."""
        if not self._select or not self._bar_on:
            return
        on_row = key is not None and key != SEP_KEY and _pkey(key) == _pkey(self._select)
        # A RowHighlighted can arrive before the bar is mounted or after the screen is torn down
        # (slow machine, app exit): then there is nothing to update.
        try:
            bar = self.query_one("#win-warning", Static)
        except NoMatches:
            return
        bar.update(Text(
            plat_banner_text(self._select)
            + ("\nPress Enter to open it, or pick another project, model or tool first." if on_row else "")))

    def _select_project(self, path: Path) -> bool:
        """Move the table cursor to the row of `path`. Returns whether the row exists."""
        name = str(path)
        table = self.query_one("#projects-table", DataTable)
        try:
            index = table.get_row_index(name)
        except Exception:
            # DataTable raises its own RowDoesNotExist (a plain Exception,
            # NOT a KeyError) when the row is missing — e.g. the project was
            # deleted (by this session or another) while it was open in
            # Claude. Best-effort cursor restore; just leave it unmoved.
            index = -1
        if index >= 0:
            table.move_cursor(row=index)
        table.focus()
        return index >= 0

    def _on_new_project(self, result) -> None:
        if not result:
            return
        name, tag = result
        path = PROJECTS_DIR / name
        try:
            path.mkdir(parents=True, exist_ok=True)
            subprocess.run([git_exe() if IS_MAC else "git", "-C", str(path), "init", "--quiet"], check=False)
        except FileNotFoundError:  # Git for Windows / Command Line Tools missing
            self.notify("git not found: project created without git init", severity="warning")
        except OSError as err:  # a name the file system refuses: no crash
            self.notify("Could not create '%s': %s" % (name, err), severity="error")
            return
        self._picked = None  # a new project never inherits a pick (a deleted folder of the same name)
        a, p = default_choice(tag, self._usage, self._custom)  # a new project has no choice yet
        save_project(path, tag=tag, agent=a, provider=p,  # tag None (split off): save_project leaves the tag alone
                     model=resolve_model(a, recall_model(a), cfg=self._cfg, provider=p, custom_model=self._custom.get("model", "")))
        self._refresh_table()
        self._select_project(path)
        self._apply_project(str(path))
        # A just-created project has no prior session, so launch fresh and
        # skip `claude --continue` (which would error + flash on screen).
        self._launch_project(path, fresh=True)

    def _on_confirm_delete(self, confirmed: bool) -> None:
        if not confirmed:
            return
        path = self._selected_project()
        if path and self._is_outside(path):  # registry entry only: never touch the folder
            try:
                plat_remove_outside(REG_ORIG.get(str(path), str(path)))
            except OSError as e:  # the row stays, so keep it in _extra and keep the bar
                self.notify(f"Could not remove '{path.name}': {e}", severity="error")
                return
            forget_project(path)
            self._extra = tuple(e for e in self._extra if _pkey(e) != _pkey(str(path)))
            if self._select and _pkey(self._select) == _pkey(str(path)):
                self._bar_on = False  # the folder the bar is about is gone from the list
                self.query_one("#win-warning", Static).display = False
            self.notify(f"'{path.name}' was removed from the Maude list. The folder still exists: {REG_ORIG.get(str(path), str(path))}. "
                        "Delete it manually if you no longer need it.", timeout=10)
            self._refresh_table()
        elif path:
            try:
                dest = soft_delete(path)
            except OSError as e:  # e.g. folder in use by a shell opened via Command Line
                self.notify(f"Could not delete '{path.name}': {e}", severity="error")
                return
            self.notify(f"'{path.name}' moved to .deleted/{dest.name if dest.name != path.name else ''}")
            self._refresh_table()


# ── Entry point ────────────────────────────────────────────────────────────

def run_wizard_only() -> int:
    """Standalone wizard mode for `maude github` — opens just the wizard."""
    class _WizardApp(App):
        CSS = MaudeApp.CSS
        def on_mount(self) -> None:
            self.push_screen(GitSetupWizard(), lambda result: self.exit(0 if result else 1))
    return _WizardApp().run() or 0


def headless_open(args: list[str]) -> int:
    """`maude.py --open <dir> [--fresh] [--model M]`: open a project through open_project (the same code as the TUI's
    Open Project), without the TUI, with the agent, provider and model saved for the project. Used by `maude <name>`
    and by maude.exe's Explorer route into the sandbox. An untagged project (Home/Work not chosen yet), or a saved
    choice that Home/Work no longer allow, starts the TUI with that folder selected instead, so the user picks.
    --model applies to Claude Code when it is valid for it."""
    path, fresh, model = None, False, ""
    it = iter(args)
    for a in it:
        if a == "--fresh":
            fresh = True
        elif a == "--model":
            model = next(it, "")
        elif path is None and not a.startswith("--"):
            path = a
        else:
            print("usage: maude.py --open <dir> [--fresh] [--model M]", file=sys.stderr)
            return 2
    if not path or not os.path.isdir(path):
        print(f"maude: not a folder: {path or ''}", file=sys.stderr)
        return 2
    finish_claude_swap()
    migrate_default_mode()
    folder = Path(os.path.realpath(path))
    seed_share(load_settings())
    migrate_workhome(lambda: [p["path"] for p in list_projects()] + [f for f in plat_outside_projects() if os.path.isdir(f)])
    rec = load_projects().get(_project_key(folder), {})
    usage, custom = load_usage(), load_custom()
    split = split_on(usage)
    tag = eff_tag(rec.get("tag"), usage)
    tool = rec.get("agent") if rec.get("agent") in AGENTS else DEFAULT_TOOL
    tool = tool if tool in AGENTS else DEFAULT_TOOL
    provider = norm_provider(tool, rec.get("provider") or "login")
    if rec.get("agent") not in AGENTS and (tag in USAGE_MODES or not split):  # tagged (or split off), no stored choice: the first viable one
        tool, provider = default_choice(tag, usage, custom)
    saved = rec.get("model") or recall_model(tool) or default_model(tool)
    model = model if (model and tool == DEFAULT_TOOL and model_ok(tool, model)) else saved
    if (split and tag not in USAGE_MODES) or valid_choice(tag, tool, provider, usage, custom) != (tool, provider) \
            or launch_block(tool, provider, tag, launch_context(), model)[0]:  # not allowed, or no key/login yet: the TUI explains
        MaudeApp(select=str(folder)).run()
        return 0
    open_project(folder, model, fresh=fresh, tool=tool, provider=provider, tag=tag)
    return 0


def print_claude_env() -> int:
    """`maude.py --claude-env`: shell lines (export / unset) of the Claude Code environment, for `maude web`."""
    _child_env()  # also seeds ~/.claude.json for Maude's own keys
    for k, v in sorted(plat_claude_env().items()):
        print(f"unset {k}" if v is None else f"export {k}={shlex.quote(v)}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--open":
        try:
            sys.exit(headless_open(sys.argv[2:]))
        except KeyboardInterrupt:
            sys.exit(130)
    if len(sys.argv) > 1 and sys.argv[1] == "--claude-env":
        sys.exit(print_claude_env())
    if len(sys.argv) > 1 and sys.argv[1] == "--github":
        sys.exit(run_wizard_only())
    if len(sys.argv) > 1 and sys.argv[1] == "--fix-bashrc":
        # Used by `maude update` to repair the orphan-fi syntax error
        # left in ~/.bashrc by an older buggy keychain stripper.
        changed, msg = fix_bashrc_orphan_fi()
        print(msg)
        sys.exit(0 if (changed or "already clean" in msg) else 1)
    if not (IS_WIN or IS_MAC):  # sandbox only: maude.exe is replaced as a whole, macOS comes with its package
        maybe_self_update()
    while True:
        app = MaudeApp()
        rv = app.run()           # app.run() returns the value passed to self.exit()
        # 42 = "Reload UI" clicked after update. Re-exec this script so the
        # fresh maude.py takes over without touching the shell.
        if rv == 42:
            script = Path(__file__).resolve()
            os.execv(sys.executable, [sys.executable, str(script)] + sys.argv[1:])
        break
