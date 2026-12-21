#!/usr/bin/env bash
# tests/test-workhome.sh - the pure Work/Home helpers of light/maude.py: provider matrix and policy
# (provider_block, allowed_agents, allowed_providers, valid_choice), ~/.maude/project-tags.json, the key scrub
# (PLATFORM_ENV, scrub_env) and the tag migration (detect_claude_backend, migrate_tags).
# Uses a mktemp HOME only (never the real ~/.maude).
set -o errexit -o nounset -o pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/lib.sh"
suite_header "Work/Home helpers"

MAUDE_PY="${SCRIPT_DIR}/../light/maude.py"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
mkdir -p "$d/home" "$d/proj/a" "$d/proj/b"

py() { HOME="$d/home" python3 -I "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY" "$1"; }

# Shared set-up: default ticks, plus custom endpoint dicts of both types.
PRE='U = {**usage_defaults(), "split": True}; CA = {"type": "anthropic"}; CO = {"type": "openai"}
def prov(agent, tag, c=CA, u=None):
    return ",".join(allowed_providers(agent, tag, u or U, c))
'

# ── matrix: every agent, default ticks ──
for row in \
  "Claude Code|home|anthropic,custom" "Claude Code|work|bedrock,kiro,foundry" "Claude Code|None|anthropic,bedrock,kiro,foundry,custom" \
  "Codex|home|openai" "Antigravity|home|" "Kiro CLI|home|" "GitHub Copilot CLI|home|" \
  "Grok CLI|home|xai" "OpenCode|home|anthropic,fireworks,openai,openrouter,xai,custom" \
  "Crush|home|anthropic,fireworks,openai,openrouter,xai,custom" \
  "Kiro CLI|work|login" "GitHub Copilot CLI|work|login" "Kiro CLI|None|login" "Codex|work|bedrock,foundry" "Crush|work|" "Grok CLI|None|xai"; do
  IFS='|' read -r a t want <<< "$row"
  [[ $t == None ]] && tag=None || tag="'$t'"
  assert_eq "providers of $a ($t), Anthropic type Custom" "$want" "$(py "$PRE
prov('$a', $tag)")"
done

assert_eq "Codex in Work (agent ticked): Bedrock and Foundry, not OpenAI" "bedrock,foundry" "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['agents']['Codex']['work'] = True
prov('Codex', 'work', CA, U2)")"
assert_eq "Codex Bedrock/Foundry need their platform tick" "AWS Bedrock is not allowed for Home.|Azure Foundry is not allowed for Home." "$(py "$PRE
'|'.join(provider_block('Codex', p, 'home', U, CA).replace('bedrock', 'AWS Bedrock').replace('foundry', 'Azure Foundry') for p in ('bedrock', 'foundry'))")"
assert_eq "Codex Custom with OpenAI type (home)" "openai,custom" "$(py "$PRE
prov('Codex', 'home', CO)")"
assert_eq "Claude Code Custom with OpenAI type is blocked" "anthropic" "$(py "$PRE
prov('Claude Code', 'home', CO)")"
assert_contains "reason names the needed type (Claude Code)" "Anthropic type" "$(py "$PRE
provider_block('Claude Code', 'custom', 'home', U, CO)")"
assert_contains "reason names the needed type (Codex)" "OpenAI type" "$(py "$PRE
provider_block('Codex', 'custom', 'home', U, CA)")"
assert_eq "OpenCode Custom fits either type" "|" "$(py "$PRE
provider_block('OpenCode', 'custom', 'home', U, CA) + '|' + provider_block('OpenCode', 'custom', 'home', U, CO)")"
assert_eq "no custom dict: Custom blocked for Claude Code" "anthropic" "$(py "$PRE
prov('Claude Code', 'home', None)")"
assert_contains "perplexity is never a provider" "cannot use" "$(py "$PRE
provider_block('Claude Code', 'perplexity', 'home', U, CA)")"
assert_contains "unknown agent" "cannot use" "$(py "$PRE
provider_block('Nope', 'login', 'home', U, CA)")"
assert_eq "allowed provider gives an empty reason" "" "$(py "$PRE
provider_block('Claude Code', 'anthropic', 'home', U, CA)")"
assert_contains "agent not ticked: reason" "Crush is not allowed for Work" "$(py "$PRE
provider_block('Crush', 'xai', 'work', U, CA)")"
assert_contains "platform not ticked: reason" "bedrock is not allowed for Home" "$(py "$PRE
provider_block('Claude Code', 'bedrock', 'home', U, CA)")"
assert_contains "login needs the login platform tick" "xai is not allowed for Work" "$(py "$PRE
U['agents']['Grok CLI']['work'] = True
provider_block('Grok CLI', 'login', 'work', U, CA)")"

# ── ticks changed: Foundry only Work, Claude Code ticked for both ──
assert_eq "Claude Code in Work with Foundry+Bedrock ticked" "bedrock,kiro,foundry" "$(py "$PRE
U['agents']['Claude Code']['work'] = True
prov('Claude Code', 'work', CA, U)")"
assert_eq "untagged is the union of both modes" "anthropic,bedrock,kiro,foundry,custom" "$(py "$PRE
U['agents']['Claude Code']['work'] = True
prov('Claude Code', None, CA, U)")"
assert_eq "Foundry is Home-blocked by default" "foundry is not allowed for Home." "$(py "$PRE
provider_block('Claude Code', 'foundry', 'home', U, CA)")"
assert_eq "untagged: agent in one mode, platform in the other is blocked" "Claude Code is not allowed for Home." "$(py "$PRE
U['agents']['Claude Code'] = {'home': False, 'work': True}
provider_block('Claude Code', 'anthropic', None, U, CA)")"

