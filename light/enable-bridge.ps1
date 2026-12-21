#requires -Version 5.1
<#
  enable-bridge.ps1
  Installs (or with -Remove uninstalls) the Maude browser bridge: the sandbox can ask Windows to open a web link,
  so that sign-ins open the Windows browser by themselves. Interop stays off. Run as your NORMAL user (no admin).
  Installs maude-bridge.ps1 to %LOCALAPPDATA%\Maude\bridge\, starts it now and at each logon (HKCU Run), and puts
  ~/bin/xdg-open and ~/bin/wslview into the sandbox. A new sandbox gets the same through setup-wsl-maude.ps1.
  Note: like enable-backup.ps1, this fetches files from GitHub (branch -Ref) without a checksum.
#>
[CmdletBinding()]
param(
    [string]$DistroName = 'Maude',
    [string]$Ref = 'main',
    [string]$ShareFolder = '',   # default: the folder the sandbox mounts (its /etc/fstab)
    [string]$SourceFile = '',    # setup-wsl-maude.ps1: its verified copy of maude-bridge.ps1
    [switch]$SkipSandbox,        # setup-wsl-maude.ps1: its bootstrap installs the sandbox side
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
$dir = Join-Path $env:LOCALAPPDATA 'Maude\bridge'
$config = Join-Path $dir 'bridge.json'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'

$shares = @{}
if (Test-Path -LiteralPath $config) {
    (Get-Content -LiteralPath $config -Raw | ConvertFrom-Json).shares.PSObject.Properties | ForEach-Object { $shares[$_.Name] = $_.Value }
}

function Save-Config {
    ConvertTo-Json -InputObject @{ shares = $shares } | Set-Content -LiteralPath $config -Encoding UTF8
}

if ($Remove) {
    $shares.Remove($DistroName)
    if ($shares.Count) {
        Save-Config
        Write-Host "Bridge removed for $DistroName. Still on for: $($shares.Keys -join ', ')"
    } else {
        Remove-ItemProperty -Path $runKey -Name MaudeBridge -ErrorAction SilentlyContinue
        # Without bridge.json the running helper stops by itself.
        if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
        Write-Host 'The Maude browser bridge is removed. The sandbox now only prints links.'
    }
    return
}

if (-not $ShareFolder) {
    $fstab = & wsl.exe -d $DistroName -u root -e cat /etc/fstab
    if ($LASTEXITCODE -ne 0) { throw "WSL distro '$DistroName' is not registered." }
    foreach ($line in $fstab) {
        $f = ($line -replace "`0", '').Trim() -split '\s+'
        if ($f.Count -ge 3 -and $f[1] -match '^/home/[^/]+/Maude$' -and $f[2] -eq 'drvfs') {
            $ShareFolder = $f[0].Replace('\040', ' ').Replace('\134', '\')
        }
    }
    if (-not $ShareFolder) { throw "No Maude share found in /etc/fstab of '$DistroName'. Pass -ShareFolder." }
}
if (-not (Test-Path -LiteralPath $ShareFolder -PathType Container)) { throw "Share folder not found: $ShareFolder" }

New-Item -ItemType Directory -Force -Path $dir | Out-Null
$script = Join-Path $dir 'maude-bridge.ps1'
if ($SourceFile) {
    Copy-Item -LiteralPath $SourceFile -Destination $script -Force
} else {
    & curl.exe --ssl-no-revoke -fsSLo "$script.new" "https://raw.githubusercontent.com/dirkpetersen/maude/$Ref/light/bridge/maude-bridge.ps1"
    if ($LASTEXITCODE -ne 0) { throw "Download of maude-bridge.ps1 failed." }
    Move-Item -LiteralPath "$script.new" -Destination $script -Force
}

# Stop an older helper (it exits when bridge.json is gone), then write the config again.
if (Test-Path -LiteralPath $config) { Remove-Item -LiteralPath $config -Force; Start-Sleep -Seconds 3 }
$shares[$DistroName] = $ShareFolder
Save-Config

# conhost --headless: no window, also when Windows Terminal is the default terminal.
$sys = Join-Path $env:SystemRoot 'System32'
$helperArgs = "--headless `"$sys\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
Set-ItemProperty -Path $runKey -Name MaudeBridge -Value "`"$sys\conhost.exe`" $helperArgs"
Start-Process -FilePath "$sys\conhost.exe" -ArgumentList $helperArgs

if (-not $SkipSandbox) {
    if ($Ref -notmatch '^[A-Za-z0-9._/-]+$') { throw "Bad -Ref." }
    $sh = "export MAUDE_RAW=https://raw.githubusercontent.com/dirkpetersen/maude/$Ref/light; d=`$(mktemp -d) && curl --max-time 30 -fsSLo `$d/dev-setup.sh `$MAUDE_RAW/lib/dev-setup.sh && . `$d/dev-setup.sh && dev_bridge_shim"
    # base64: PowerShell 5.1 damages quotes inside native arguments.
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($sh))
    & wsl.exe -d $DistroName -e bash -c "echo $b64 | base64 -d | bash"
    if ($LASTEXITCODE -ne 0) { throw "The sandbox side was not installed. The Windows helper is." }
}
Write-Host "Browser bridge is on. Test in the sandbox: xdg-open https://claude.ai" -ForegroundColor Green
