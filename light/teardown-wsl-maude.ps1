#Requires -Version 5.1
<#
.SYNOPSIS
    Removes the Maude WSL distro and all associated files.

.DESCRIPTION
    Idempotent teardown. Mirrors the setup script's two-phase model:

      User mode (default, no admin required):
        - Remove the Windows Terminal profile and desktop shortcut
        - Unpin the Maude folder from Quick Access
        - wsl --unregister the Maude distro (per-user HKCU operation)
        - Remove the install directory
        - Optionally wsl --unregister the Ubuntu template(s) too

      Admin mode (-Admin, only useful with -IncludeTemplate):
        - All of the above (still as your own user), PLUS
        - Remove the Windows Defender exclusion that the setup admin
          phase added for $env:LOCALAPPDATA\Maude* (only this step is
          elevated, with a UAC prompt)

    Most uninstalls are user-mode — the WSL distro registry, install
    directory, Windows Terminal profile, and desktop shortcut are all
    per-user state. The only genuinely admin-only step is removing
    the Defender exclusion. If you don't pass -IncludeTemplate (or you
    don't care about lingering Defender exclusion entries), no admin
    is needed.

    Backup: before the distro is unregistered, the sandbox saves its logins, keys, settings and history to
    %LOCALAPPDATA%\Maude\Home\<distro> (maude-backup.py save, repeated until it is complete; a hang is stopped after 10 minutes per run). If the save fails, nothing is removed; -SkipBackup removes the sandbox anyway. The backup folder is never
    removed unless -DeleteBackup is given AND you answer yes (default no). Without a terminal nothing is asked and
    nothing is deleted. If the backup is not switched on, teardown asks before it removes the sandbox (without
    a terminal it stops; -SkipBackup goes on).

.NOTES
    Typical uninstall (user-mode, no admin needed):
        Set-ExecutionPolicy Bypass -Scope Process -Force
        .\teardown-wsl-maude.ps1                     # keep template
        .\teardown-wsl-maude.ps1 -IncludeTemplate    # remove template too

    Full cleanup including Defender exclusion (one-time, on machine
    decommission). Admin is needed because Defender preferences are
    machine-wide:
        .\teardown-wsl-maude.ps1 -Admin -IncludeTemplate
#>

param(
    [string]$DistroName      = "Maude",
    [string]$InstallDir      = "$env:LOCALAPPDATA\Maude\OS",
    [switch]$IncludeTemplate,
    [switch]$Admin,
    [switch]$DeleteBackup,
    [switch]$SkipBackup
)

# Hard rule: the user's project data lives at %LOCALAPPDATA%\Maude\Data
# and must NEVER be removed by teardown. We delete only the OS\ and
# Template\ siblings explicitly. The Maude\ parent itself is left alone
# for the same reason — it's the parent of Data\.
$DataFolder = Join-Path $env:LOCALAPPDATA "Maude\Data"

# An empty value would normalize to the current folder.
if ([string]::IsNullOrWhiteSpace($InstallDir)) {
    Write-Host "STOP: -InstallDir is empty. Nothing was changed." -ForegroundColor Red
    exit 1
}