# ── allowed_agents ──
assert_eq "allowed_agents home" "('Claude Code', 'Codex', 'Crush', 'Grok CLI', 'OpenCode')" "$(py "$PRE
allowed_agents('home', U, CA)")"
assert_eq "allowed_agents work" "('Claude Code', 'Codex', 'GitHub Copilot CLI', 'Kiro CLI', 'Perplexity CLI')" "$(py "$PRE
allowed_agents('work', U, CA)")"
assert_eq "allowed_agents untagged = all but Antigravity (off by default)" "8" "$(py "$PRE
len(allowed_agents(None, U, CA))")"
assert_eq "Claude Code with only Custom ticked needs the right type" "()" "$(py "$PRE
U['agents'] = {k: {'home': k == 'Claude Code', 'work': False} for k in U['agents']}
U['platforms'] = {k: {'home': k == 'custom', 'work': False} for k in U['platforms']}
allowed_agents('home', U, CO)")"

# ── valid_choice ──
assert_eq "a Work choice that is not allowed snaps to the first allowed provider (alphabetical)" "('Claude Code', 'bedrock')" "$(py "$PRE
valid_choice('work', 'Claude Code', 'anthropic', U, CA)")"
assert_eq "kiro: not allowed in Home by default" "kiro is not allowed for Home." "$(py "$PRE
provider_block('Claude Code', 'kiro', 'home', U, CA)")"
assert_eq "kiro: a Home choice of kiro snaps to Own login" "('Claude Code', 'anthropic')" "$(py "$PRE
valid_choice('home', 'Claude Code', 'kiro', U, CA)")"
assert_eq "kiro: only Claude Code can use it" "Kiro CLI cannot use kiro." "$(py "$PRE
provider_block('Kiro CLI', 'kiro', 'work', U, CA)")"
assert_eq "valid pair stays" "('Claude Code', 'anthropic')" "$(py "$PRE
valid_choice('home', 'Claude Code', 'anthropic', U, CA)")"
assert_eq "snaps to Own login when allowed" "('Claude Code', 'anthropic')" "$(py "$PRE
valid_choice('home', 'Claude Code', 'foundry', U, CA)")"
assert_eq "Codex in Home snaps to Own login" "('Codex', 'openai')" "$(py "$PRE
valid_choice('home', 'Codex', 'custom', U, CA)")"
assert_eq "snaps to the first allowed agent" "('Claude Code', 'bedrock')" "$(py "$PRE
valid_choice('work', 'Crush', 'login', U, CA)")"
assert_eq "Home from Kiro goes to Claude Code" "('Claude Code', 'anthropic')" "$(py "$PRE
valid_choice('home', 'Kiro CLI', 'login', U, CA)")"
assert_eq "nothing allowed: unchanged" "('Codex', 'openai')" "$(py "$PRE
U['agents'] = {k: {'home': False, 'work': False} for k in U['agents']}
valid_choice('home', 'Codex', 'login', U, CA)")"

# ── scrub_env ──
ENV='E = {"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "k", "ANTHROPIC_BASE_URL": "u", "ANTHROPIC_DEFAULT_OPUS_MODEL": "m",
     "CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": "p", "ANTHROPIC_FOUNDRY_API_KEY": "f", "AZURE_X": "z",
     "OPENAI_API_KEY": "o", "CODEX_API_KEY": "c", "XAI_API_KEY": "x", "PERPLEXITY_API_KEY": "p", "MAUDE_CUSTOM_KEY": "m"}
