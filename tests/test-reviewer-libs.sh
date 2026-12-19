#!/usr/bin/env bash
# test-reviewer-libs.sh — reviewer-CLI libs (llm-mode, codex, opencode, grok)
set -u
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB_DIR="$REPO_ROOT/light/lib"

suite_header "Reviewer CLI libraries"

# Never reach the real installers (curl|sh, npm): config tests skip the CLI step; the npm cases below unset this and put fake curl/npm first on PATH.
export MAUDE_NO_CLI=1

# ── Syntax ────────────────────────────────────────────────────────────
for _lib in llm-mode.sh codex.sh opencode.sh grok.sh; do
    assert_exit_zero "bash -n $_lib" bash -n "$LIB_DIR/$_lib"
done

# ── Function presence after sourcing ──────────────────────────────────
# shellcheck source=/dev/null
source "$LIB_DIR/llm-mode.sh"
# shellcheck source=/dev/null
source "$LIB_DIR/codex.sh"
# shellcheck source=/dev/null
source "$LIB_DIR/opencode.sh"
# shellcheck source=/dev/null
source "$LIB_DIR/grok.sh"

for _fn in detect_llm_mode maude_fetch_skill foundry_openai_url update_codex update_opencode update_grok; do
    assert_exit_zero "function $_fn defined" declare -F "$_fn"
done

# ── detect_llm_mode: all three modes, against a scratch HOME ─────────
SCRATCH=$(mktemp -d)
trap 'rm -rf "$SCRATCH"' EXIT

# direct: no clauderc, no aws credentials
mode=$(HOME="$SCRATCH" detect_llm_mode)
assert_eq "detect_llm_mode: bare HOME → direct" "direct" "$mode"

# aws via ~/.aws/credentials
mkdir -p "$SCRATCH/.aws"
touch "$SCRATCH/.aws/credentials"
mode=$(HOME="$SCRATCH" detect_llm_mode)
assert_eq "detect_llm_mode: ~/.aws/credentials → aws" "aws" "$mode"

# azure wins over aws (Foundry beats Bedrock, mirroring the claude wrapper)
mkdir -p "$SCRATCH/.azure"
echo 'export CLAUDE_CODE_USE_FOUNDRY=1' > "$SCRATCH/.azure/clauderc"
mode=$(HOME="$SCRATCH" detect_llm_mode)
assert_eq "detect_llm_mode: CLAUDE_CODE_USE_FOUNDRY=1 → azure" "azure" "$mode"

# explicit bedrock flag without ~/.aws/credentials
rm -rf "$SCRATCH/.aws"
echo 'export CLAUDE_CODE_USE_BEDROCK=1' > "$SCRATCH/.azure/clauderc"
mode=$(HOME="$SCRATCH" detect_llm_mode)
assert_eq "detect_llm_mode: CLAUDE_CODE_USE_BEDROCK=1 → aws" "aws" "$mode"

# detection must not leak clauderc vars into the caller's environment
# (run in a clean subshell — the dev machine itself may export these flags)
echo 'export CLAUDE_CODE_USE_FOUNDRY=1' > "$SCRATCH/.azure/clauderc"
leak=$(unset CLAUDE_CODE_USE_FOUNDRY
       HOME="$SCRATCH" detect_llm_mode >/dev/null
       echo "${CLAUDE_CODE_USE_FOUNDRY:-}")
assert_eq "detect_llm_mode: no env leakage" "" "$leak"

# ── clauderc_env: env wins, clauderc fills the gap, no leakage ───────
echo 'export AZURE_OPENAI_RESOURCE=from-clauderc' > "$SCRATCH/.azure/clauderc"
val=$(HOME="$SCRATCH" clauderc_env AZURE_OPENAI_RESOURCE)
assert_eq "clauderc_env: reads from clauderc" "from-clauderc" "$val"
val=$(AZURE_OPENAI_RESOURCE=from-env HOME="$SCRATCH" clauderc_env AZURE_OPENAI_RESOURCE)
assert_eq "clauderc_env: ambient env wins over clauderc" "from-env" "$val"
val=$(HOME="$SCRATCH" clauderc_env NO_SUCH_VAR_XYZ)
assert_eq "clauderc_env: undefined var → empty" "" "$val"

