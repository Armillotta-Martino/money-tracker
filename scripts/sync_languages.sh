#!/bin/sh
# Run on the Pi by cron every 5 minutes (see README).
# Builds the app texts of a language added on the Languages page (with the AI
# of .env), then restarts the app so it offers the language in Profile.
cd "$(dirname "$0")/.." || exit 1

# One run at a time (a build with the AI's free tier can take longer than 5 minutes).
exec 9>/tmp/money-sync-languages.lock
flock -n 9 || exit 0

OUT=$(docker compose exec -T app python manage.py build_language --pending 2>&1)
case "$OUT" in
  *"texts translated"*) echo "$(date) $OUT"; docker compose restart app ;;
esac
