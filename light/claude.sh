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

# Login, auth and housekeeping commands run with the plain environment (no key, base URL or cloud flag).
plain=0
case "${1:-}" in
    auth|/login|/logout|setup-token|update|upgrade|install|mcp|doctor|plugin|plugins|--version|-v|--help|-h) plain=1 ;;
esac

if (( ! plain )); then
    py="$HOME/.local/bin/maude.py"
    # On any failure claude starts with the plain environment.
    if [[ -f "$py" ]] && _e=$(timeout 15 python3 "$py" --claude-env 2>/dev/null </dev/null); then
        eval "$_e" 2>/dev/null
    fi
    # Permission mode as Maude does it, only for a start without an option of the user.
    if [[ -z "${1:-}" || "${1:-}" == -* || "${1:-}" == *[[:space:]]* ]]; then
        skip=0
        for a in "$@"; do
            case "$a" in -p|--print|--permission-mode|--permission-mode=*|--dangerously-skip-permissions|--allow-dangerously-skip-permissions) skip=1 ;; esac
        done
        if (( ! skip )); then
            mode=auto
            [[ "${_e:-}" == *"export IS_SANDBOX="* ]] && mode=bypassPermissions
            set -- --permission-mode "$mode" "$@"
        fi
    fi
    unset _e
fi
exec "$real" "$@"