# ── foundry_openai_url: derive the OpenAI endpoint from an APIM gateway ──
val=$(ANTHROPIC_FOUNDRY_BASE_URL="https://gw.azure-api.net/anthropic" foundry_openai_url)
assert_eq "foundry_openai_url: /anthropic -> /openai" \
    "https://gw.azure-api.net/openai" "$val"
val=$(ANTHROPIC_FOUNDRY_BASE_URL="https://gw.azure-api.net/anthropic/" foundry_openai_url)
assert_eq "foundry_openai_url: trailing slash tolerated" \
    "https://gw.azure-api.net/openai" "$val"
val=$(ANTHROPIC_FOUNDRY_BASE_URL="https://x.openai.azure.com/openai/v1" foundry_openai_url)
assert_eq "foundry_openai_url: non-/anthropic URL -> empty" "" "$val"
NOCFG_HOME=$(mktemp -d)
val=$(unset ANTHROPIC_FOUNDRY_BASE_URL; HOME="$NOCFG_HOME" foundry_openai_url)
assert_eq "foundry_openai_url: unset + no clauderc -> empty" "" "$val"
rm -rf "$NOCFG_HOME"

# generators pick the resource name up from clauderc
CFG_HOME=$(mktemp -d)
mkdir -p "$CFG_HOME/.azure"
echo 'export AZURE_OPENAI_RESOURCE=osu-openai-prod' > "$CFG_HOME/.azure/clauderc"
# Explicitly unset ANTHROPIC_FOUNDRY_BASE_URL: this test exercises the
# resource-URL fallback path specifically, which only applies when no Foundry
# /anthropic endpoint is configured. Dev machines commonly have this exported
# ambiently (it's how Claude itself is configured in Foundry mode), which
# would otherwise make foundry_openai_url() win and silently break this test.
( unset ANTHROPIC_FOUNDRY_BASE_URL
  HOME="$CFG_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="/usr/bin:/bin" update_codex >/dev/null 2>&1 ) || true
assert_exit_zero "codex config uses clauderc resource name" \
    grep -q 'osu-openai-prod.openai.azure.com' "$CFG_HOME/.codex/config.toml"
rm -rf "$CFG_HOME"
CFG_HOME=$(mktemp -d)
( ANTHROPIC_FOUNDRY_BASE_URL="https://gw.azure-api.net/anthropic"
  HOME="$CFG_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="/usr/bin:/bin" update_codex >/dev/null 2>&1 ) || true
assert_exit_zero "codex config derives the Foundry base_url on the v1 route (no api-version needed)" \
    grep -q '^base_url = "https://gw.azure-api.net/openai/v1"$' "$CFG_HOME/.codex/config.toml"
rm -rf "$CFG_HOME"

# ── npm fallback re-links ~/.local/bin/<name> to the npm copy ────────
for _n in codex grok; do
  NPM_HOME=$(mktemp -d); mkdir -p "$NPM_HOME/fake" "$NPM_HOME/prefix/bin" "$NPM_HOME/.local/bin"
  printf '#!/bin/sh\necho exit 1\n' > "$NPM_HOME/fake/curl"
  printf '#!/bin/sh\n[ "$1" = prefix ] && echo "%s/prefix"\nexit 0\n' "$NPM_HOME" > "$NPM_HOME/fake/npm"
  printf '#!/bin/sh\necho 1.2.3\n' > "$NPM_HOME/prefix/bin/$_n"
  chmod +x "$NPM_HOME/fake/curl" "$NPM_HOME/fake/npm" "$NPM_HOME/prefix/bin/$_n"
  printf '#!/bin/sh\necho 0.0.1\n' > "$NPM_HOME/old"; chmod +x "$NPM_HOME/old"
  ln -s "$NPM_HOME/old" "$NPM_HOME/.local/bin/$_n"
  ( unset MAUDE_NO_CLI; HOME="$NPM_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="$NPM_HOME/fake:/usr/bin:/bin" update_$_n >/dev/null 2>&1 ) || true
  assert_eq "update_$_n: npm fallback re-links ~/.local/bin/$_n to the npm copy" "$NPM_HOME/prefix/bin/$_n" "$(readlink "$NPM_HOME/.local/bin/$_n")"
  rm -rf "$NPM_HOME"
done

# npm prefix = ~/.local (npm shape: bin/<name> is a link into lib/node_modules): the link must stay as it is
# npm bin missing or not executable: ~/.local/bin/<name> is left alone
for _n in codex grok; do
  case $_n in codex) _pkg=@openai/codex ;; grok) _pkg=@xai-official/grok ;; esac
  NPM_HOME=$(mktemp -d); mkdir -p "$NPM_HOME/fake" "$NPM_HOME/.local/bin" "$NPM_HOME/.local/lib/node_modules/$_pkg/bin"
  printf '#!/bin/sh\necho exit 1\n' > "$NPM_HOME/fake/curl"
  printf '#!/bin/sh\n[ "$1" = prefix ] && echo "%s/.local"\nexit 0\n' "$NPM_HOME" > "$NPM_HOME/fake/npm"
  printf '#!/bin/sh\necho 1.2.3\n' > "$NPM_HOME/.local/lib/node_modules/$_pkg/bin/$_n.js"
  chmod +x "$NPM_HOME/fake/curl" "$NPM_HOME/fake/npm" "$NPM_HOME/.local/lib/node_modules/$_pkg/bin/$_n.js"
  ln -s "../lib/node_modules/$_pkg/bin/$_n.js" "$NPM_HOME/.local/bin/$_n"
  ( unset MAUDE_NO_CLI; HOME="$NPM_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="$NPM_HOME/fake:/usr/bin:/bin" update_$_n >/dev/null 2>&1 ) || true
  assert_eq "update_$_n: npm prefix ~/.local keeps the npm link" "../lib/node_modules/$_pkg/bin/$_n.js" "$(readlink "$NPM_HOME/.local/bin/$_n")"
  assert_eq "update_$_n: npm prefix ~/.local, binary still runs" "1.2.3" "$("$NPM_HOME/.local/bin/$_n" 2>&1)"
  rm -rf "$NPM_HOME"
  NPM_HOME=$(mktemp -d); mkdir -p "$NPM_HOME/fake" "$NPM_HOME/prefix/bin" "$NPM_HOME/.local/bin"
  printf '#!/bin/sh\necho exit 1\n' > "$NPM_HOME/fake/curl"
  printf '#!/bin/sh\n[ "$1" = prefix ] && echo "%s/prefix"\nexit 0\n' "$NPM_HOME" > "$NPM_HOME/fake/npm"
  printf '#!/bin/sh\necho 0.0.1\n' > "$NPM_HOME/old"; chmod +x "$NPM_HOME/old"
  ln -s "$NPM_HOME/old" "$NPM_HOME/.local/bin/$_n"
  printf '#!/bin/sh\n' > "$NPM_HOME/prefix/bin/$_n"   # not executable
  chmod +x "$NPM_HOME/fake/curl" "$NPM_HOME/fake/npm"
  ( unset MAUDE_NO_CLI; HOME="$NPM_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="$NPM_HOME/fake:/usr/bin:/bin" update_$_n >/dev/null 2>&1 ) || true
  assert_eq "update_$_n: npm bin not executable -> ~/.local/bin/$_n left alone" "$NPM_HOME/old" "$(readlink "$NPM_HOME/.local/bin/$_n")"
  rm -rf "$NPM_HOME"
done

# update_crush: same npm shape, prefix ~/.local
source "$LIB_DIR/cli-tools.sh"
NPM_HOME=$(mktemp -d); mkdir -p "$NPM_HOME/fake" "$NPM_HOME/.local/bin" "$NPM_HOME/.local/lib/node_modules/@charmland/crush/bin"
printf '#!/bin/sh\n[ "$1" = prefix ] && echo "%s/.local"\nexit 0\n' "$NPM_HOME" > "$NPM_HOME/fake/npm"
printf '#!/bin/sh\necho 1.2.3\n' > "$NPM_HOME/.local/lib/node_modules/@charmland/crush/bin/crush.js"
chmod +x "$NPM_HOME/fake/npm" "$NPM_HOME/.local/lib/node_modules/@charmland/crush/bin/crush.js"
rm -f "$NPM_HOME/.local/bin/crush"
ln -s ../lib/node_modules/@charmland/crush/bin/crush.js "$NPM_HOME/.local/bin/crush"
( export MAUDE_AGENT_UPGRADE=1; HOME="$NPM_HOME" PATH="$NPM_HOME/fake:/usr/bin:/bin" update_crush >/dev/null 2>&1 ) || true
assert_eq "update_crush: npm prefix ~/.local keeps the npm link and it runs" "../lib/node_modules/@charmland/crush/bin/crush.js 1.2.3" "$(readlink "$NPM_HOME/.local/bin/crush") $("$NPM_HOME/.local/bin/crush" 2>&1)"
rm -rf "$NPM_HOME"

# ── maude_fetch_skill: fetch from the local repo via file:// ─────────
FETCH_HOME=$(mktemp -d)
for _skill in codex opencode grok; do
    out=$(HOME="$FETCH_HOME" MAUDE_RAW="file://$REPO_ROOT/light" maude_fetch_skill "$_skill")
    assert_eq "maude_fetch_skill $_skill: installs from repo" "installed (new)" "$out"
    assert_file_exists "maude_fetch_skill $_skill: SKILL.md present" \
        "$FETCH_HOME/.claude/skills/$_skill/SKILL.md"
done
# Second fetch is a no-op
out=$(HOME="$FETCH_HOME" MAUDE_RAW="file://$REPO_ROOT/light" maude_fetch_skill codex)
assert_eq "maude_fetch_skill: unchanged → up to date" "up to date" "$out"
# Missing skill fails loudly, non-zero
if out=$(HOME="$FETCH_HOME" MAUDE_RAW="file://$REPO_ROOT/light" maude_fetch_skill no-such-skill); then
    assert_eq "maude_fetch_skill: missing skill returns non-zero" "non-zero" "zero"
else
    assert_contains "maude_fetch_skill: missing skill reports failure" "failed" "$out"
fi
rm -rf "$FETCH_HOME"

# ── Config generators: marker-guard behaviour (no network needed) ────
# The generator halves of update_codex/update_grok run even when the CLI
# install fails, so we can exercise them offline in a scratch HOME.
GEN_HOME=$(mktemp -d)

# Fresh HOME → configs written with the maude marker
( HOME="$GEN_HOME" MAUDE_RAW="file://$REPO_ROOT/light" update_codex >/dev/null 2>&1 ) || true
( HOME="$GEN_HOME" MAUDE_RAW="file://$REPO_ROOT/light" update_grok  >/dev/null 2>&1 ) || true
( HOME="$GEN_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="/usr/bin:/bin" update_opencode >/dev/null 2>&1 ) || true

assert_file_exists "codex config generated"    "$GEN_HOME/.codex/config.toml"
assert_file_exists "grok config generated"     "$GEN_HOME/.grok/config.toml"
assert_file_exists "opencode config generated" "$GEN_HOME/.config/opencode/opencode.json"

assert_exit_zero "codex config carries maude marker" \
    grep -q '^# managed by maude' "$GEN_HOME/.codex/config.toml"
assert_exit_zero "grok config carries maude marker" \
    grep -q '^# managed by maude' "$GEN_HOME/.grok/config.toml"
assert_exit_zero "opencode config carries maude marker" \
    grep -q 'managed by maude' "$GEN_HOME/.config/opencode/opencode.json"

# Content sanity: all three modes pre-declared
assert_exit_zero "codex config declares azure profile" \
    grep -q 'profiles.maude-azure' "$GEN_HOME/.codex/config.toml"
assert_exit_zero "codex config declares aws profile" \
    grep -q 'profiles.maude-aws' "$GEN_HOME/.codex/config.toml"
assert_exit_zero "grok config declares all mode aliases" \
    grep -q 'model.grok-aws' "$GEN_HOME/.grok/config.toml"
assert_exit_zero "grok config disables self-update" \
    grep -q 'auto_update = false' "$GEN_HOME/.grok/config.toml"
assert_exit_zero "opencode config is valid JSON" \
    python3 -c "import json,sys;json.load(open('$GEN_HOME/.config/opencode/opencode.json'))"
assert_exit_zero "opencode config has no literal key material" \
    grep -q '{env:ZHIPU_API_KEY}' "$GEN_HOME/.config/opencode/opencode.json"

# Installer PATH blocks must be stripped from ~/.bashrc (they append AFTER
# maude-path.sh and would put their dirs ahead of ~/bin, bypassing the wrapper).
# Fake curl prints an installer that creates the binary and appends the block.
for _n in codex grok; do
  case $_n in codex) _m=Codex ;; grok) _m=grok ;; esac
  RC_HOME=$(mktemp -d); mkdir -p "$RC_HOME/fake"
  printf 'own line 1\nown line 2\n' > "$RC_HOME/.bashrc"
  printf '#!/bin/sh\ncat <<'"'"'EOS'"'"'\nmkdir -p "$HOME/.local/bin"\nprintf "#!/bin/sh\\necho 1.2.3\\n" > "$HOME/.local/bin/%s"\nchmod +x "$HOME/.local/bin/%s"\nprintf "# >>> %s installer >>>\\nexport PATH=/x:$PATH\\n# <<< %s installer <<<\\n" >> "$HOME/.bashrc"\nEOS\n' \
      "$_n" "$_n" "$_m" "$_m" > "$RC_HOME/fake/curl"
  chmod +x "$RC_HOME/fake/curl"
  ( unset MAUDE_NO_CLI; HOME="$RC_HOME" MAUDE_RAW="file://$REPO_ROOT/light" PATH="$RC_HOME/fake:/usr/bin:/bin" update_$_n >/dev/null 2>&1 ) || true
  assert_exit_zero "$_n installer ran (fake curl)" test -x "$RC_HOME/.local/bin/$_n"
  assert_exit_nonzero "$_n installer PATH block stripped from .bashrc" grep -q 'installer' "$RC_HOME/.bashrc"
  assert_eq "$_n: user's own .bashrc lines unchanged" "own line 1 own line 2" "$(tr '\n' ' ' < "$RC_HOME/.bashrc" | sed 's/ $//')"
  rm -rf "$RC_HOME"
done

# User-owned config (marker removed) must be preserved
sed -i 's/^# managed by maude$/# mine now/' "$GEN_HOME/.codex/config.toml"
echo '# user addition' >> "$GEN_HOME/.codex/config.toml"
( HOME="$GEN_HOME" MAUDE_RAW="file://$REPO_ROOT/light" update_codex >/dev/null 2>&1 ) || true
assert_exit_zero "codex config: user-owned file preserved" \
    grep -q '# user addition' "$GEN_HOME/.codex/config.toml"

rm -rf "$GEN_HOME"

# ── Pipeline wiring ───────────────────────────────────────────────────
assert_exit_zero "bootstrap lib loop includes reviewer libs" \
    grep -q 'update-skills.sh llm-mode.sh codex.sh opencode.sh grok.sh' "$REPO_ROOT/light/maude-bootstrap.sh"
assert_exit_zero "bootstrap installs reviewers" \
    grep -q 'for _tool in codex opencode grok' "$REPO_ROOT/light/maude-bootstrap.sh"
assert_exit_zero "update_all lib list includes reviewer libs" \
    grep -q 'update-skills.sh llm-mode.sh codex.sh opencode.sh grok.sh' "$REPO_ROOT/light/maude"
assert_exit_zero "update_all refreshes reviewer skill + config" \
    grep -q 'for _rtool in codex opencode grok' "$REPO_ROOT/light/maude"

# Repo-root skills committed for all three tools
for _skill in codex opencode grok; do
    assert_file_exists "repo skill $_skill/SKILL.md" "$REPO_ROOT/.claude/skills/$_skill/SKILL.md"
    assert_exit_zero "skill $_skill has frontmatter" \
        bash -c "head -n1 '$REPO_ROOT/.claude/skills/$_skill/SKILL.md' | grep -q '^---$'"
done

suite_summary
