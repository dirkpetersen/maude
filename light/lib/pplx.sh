# pplx.sh - sourced by maude-bootstrap.sh and the maude CLI.
# pplx is the command-line client for the Perplexity Search API. It is a search tool the other agents can
# call, not an agent. Official installer only (the repo has no license, so Maude never copies the binary or
# the script): it puts ~/.local/bin/pplx in place without sudo and writes ~/.config/pplx/pplx-receipt.json,
# which `pplx update` needs. Linux x86_64 and arm64 only. The API key (PERPLEXITY_API_KEY) is not set here.
# Prints one `cli:` status line and returns non-zero on failure, like the other libs. No package lock: the
# installer does not use npm or bun.

update_pplx() {
    local bin="$HOME/.local/bin/pplx" t="${MAUDE_PKG_TIMEOUT:-300}" rc=0
    if [[ -x "$bin" ]]; then
        timeout -k 10 "$t" "$bin" update </dev/null >/dev/null 2>&1 || rc=$?
        if [[ $rc -eq 0 ]]; then echo "cli: installed (updated)"; return 0; fi
        if [[ $rc == 124 || $rc == 137 ]]; then echo "update timed out after $t s" >&2; fi
        echo "cli: update failed"; return 1
    fi
    case "$(uname -m)" in
        x86_64|amd64|aarch64|arm64) ;;
        *) echo "cli: skipped (unsupported CPU)"; return 1 ;;
    esac
    local d
    d=$(mktemp -d) || { echo "cli: failed (no temp dir)"; return 1; }
    # Download first, then run (no curl | sh).
    if curl -fsSL --proto '=https' --proto-redir '=https' --max-time 60 \
         https://github.com/perplexityai/perplexity-cli/releases/latest/download/install.sh -o "$d/install.sh"; then
        mkdir -p "$HOME/.local/bin"
        timeout -k 10 "$t" sh "$d/install.sh" </dev/null >/dev/null 2>&1 || rc=$?
        if [[ $rc == 124 || $rc == 137 ]]; then echo "install timed out after $t s" >&2; fi
    else
        rc=1
    fi
    rm -rf "$d"
    if [[ $rc -eq 0 && -x "$bin" ]]; then echo "cli: installed"; return 0; fi
    echo "cli: failed"; return 1
}
