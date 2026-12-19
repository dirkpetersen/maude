#!/bin/bash
# enable-backup.sh - run as root inside the Maude WSL distro.
# Usage: enable-backup.sh <Windows folder>   or   enable-backup.sh --b64 <base64 of the Windows folder>
# Adds one drvfs line to /etc/fstab that mounts the Windows backup folder at /mnt/maude-backup (owner: the Maude
# user, mode 700), then mounts it. Idempotent: a second run leaves one line. The folder must hold the marker
# file .maude-backup-root (made by enable-backup.ps1 or setup-wsl-maude.ps1); maude-backup.py checks it.
# /etc/wsl.conf is not changed: automount and interop stay off.
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Run as root: wsl -d Maude -u root -e ..." >&2; exit 1; }
[ $# -ge 1 ] || { echo "Usage: enable-backup.sh <Windows folder>" >&2; exit 1; }
if [ "$1" = "--b64" ]; then WINPATH=$(printf '%s' "${2:-}" | base64 -d 2>/dev/null) || WINPATH=""; else WINPATH="$1"; fi
re='^[A-Za-z]:\\[^[:cntrl:]"<>|*?]+$'
[[ "$WINPATH" =~ $re ]] || { echo "Bad Windows folder '$WINPATH'" >&2; exit 1; }
DEFAULT_USER=$({ sed -n 's/^default *= *//p' /etc/wsl.conf 2>/dev/null | head -n 1; } || true)
[[ "$DEFAULT_USER" =~ ^[a-z][a-z0-9_-]{0,31}$ ]] || { echo "No valid [user] default= in /etc/wsl.conf" >&2; exit 1; }
UID_N=$(id -u "$DEFAULT_USER"); GID_N=$(id -g "$DEFAULT_USER")

MP=/mnt/maude-backup
mkdir -p "$MP"
# A backslash before three octal digits would be read as an fstab escape (\001): write those as \134. Spaces: \040.
src=$(printf '%s' "$WINPATH" | sed -E 's/\\([0-7]{3})/\\134\1/g')
src=${src// /\\040}
line=$(printf '%s %s drvfs defaults,uid=%s,gid=%s,umask=077 0 0' "$src" "$MP" "$UID_N" "$GID_N")
if ! grep -qxF "$line" /etc/fstab 2>/dev/null; then
  # Drop any stale line for this mount point (old path or options), then add ours.
  [ ! -f /etc/fstab ] || sed -i "\\#[[:space:]]$MP[[:space:]]#d" /etc/fstab
  printf '%s\n' "$line" >> /etc/fstab
fi
if mountpoint -q "$MP" || mount "$MP"; then
  echo "Backup folder mounted: $WINPATH -> $MP"
else
  echo "WARNING: could not mount $WINPATH at $MP now. It mounts at the next WSL start." >&2
fi
