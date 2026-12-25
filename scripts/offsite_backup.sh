#!/usr/bin/env bash
# Copy the newest database backup to Google Drive, keeping the last few there.
#
# Runs on the Pi itself (not in the container), every night after backup_db:
#   45 2 * * *  cd /home/raspberry/money && ./scripts/offsite_backup.sh >> data/cron.log 2>&1
#
# It needs rclone with two remotes (README, "Off-site backup"): "gdrive" (the
# Google Drive) and "moneycrypt", an rclone *crypt* remote on top of it
# (gdrive:Money DB backup) that encrypts every file on the Pi before it leaves:
# Google only ever stores encrypted bytes. The script refuses a remote that
# does not encrypt. The result is written to data/offsite.json, which the
# morning self-check reads, so a failed or missing copy shows on the Overview.
#
# Settings (environment, optional):
#   OFFSITE_REMOTE  where the copies go   (default "moneycrypt:")
#   OFFSITE_KEEP    how many to keep there (default 5, one per night)
#   OFFSITE_PLAIN=1 allow a remote that does not encrypt (not recommended)

set -uo pipefail
cd "$(dirname "$0")/.."

REMOTE="${OFFSITE_REMOTE:-moneycrypt:}"
KEEP="${OFFSITE_KEEP:-5}"
STATUS="data/offsite.json"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }

at() {  # a file in $REMOTE ("moneycrypt:" + "x" or "gdrive:Folder" + "/x")
    case "$REMOTE" in *:) printf '%s%s' "$REMOTE" "$1" ;; *) printf '%s/%s' "$REMOTE" "$1" ;; esac
}

result() {  # ok file error
    printf '{"at": "%s", "ok": %s, "file": "%s", "error": "%s", "remote": "%s"}\n' \
        "$(stamp)" "$1" "$2" "$(printf %s "$3" | tr -d '"\\\n')" "$REMOTE" > "$STATUS"
}

fail() {
    echo "$(stamp) offsite backup FAILED: $1"
    result false "${NAME:-}" "$1"
    exit 1
}

command -v rclone >/dev/null || fail "rclone is not installed"
rclone listremotes 2>/dev/null | grep -qx "${REMOTE%%:*}:" \
    || fail "rclone has no remote called ${REMOTE%%:*} (run: rclone config)"
if [ "${OFFSITE_PLAIN:-0}" != 1 ]; then
    rclone config show "${REMOTE%%:*}" 2>/dev/null | grep -qx "type = crypt" \
        || fail "${REMOTE%%:*} does not encrypt: use a crypt remote (README, Off-site backup)"
fi

LATEST="$(ls -1t data/backups/db-*.sqlite3 2>/dev/null | head -1)"
[ -n "$LATEST" ] || fail "no backup in data/backups"
NAME="$(basename "$LATEST").gz"

gzip -c "$LATEST" > "$TMP/$NAME" || fail "could not compress $LATEST"
rclone copyto "$TMP/$NAME" "$(at "$NAME")" --retries 3 2>"$TMP/err" \
    || fail "upload: $(tail -1 "$TMP/err")"

# The copy must be there with the right size before older ones are removed.
SIZE_LOCAL="$(stat -c %s "$TMP/$NAME")"
SIZE_REMOTE="$(rclone lsf --format s "$(at "$NAME")" 2>/dev/null)"   # crypt: the size before encryption
[ "$SIZE_LOCAL" = "$SIZE_REMOTE" ] || fail "uploaded size $SIZE_REMOTE, expected $SIZE_LOCAL"

# Keep the newest $KEEP (names sort by date), delete the rest.
rclone lsf --files-only "$REMOTE" 2>/dev/null | grep -E '^db-.*\.sqlite3\.gz$' | sort \
    | head -n "-$KEEP" | while read -r old; do
        rclone deletefile "$(at "$old")" && echo "$(stamp) offsite: removed $old"
    done

result true "$NAME" ""
echo "$(stamp) offsite backup ok: $NAME ($SIZE_LOCAL bytes) -> $REMOTE"
