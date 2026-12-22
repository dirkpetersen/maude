#!/bin/bash
# lib/dev-setup.sh — sourced by maude-bootstrap.sh and `maude update`. Replaces the dok dev-station installer.
# Every function warns and returns non-zero on failure; callers continue. Idempotent. No sudo.

_DEV_NODE_VERSION="${MAUDE_NODE_VERSION:-v24.24.0}"
_DEV_RC="$HOME/.bashrc"

# Same marker lines as the old shell-setup.sh --light, so a sandbox set up by it gets nothing twice.
dev_setup_shell() {
    local m1="# Convenience environment settings (shell-setup.sh)" m2="# Container support (shell-setup.sh)"
    touch "$_DEV_RC"
    if ! grep -Fq "$m1" "$_DEV_RC" 2>/dev/null; then
        # HISTCONTROL etc. are only added when the user did not set them already.
        {
            printf '\n%s\n\n# Change directory color from dark blue to cyan for better visibility\n' "$m1"
            printf 'export LS_COLORS="${LS_COLORS:-rs=0:di=01;34:ln=01;36:ex=01;32}"\nexport LS_COLORS="${LS_COLORS//di=01;34/di=01;36}"\n'
            printf '\n# Increase history size\n'
            grep -Eq '^(export )?HISTSIZE=' "$_DEV_RC" || echo 'export HISTSIZE=10000'
            grep -Eq '^(export )?HISTFILESIZE=' "$_DEV_RC" || echo 'export HISTFILESIZE=20000'
            grep -Eq '^(export )?HISTCONTROL=' "$_DEV_RC" || echo 'export HISTCONTROL=ignoreboth'
        } >> "$_DEV_RC" || return 1
    fi
    if ! grep -Fq "$m2" "$_DEV_RC" 2>/dev/null; then
        printf '\n%s\nexport XDG_RUNTIME_DIR="/run/user/$(id -u)"\n' "$m2" >> "$_DEV_RC" || return 1
    fi
    command -v git >/dev/null 2>&1 && [[ "$(git config --global init.defaultBranch 2>/dev/null)" != main ]] \
        && git config --global init.defaultBranch main
    # Vim: desert theme and `edr` (insert mode at start, Esc Esc saves and quits). Existing files are kept.
    if command -v vim >/dev/null 2>&1; then
        local vrc="$HOME/.vimrc"
        grep -q '^colorscheme desert' "$vrc" 2>/dev/null || printf '\n" Use desert color scheme\nsyntax on\ncolorscheme desert\n' >> "$vrc"
        grep -qE '^[[:space:]]*set mouse' "$vrc" || printf '\n" Disable the mouse visual mode\nset mouse=\n' >> "$vrc"
        mkdir -p "$HOME/bin"
        if [[ ! -e "$HOME/.edrrc" ]]; then
            cat > "$HOME/.edrrc" <<'VIMRC'
" Easy editor config: starts in insert mode, press Escape twice to save and quit
set nocompatible
set ttimeoutlen=50
syntax on
colorscheme desert
inoremap <Esc><Esc> <Esc>:x<CR>
nnoremap <Esc><Esc> :x<CR>
autocmd VimEnter * startinsert
VIMRC
        fi
        if [[ ! -e "$HOME/bin/edr" && ! -L "$HOME/bin/edr" ]]; then
            printf '#!/bin/bash\nexec vim -N -n -u "$HOME/.edrrc" "$@"\n' > "$HOME/bin/edr" && chmod +x "$HOME/bin/edr"
        fi
    fi
    return 0
}