'
assert_eq "scrub keeps only the kept platform (anthropic)" "['ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_DEFAULT_OPUS_MODEL', 'AWS_CONFIG_FILE', 'AWS_SHARED_CREDENTIALS_FILE', 'HOME', 'PATH']" "$(py "$ENV
sorted(scrub_env(E, {'anthropic'}))")"
assert_eq "AWS files point at the null device without bedrock" "True" "$(py "$ENV
o = scrub_env(E, {'anthropic'}); o['AWS_CONFIG_FILE'] == os.devnull == o['AWS_SHARED_CREDENTIALS_FILE']")"
assert_eq "bedrock kept: AWS vars stay, files untouched" "('p', False)" "$(py "$ENV
E['AWS_CONFIG_FILE'] = '/real'; o = scrub_env(E, {'bedrock'}); (o['AWS_PROFILE'], o['AWS_CONFIG_FILE'] == os.devnull)")"
assert_eq "foundry, openai, xai, perplexity, custom variables go when not kept (model ids stay)" "['ANTHROPIC_DEFAULT_OPUS_MODEL', 'CLAUDE_CODE_USE_BEDROCK']" "$(py "$ENV
o = scrub_env(E, {'bedrock'}); sorted(k for k in o if k.startswith('CLAUDE') or k.startswith('ANTHROPIC') or k.startswith('AZURE') or k.startswith('OPENAI') or k.endswith('_KEY'))")"
assert_eq "kept platforms keep their variables" "['CODEX_API_KEY', 'OPENAI_API_KEY', 'PERPLEXITY_API_KEY']" "$(py "$ENV
o = scrub_env(E, {'openai', 'perplexity', 'bedrock'}); sorted(k for k in o if k.endswith('_KEY') and k != 'AWS_X')")"
assert_eq "google: GEMINI/GOOGLE variables go unless google is kept; Vertex always" "(['PATH'], ['GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_GENERATIVE_AI_API_KEY', 'PATH'])" "$(py "
E = {'PATH': '/b', 'GEMINI_API_KEY': 'g', 'GOOGLE_API_KEY': 'g', 'GOOGLE_GENERATIVE_AI_API_KEY': 'g', 'GOOGLE_APPLICATION_CREDENTIALS': '/c', 'CLAUDE_CODE_USE_VERTEX': '1'}
(sorted(scrub_env(E, {'anthropic'}, False)), sorted(scrub_env(E, {'google'}, False)))")"
assert_eq "google platform: label, off by default, key file, Antigravity login follows it" "('Google', False, False, True, 'google')" "$(py "$PRE
u = usage_defaults()['platforms']['google']
(dict(USAGE_PLATFORMS)['google'], u['home'], u['work'], 'google' in KEY_ONLY_PLATFORMS, LOGIN_PLATFORM['Antigravity'])")"
assert_eq "platform order stays alphabetical by label (Custom last)" "True" "$(py "$PRE
l = [x for _, x in USAGE_PLATFORMS]; l[:-1] == sorted(l[:-1], key=str.lower) and l[-1] == 'Custom'")"
assert_contains "Antigravity in Work needs the google tick" "Antigravity is not allowed for Work" "$(py "$PRE
provider_block('Antigravity', 'login', 'work', U, CA)")"
assert_eq "OpenCode and Crush can use google, Codex cannot" "(True, True, False)" "$(py "$PRE
tuple('google' in AGENT_PROVIDERS[a] for a in ('OpenCode', 'Crush', 'Codex'))")"
assert_eq "the input env is not changed" "True" "$(py "$ENV
c = dict(E); scrub_env(E, set()); c == E")"
assert_eq "Linux: names are case-sensitive" "['anthropic_api_key']" "$(py "
o = scrub_env({'anthropic_api_key': 'k', 'ANTHROPIC_API_KEY': 'k2'}, set()); sorted(k for k in o if k.lower().startswith('anthropic'))")"
assert_eq "Windows: names are case-insensitive" "['Path']" "$(py "
IS_WIN = True
o = scrub_env({'Path': 'p', 'Anthropic_Api_Key': 'k', 'aws_profile': 'x', 'Azure_Foo': 'z', 'openai_api_key': 'o'}, set())
sorted(k for k in o if not k.startswith('AWS_'))")"

assert_eq "always-scrubbed secrets go even when every platform is kept" "['ANTHROPIC_CUSTOM_HEADERS', 'HOME', 'ZHIPU_API_KEY']" "$(py "
E = {'HOME': 'h', 'ZHIPU_API_KEY': 'z', 'ANTHROPIC_CUSTOM_HEADERS': 'x', 'CLAUDE_CODE_USE_VERTEX': '1', 'ANTHROPIC_VERTEX_PROJECT_ID': 'p',
     'CLOUD_ML_REGION': 'r', 'GOOGLE_APPLICATION_CREDENTIALS': '/f'}
sorted(scrub_env(E, set(PLATFORM_ENV)))")"
assert_eq "custom headers belong to the anthropic platform: dropped without it" "['HOME', 'ZHIPU_API_KEY']" "$(py "
E = {'HOME': 'h', 'ZHIPU_API_KEY': 'z', 'ANTHROPIC_CUSTOM_HEADERS': 'x'}
sorted(k for k in scrub_env(E, {'openai'}) if not k.startswith('AWS_'))")"
assert_eq "custom headers are kept with the anthropic platform" "['ANTHROPIC_CUSTOM_HEADERS', 'HOME']" "$(py "
sorted(k for k in scrub_env({'HOME': 'h', 'ANTHROPIC_CUSTOM_HEADERS': 'x'}, {'anthropic'}) if not k.startswith('AWS_'))")"

