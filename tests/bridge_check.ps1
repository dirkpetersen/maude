# bridge_check.ps1 - run on Windows: powershell -ExecutionPolicy Bypass -File tests\bridge_check.ps1
# Checks the URL table, the request file checks and the rate limit of light\bridge\maude-bridge.ps1.
# It never opens a browser or a dialog (the share is checked with -DryRun) and writes only to a new folder in TEMP.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\light\bridge\maude-bridge.ps1')
$tmp = Join-Path $env:TEMP ('maude-bridge-check-' + [guid]::NewGuid().ToString('N'))
$open = Join-Path $tmp '.maude\open'
New-Item -ItemType Directory -Force -Path $open | Out-Null
$Dir = $tmp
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
    'https://claude.ai/oauth/authorize?x=1&y=%20' = 'open'
    'HTTPS://CLAUDE.AI/' = 'open'
    'http://claude.ai/' = 'ask'
    'https://claude.ai:8443/' = 'ask'
    'https://claude.ai.evil.example/' = 'ask'
    'https://github.com/login/device' = 'open'
    'https://github.com/evil/repo' = 'ask'
    'https://github.com/login/../evil' = 'ask'
    'https://github.com/login/%2e%2e/evil' = 'ask'
    'https://device.sso.us-west-2.amazonaws.com/' = 'open'
    'https://device.sso.s3.amazonaws.com/x' = 'ask'
    'https://d-123.awsapps.com/start' = 'open'
    'https://a.b.awsapps.com/' = 'ask'
    'https://x.signin.aws/' = 'open'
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

# The whole path with -DryRun: 4 requests, 3 are read, all 4 are deleted.
Get-ChildItem -LiteralPath $open -File | ForEach-Object { [IO.File]::Delete($_.FullName) }
$t = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
1..4 | ForEach-Object { Request ('{"v":1,"url":"https://claude.ai/","agent":"x","t":' + $t + "}`n") | Out-Null }
$out = @(Invoke-BridgeShare $tmp (New-BridgeState) -DryRun)
Check 'burst: would open' 3 $out.Count
Check 'burst: files left' 0 @(Get-ChildItem -LiteralPath $open -File).Count

Remove-Item -LiteralPath $tmp -Recurse -Force
if ($script:failed) { Write-Host "$script:failed check(s) failed."; exit 1 }
Write-Host 'All bridge checks passed.'
