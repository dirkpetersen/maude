#!/bin/bash
# maude-claude-shim: Maude's ~/bin/claude. Source: light/claude.sh in the Maude repo, installed by maude-bootstrap.sh / maude update.
# Starts the real Claude Code (~/.local/bin/claude) with the environment Maude gives it for the chosen backend
# (python3 ~/.local/bin/maude.py --claude-env: the same rules as `maude web`). Never prints a key.
real="$HOME/.local/bin/claude"
if [[ ! -x "$real" ]]; then echo "claude: $real not found. Run: maude update" >&2; exit 127; fi
[[ "$(readlink -f "$real")" == "$(readlink -f "$0")" ]] && { echo "claude: $real points to this script" >&2; exit 127; }

for a in "$@"; do
    case "$a" in --az|--aws) _gone=1 ;; esac
done
if [[ -n "${_gone:-}" || "${1:-}" == default ]]; then
    echo "claude: --az, --aws and 'claude default' are gone. Choose the backend in Maude: run 'menu', then Settings." >&2
    exit 2
fi

# `claude opus` (as the old wrapper and maude.exe write it) means --model opus.
model=""
case "${1:-}" in fable|opus|sonnet|haiku) model="$1"; shift ;; esac

# Login, auth and housekeeping commands run with the plain environment (no key, base URL or cloud flag).
plain=0; strip=0
case "${1:-}" in
    auth|login|logout|setup-token|/login|/logout) plain=1; strip=1 ;;
    update|upgrade|install|mcp|doctor|plugin|plugins|--version|-v|--help|-h) plain=1 ;;
esac
if (( strip )); then
    exec env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL \
        -u CLAUDE_CODE_USE_BEDROCK -u CLAUDE_CODE_USE_FOUNDRY -u CLAUDE_CODE_USE_VERTEX "$real" "$@"
fi

if (( ! plain )); then
    py="$HOME/.local/bin/maude.py"
    if [[ -f "$py" ]]; then
        if _e=$(timeout 15 python3 "$py" --claude-env 2>/dev/null </dev/null); then
            eval "$_e" 2>/dev/null
        else
            echo "claude: Maude could not read its settings, starting with the plain environment." >&2
        fi
    fi
    # Permission mode as Maude does it, only for a start without an option of the user.
    interactive=0
    if [[ -z "${1:-}" || "${1:-}" == -* || "${1:-}" == *[[:space:]]* ]]; then
        interactive=1
        for a in "$@"; do
            case "$a" in -p|--print|--permission-mode|--permission-mode=*|--dangerously-skip-permissions|--allow-dangerously-skip-permissions) interactive=0 ;; esac
        done
    fi
    if (( interactive )); then
        mode=auto
        [[ "${_e:-}" == *"export IS_SANDBOX="* ]] && mode=bypassPermissions
        set -- --permission-mode "$mode" "$@"
    fi
    unset _e
fi
[[ -n "$model" ]] && set -- --model "$model" "$@"
exec "$real" "$@"
