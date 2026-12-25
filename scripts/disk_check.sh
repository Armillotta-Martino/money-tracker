#!/usr/bin/env bash
# Look for signs that the Pi's SD card (or disk) is failing.
#
# Runs on the Pi itself (not in the container: it reads the kernel log), every
# morning just before the self-check:
#   55 6 * * *  cd /home/raspberry/money && ./scripts/disk_check.sh >> data/cron.log 2>&1
#
# SD cards give no health numbers (no SMART), but a dying card shows itself:
# read / write errors in the kernel log, and Linux switching the disk to
# read-only to protect it. The result goes to data/disk.json, which the
# self-check (ledger/health.py, check_disk_health) turns into a warning on
# the Overview page. Also recorded: how much is written a day (wear), the
# card's name and when it was made.

set -uo pipefail
cd "$(dirname "$0")/.."

STATUS="data/disk.json"
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
clean() { tr -d '"\\\n' | cut -c1-200; }

# Errors of the last 24 hours (the user is in the "adm" group: no sudo needed).
PATTERN='mmc[0-9]+:.*(error|timeout|timed out)|mmcblk[0-9].*error|I/O error|EXT4-fs (error|warning)|remount.*read-only|Remounting filesystem read-only|Buffer I/O error'
LINES="$(journalctl -k --since "-24h" --no-pager -q -o short 2>/dev/null | grep -E -i "$PATTERN")"
ERRORS="$(printf '%s' "$LINES" | grep -c . || true)"
LAST="$(printf '%s' "$LINES" | tail -1 | clean)"

case "$(findmnt -no OPTIONS / 2>/dev/null)" in ro,*|ro) READONLY=true ;; *) READONLY=false ;; esac

# The disk under / (mmcblk0 for the SD card), its card data and writes since boot.
DISK="$(lsblk -no pkname "$(findmnt -no SOURCE /)" 2>/dev/null | head -1)"
DISK="${DISK:-mmcblk0}"
CARD="$(cat "/sys/block/$DISK/device/name" 2>/dev/null | clean)"
MADE="$(cat "/sys/block/$DISK/device/date" 2>/dev/null | clean)"
SECTORS="$(awk '{print $7}' "/sys/block/$DISK/stat" 2>/dev/null)"
UP="$(awk '{print int($1)}' /proc/uptime)"
GB_DAY="$(awk -v s="${SECTORS:-0}" -v u="$UP" 'BEGIN { if (u > 0) printf "%.1f", s * 512 / 1e9 / (u / 86400); else print 0 }')"

printf '{"at": "%s", "disk": "%s", "card": "%s", "made": "%s", "errors": %s, "last": "%s", "readonly": %s, "written_gb_day": %s}\n' \
    "$(stamp)" "$DISK" "$CARD" "$MADE" "${ERRORS:-0}" "$LAST" "$READONLY" "$GB_DAY" > "$STATUS"
echo "$(stamp) disk check: $DISK, ${ERRORS:-0} errors in 24 h, read-only $READONLY, ${GB_DAY} GB written a day"
