# kiro-gateway.sh - sourced by maude.py (sandbox_kiro_gateway_install) to run update_kiro_gateway.
# Installs the third-party kiro-gateway (https://github.com/ankitcharolia/kiro-gateway, AGPL-3.0) that lets Claude Code
# talk to AWS Kiro through your kiro-cli login. Maude only runs it as a separate local process, never copies its code.
# User level only (no sudo): uv (pinned, SHA-256 checked) -> Python 3.14 (uv python install) -> the repo at one pinned
# commit (verified with git rev-parse) -> `uv sync --frozen` (the repo's own uv.lock) -> the tiktoken vocabulary file.
# Why the vocabulary is downloaded here: the gateway counts tokens with tiktoken, which fetches cl100k_base from
# openaipublic.blob.core.windows.net (a non-AWS host) at the first request. Fetching it ONCE here, with a SHA-256 check
# (the same hash tiktoken itself expects), and pointing TIKTOKEN_CACHE_DIR at it means the running gateway makes no
# such request. Nothing is vendored in the Maude repo.
# Prints one `cli:` status line and returns non-zero on failure, like the other libs.
# Pin bump = change KG_COMMIT (and check the new tag by hand: env names, /health, model ids in maude.py).

KG_REPO="${MAUDE_KG_REPO:-https://github.com/ankitcharolia/kiro-gateway}"
KG_COMMIT=94f75c13a383b022be82142ae0c09834d0c45016
KG_UV_VERSION=0.13.9
KG_UV_SHA256_X86_64=a7fbaff2b9a271d85c1bdb540941090fd1ce011797b4abeb48e4dcd39c2471d5
KG_UV_SHA256_AARCH64=0797542018e541a9288855df555c8077eed06f7a47d206362030480e8ecc9f3d
KG_VOCAB_URL=https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken
KG_VOCAB_SHA256=223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7

# Echo a SHA-256 of a file, or nothing.
_kg_sha256() { sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

# _kg_download <url> <file> <sha256>: download, then check. Non-zero on a bad hash (the file is removed).
_kg_download() {
    curl -fsSL --proto '=https' --proto-redir '=https' --max-time 120 "$1" -o "$2" 2>/dev/null || return 1
    [[ "$(_kg_sha256 "$2")" == "$3" ]] || { rm -f "$2"; echo "checksum mismatch for $1" >&2; return 2; }
}

_kg_ensure_uv() {  # echoes the uv path
    local uv d arch sum
    uv=$(command -v uv 2>/dev/null) || uv=""
    [[ -z "$uv" && -x "$HOME/.local/bin/uv" ]] && uv="$HOME/.local/bin/uv"
    if [[ -n "$uv" ]]; then echo "$uv"; return 0; fi
    case "$(uname -m)" in
        x86_64|amd64) arch=x86_64; sum=$KG_UV_SHA256_X86_64 ;;
        aarch64|arm64) arch=aarch64; sum=$KG_UV_SHA256_AARCH64 ;;
        *) echo "unsupported CPU for uv" >&2; return 1 ;;
    esac
    d=$(mktemp -d) || return 1
    if _kg_download "https://github.com/astral-sh/uv/releases/download/$KG_UV_VERSION/uv-$arch-unknown-linux-gnu.tar.gz" \
           "$d/uv.tar.gz" "$sum" && tar -xzf "$d/uv.tar.gz" -C "$d" --strip-components=1 \
           && mkdir -p "$HOME/.local/bin" && install -m 755 "$d/uv" "$HOME/.local/bin/uv"; then
        rm -rf "$d"; echo "$HOME/.local/bin/uv"; return 0
    fi
    rm -rf "$d"; return 1
}

update_kiro_gateway() {
    local base="$HOME/.local/share/maude" dir t="${MAUDE_PKG_TIMEOUT:-300}" uv stage name head rc=0
    dir="$base/kiro-gateway"
    mkdir -p "$base" || { echo "cli: failed (no folder)"; return 1; }
    uv=$(_kg_ensure_uv) || { echo "cli: failed (uv)"; return 1; }
    # Python 3.14: an existing one (system or uv's) is used, else uv installs its own copy (user level).
    if ! "$uv" python find 3.14 >/dev/null 2>&1; then
        UV_PYTHON_INSTALL_BIN=0 timeout -k 10 "$t" "$uv" python install 3.14 </dev/null >/dev/null 2>&1 || { echo "cli: failed (python 3.14)"; return 1; }
    fi
    if [[ -d "$dir/.git" ]]; then
        timeout -k 10 "$t" git -C "$dir" fetch --quiet origin "$KG_COMMIT" 2>/dev/null && git -C "$dir" checkout --quiet --force "$KG_COMMIT" 2>/dev/null \
            || { echo "cli: failed (update)"; return 1; }
    else
        stage=$(mktemp -d "$base/.kg-stage-XXXXXX") || { echo "cli: failed (temp dir)"; return 1; }
        if timeout -k 10 "$t" git clone --quiet "$KG_REPO" "$stage/src" 2>/dev/null \
           && git -C "$stage/src" checkout --quiet "$KG_COMMIT" 2>/dev/null; then
            [[ -e "$dir" ]] && mv "$dir" "$stage/old"  # a folder without .git: set it aside, then removed with the stage
            mv "$stage/src" "$dir" || rc=1
        else
            rc=1
        fi
        rm -rf "$stage"
        [[ $rc -eq 0 ]] || { echo "cli: failed (clone)"; return 1; }
    fi
    head=$(git -C "$dir" rev-parse HEAD 2>/dev/null)
    [[ "$head" == "$KG_COMMIT" ]] || { echo "cli: failed (commit $head is not the pinned one)"; return 1; }
    rm -f "$dir/.maude-ok"
    # The project itself is not built (no hatch-vcs needed): the gateway is run as `python main.py` from this folder.
    (cd "$dir" && timeout -k 10 "$t" "$uv" sync --frozen --no-dev --no-install-project --python 3.14 </dev/null >/dev/null 2>&1) \
        || { echo "cli: failed (uv sync)"; return 1; }
    # main.py calls load_dotenv(), which walks up from this folder: an empty 0600 .env here stops it before ~/.local/share/maude/.env and ~/.env
    ( umask 077; : > "$dir/.env" ) && chmod 600 "$dir/.env" || { echo "cli: failed (.env)"; return 1; }
    # tiktoken's cache file name is the SHA-1 of the URL.
    name=$(printf '%s' "$KG_VOCAB_URL" | sha1sum | cut -d' ' -f1)
    mkdir -p "$dir/tiktoken-cache" || return 1
    if [[ "$(_kg_sha256 "$dir/tiktoken-cache/$name")" != "$KG_VOCAB_SHA256" ]]; then
        _kg_download "$KG_VOCAB_URL" "$dir/tiktoken-cache/$name" "$KG_VOCAB_SHA256" || { echo "cli: failed (vocabulary file)"; return 1; }
    fi
    : > "$dir/.maude-ok"
    echo "cli: installed"
}
