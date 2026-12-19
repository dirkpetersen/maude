#requires -Version 5.1
<#
  enable-backup.ps1
  Turns on the backup of the sandbox settings and history for an EXISTING Maude sandbox: makes the Windows
  folder (default %LOCALAPPDATA%\Maude\Home\<distro>, never OneDrive, never the shared folder), puts the marker
  file in it and mounts it in the distro at /mnt/maude-backup (one /etc/fstab line, added as root).
  Run as your NORMAL user (not elevated). A new sandbox gets the same through setup-wsl-maude.ps1.
  Note: like add-user.ps1, this fetches the root script enable-backup.sh from the main branch without a checksum.
#>
[CmdletBinding()]
param(
    [string]$DistroName = 'Maude',
    [string]$BackupFolder = (Join-Path $env:LOCALAPPDATA "Maude\Home\$DistroName")
)
$ErrorActionPreference = 'Stop'

& wsl.exe -d $DistroName -u root -e true
if ($LASTEXITCODE -ne 0) { throw "WSL distro '$DistroName' is not registered." }

New-Item -ItemType Directory -Force -Path $BackupFolder | Out-Null
$marker = Join-Path $BackupFolder '.maude-backup-root'
if (-not (Test-Path -LiteralPath $marker)) {
    [IO.File]::WriteAllText($marker, "maude-backup 1`n", (New-Object Text.UTF8Encoding($false)))
}

# The folder goes in as base64, so spaces or quotes in the path cannot split the argument (PowerShell 5.1 drops inner quotes).
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($BackupFolder))
& wsl.exe -d $DistroName -u root -e bash -c 'd=$(mktemp -d) && curl --max-time 30 -fsSLo $d/enable-backup.sh https://raw.githubusercontent.com/dirkpetersen/maude/main/light/enable-backup.sh && bash $d/enable-backup.sh --b64 $1' _ $b64
if ($LASTEXITCODE -ne 0) { throw "enable-backup.sh failed (exit $LASTEXITCODE). Nothing else was changed." }

& wsl.exe -d $DistroName -u root -e mountpoint -q /mnt/maude-backup
if ($LASTEXITCODE -ne 0) { throw "The folder is not mounted. Run: wsl --terminate $DistroName, then try again." }

Write-Host ""
Write-Host "Backup is on. Folder: $BackupFolder" -ForegroundColor Green
Write-Host "Inside the sandbox run: maude backup status" -ForegroundColor Green