dev_setup_aws() {
    if command -v aws >/dev/null 2>&1 || [[ -x "$HOME/.local/bin/aws" ]]; then echo "aws: already installed"; return 0; fi
    local arch url d rc=0
    case "$(uname -m)" in
        x86_64|amd64) arch=x86_64 ;;
        aarch64|arm64) arch=aarch64 ;;
        *) echo "WARNING: aws: unsupported architecture $(uname -m)" >&2; return 1 ;;
    esac
    url="https://awscli.amazonaws.com/awscli-exe-linux-$arch.zip"
    d=$(mktemp -d) || return 1
    (
        cd "$d" || exit 1
        curl -fsSL --max-time 300 "$url" -o awscliv2.zip || exit 1
        if command -v unzip >/dev/null 2>&1; then unzip -q awscliv2.zip
        else python3 -I -c 'import zipfile; zipfile.ZipFile("awscliv2.zip").extractall(".")'; fi || exit 1
        mkdir -p "$HOME/.local/bin" "$HOME/.local/aws-cli"
        bash ./aws/install -i "$HOME/.local/aws-cli" -b "$HOME/.local/bin" --update >/dev/null
    ) || rc=1
    rm -rf "$d"
    [[ $rc == 0 && -x "$HOME/.local/bin/aws" ]] && { echo "aws: installed"; return 0; }
    echo "WARNING: AWS CLI install failed" >&2; return 1
}

# Node.js from the official tarball into the NVM folder layout (~/.nvm/versions/node/<v>), which ensure-tools.sh
# and `maude` already link into ~/.local/bin, so node, npm and npx work in non-login shells.
# shortcut: SHASUMS256.txt comes from the same host as the tarball (no GPG check), when needed pin the hashes here.
dev_setup_node() {
    local nroot="${NVM_DIR:-$HOME/.nvm}"
    if command -v npm >/dev/null 2>&1 || compgen -G "$nroot/versions/node/*/bin/npm" >/dev/null; then echo "node: already installed"; return 0; fi
    local arch v="$_DEV_NODE_VERSION" d rc=0 base tar line
    case "$(uname -m)" in
        x86_64|amd64) arch=x64 ;;
        aarch64|arm64) arch=arm64 ;;
        *) echo "WARNING: node: unsupported architecture $(uname -m)" >&2; return 1 ;;
    esac
    base="${MAUDE_NODE_BASE:-https://nodejs.org/dist}/$v"; tar="node-$v-linux-$arch.tar.xz"
    d=$(mktemp -d) || return 1
    (
        cd "$d" || exit 1
        curl -fsSL --max-time 60 "$base/SHASUMS256.txt" -o SHASUMS256.txt || exit 1
        curl -fsSL --max-time 600 "$base/$tar" -o "$tar" || exit 1
        line=$(grep -F "  $tar" SHASUMS256.txt) && [[ -n "$line" ]] || { echo "no checksum for $tar" >&2; exit 1; }
        [[ "$(sha256sum "$tar" | cut -d' ' -f1)" == "${line%% *}" ]] || { echo "checksum mismatch for $tar" >&2; exit 1; }
        mkdir -p "$nroot/versions/node/$v.tmp" && tar -xJf "$tar" -C "$nroot/versions/node/$v.tmp" --strip-components=1 || exit 1
        rm -rf "$nroot/versions/node/$v"
        mv "$nroot/versions/node/$v.tmp" "$nroot/versions/node/$v" || exit 1
        mkdir -p "$nroot/alias"; echo "$v" > "$nroot/alias/default"
    ) || rc=1
    rm -rf "$d" "$nroot/versions/node/$v.tmp"
    if [[ $rc == 0 ]]; then
        declare -F ensure_tool_symlinks >/dev/null && ensure_tool_symlinks >/dev/null 2>&1
        # npm i -g tools live in the node bin folder; append it (never in front of ~/bin), marker keeps it once.
        grep -Fq "# Node.js bin (maude dev-setup)" "$_DEV_RC" 2>/dev/null || \
            printf '\n# Node.js bin (maude dev-setup)\n[ -s "$HOME/.nvm/alias/default" ] && PATH="$PATH:$HOME/.nvm/versions/node/$(cat "$HOME/.nvm/alias/default")/bin"\n' >> "$_DEV_RC"
        echo "node: installed $v"; return 0
    fi
    echo "WARNING: Node.js install failed" >&2; return 1
}