# ── project-tags.json ──
assert_eq "no file: empty" "{}" "$(py 'load_projects()')"
assert_eq "no tag yet" "None" "$(py "project_tag('$d/proj/a')")"
assert_eq "save + read tag" "work" "$(py "save_project('$d/proj/a', tag='work'); project_tag('$d/proj/a')")"
assert_eq "second save merges fields" "{'tag': 'work', 'agent': 'Kiro CLI', 'provider': 'login', 'model': 'auto'}" "$(py "save_project('$d/proj/a', agent='Kiro CLI', provider='login', model='auto'); list(load_projects().values())[0]")"
assert_eq "the key is the realpath" "1" "$(ln -s "$d/proj/a" "$d/link"; py "save_project('$d/link', model='x'); len(load_projects())")"
assert_eq "invalid tag and unknown field are ignored" "{'tag': 'work', 'agent': 'Kiro CLI', 'provider': 'login', 'model': 'x'}" "$(py "save_project('$d/proj/a', tag='both', color='red'); list(load_projects().values())[0]")"
assert_eq "second project is separate" "2" "$(py "save_project('$d/proj/b', tag='home'); len(load_projects())")"
assert_eq "project-tags.json mode is 0600" "600" "$(stat -c %a "$d/home/.maude/project-tags.json")"
assert_eq "file format has version 1" "1" "$(py "json.loads(PROJECTS_FILE.read_text())['version']")"
assert_eq "forget removes one record" "(1, 'home')" "$(py "forget_project('$d/proj/a'); (len(load_projects()), project_tag('$d/proj/b'))")"
assert_eq "forget of an unknown folder is fine" "True" "$(py "forget_project('$d/proj/none')")"
printf 'not json{' > "$d/home/.maude/project-tags.json"
assert_eq "corrupt file: empty, no exception" "{}" "$(py 'load_projects()')"
assert_eq "save after a corrupt file works" "home" "$(py "save_project('$d/proj/a', tag='home'); project_tag('$d/proj/a')")"
assert_eq "corrupt file kept as .bak" "not json{" "$(cat "$d/home/.maude/project-tags.json.bak")"
printf '{"version": 1, "projects": {"k": {"tag": "evil", "agent": 5, "model": "m"}, "j": 3}}' > "$d/home/.maude/project-tags.json"
assert_eq "bad records are cleaned" "{'k': {'model': 'm'}, 'j': {}}" "$(py 'load_projects()')"
printf '[1]' > "$d/home/.maude/project-tags.json"
assert_eq "wrong top-level type: empty" "{}" "$(py 'load_projects()')"

# ── backend detection and tag migration ──
for row in \
  "{'CLAUDE_CODE_USE_FOUNDRY':'1','ANTHROPIC_FOUNDRY_BASE_URL':'u','ANTHROPIC_FOUNDRY_API_KEY':'k'}, False|foundry" \
  "{'CLAUDE_CODE_USE_BEDROCK':'1'}, False|bedrock" \
  "{}, True|login" \
  "{'ANTHROPIC_API_KEY':'sk-ant-x'}, False|anthropic" \
  "{'ANTHROPIC_BASE_URL':'u'}, False|anthropic" \
  "{'CLAUDE_CODE_USE_FOUNDRY':'1'}, False|None" \
  "{}, False|None"; do
  IFS='|' read -r args want <<< "$row"
  assert_eq "detect_claude_backend($args)" "$want" "$(py "detect_claude_backend($args)")"
done
assert_eq "a saved Bedrock flag in clauderc counts as bedrock" "bedrock" "$(py "detect_claude_backend({'CLAUDE_CODE_USE_BEDROCK': '1'}, False)")"
assert_eq "a saved Anthropic key counts" "anthropic" "$(py "detect_claude_backend({}, False, anthropic_key=True)")"
assert_eq "the environment counts too" "anthropic" "$(py "detect_claude_backend({}, False, {'ANTHROPIC_API_KEY': 'k'})")"
assert_eq "sandbox: a bedrock profile in ~/.aws/config alone means bedrock" "bedrock" "$(py "detect_claude_backend({}, False, aws_config='[profile bedrock]\\n')")"
assert_eq "sandbox: [bedrock] section too" "bedrock" "$(py "detect_claude_backend({}, False, aws_config='[bedrock]\\nx=1\\n')")"
assert_eq "native: the aws config alone selects nothing" "None" "$(py "NATIVE = True; detect_claude_backend({}, False, aws_config='[profile bedrock]\\n')")"
assert_eq "an active Anthropic key wins over Foundry" "anthropic" "$(py "detect_claude_backend({'CLAUDE_CODE_USE_FOUNDRY':'1','ANTHROPIC_FOUNDRY_BASE_URL':'u'}, True, anthropic_key=True)")"
assert_eq "a login wins over a Foundry clauderc, like the wrapper" "login" "$(py "detect_claude_backend({'CLAUDE_CODE_USE_FOUNDRY':'1','ANTHROPIC_FOUNDRY_BASE_URL':'u'}, True)")"

P="{'a': {}, 'b': {'tag': 'home', 'agent': 'Codex'}, 'c': {'model': 'm'}}"
assert_eq "migrate: foundry -> work, tagged stays" "{'a': {'tag': 'work'}, 'b': {'tag': 'home', 'agent': 'Codex'}, 'c': {'model': 'm', 'tag': 'work'}}" "$(py "migrate_tags($P, 'foundry')")"
assert_eq "migrate: bedrock -> work" "work" "$(py "migrate_tags($P, 'bedrock')['a']['tag']")"
assert_eq "migrate: login -> home" "home" "$(py "migrate_tags($P, 'login')['c']['tag']")"
assert_eq "migrate: anthropic -> home" "home" "$(py "migrate_tags($P, 'anthropic')['a']['tag']")"
assert_eq "migrate: unknown backend leaves projects untagged" "{'a': {}, 'b': {'tag': 'home', 'agent': 'Codex'}, 'c': {'model': 'm'}}" "$(py "migrate_tags($P, None)")"
assert_eq "migrate returns a new dict" "{}" "$(py "p = {'a': {}}; migrate_tags(p, 'foundry'); p['a']")"

