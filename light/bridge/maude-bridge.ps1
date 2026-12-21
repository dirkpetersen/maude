#requires -Version 5.1
<#
  maude-bridge.ps1
  Windows side of the Maude browser bridge. Runs hidden, as the normal user. It reads request files that the
  sandbox writes into <share>\.maude\open\ and opens the web link in the Windows browser. The sandbox is not
  trusted: every request is checked, and unknown hosts need a click. Installed by enable-bridge.ps1.
  Dot-source it to get the functions only (tests\bridge_check.ps1).
#>
[CmdletBinding()]
param([string]$Dir = $PSScriptRoot)

# The exact line that light/bridge/xdg-open writes. Anything else is refused (strict, no JSON parser quirks).
$script:RequestPattern = '^\{"v":1,"url":"((?:[^"\\\x00-\x1f]|\\["\\])*)","agent":"([A-Za-z0-9._-]{0,32})","t":([0-9]{1,12})\}\n?\z'

# Only these open without a question. Every other sign-in host also has authorize endpoints that can hand a token to
# a listener in the sandbox without a click, so it asks (the dialog offers "always allow").
$script:WebUiPort = 3210

function Test-BridgeUrl([string]$Url) {
    # Returns the parsed [Uri], or a string with the reason for the refusal.
    if (-not $Url -or $Url.Length -gt 2048) { return 'bad length' }
    if ($Url -cnotmatch '^[\x21-\x7e]+\z') { return 'space, control or non-ASCII character' }
    # A quote could break out of the "%1" of a browser's command line.
    if ($Url.IndexOfAny([char[]]'\"<>`') -ge 0) { return 'forbidden character' }
    # Plain host and port only: no user or password, no percent-encoded host.
    if ($Url -notmatch '^https?://[A-Za-z0-9._\-\[\]:]+([/?#]|\z)') { return 'not a plain http or https address' }
    $uri = $null
    if (-not [Uri]::TryCreate($Url, [UriKind]::Absolute, [ref]$uri)) { return 'cannot parse' }
    if ($uri.Scheme -ne 'http' -and $uri.Scheme -ne 'https') { return 'scheme' }
    if ($uri.UserInfo) { return 'user info' }
    if (-not $uri.Host -or $uri.Port -lt 1) { return 'no host or port' }
    if ($uri.AbsoluteUri.IndexOfAny([char[]]' "') -ge 0) { return 'forbidden character' }
    return $uri
}

function Test-BridgeLocalHost([string]$HostName) {
    # Addresses on this computer or a private network.
    $h = $HostName.Trim('[', ']').TrimEnd('.').ToLowerInvariant()
    if ($h -match '^(10|127|0)\.|^192\.168\.|^169\.254\.|^172\.(1[6-9]|2[0-9]|3[01])\.') { return $true }
    if ($h.Contains(':')) { return ($h -match '^(::|f[cd]|fe[89ab])') }
    return (-not $h.Contains('.') -or $h -match '\.(local|internal|localhost)\z')
}

function Get-BridgePolicy([Uri]$Uri, [string[]]$Allowed = @()) {
    # 'open', 'ask' (the dialog offers "always allow") or 'askonce' (local addresses: ask every time).
    $h = $Uri.Host.Trim('[', ']').ToLowerInvariant()
    if (@('localhost', '127.0.0.1', '::1') -contains $h) {
        if ($Uri.Port -eq $script:WebUiPort) { return 'open' }
        return 'askonce'
    }
    if (Test-BridgeLocalHost $h) { return 'askonce' }
    # The GitHub device page: the user still has to type a code. Exact path, no query.
    if ($Uri.Scheme -eq 'https' -and $Uri.IsDefaultPort -and $h -eq 'github.com' -and $Uri.AbsolutePath -ceq '/login/device' -and -not $Uri.Query) { return 'open' }
    if ($Allowed -contains $Uri.GetLeftPart([UriPartial]::Authority).ToLowerInvariant()) { return 'open' }
    return 'ask'
}