# Normalize once (C:/..., \..\, relative paths), so that the guards and the delete see the same path.
function Get-NormalPath([string]$path) {
    $p = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(($path -replace '^\\\\\?\\', ''))
    return [IO.Path]::GetFullPath($p).TrimEnd('\')
}
try {
    $InstallDir = Get-NormalPath $InstallDir
    $DataFolder = Get-NormalPath $DataFolder
    $LocalRoot  = Get-NormalPath (Join-Path $env:LOCALAPPDATA "Maude")
} catch { $InstallDir = '' }
if ($InstallDir.Length -le 2) {
    Write-Host "STOP: -InstallDir is not a usable folder (a drive root is refused). Nothing was changed." -ForegroundColor Red
    exit 1
}

Write-Host "=== Maude WSL Teardown ===" -ForegroundColor Cyan

# ── Helper: reliably test if a WSL distro is registered ──
function Test-WslDistro([string]$name) {
    $lines = (wsl --list --verbose 2>&1) -replace "`0", ""
    foreach ($line in $lines) {
        $fields = ($line -replace '^\*?\s+', '').Trim() -split '\s+'
        if ($fields[0] -ieq $name) { return $true }
    }
    return $false
}

# ── Backup step (normal user, before anything is removed) ──
$interactive = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected
$BackupFolder = Join-Path $env:LOCALAPPDATA "Maude\Home\$DistroName"
$script:DeleteBackupOk = $false

function Read-YesNo([string]$question) {
    # Default no. Without a terminal the answer is no (nothing hangs).
    if (-not $interactive) { return $false }
    return ((Read-Host "$question [y/N]") -match '^(y|yes)$')
}

function Invoke-BackupStep {
    # Returns $false when the user chose to stop. Works with an old sandbox that has no backup tool.
    if (Test-WslDistro $DistroName) {
        Write-Host "`nSaving the sandbox settings and history (backup)..." -ForegroundColor Green
        $sh = @'
t="$HOME/.local/bin/maude-backup.py"
[ -d "$HOME/.claude" ] && [ ! -L "$HOME/.claude" ] && echo MAUDE_LOCAL_CLAUDE
[ -f "$t" ] || exit 10
[ -f /mnt/maude-backup/.maude-backup-root ] || exit 11
# a save that is not complete (a history restore still pending, a time limit) is run again, up to 12 times; a hang is killed after 10 minutes
for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
  timeout -k 5 600 python3 "$t" save --budget 86400 && exit 0
  [ $? -eq 124 ] && exit 124
done
exit 1
'@
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($sh.Replace("`r", "")))
        $out = Join-Path $env:TEMP ("maude-save-" + [guid]::NewGuid().ToString('N') + ".txt")
        $rc = 124
        try {
            $p = Start-Process -FilePath wsl.exe -ArgumentList "-d $DistroName -- bash -c `"echo $b64 | base64 -d | bash`"" -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError "$out.err"
            $null = $p.Handle
            Write-Host "  This can take several minutes for a large history. It stops by itself if it hangs." -ForegroundColor Gray
            if ($p.WaitForExit(7500000)) { $rc = $p.ExitCode } else { try { $p.Kill() } catch { } }
        } catch { $rc = 124 }
        $localClaude = $false
        foreach ($f in @($out, "$out.err")) {
            if (Test-Path -LiteralPath $f) {
                if (Select-String -LiteralPath $f -Pattern 'MAUDE_LOCAL_CLAUDE' -Quiet -ErrorAction SilentlyContinue) { $localClaude = $true }
                Get-Content -LiteralPath $f -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object { $_ -and $_.Trim() -and $_ -notmatch 'MAUDE_LOCAL_CLAUDE' } | Select-Object -First 6 | ForEach-Object { Write-Host "  $_" -ForegroundColor Gray }
                Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue
            }
        }
        if ($rc -eq 0) {
            Write-Host "Backup saved to $BackupFolder" -ForegroundColor Gray
        } elseif ($rc -eq 10 -or $rc -eq 11) {
            Write-Host "The backup is not switched on for this sandbox, so nothing was saved." -ForegroundColor Yellow
            $question = "Remove the sandbox and lose these for good?"
            if ($localClaude) {
                Write-Host "~/.claude is a local folder in this sandbox: ALL your Claude chats and settings will be LOST for good." -ForegroundColor Red
                $question = "Remove the sandbox and lose the Claude chats, logins and keys?"
            }
            Write-Host "If you go on, these are lost for good: the logins of the agents (Codex, Kiro, GitHub CLI and so on; Claude stays on the shared folder while ~/.claude is a link), your SSH and GPG keys, and your settings and API keys." -ForegroundColor Yellow
            Write-Host "To switch the backup on first, answer N (or stop with Ctrl+C) and run in PowerShell:" -ForegroundColor Yellow
            Write-Host "  curl.exe --ssl-no-revoke -fSLo `$env:TEMP\enable-backup.ps1 https://raw.githubusercontent.com/dirkpetersen/maude/main/light/enable-backup.ps1; powershell -ExecutionPolicy Bypass -File `$env:TEMP\enable-backup.ps1" -ForegroundColor Yellow
            if (-not $SkipBackup -and -not (Read-YesNo $question)) {
                Write-Host "Teardown stopped. Nothing was removed. (-SkipBackup removes it without a backup.)" -ForegroundColor Cyan
                return $false
            }
        } else {
            Write-Host "ERROR: the backup did not finish (code $rc). Changes since the last good save would be lost." -ForegroundColor Red
            if ($localClaude) { Write-Host "~/.claude is a local folder: the Claude chats since the last good save would be LOST." -ForegroundColor Red }
            if (-not $SkipBackup) {
                Write-Host "Teardown stopped. Nothing was removed. Fix the problem (maude backup status in the sandbox) and run it again, or use -SkipBackup to remove the sandbox without a backup." -ForegroundColor Cyan
                return $false
            }
            Write-Host "-SkipBackup: going on without a complete backup." -ForegroundColor Yellow
        }
    }
    if ($DeleteBackup) {
        if (-not (Test-Path -LiteralPath $BackupFolder)) {
            Write-Host "No backup folder at $BackupFolder." -ForegroundColor Gray
        } elseif (Read-YesNo "Delete the backup folder $BackupFolder for good (logins, keys, history)?") {
            $script:DeleteBackupOk = $true
        } else {
            Write-Host "The backup folder is kept." -ForegroundColor Gray
        }
    }
    return $true
}