# ── Perplexity CLI: only the perplexity platform, Work only by default ──
assert_eq "Perplexity CLI: default ticks Work only" "(False, True)" "$(py "U = {**usage_defaults(), 'split': True}; (U['agents']['Perplexity CLI']['home'], U['agents']['Perplexity CLI']['work'])")"
assert_eq "Perplexity CLI: provider list is perplexity only" "('perplexity',)" "$(py "AGENT_PROVIDERS['Perplexity CLI']")"
assert_eq "Perplexity CLI: default ticks allow it in Work only (agent and platform are Work only)" "perplexity|" "$(py "$PRE
prov('Perplexity CLI', 'work') + '|' + prov('Perplexity CLI', 'home')")"
assert_eq "Perplexity CLI: Work is refused when the platform is unticked for Work" "" "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['platforms']['perplexity']['work'] = False
prov('Perplexity CLI', 'work', CA, U2)")"
assert_eq "Perplexity CLI: Home needs both ticks" "perplexity" "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['platforms']['perplexity']['home'] = True; U2['agents']['Perplexity CLI']['home'] = True
prov('Perplexity CLI', 'home', CA, U2)")"
assert_eq "Perplexity CLI: block reason names the platform" "perplexity is not allowed for Work." "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['platforms']['perplexity']['work'] = False
provider_block('Perplexity CLI', 'perplexity', 'work', U2, CA)")"

# ── tick warnings (Settings Save, agent tooltip) ──
assert_eq "default ticks give no tick warning" "0" "$(py "$PRE
len(tick_warnings(U, CA)) + len(tick_warnings(U, CO)) + len(tick_warnings(U, None))")"
assert_eq "Codex Work on, OpenAI Work off: one warning" "Codex is ticked for Work, but none of its platforms are: tick AWS Bedrock, Azure Foundry, OpenAI or Custom for Work." "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['agents']['Codex']['work'] = True; U2['platforms']['bedrock']['work'] = U2['platforms']['foundry']['work'] = False
'|'.join(tick_warnings(U2, CO))")"
assert_eq "Codex warning leaves out Custom of the wrong type" "Codex is ticked for Work, but none of its platforms are: tick AWS Bedrock, Azure Foundry or OpenAI for Work." "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['agents']['Codex']['work'] = True; U2['platforms']['bedrock']['work'] = U2['platforms']['foundry']['work'] = False
'|'.join(tick_warnings(U2, CA))")"
assert_eq "OpenAI Work on: no warning" "0" "$(py "$PRE
U2 = {**usage_defaults(), 'split': True}; U2['agents']['Codex']['work'] = True; U2['platforms']['openai']['work'] = True
len(tick_warnings(U2, CA))")"