function Test-BridgeLink([string]$Path) {
    return [bool]((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)
}

function Test-BridgeFolder([string]$Share) {
    # True when <share>\.maude\open is a real folder, with no link on the way.
    $maude = Join-Path $Share '.maude'
    $open = Join-Path $maude 'open'
    if (-not (Test-Path -LiteralPath $open -PathType Container)) { return $false }
    return (-not (Test-BridgeLink $maude) -and -not (Test-BridgeLink $open))
}

function Test-BridgeInside([string]$Path, [string]$Folder) {
    $p = [IO.Path]::GetFullPath($Path).TrimEnd('\') + '\'
    return $p.StartsWith([IO.Path]::GetFullPath($Folder).TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Get-BridgeShares([string]$Config) {
    # distro -> share folder; empty when the file is missing or corrupt.
    $shares = @{}
    try { (Get-Content -LiteralPath $Config -Raw -ErrorAction Stop | ConvertFrom-Json).shares.PSObject.Properties | ForEach-Object { $shares[$_.Name] = [string]$_.Value } }
    catch { }
    return $shares
}

function Read-BridgeRequest([string]$Path, [long]$Now) {
    # Returns @{Url;Agent}, or a string with the reason for the refusal. Does not delete.
    $stream = $null
    try {
        # One handle, no sharing for write or delete: what is checked is what is read, and never more than 4097 bytes.
        $stream = New-Object IO.FileStream($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
        if (Test-BridgeLink $Path) { return 'not a regular file' }
        $bytes = New-Object byte[] 4097
        $n = 0
        while ($n -lt 4097 -and ($r = $stream.Read($bytes, $n, 4097 - $n)) -gt 0) { $n += $r }
        if ($n -gt 4096) { return 'file too large' }
        $text = (New-Object Text.UTF8Encoding($false, $true)).GetString($bytes, 0, $n)
    } catch { return 'cannot read' }
    finally { if ($stream) { $stream.Dispose() } }
    if (-not ($text -cmatch $script:RequestPattern)) { return 'bad format' }
    $url = $Matches[1] -replace '\\(["\\])', '$1'
    $agent = $Matches[2]
    if ([Math]::Abs($Now - [long]$Matches[3]) -gt 60) { return 'too old' }
    return @{ Url = $url; Agent = $agent }
}

function New-BridgeState { return @{ Opens = @(); Day = @(); Refusals = 0; PausedUntil = 0 } }

function Test-BridgeRate($State, [long]$Now) {
    if ($Now -lt $State.PausedUntil) { return $false }
    $State.Opens = @($State.Opens | Where-Object { $_ -gt $Now - 60 })
    $State.Day = @($State.Day | Where-Object { $_ -gt $Now - 86400 })
    # 5 a minute and 50 a day, for opened links and dialogs together.
    return ($State.Opens.Count -lt 5 -and $State.Day.Count -lt 50)
}

function Add-BridgeRefusal($State, [long]$Now) {
    $State.Refusals++
    if ($State.Refusals -ge 3) { $State.PausedUntil = $Now + 600; $State.Refusals = 0 }
}

function Write-BridgeLog([string]$Message) {
    # Never pass a full URL here: queries hold sign-in codes.
    try {
        $log = Join-Path $Dir 'bridge.log'
        if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 65536) { Move-Item -LiteralPath $log -Destination "$log.old" -Force }
        Add-Content -LiteralPath $log -Value "$(Get-Date -Format s) $Message" -Encoding UTF8
    } catch { }
}

function Get-BridgeAllowed {
    try { return @(Get-Content -LiteralPath (Join-Path $Dir 'bridge-allowed.json') -Raw -ErrorAction Stop | ConvertFrom-Json | ForEach-Object { $_ }) }
    catch { return @() }
}

function Add-BridgeAllowed([string]$Origin) {
    $all = @(Get-BridgeAllowed) + $Origin | Select-Object -Unique
    ConvertTo-Json -InputObject @($all) | Set-Content -LiteralPath (Join-Path $Dir 'bridge-allowed.json') -Encoding UTF8
}

function Show-BridgeDialog([Uri]$Uri, [string]$Agent, [bool]$OfferAlways) {
    # Returns 'yes', 'always' or 'no'. No is the default.
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    $form = New-Object Windows.Forms.Form
    $form.Text = 'Maude: open a web page?'
    $form.ClientSize = New-Object Drawing.Size(520, 220)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true
    $url = $Uri.AbsoluteUri
    if ($url.Length -gt 600) { $url = $url.Substring(0, 600) + ' ...' }
    $box = New-Object Windows.Forms.TextBox
    $box.Multiline = $true
    $box.ReadOnly = $true
    $box.TabStop = $false
    $box.SetBounds(10, 10, 500, 160)
    $box.Text = "The sandbox ($Agent) asks to open a web page.`r`n`r`nHost: $($Uri.Host)`r`n`r`n$url"
    $form.Controls.Add($box)
    $buttons = @(@('Do not open', 'No', 400), @('Open', 'Yes', 290))
    if ($OfferAlways) { $buttons += , @('Always allow this host', 'Retry', 130) }
    foreach ($b in $buttons) {
        $btn = New-Object Windows.Forms.Button
        $btn.Text = $b[0]
        $btn.DialogResult = $b[1]
        $btn.SetBounds($b[2], 182, $(if ($b[1] -eq 'Retry') { 150 } else { 100 }), 28)
        $form.Controls.Add($btn)
        if ($b[1] -eq 'No') { $btn.TabIndex = 0; $form.AcceptButton = $btn; $form.CancelButton = $btn }
    }
    $result = $form.ShowDialog()
    $form.Dispose()
    if ($result -eq 'Yes') { return 'yes' }
    if ($result -eq 'Retry') { return 'always' }
    return 'no'
}

function Open-BridgeUri([Uri]$Uri) {
    # The URL is the program to open and there are no arguments: nothing can be split, no shell is involved.
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $Uri.AbsoluteUri
    $start.UseShellExecute = $true
    [void][Diagnostics.Process]::Start($start)
}

function Invoke-BridgeShare([string]$Share, $State, [switch]$DryRun) {
    if (-not (Test-BridgeFolder $Share)) { return }
    # The sandbox must never be able to write the helper or its allow list.
    if (Test-BridgeInside $Dir $Share) { Write-BridgeLog 'refused: the helper is inside the share'; return }
    $open = Join-Path $Share '.maude\open'
    $files = @(Get-ChildItem -LiteralPath $open -Filter '*.json' -File -Force | Sort-Object LastWriteTimeUtc -Descending)
    $n = 0
    foreach ($f in $files) {
        $n++
        $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        $req = if ($n -le 3) { Read-BridgeRequest $f.FullName $now } else { 'dropped' }
        # Delete in every case, before anything else happens with it. Not through a folder that turned into a link.
        if (-not (Test-BridgeFolder $Share)) { return }
        try { [IO.File]::Delete($f.FullName) } catch { Write-BridgeLog 'cannot delete a request'; continue }
        if ($n -gt 3 -or -not (Test-BridgeRate $State $now)) { Write-BridgeLog 'dropped: too many requests or paused'; continue }
        # Left over from a time without the helper: no sign of an attack, so it does not count towards the pause.
        if ($req -is [string] -and $req -eq 'too old') { Write-BridgeLog 'refused: too old'; continue }
        if ($req -is [string]) { Write-BridgeLog "refused: $req"; Add-BridgeRefusal $State $now; continue }
        $uri = Test-BridgeUrl $req.Url
        if ($uri -is [string]) { Write-BridgeLog "refused: $uri"; Add-BridgeRefusal $State $now; continue }
        $State.Opens += $now
        $State.Day += $now
        $policy = Get-BridgePolicy $uri (Get-BridgeAllowed)
        if ($DryRun) { "$policy $($uri.AbsoluteUri)"; continue }
        if ($policy -ne 'open') {
            $answer = Show-BridgeDialog $uri $req.Agent ($policy -eq 'ask')
            if ($answer -eq 'no') { Write-BridgeLog "not opened by the user: $($uri.Host)"; Add-BridgeRefusal $State $now; continue }
            # Only a click on Open ends a row of refusals: links that open by themselves must not.
            $State.Refusals = 0
            if ($answer -eq 'always') { Add-BridgeAllowed $uri.GetLeftPart([UriPartial]::Authority).ToLowerInvariant() }
        }
        try { Open-BridgeUri $uri } catch { Write-BridgeLog "could not open: $($uri.Host)" }
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }

$mutex = New-Object Threading.Mutex($false, 'Local\MaudeBridge')
try { if (-not $mutex.WaitOne(15000)) { return } } catch [Threading.AbandonedMutexException] { }
$state = New-BridgeState
$config = Join-Path $Dir 'bridge.json'
# enable-bridge.ps1 -Remove deletes bridge.json: that stops this helper.
while (Test-Path -LiteralPath $config) {
    try {
        foreach ($share in @((Get-BridgeShares $config).Values)) { Invoke-BridgeShare $share $state }
    } catch { Write-BridgeLog "error: $($_.Exception.GetType().Name)" }
    Start-Sleep -Seconds 1
}