function Remove-BackupFolder {
    # Only the exact folder %LOCALAPPDATA%\Maude\Home\<distro>, only with the marker, never a link.
    if (-not $script:DeleteBackupOk) { return }
    if (Test-WslDistro $DistroName) {
        Write-Host "$DistroName is still registered, so the backup folder is kept: $BackupFolder" -ForegroundColor Yellow
        return
    }
    $item = Get-Item -LiteralPath $BackupFolder -Force -ErrorAction SilentlyContinue
    if (-not $item -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or -not (Test-Path -LiteralPath (Join-Path $BackupFolder '.maude-backup-root'))) {
        Write-Host "REFUSING to delete $BackupFolder (not the Maude backup folder)." -ForegroundColor Red
        return
    }
    Remove-Item -LiteralPath $BackupFolder -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $BackupFolder) { Write-Host "WARNING: could not remove all of $BackupFolder." -ForegroundColor Yellow } else { Write-Host "Removed the backup folder $BackupFolder" -ForegroundColor Gray }
}

# Names of the registered distros (of this Windows user) whose disk is in $dir or below it.
function Get-DistrosIn([string]$dir) {
    $d = $dir.TrimEnd('\').TrimEnd('/') + '\'
    Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' -ErrorAction SilentlyContinue | Get-ItemProperty |
        Where-Object { $_.BasePath -and (($_.BasePath -replace '^\\\\\?\\', '').TrimEnd('\') + '\').StartsWith($d, [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { $_.DistributionName }
}

# ── Elevation gating (mirrors setup-wsl-maude.ps1) ──
# -Admin runs the Defender-exclusion cleanup; everything else runs as user.
# Default flow (no -Admin) MUST be unelevated so WT/shortcut/distro state
# lands in the actual end user's profile.
$isElevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

# Before anything is changed: the install folder must not hold the disk of ANOTHER sandbox (-DistroName without -InstallDir).
$others = @(Get-DistrosIn $InstallDir | Where-Object { $_ -ne $DistroName })
if ($others) {
    Write-Host "STOP: $InstallDir holds the disk of another WSL distro: '$($others -join "', '")'. Nothing was changed." -ForegroundColor Red
    Write-Host "Pass the folder of '$DistroName' with -InstallDir." -ForegroundColor Yellow
    exit 1
}

# The save and the questions belong to the normal user (own %LOCALAPPDATA%, own distro). With -Admin
# everything runs in this process too; only the Defender step at the end is elevated, because the admin
# account may be another account with its own distros and %LOCALAPPDATA%.
if (-not ($isElevated -and -not $Admin)) {
    if (-not (Invoke-BackupStep)) { exit 1 }
}

if (-not $Admin -and $isElevated) {
    Write-Host @"

ERROR: PowerShell is running as Administrator but -Admin was NOT supplied.

The default teardown removes per-user state (Windows Terminal profile,
desktop shortcut, WSL distro registration). Running it elevated would
operate on the admin's profile, not yours.

Do one of:
  * Run from a non-elevated PowerShell for the default teardown, or
  * Re-run with -Admin (only needed if you also want to remove the
    Windows Defender exclusion, which is machine-wide).

"@ -ForegroundColor Red
    exit 1
}

# ── Step 1 (user): Remove Windows Terminal profile + desktop shortcut ──
Write-Host "`n[1/4] Cleaning up Windows Terminal profile..." -ForegroundColor Green

function Remove-WTMaudeProfiles {
    $wtCandidates = @(
        Join-Path $env:LOCALAPPDATA "Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe\LocalState\settings.json"
        Join-Path $env:LOCALAPPDATA "Packages\Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe\LocalState\settings.json"
        Join-Path $env:LOCALAPPDATA "Microsoft\Windows Terminal\settings.json"
    )
    $wtSettingsPath = $wtCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $wtSettingsPath) {
        Write-Host "Windows Terminal settings not found, skipping." -ForegroundColor Gray
        return
    }
    $raw = Get-Content -LiteralPath $wtSettingsPath -Raw -Encoding UTF8
    $wtJson = $null
    try { $wtJson = $raw | ConvertFrom-Json }
    catch {
        # PowerShell 5.1 rejects comments: drop the lines that start with // (never inside a JSON string).
        try { $wtJson = (($raw -split "`n" | Where-Object { $_.TrimStart() -notlike '//*' }) -join "`n") | ConvertFrom-Json } catch { }
    }
    if (-not $wtJson -or -not $wtJson.profiles -or -not $wtJson.profiles.PSObject.Properties['list']) {
        Write-Host "WARNING: cannot read $wtSettingsPath, so it is NOT changed. Remove the $DistroName profile by hand." -ForegroundColor Yellow
        return
    }
    $before = $wtJson.profiles.list.Count
    $removeNames = @($DistroName)
    if ($IncludeTemplate) { $removeNames += @("Ubuntu-24.04-Template", "Ubuntu-26.04-Template") }
    $wtJson.profiles.list = @(
        $wtJson.profiles.list | Where-Object {
            $nm = if ($_.PSObject.Properties['name']) { $_.name } else { '' }
            $nm -notin $removeNames
        }
    )
    if ($wtJson.profiles.list.Count -lt $before) {
        $wtText = $wtJson | ConvertTo-Json -Depth 100
        if (-not $wtText) { return }
        try {
            Copy-Item -LiteralPath $wtSettingsPath -Destination "$wtSettingsPath.bak" -Force -ErrorAction Stop
            $wtText | Set-Content -LiteralPath $wtSettingsPath -Encoding UTF8
            $removed = $before - $wtJson.profiles.list.Count
            Write-Host "Removed $removed profile(s) from Windows Terminal." -ForegroundColor Gray
        } catch {
            Write-Host "WARNING: could not change ${wtSettingsPath}: $_" -ForegroundColor Yellow
        }
    } else {
        Write-Host "No matching Windows Terminal profiles to remove." -ForegroundColor Gray
    }
}

Remove-WTMaudeProfiles

# Check both local and OneDrive desktops for shortcut
$desktopPaths = @([Environment]::GetFolderPath('Desktop'))
$userDesktop = Join-Path $env:USERPROFILE "Desktop"
if ($userDesktop -ne $desktopPaths[0]) { $desktopPaths += $userDesktop }
foreach ($od in @($env:OneDriveCommercial, $env:OneDriveConsumer, $env:OneDrive)) {
    if ($od) {
        $odDesktop = Join-Path $od "Desktop"
        if ((Test-Path -LiteralPath $odDesktop) -and ($desktopPaths -notcontains $odDesktop)) {
            $desktopPaths += $odDesktop
        }
    }
}
foreach ($dp in $desktopPaths) {
    $shortcutFile = Join-Path $dp "$DistroName.lnk"
    if (Test-Path -LiteralPath $shortcutFile) {
        Remove-Item -LiteralPath $shortcutFile -Force
        Write-Host "$DistroName desktop shortcut removed from $dp." -ForegroundColor Gray
    }
}

# Unpin Maude folder from Quick Access if pinned
try {
    $Shell = New-Object -ComObject Shell.Application
    $QuickAccess = $Shell.Namespace("shell:::{679f85cb-0220-4080-b29b-5540cc05aab6}")
    foreach ($item in $QuickAccess.Items()) {
        if ($item.Name -eq 'Maude') {
            $item.InvokeVerb("unpinfromhome")
            Write-Host "Unpinned Maude from Quick Access." -ForegroundColor Gray
            break
        }
    }
} catch {
    # Not critical — ignore
}

# ── Step 2 (user): Unregister the Maude WSL distro ──
# wsl --unregister writes to HKCU\...\Lxss — per-user, no admin needed.
Write-Host "`n[2/4] Checking for $DistroName WSL distro..." -ForegroundColor Green
$wasRegistered = Test-WslDistro $DistroName
if ($wasRegistered) {
    Write-Host "Unregistering $DistroName..."
    wsl --terminate $DistroName 2>$null
    wsl --unregister $DistroName 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "$DistroName unregistered." -ForegroundColor Gray
    } else {
        Write-Host "WARNING: wsl --unregister returned non-zero." -ForegroundColor Yellow
    }
} else {
    Write-Host "$DistroName is not installed. Nothing to unregister." -ForegroundColor Gray
}

# Browser bridge (enable-bridge.ps1): removed when no other Maude distro uses it.
$bridgeDir = Join-Path $env:LOCALAPPDATA "Maude\bridge"
$bridgeConfig = Join-Path $bridgeDir "bridge.json"
if ($isElevated -and -not (Test-Path -LiteralPath $bridgeConfig)) {
    Write-Host "No browser bridge found for the account '$env:USERNAME'. If Maude was installed by another account, its" -ForegroundColor Yellow
    Write-Host "%LOCALAPPDATA%\Maude\bridge folder, the MaudeBridge logon entry and the running helper were NOT removed:" -ForegroundColor Yellow
    Write-Host "run enable-bridge.ps1 -Remove as that user." -ForegroundColor Yellow
}
if ((Test-Path -LiteralPath $bridgeConfig) -and -not (Test-WslDistro $DistroName)) {
    try {
        # A damaged bridge.json counts as empty.
        $shares = $null
        try { $shares = (Get-Content -LiteralPath $bridgeConfig -Raw | ConvertFrom-Json).shares } catch { }
        if ($shares) { $shares.PSObject.Properties.Remove($DistroName) }
        if ($shares -and @($shares.PSObject.Properties).Count) {
            ConvertTo-Json -InputObject @{ shares = $shares } | Set-Content -LiteralPath $bridgeConfig -Encoding UTF8
        } else {
            Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name MaudeBridge -ErrorAction SilentlyContinue
            $bridgeScript = Join-Path $bridgeDir 'maude-bridge.ps1'
            Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
                Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine.IndexOf($bridgeScript, [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
                ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Wait-Process -Id $_.ProcessId -Timeout 10 -ErrorAction SilentlyContinue }
            Remove-Item -LiteralPath $bridgeDir -Recurse -Force
            Write-Host "Browser bridge removed." -ForegroundColor Gray
        }
    } catch {
        Write-Host "WARNING: could not remove the browser bridge in ${bridgeDir}: $_" -ForegroundColor Yellow
    }
}

# ── Step 3 (user): Remove the install directory ──
Write-Host "`n[3/4] Removing install directory..." -ForegroundColor Green

# Safety guard: NEVER delete a path that is %LOCALAPPDATA%\Maude itself
# (parent of Data\) or that contains the Data\ subtree. The Data\ folder
# holds user project work and must survive any teardown operation.
# A distro that is still registered in this folder (or below it) is another sandbox, or an unregister that failed: never delete its disk.
$usedBy = @(Get-DistrosIn $InstallDir)
# Both paths end in a backslash, so that Maude2 is not taken as inside Maude.
$installSlash = "$InstallDir\"
$dataSlash = "$DataFolder\"
# Independent of the spelling (short name, junction): no link, and no Data or Home with content inside.
$item = Get-Item -LiteralPath $InstallDir -Force -ErrorAction SilentlyContinue
$unsafe = $item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    (@('Data', 'Home') | Where-Object { Get-ChildItem -LiteralPath (Join-Path $InstallDir $_) -Force -ErrorAction SilentlyContinue | Select-Object -First 1 }))
if ($InstallDir -ieq $LocalRoot) {
    Write-Host "REFUSING to remove $InstallDir — this is the parent of Data\ and would delete user files." -ForegroundColor Red
    Write-Host "  (the safe install dir is $env:LOCALAPPDATA\Maude\OS)" -ForegroundColor Yellow
} elseif ($installSlash.StartsWith($dataSlash, [StringComparison]::OrdinalIgnoreCase) -or
          ((Test-Path -LiteralPath $DataFolder) -and $dataSlash.StartsWith($installSlash, [StringComparison]::OrdinalIgnoreCase))) {
    Write-Host "REFUSING to remove $InstallDir — it contains or is inside the Data\ folder with user files." -ForegroundColor Red
} elseif ($unsafe) {
    Write-Host "REFUSING to remove $InstallDir — it is a link, or it holds a Data or Home folder with content." -ForegroundColor Red
} elseif ($isElevated -and -not $wasRegistered) {
    # An elevated shell can belong to another account, which does not see the user's distro.
    Write-Host "Keeping ${InstallDir}: '$DistroName' is not registered for '$env:USERNAME'. Run teardown without elevation to remove it." -ForegroundColor Yellow
} elseif ($usedBy) {
    Write-Host "REFUSING to remove ${InstallDir}: the WSL distro '$($usedBy -join "', '")' is installed there." -ForegroundColor Red
    Write-Host "  (for a second sandbox pass its own folder with -InstallDir)" -ForegroundColor Yellow
} elseif (Test-Path -LiteralPath $InstallDir) {
    Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $InstallDir) {
        # Retry after a brief pause (WSL may need a moment to release locks)
        Start-Sleep -Seconds 2
        Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $InstallDir) {
        # Last resort: shut down all of WSL to release stubborn locks
        Write-Host "Files locked. Stopping WSL to release locks..." -ForegroundColor Yellow
        wsl --shutdown 2>$null
        Start-Sleep -Seconds 2
        Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $InstallDir) {
        Write-Host "WARNING: Could not fully remove $InstallDir (files may be locked)." -ForegroundColor Yellow
    } else {
        Write-Host "Removed $InstallDir" -ForegroundColor Gray
    }
} else {
    Write-Host "$InstallDir does not exist. Nothing to remove." -ForegroundColor Gray
}

# ── Step 4 (user): Optionally remove Ubuntu template distros ──
$templateDistros = @("Ubuntu-24.04-Template", "Ubuntu-26.04-Template")

if ($IncludeTemplate) {
    Write-Host "`n[4/4] Removing Ubuntu templates..." -ForegroundColor Green
    foreach ($tpl in $templateDistros) {
        if (Test-WslDistro $tpl) {
            wsl --unregister $tpl 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) {
                Write-Host "'$tpl' unregistered." -ForegroundColor Gray
            }
        }
    }
    # Also remove the template install directory (new layout)
    $tplDir = Join-Path $env:LOCALAPPDATA "Maude\Template"
    if (Test-Path -LiteralPath $tplDir) {
        Remove-Item -LiteralPath $tplDir -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $tplDir) {
            Start-Sleep -Seconds 2
            Remove-Item -LiteralPath $tplDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (-not (Test-Path -LiteralPath $tplDir)) {
            Write-Host "Removed $tplDir" -ForegroundColor Gray
        }
    }
    # Also clean up the legacy template location if a pre-restructure
    # install left one behind. Belt-and-braces; safe because this exact
    # path is never user data.
    $legacyTplDir = Join-Path $env:LOCALAPPDATA "Maude-Template"
    if (Test-Path -LiteralPath $legacyTplDir) {
        Remove-Item -LiteralPath $legacyTplDir -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $legacyTplDir)) {
            Write-Host "Removed legacy $legacyTplDir" -ForegroundColor Gray
        }
    }
} else {
    $kept = $templateDistros | Where-Object { Test-WslDistro $_ }
    if ($kept) {
        Write-Host "`n[4/4] Keeping template(s) for fast rebuilds: $($kept -join ', ')" -ForegroundColor Green
        Write-Host "  (pass -IncludeTemplate to remove them too)" -ForegroundColor Gray
    } else {
        Write-Host "`n[4/4] No templates found." -ForegroundColor Green
    }
}

