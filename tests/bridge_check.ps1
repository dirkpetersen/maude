# bridge_check.ps1 - run on Windows: powershell -ExecutionPolicy Bypass -File tests\bridge_check.ps1
# Checks the URL table, the request file checks and the rate limit of light\bridge\maude-bridge.ps1.
# It never opens a browser or a dialog (the share is checked with -DryRun) and writes only to a new folder in TEMP.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\light\bridge\maude-bridge.ps1')
$tmp = Join-Path $env:TEMP ('maude-bridge-check-' + [guid]::NewGuid().ToString('N'))
# Share and helper folder side by side: the helper refuses a share that contains it.
$share = Join-Path $tmp 'share'
$open = Join-Path $share '.maude\open'
$Dir = Join-Path $tmp 'helper'
New-Item -ItemType Directory -Force -Path $open, $Dir | Out-Null
$script:failed = 0
function Check([string]$what, $expected, $actual) {
    if ("$expected" -cne "$actual") { Write-Host "FAIL $what : expected '$expected', got '$actual'"; $script:failed++ }
}
function Policy([string]$u) {
    $r = Test-BridgeUrl $u
    if ($r -is [string]) { return 'refuse' }
    return Get-BridgePolicy $r
}

$table = @{
    'https://github.com/login/device' = 'open'
    'https://github.com/login/device?x=1' = 'ask'
    'https://github.com/login/device/x' = 'ask'
    'https://github.com/login/oauth/authorize?client_id=x&redirect_uri=http://127.0.0.1:1' = 'ask'
    'https://github.com/login/device/../oauth/authorize' = 'ask'
    'https://github.com/login/%2e%2e/evil' = 'ask'
    'http://github.com/login/device' = 'ask'
    'https://github.com:8443/login/device' = 'ask'
    'https://claude.ai/oauth/authorize?x=1&y=%20' = 'ask'
    'https://platform.claude.com/oauth/authorize' = 'ask'
    'https://console.anthropic.com/oauth/authorize' = 'ask'
    'https://auth.openai.com/oauth/authorize' = 'ask'
    'https://app.kiro.dev/signin' = 'ask'
    'https://d-123.awsapps.com/start' = 'ask'
    'https://x.signin.aws/' = 'ask'
    'https://device.sso.us-west-2.amazonaws.com/' = 'ask'
    'http://localhost:3210/' = 'open'
    'http://127.0.0.1:3210/' = 'open'
    'http://[::1]:3210/' = 'open'
    'http://localhost:8000/' = 'askonce'
    'http://192.168.1.1/' = 'askonce'
    'http://router/' = 'askonce'
    'http://nas.local/' = 'askonce'
    'https://xn--clude-9ua.ai/' = 'ask'
    'javascript:alert(1)' = 'refuse'
    'file:///C:/Windows/System32/calc.exe' = 'refuse'
    'ms-settings:privacy' = 'refuse'
    'https:claude.ai' = 'refuse'
    'https://user@claude.ai/' = 'refuse'
    'https://claude.ai@evil.example/' = 'refuse'
    'https://cl%61ude.ai/' = 'refuse'
    'https://claude.ai\@evil.example/' = 'refuse'
    'https://claude.ai/" --renderer-cmd-prefix=calc "' = 'refuse'
    'https://claude.ai/a b' = 'refuse'
    "https://claude.ai/`n" = 'refuse'
    'https://claude.ai:0/' = 'refuse'
    'https:///x' = 'refuse'
    '' = 'refuse'
}
foreach ($k in $table.Keys) { Check "url $k" $table[$k] (Policy $k) }
Check 'url too long' 'refuse' (Policy ('https://claude.ai/' + ('a' * 2048)))
Check 'always allowed' 'open' (Get-BridgePolicy (Test-BridgeUrl 'https://example.org/a') @('https://example.org'))

Check 'inside: helper in share' $true (Test-BridgeInside 'C:\a\Maude\bridge' 'C:\A')
Check 'inside: sibling' $false (Test-BridgeInside 'C:\a\Maude\bridge' 'C:\a\Maude\Data')
$bad = Join-Path $tmp 'bad.json'
[IO.File]::WriteAllText($bad, '{oops')
Check 'corrupt bridge.json' 0 (Get-BridgeShares $bad).Count
# The -Ref pattern, read from the parameter: enable-bridge.ps1 is not run.
$ref = (Get-Command (Join-Path $PSScriptRoot '..\light\enable-bridge.ps1')).Parameters['Ref'].Attributes |
    Where-Object { $_ -is [Management.Automation.ValidatePatternAttribute] }
Check 'ref ok' $true ('test-stage2' -match $ref.RegexPattern)
Check 'ref with ..' $false ('../x' -match $ref.RegexPattern)
Check 'ref with space' $false ('a b' -match $ref.RegexPattern)

$now = 1000000
function Request([string]$body) {
    $f = Join-Path $open ('req-' + [guid]::NewGuid().ToString('N') + '.json')
    [IO.File]::WriteAllText($f, $body)
    return $f
}
$good = '{"v":1,"url":"https://claude.ai/?a=\"","agent":"bash","t":1000000}' + "`n"
$r = Read-BridgeRequest (Request $good) $now
Check 'good request' 'https://claude.ai/?a="' $r.Url
Check 'old' 'too old' (Read-BridgeRequest (Request $good) ($now + 61))
Check 'extra field' 'bad format' (Read-BridgeRequest (Request '{"v":1,"url":"https://a.example","agent":"","t":1,"cmd":"x"}') 1)
Check 'other version' 'bad format' (Read-BridgeRequest (Request '{"v":2,"url":"https://a.example","agent":"","t":1}') 1)
Check 'large' 'file too large' (Read-BridgeRequest (Request ('x' * 5000)) $now)

$s = New-BridgeState
1..5 | ForEach-Object { $s.Opens += $now }
Check 'rate: sixth in a minute' $false (Test-BridgeRate $s $now)
Check 'rate: a minute later' $true (Test-BridgeRate $s ($now + 61))
1..3 | ForEach-Object { Add-BridgeRefusal $s $now }
Check 'pause after three refusals' $false (Test-BridgeRate $s ($now + 500))
Check 'pause ends' $true (Test-BridgeRate $s ($now + 601))
$s = New-BridgeState
1..50 | ForEach-Object { $s.Day += $now }
Check 'daily cap' $false (Test-BridgeRate $s ($now + 3600))
Check 'daily cap ends' $true (Test-BridgeRate $s ($now + 86401))

# The whole path with -DryRun: 4 requests, 3 are read, all 4 are deleted.
Get-ChildItem -LiteralPath $open -File | ForEach-Object { [IO.File]::Delete($_.FullName) }
$t = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
1..4 | ForEach-Object { Request ('{"v":1,"url":"https://github.com/login/device","agent":"x","t":' + $t + "}`n") | Out-Null }
$out = @(Invoke-BridgeShare $share (New-BridgeState) -DryRun)
Check 'burst: would open' 3 $out.Count
Check 'burst: files left' 0 @(Get-ChildItem -LiteralPath $open -File).Count

# Links that open by themselves do not reset the row of refusals.
$s = New-BridgeState
$s.Refusals = 2
Request ('{"v":1,"url":"https://github.com/login/device","agent":"x","t":' + $t + "}`n") | Out-Null
Invoke-BridgeShare $share $s -DryRun | Out-Null
Check 'auto-open keeps refusals' 2 $s.Refusals

Remove-Item -LiteralPath $tmp -Recurse -Force
if ($script:failed) { Write-Host "$script:failed check(s) failed."; exit 1 }
Write-Host 'All bridge checks passed.'
