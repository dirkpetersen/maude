#!/usr/bin/env bash
# tests/test-provider-configs.sh - pure per-provider config builders for Codex, Grok, OpenCode and Crush
# (opencode_launch, crush_launch, codex_launch, grok_launch, provider_models) and the "providers" model lists.
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Provider config builders"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home"
py() { HOME="$d/home" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$1"; }

OAI="{'type': 'openai', 'url': 'https://gw.example.com/v1', 'model': 'm1'}"
ANT="{'type': 'anthropic', 'url': 'https://gw.example.com', 'model': ''}"

# ── OpenCode ──
for p in anthropic openai openrouter fireworks google xai; do
    assert_eq "opencode $p: only that provider enabled, key var left to the caller" "True" "$(py "
a, e = opencode_launch('$p', 'some-model', None, '/k')
c = json.loads(e['OPENCODE_CONFIG_CONTENT'])
pid = OC_PROVIDER_ID['$p']
a == ['--model', pid + '/some-model'] and c == {'enabled_providers': [pid], 'disabled_providers': []} and e[KEY_VAR['$p']] is None and len(e) == 2")"
done
assert_eq "opencode fireworks id is fireworks-ai" "['--model', 'fireworks-ai/accounts/fireworks/models/glm-5p3']" "$(py "opencode_launch('fireworks', 'accounts/fireworks/models/glm-5p3', None, '/k')[0]")"
assert_eq "opencode auto: no --model" "[]" "$(py "opencode_launch('xai', 'auto', None, '/k')[0]")"
assert_eq "opencode custom openai block" "True" "$(py "
a, e = opencode_launch('custom', 'auto', $OAI, '/home/u/.maude/opencode-key')
c = json.loads(e['OPENCODE_CONFIG_CONTENT']); b = c['provider']['maude-custom']
a == ['--model', 'maude-custom/m1'] and c['enabled_providers'] == ['maude-custom'] and c['disabled_providers'] == [] and b['npm'] == '@ai-sdk/openai-compatible' and b['options'] == {'baseURL': 'https://gw.example.com/v1', 'apiKey': '{file:/home/u/.maude/opencode-key}'} and 'm1' in b['models'] and list(e) == ['OPENCODE_CONFIG_CONTENT']")"
assert_eq "opencode custom anthropic block: /v1 appended" "True" "$(py "
a, e = opencode_launch('custom', 'claude-x', $ANT, '/k')
b = json.loads(e['OPENCODE_CONFIG_CONTENT'])['provider']['maude-custom']
a == ['--model', 'maude-custom/claude-x'] and b['npm'] == '@ai-sdk/anthropic' and b['options']['baseURL'] == 'https://gw.example.com/v1'")"
assert_eq "opencode custom without a model refused" "refused" "$(py "
try: opencode_launch('custom', 'auto', {'type': 'openai', 'url': 'https://h/v1', 'model': ''}, '/k')
except ValueError as e: r = 'refused' if 'needs a model' in str(e) else str(e)
r")"
assert_eq "opencode custom key_file None refused" "refused" "$(py "
try: opencode_launch('custom', 'm', $OAI, None)
except ValueError: r = 'refused'
r")"
assert_eq "url with query or fragment refused" "['x', 'x', '']" "$(py "
[('x' if opencode_url_error(u) else '') for u in ('https://h/v1?x=1', 'https://h/v1#f', 'https://h/v1')]")"
assert_eq "opencode hostile url refused" "refused" "$(py "
try: opencode_launch('custom', 'm', {'type': 'openai', 'url': 'https://h/v1\", \"x\": \"y', 'model': ''}, '/k')
except ValueError: r = 'refused'
r")"
assert_eq "opencode key path with } refused" "refused" "$(py "
try: opencode_launch('custom', 'm', $OAI, '/k}x')
except ValueError: r = 'refused'
r")"
assert_eq "opencode unknown provider refused" "refused" "$(py "
try: opencode_launch('login', 'm', None, '/k')
except ValueError: r = 'refused'
r")"

# ── Crush ──
for p in anthropic openai openrouter fireworks google xai; do
    assert_eq "crush $p: one provider, defaults off, \$VAR key, model in models.large" "True" "$(py "
a, e, f = crush_launch('$p', 'some-model', None, '/t/cr')
(path, text), = f.items()
c = json.loads(text); (pid, pb), = c['providers'].items()
a == [] and path == '/t/cr/crush.json' and pid == '$p' and c['options']['disable_default_providers'] is True and pb['api_key'] == '\$' + KEY_VAR['$p'] and pb['base_url'] == CRUSH_BASE_URL['$p'] and pb['models'][0]['id'] == 'some-model' and c['models']['large'] == {'provider': '$p', 'model': 'some-model'} and e['CRUSH_GLOBAL_CONFIG'] == '/t/cr' and e['CRUSH_GLOBAL_DATA'] == '/t/cr/data' and e[KEY_VAR['$p']] is None")"
done
assert_eq "crush custom openai: openai-compat + MAUDE_CUSTOM_KEY" "True" "$(py "
a, e, f = crush_launch('custom', 'auto', $OAI, '/t/cr')
pb = json.loads(list(f.values())[0])['providers']['maude-custom']
pb['type'] == 'openai-compat' and pb['base_url'] == 'https://gw.example.com/v1' and pb['api_key'] == '\$MAUDE_CUSTOM_KEY' and e['MAUDE_CUSTOM_KEY'] is None")"
assert_eq "crush custom anthropic: anthropic type, /v1" "True" "$(py "
a, e, f = crush_launch('custom', 'claude-x', $ANT, '/t/cr')
pb = json.loads(list(f.values())[0])['providers']['maude-custom']
pb['type'] == 'anthropic' and pb['base_url'] == 'https://gw.example.com/v1'")"
assert_eq "crush without model refused" "refused" "$(py "
try: crush_launch('xai', 'auto', None, '/t')
except ValueError: r = 'refused'
r")"
assert_eq "crush hostile model refused" "refused" "$(py "
try: crush_launch('xai', 'a\"b', None, '/t')
except ValueError: r = 'refused'
r")"

# ── Codex ──
assert_eq "codex login: nothing" "([], {})" "$(py "codex_launch('login', 'm', None)")"
assert_eq "codex openai" "(['-c', 'model_provider=\"maude-openai\"', '-c', 'model_providers.maude-openai.name=\"OpenAI\"', '-c', 'model_providers.maude-openai.base_url=\"https://api.openai.com/v1\"', '-c', 'model_providers.maude-openai.env_key=\"OPENAI_API_KEY\"', '-c', 'model_providers.maude-openai.wire_api=\"responses\"'], {'OPENAI_API_KEY': None})" "$(py "codex_launch('openai', 'm', None)")"
assert_eq "codex custom: url and MAUDE_CUSTOM_KEY" "True" "$(py "
a, e = codex_launch('custom', 'm', $OAI)
'model_providers.maude-custom.base_url=\"https://gw.example.com/v1\"' in a and 'model_providers.maude-custom.env_key=\"MAUDE_CUSTOM_KEY\"' in a and 'model_provider=\"maude-custom\"' in a and e == {'MAUDE_CUSTOM_KEY': None}")"
assert_eq "codex custom anthropic type refused" "refused" "$(py "
try: codex_launch('custom', 'm', $ANT)
except ValueError: r = 'refused'
r")"
assert_eq "codex hostile url refused" "refused" "$(py "
try: codex_launch('custom', 'm', {'type': 'openai', 'url': 'https://h/\" \nx=1', 'model': ''})
except ValueError: r = 'refused'
r")"
assert_eq "toml quoting escapes quote and backslash" '"a\"b\\c"' "$(py '_toml_str("a\"b\\c")')"
assert_eq "toml quoting refuses newline" "refused" "$(py '
try: _toml_str("a\nb")
except ValueError: r = "refused"
r')"