# ── Admin-only: remove Defender exclusion ──
# Only relevant when -Admin is supplied. Setup added these in the admin
# phase; remove them on full uninstall.
if ($Admin) {
    Write-Host "`n[admin] Removing Defender exclusion..." -ForegroundColor Green
    # Both new-layout paths and legacy paths from previous installs.
    $exclusionPaths = @(
        (Join-Path $env:LOCALAPPDATA "Maude\OS")
        (Join-Path $env:LOCALAPPDATA "Maude\Template")
        # Legacy paths from previous installer versions:
        (Join-Path $env:LOCALAPPDATA "Maude")
        (Join-Path $env:LOCALAPPDATA "Maude-Template")
    )
    # Only this runs elevated. The paths of THIS user are written into the command, single-quoted.
    $cmd = ($exclusionPaths | ForEach-Object {
        $q = [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($_)
        "try { Remove-MpPreference -ExclusionPath '$q' -ErrorAction Stop } catch { `$rc = 1 }"
    }) -join '; '
    $cmd = "`$rc = 0; $cmd"
    try {
        if ($isElevated) {
            $rc = & ([scriptblock]::Create("$cmd; `$rc"))
        } else {
            $p = Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command `"$cmd; exit `$rc`"" -Wait -PassThru -ErrorAction Stop
            $rc = $p.ExitCode
        }
    } catch {
        Write-Host "ERROR: elevation failed: $_" -ForegroundColor Red
        $rc = 1
    }
    if ($rc -eq 0) {
        Write-Host "  Removed the exclusions for: $($exclusionPaths -join ', ')" -ForegroundColor Gray
    } else {
        Write-Host "WARNING: not all Defender exclusions were removed (code $rc)." -ForegroundColor Yellow
    }
} else {
    # Inform the user that the Defender exclusion is still present (it's
    # harmless on its own, but full cleanup needs -Admin).
    $hasMaudeExclusion = $false
    try {
        $prefs = Get-MpPreference -ErrorAction Stop
        $newOsPath = Join-Path $env:LOCALAPPDATA "Maude\OS"
        $legacyPath = Join-Path $env:LOCALAPPDATA "Maude"
        if ($prefs.ExclusionPath -and (
              ($prefs.ExclusionPath -contains $newOsPath) -or
              ($prefs.ExclusionPath -contains $legacyPath))) {
            $hasMaudeExclusion = $true
        }
    } catch {
        # Defender not reachable (third-party AV, server SKU, etc.)
    }
    if ($hasMaudeExclusion) {
        Write-Host "`nNote: a Windows Defender exclusion for the Maude install path is still in place." -ForegroundColor Gray
        Write-Host "      Re-run with -Admin -IncludeTemplate to remove it as part of full cleanup." -ForegroundColor Gray
    }
}

Remove-BackupFolder
if (-not $script:DeleteBackupOk -and (Test-Path -LiteralPath $BackupFolder)) {
    Write-Host "`nYour backup is kept at $BackupFolder (a new sandbox restores from it; -DeleteBackup removes it)." -ForegroundColor Gray
}

Write-Host "`nMaude teardown complete." -ForegroundColor Cyan