# ~/bin/claude = the Maude script (light/claude.sh). Only the old dok wrapper is replaced; a user's own file is never touched.
dev_claude_shim() {
    local dst="$HOME/bin/claude" url="${MAUDE_RAW:-https://raw.githubusercontent.com/dirkpetersen/maude/main/light}/claude.sh" tmp tgt="" raw old=""
    mkdir -p "$HOME/bin"
    tmp=$(mktemp "$HOME/bin/.claude-shim.XXXXXX") || return 1
    if ! curl -fsSL --max-time 30 "$url" -o "$tmp" || ! head -n2 "$tmp" | grep -q 'maude-claude-shim'; then
        rm -f "$tmp"; echo "WARNING: could not fetch claude.sh (kept ~/bin/claude)" >&2; return 1
    fi
    chmod +x "$tmp"
    if [[ -e "$dst" || -L "$dst" ]]; then
        if [[ -L "$dst" && ! -e "$dst" ]]; then
            # Dangling link (also what an interrupted old repair leaves): ours to replace only when it pointed at the wrapper.
            raw=$(readlink "$dst")
            [[ "${raw##*/}" == claude-wrapper.sh ]] || { rm -f "$tmp"; return 0; }
        else
            tgt=$(readlink -f "$dst")
            if head -n2 "$tgt" 2>/dev/null | grep -q 'maude-claude-shim'; then :   # already ours: refresh below
            elif head -n12 "$tgt" 2>/dev/null | grep -q '^SCRIPT_NAME="claude-wrapper.sh"'; then
                old="$tgt"   # the dok wrapper (file, relative or absolute link to it)
            else
                rm -f "$tmp"; return 0   # the user's own claude
            fi
        fi
    fi
    if [[ ! -L "$dst" ]] && cmp -s "$tmp" "$dst" 2>/dev/null; then rm -f "$tmp"; return 0; fi
    # Keep the wrapper once, then put the new file over ~/bin/claude (atomic, replaces a link itself) BEFORE the old wrapper goes.
    [[ -n "$old" && ! -e "$HOME/bin/claude-wrapper.sh.dok-old" ]] && cp -p "$old" "$HOME/bin/claude-wrapper.sh.dok-old"
    mv -f "$tmp" "$dst" || { rm -f "$tmp"; return 1; }
    [[ -n "$old" && "$old" != "$(readlink -f "$dst")" && "$(dirname "$old")" == "$(readlink -f "$HOME/bin")" && "${old##*/}" == claude-wrapper.sh ]] && rm -f "$old"
    return 0
}

# ~/bin/xdg-open and ~/bin/wslview: the browser bridge (light/bridge/). A user's own file or link is never touched.
dev_bridge_shim() {
    local url="${MAUDE_RAW:-https://raw.githubusercontent.com/dirkpetersen/maude/main/light}/bridge/xdg-open" tmp name dst rc=0
    mkdir -p "$HOME/bin"
    tmp=$(mktemp "$HOME/bin/.bridge.XXXXXX") || return 1
    if ! curl -fsSL --max-time 30 "$url" -o "$tmp" || ! head -n2 "$tmp" | grep -q 'maude-bridge'; then
        rm -f "$tmp"; echo "WARNING: could not fetch bridge/xdg-open" >&2; return 1
    fi
    chmod +x "$tmp"
    for name in xdg-open wslview; do
        dst="$HOME/bin/$name"
        if [[ -e "$dst" || -L "$dst" ]]; then
            [[ ! -L "$dst" ]] && head -n2 "$dst" 2>/dev/null | grep -q 'maude-bridge' || continue
        fi
        cp -p "$tmp" "$dst.new" && mv -f "$dst.new" "$dst" || rc=1
    done
    rm -f "$tmp"
    return "$rc"
}

dev_setup_all() {
    local f
    DEV_SETUP_FAILED=""   # read by maude-bootstrap.sh for its summary
    for f in dev_setup_shell dev_setup_aws dev_setup_node dev_claude_shim dev_bridge_shim; do
        "$f" || { echo "WARNING: $f failed, continuing"; DEV_SETUP_FAILED+=" $f"; }
    done
    return 0
}