# ── Grok ──
assert_eq "grok login: nothing" "([], {})" "$(py "grok_launch('login', 'grok-4.7')")"
assert_eq "grok xai: key var" "([], {'XAI_API_KEY': None})" "$(py "grok_launch('xai', 'grok-4.7')")"
assert_eq "grok unknown provider refused" "refused" "$(py "
try: grok_launch('openai', 'm')
except ValueError: r = 'refused'
r")"

# ── per-provider model lists ──
assert_eq "every provider of OpenCode and Crush has models" "True" "$(py "
all(provider_models(a, p) for a in ('OpenCode', 'Crush') for p in ('anthropic', 'openai', 'openrouter', 'fireworks', 'google', 'xai'))")"
assert_eq "Codex openai and Grok xai have models, custom none" "True" "$(py "
provider_models('Codex', 'openai') and provider_models('Grok CLI', 'xai') and provider_models('Codex', 'custom') == []")"
assert_eq "labels short and clean, ids valid" "True" "$(py "
doc = json.loads(MODELS_FALLBACK_JSON)
all(l == _clean_label(l) and valid_model_id(i) for a, v in doc['agents'].items() for p in v.get('providers', {}) for l, i in provider_models(a, p))")"
assert_eq "provider_models: user file replaces the provider list" "[('x', 'gpt-x')]" "$(py "
provider_models('Codex', 'openai', {'agents': {'Codex': {'providers': {'openai': [{'label': 'x', 'id': 'gpt-x'}]}}}})")"
assert_eq "provider_models: unknown agent/provider is empty" "[]" "$(py "provider_models('Nope', 'x') + provider_models('Codex', 'zzz')")"
assert_eq "providers key does not break validation" "True" "$(py "validate_models_bytes(MODELS_FALLBACK_JSON.encode())")"
assert_eq "models lists unchanged by providers map" "['auto', 'grok-4.7', 'grok-4.6', 'grok-4.5']" "$(py '[i for _,i in agent_models("Grok CLI")]')"
assert_eq "every OpenCode provider-list id is valid and makes a --model argv" "True" "$(py "
all(valid_model_id(i) and opencode_launch(p, i, None, '/k')[0] == ['--model', OC_PROVIDER_ID[p] + '/' + i] for p in OC_PROVIDER_ID for _, i in provider_models('OpenCode', p))")"
assert_eq "provider_models skips a doc with a wrong version" "[]" "$(py "
provider_models('Codex', 'zzz', {'version': 2, 'agents': {'Codex': {'providers': {'zzz': [{'label': 'x', 'id': 'gpt-x'}]}}}})")"
assert_eq "provider_models accepts version 1" "[('x', 'gpt-x')]" "$(py "
provider_models('Codex', 'zzz', {'version': 1, 'agents': {'Codex': {'providers': {'zzz': [{'label': 'x', 'id': 'gpt-x'}]}}}})")"

suite_summary