# ── shared Work/Home ticks: <share>/.maude/usage.json (fake HOME, fake ~/Maude, never a key) ──
SH="$d/home/Maude/.maude/usage.json"
mkdir -p "$d/home/.maude"
echo '{"usage": {"agents": {"Codex": {"home": true, "work": false}}}}' > "$d/home/.maude/settings.json"
assert_eq "no share folder: no file path, write is a no-op" "None|True" "$(py "seed_usage_share(load_settings()); str(usage_share_file()) + '|' + str(write_usage_share(usage_defaults()))")"
assert_eq "no share folder: nothing created" "no" "$([[ -e $d/home/Maude ]] && echo yes || echo no)"
assert_eq "no share folder: settings.json usage is used" "True" "$(py "load_usage()['agents']['Codex']['home']")"
mkdir -p "$d/home/Maude"
assert_eq "reading creates no .maude folder" "no" "$([[ -e $d/home/Maude/.maude ]] && echo yes || echo no)"
py "seed_usage_share(load_settings())" > /dev/null
assert_file_exists "seed copies settings.json usage to the share (creates .maude)" "$SH"
assert_eq "seeded file holds exactly the usage dict" "['agents']" "$(py "str(list(json.load(open('$SH')).keys()))")"
echo '{"agents": {"Codex": {"home": false, "work": true}}}' > "$SH"
py "seed_usage_share(load_settings())" > /dev/null
assert_eq "seed never overwrites" "False" "$(py "json.load(open('$SH'))['agents']['Codex']['home']")"
assert_eq "shared file wins over settings.json" "False,True" "$(py "u = load_usage()['agents']['Codex']; str(u['home']) + ',' + str(u['work'])")"
echo '{"agents": {"Codex": {"home": "yes", "work": 1}}, "x": 1}' > "$SH"
assert_eq "shared file: non-bool values give the defaults" "True" "$(py "load_usage()['agents']['Codex'] == usage_defaults()['agents']['Codex']")"
echo 'not json {' > "$SH"
assert_eq "corrupt shared file falls back to settings.json" "True" "$(py "load_usage()['agents']['Codex']['home']")"
echo '[1]' > "$SH"
assert_eq "shared file that is not an object falls back" "True" "$(py "load_usage()['agents']['Codex']['home']")"
rm -f "$SH"; ln -s /dev/zero "$SH"
assert_eq "shared file that is a link (e.g. to /dev/zero) is ignored" "True" "$(timeout 10 bash -c 'HOME="$1" python3 -I "$2" "$3" "load_usage()[\"agents\"][\"Codex\"][\"home\"]"' _ "$d/home" "${SCRIPT_DIR}/maude-extract.py" "$MAUDE_PY")"
rm -f "$SH"; head -c 70000 /dev/zero | tr '\0' ' ' > "$SH"
assert_eq "shared file over 64 KiB is ignored" "True" "$(py "load_usage()['agents']['Codex']['home']")"
echo '[1]' > "$SH"
assert_eq "shared file that is not an object falls back" "True" "$(py "load_usage()['agents']['Codex']['home']")"
assert_eq "write_usage_share writes and is read back" "False" "$(py "u = usage_defaults(); u['agents']['Codex']['home'] = False; write_usage_share(u); load_usage()['agents']['Codex']['home']")"
assert_eq "no temp file is left in the share" "1" "$(ls -A "$d/home/Maude/.maude" | wc -l)"

# ── move from the old names (<share>/.maude-usage.json, .maude-tags.json) into <share>/.maude/ ──
M="$d/home/Maude"
rm -rf "$M/.maude"; rm -f "$M"/.maude-*
echo '{"agents": {"Codex": {"home": false, "work": true}}}' > "$M/.maude-usage.json"
assert_eq "old file only: read through load_usage" "False,True" "$(py "u = load_usage()['agents']['Codex']; str(u['home']) + ',' + str(u['work'])")"
assert_eq "old file only: moved, content same, old gone" "no|yes" "$([[ -e $M/.maude-usage.json ]] && echo yes || echo no)|$(grep -q '"work": true' "$M/.maude/usage.json" && echo yes || echo no)"
echo '{"p9": "work"}' > "$M/.maude-tags.json"
assert_eq "old tags file is read and moved" "{'p9': 'work'}|no" "$(py "str(_share_tags())")|$([[ -e $M/.maude-tags.json ]] && echo yes || echo no)"
echo '{"agents": {"Codex": {"home": true, "work": true}}}' > "$M/.maude-usage.json"
assert_eq "both exist: the new file wins, the old one is untouched" "False|yes" "$(py "str(load_usage()['agents']['Codex']['home'])")|$([[ -e $M/.maude-usage.json ]] && echo yes || echo no)"
# move fails (.maude is a regular file): the old path is used for read and write
rm -rf "$M/.maude"; : > "$M/.maude"
assert_eq "move fails: old path returned" ".maude-usage.json" "$(py "usage_share_file().name")"
assert_eq "move fails: old file still read" "True,True" "$(py "u = load_usage()['agents']['Codex']; str(u['home']) + ',' + str(u['work'])")"
assert_eq "move fails: write goes to the old file" "True|False|yes" "$(py "u = usage_defaults(); u['agents']['Codex']['home'] = False; str(write_usage_share(u)) + '|' + str(load_usage()['agents']['Codex']['home'])")|$(grep -q '"home": false' "$M/.maude-usage.json" && echo yes || echo no)"
rm -f "$M/.maude" "$M"/.maude-*
# no file at all: reading creates nothing
py "load_usage(); _share_tags(); seed_usage_share({})" > /dev/null
assert_eq "no file: reading creates no .maude folder" "no" "$([[ -e $M/.maude ]] && echo yes || echo no)"
# .maude is a link: never followed
mkdir -p "$d/elsewhere"; echo '{"agents": {"Codex": {"home": false, "work": false}}}' > "$d/elsewhere/usage.json"
ln -s "$d/elsewhere" "$M/.maude"
assert_eq ".maude link: not read" "True" "$(py "load_usage()['agents']['Codex']['home']")"
assert_eq ".maude link: write refused, target untouched" "False|1" "$(py "str(write_usage_share(usage_defaults()))")|$(ls -A "$d/elsewhere" | wc -l)"
echo '{"agents": {}}' > "$M/.maude-usage.json"
py "usage_share_file()" > /dev/null
assert_eq ".maude link: old file not moved through it" "yes" "$([[ -e $M/.maude-usage.json ]] && echo yes || echo no)"
rm -f "$M/.maude" "$M"/.maude-*
assert_eq "write creates the .maude folder" "True|yes" "$(py "str(write_usage_share(usage_defaults()))")|$([[ -d $M/.maude ]] && echo yes || echo no)"
rm -rf "$M/.maude"

# ── Windows without a sandbox: seed_share makes the share, later saves land in <share>/.maude ──
d0="$d"; d="$d0/win"; S="$d0/winshare"; SPJ="import types; mx = types.SimpleNamespace(project_key=lambda f: os.path.normpath(f).casefold()); IS_WIN = True; PROJECTS_DIR = Path('$S/Projects'); "
mkdir -p "$d/home/.maude"; rm -f "$d/home/.maude/project-tags.json"
echo '{"usage": {"agents": {"Codex": {"home": false, "work": true}}}}' > "$d/home/.maude/settings.json"
py "$SPJ seed_share(load_settings())" > /dev/null
assert_eq "IS_WIN, no share: seed_share makes the share and Projects" "yes" "$([[ -d $S/Projects ]] && echo yes || echo no)"
assert_eq "the local usage is seeded into <share>/.maude/usage.json" "False" "$(py "str(json.load(open('$S/.maude/usage.json'))['agents']['Codex']['home'])")"
mkdir -p "$S/Projects/pa"
py "$SPJ save_project('$S/Projects/pa', tag='home')" > /dev/null
assert_eq "a saved tag lands in <share>/.maude/tags.json" '{"pa": "home"}' "$(py "json.dumps(json.load(open('$S/.maude/tags.json')))")"
assert_eq "no old-style files in the share" "0" "$(ls -A "$S" | grep -c '^\.maude-')"
# a sandbox set up later: fresh HOME, same share, nothing local
d="$d0/fresh"; mkdir -p "$d/home"
SJ="PROJECTS_DIR = Path('$S/Projects'); "
before="$(cat "$S/.maude/usage.json" "$S/.maude/tags.json")"
assert_eq "fresh sandbox reads the shared ticks" "False,True" "$(py "$SJ u = load_usage()['agents']['Codex']; str(u['home']) + ',' + str(u['work'])")"
assert_eq "fresh sandbox reads the shared tag" "home" "$(py "$SJ project_tag('$S/Projects/pa')")"
py "$SJ seed_share(load_settings())" > /dev/null
assert_eq "seeds leave the shared files unchanged" "$before" "$(cat "$S/.maude/usage.json" "$S/.maude/tags.json")"
d="$d0"

# ── shared project tags: <share>/.maude/tags.json (keyed by folder name, share projects only) ──
TG="$d/home/Maude/.maude/tags.json"
rm -f "$SH" "$TG"; mkdir -p "$d/home/Maude/Projects/p1" "$d/home/Maude/Projects/p2" "$d/home/Maude/Projects/p3" "$d/out"
P="$d/home/Maude/Projects"
printf '{"version": 1, "projects": {"%s": {"tag": "work", "agent": "Codex"}, "%s": {"tag": "home"}, "%s": {"tag": "work"}}}\n' "$P/p1" "$P/p2" "$d/out" > "$d/home/.maude/project-tags.json"
py "seed_tags_share()" > /dev/null
assert_eq "seed copies the share tags once, outside folders never" '{"p1": "work", "p2": "home"}' "$(py "json.dumps(json.load(open('$TG')), sort_keys=True)")"
echo '{"p1": "home"}' > "$TG"
py "seed_tags_share()" > /dev/null
assert_eq "second start does nothing (marker), never overwrites" '{"p1": "home"}' "$(py "json.dumps(json.load(open('$TG')))")"
assert_eq "the shared tag wins over the local one" "home" "$(py "project_tag('$P/p1')")"
assert_eq "no entry in a valid file = untagged, even with a local tag" "None" "$(py "project_tag('$P/p2')")"
assert_eq "agent stays from the local record" "Codex" "$(py "load_projects()[_project_key('$P/p1')]['agent']")"
assert_eq "an outside folder keeps its local tag" "work" "$(py "project_tag('$d/out')")"
py "save_project('$P/p3', tag='work')" > /dev/null
py "save_project('$d/out', tag='home')" > /dev/null
assert_eq "set writes the file, an outside folder never" '{"p1": "home", "p3": "work"}' "$(py "json.dumps(json.load(open('$TG')), sort_keys=True)")"
py "clear_project_tag('$P/p3')" > /dev/null
assert_eq "clear removes the entry" '{"p1": "home"}' "$(py "json.dumps(json.load(open('$TG')))")"
py "move_project_record(_project_key('$P/p1'), _project_key('$P/p2'))" > /dev/null
assert_eq "rename moves the entry" '{"p2": "home"}' "$(py "json.dumps(json.load(open('$TG')))")"
py "forget_project('$P/p2')" > /dev/null
assert_eq "delete removes the entry" '{}' "$(py "json.dumps(json.load(open('$TG')))")"
echo 'not json {' > "$TG"
assert_eq "an invalid file falls back to the local record" "home" "$(py "project_tag('$d/out')")"
py "save_project('$P/p1', tag='work')" > /dev/null
assert_eq "a write replaces an invalid file" '{"p1": "work"}' "$(py "json.dumps(json.load(open('$TG')))")"
rm -f "$TG"
assert_eq "a missing file falls back to the local record" "work" "$(py "project_tag('$P/p1')")"

# ── merge once per machine (marker tags_seeded in the local settings.json) ──
unseed() { py "st = load_settings(); st.pop('tags_seeded', None); save_settings(st)" > /dev/null; }
tagsrc() { py "json.dumps(json.load(open('$TG')), sort_keys=True)"; }
rm -f "$TG"; unseed
echo '{"version": 1, "projects": {}}' > "$d/home/.maude/project-tags.json"
py "seed_tags_share()" > /dev/null
assert_eq "nothing to add and no file: no file is created" "no" "$([[ -e $TG ]] && echo yes || echo no)"
assert_eq "the marker is set anyway" "1" "$(py "load_settings().get('tags_seeded')")"
echo '{"p1": "work"}' > "$TG"
printf '{"version": 1, "projects": {"%s": {"tag": "home"}, "%s": {"tag": "home"}}}\n' "$P/p1" "$P/p2" > "$d/home/.maude/project-tags.json"
py "seed_tags_share()" > /dev/null
assert_eq "marker set: a later start adds nothing" '{"p1": "work"}' "$(tagsrc)"
unseed; py "seed_tags_share()" > /dev/null
assert_eq "union of both sides, an existing key is never overwritten" '{"p1": "work", "p2": "home"}' "$(tagsrc)"
py "clear_project_tag('$P/p2')" > /dev/null
py "seed_tags_share()" > /dev/null
assert_eq "a tag cleared after the seed stays cleared" '{"p1": "work"}' "$(tagsrc)"
rm -f "$TG"; unseed
printf '{"version": 1, "projects": {"%s": {"tag": "home"}}}\n' "$P/p3" > "$d/home/.maude/project-tags.json"
py "seed_tags_share()" > /dev/null
assert_eq "file missing, local tags: the file is created" '{"p3": "home"}' "$(tagsrc)"

# ── split off (the default): Home and Work are not separate ──
OFF='UO = usage_defaults(); UO["split"] = False; UO["agents"]["Codex"]["work"] = True; UO["platforms"]["perplexity"]["home"] = False;'
assert_eq "split is off by default" "False" "$(py "usage_defaults()['split']")"
assert_eq "no usage file: split off" "False" "$(py "load_usage()['split']")"
assert_eq "old usage file without split: off" "False" "$(py "write_usage_share({'agents': {'Codex': {'home': True, 'work': True}}}); load_usage()['split']")"
assert_eq "split saved in usage.json is read back" "True" "$(py "u = usage_defaults(); u['split'] = True; write_usage_share(u); load_usage()['split']")"
assert_eq "split is saved with the ticks" "True" "$(py "json.load(open(usage_share_file()))['split']")"
assert_eq "a non-bool split is off" "False" "$(py "write_usage_share({'split': 'yes'}); load_usage()['split']")"
assert_eq "eff_tag: off ignores the tag, on keeps it" "None|work|None" "$(py "$PRE
str(eff_tag('work', {'split': False})) + '|' + str(eff_tag('work', U)) + '|' + str(eff_tag(None, U))")"
assert_eq "off: Home tag allows what Work allows too (the union)" "$(py "$PRE
prov('Claude Code', None)")" "$(py "$PRE
UO = dict(U, split=False); prov('Claude Code', 'home', CA, UO) + '|'" | tr -d '|')"
assert_eq "off: Kiro CLI (Work only) is allowed whatever the tag" "login|login" "$(py "$PRE
UO = dict(U, split=False); prov('Kiro CLI', 'home', CA, UO) + '|' + prov('Kiro CLI', 'work', CA, UO)")"
assert_eq "off: allowed_agents is the same for every tag" "True" "$(py "$PRE
UO = dict(U, split=False); allowed_agents('home', UO, CA) == allowed_agents('work', UO, CA) == allowed_agents(None, U, CA)")"
assert_eq "off: default choice is the untagged one (Claude Code + Foundry)" "('Claude Code', 'foundry')|('Claude Code', 'foundry')" "$(py "$PRE
UO = dict(U, split=False); str(default_choice('home', UO, CA, 'linux-sandbox')) + '|' + str(default_choice(None, UO, CA, 'linux-sandbox'))")"
assert_eq "on: Home still gets Anthropic" "('Claude Code', 'anthropic')" "$(py "$PRE
str(default_choice('home', U, CA, 'linux-sandbox'))")"
assert_eq "off: valid_choice for a Work choice in a Home project stays" "('Claude Code', 'foundry')" "$(py "$PRE
UO = dict(U, split=False); str(valid_choice('home', 'Claude Code', 'foundry', UO, CA))")"
assert_eq "off: Perplexity key kept when Home or Work allows it" "True|False" "$(py "$PRE
UO = dict(U, split=False); str('perplexity' in launch_keep('xai', 'home', UO, '')) + '|' + str('perplexity' in launch_keep('xai', None, U, ''))")"
assert_eq "off: no Perplexity key when neither allows it" "False" "$(py "$PRE
UO = dict(U, split=False); UO['platforms']['perplexity'] = {'home': False, 'work': False}; str('perplexity' in launch_keep('xai', 'work', UO, ''))")"
assert_eq "feature_cell: split off shows no Home or Untagged" "GitHub|GitHub|GitHub, Home" "$(py "feature_cell('GitHub', None, False) + '|' + feature_cell('GitHub', 'home', False) + '|' + feature_cell('GitHub', 'home')")"
assert_eq "tick_warnings off: no 'for Home' text" "True" "$(py "$PRE
UO = dict(U, split=False); UO['platforms']['xai'] = {'home': False, 'work': False}; UO['agents']['Grok CLI'] = {'home': True, 'work': False}; w = tick_warnings(UO, CA); str(len(w) > 0 and not any('Home' in x or 'Work' in x for x in w))")"
assert_eq "toggling split never touches the tags" "work|home" "$(py "save_project('$P/p1', tag='work'); save_project('$P/p2', tag='home'); u = usage_defaults(); u['split'] = True; write_usage_share(u); u['split'] = False; write_usage_share(u); u['split'] = True; write_usage_share(u); project_tag('$P/p1') + '|' + project_tag('$P/p2')")"
assert_eq "off: agent only in Work, platform only in Home is allowed (same union in pickers and launch)" "" "$(py "$PRE
UO = dict(U, split=False); UO['agents']['Grok CLI'] = {'home': False, 'work': True}; UO['platforms']['xai'] = {'home': True, 'work': False}; provider_block('Grok CLI', 'xai', 'home', UO, CA) + provider_block('Grok CLI', 'xai', None, UO, CA)")"
assert_eq "on: the same mixed pair stays blocked" "True" "$(py "$PRE
UM = dict(U); UM['agents']['Grok CLI'] = {'home': False, 'work': True}; UM['platforms']['xai'] = {'home': True, 'work': False}; str(bool(provider_block('Grok CLI', 'xai', None, UM, CA)))")"
assert_eq "share file without split: the local settings value stands" "True" "$(py "save_settings({'usage': {'split': True}}); write_usage_share({'agents': {'Codex': {'home': True, 'work': True}}}); load_usage()['split']")"
assert_eq "share file with split wins over the local value" "False" "$(py "save_settings({'usage': {'split': True}}); write_usage_share({'split': False}); load_usage()['split']")"

suite_summary
