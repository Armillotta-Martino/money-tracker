#!/bin/sh
# Update the app on the Raspberry Pi, checking everything first.
#
#   ./scripts/deploy.sh                 (from the project folder, Git Bash on Windows)
#
# 1. Django checks, missing migrations, translations.
# 2. The whole test suite (also: every page opens, Unix line endings…).
# 3. A backup of the database on the Pi.
# 4. Upload and rebuild the app (migrations apply at start).
# 5. The self-check on the Pi (check_health): every page as every user.
#
# Stops at the first failure: nothing is uploaded when a test fails.
# Settings (optional): DEPLOY_HOST (default mypi, an alias in ~/.ssh/config)
# and DEPLOY_DIR (default money, the folder in the Pi user's home).
set -eu
cd "$(dirname "$0")/.."

HOST="${DEPLOY_HOST:-mypi}"
DIR="${DEPLOY_DIR:-money}"
if [ -x .venv/Scripts/python.exe ]; then PY=.venv/Scripts/python.exe; else PY=.venv/bin/python; fi
export PYTHONIOENCODING=utf-8

step() { printf '\n== %s\n' "$1"; }

step "1/5 Checks"
$PY manage.py check
$PY manage.py makemigrations --check --dry-run
$PY scripts/translations.py --check
# (Unix line endings of the files run on the Pi: checked by the tests below.)

step "2/5 Tests"
# In parallel (8 processes): about 1.5 minutes instead of 7. DEPLOY_TEST_JOBS=1
# runs them one by one (to read a failure more easily).
$PY -W ignore manage.py test ledger --parallel "${DEPLOY_TEST_JOBS:-8}"

step "3/5 Backup on the Pi"
ssh "$HOST" "cd $DIR && docker compose exec -T app python manage.py backup_db"

step "4/5 Upload and rebuild"
ARCHIVE="${TMPDIR:-/tmp}/money-deploy.tgz"
tar --force-local -czf "$ARCHIVE" \
  --exclude=.venv --exclude=data --exclude=staticfiles --exclude=__pycache__ \
  --exclude=.claude --exclude=.git --exclude=test-media-tmp --exclude=.env.test \
  --exclude=.coverage --exclude=htmlcov --exclude='bank_emails*.json' .
scp -q "$ARCHIVE" "$HOST:/tmp/money-deploy.tgz"
ssh "$HOST" "cd $DIR && tar -xzf /tmp/money-deploy.tgz && rm /tmp/money-deploy.tgz \
  && chmod +x scripts/*.sh && docker compose up -d --build app"
rm -f "$ARCHIVE"

step "5/5 Self-check on the Pi"
ssh "$HOST" "cd $DIR && for i in \$(seq 1 30); do
    s=\$(docker compose ps app --format '{{.Status}}'); case \"\$s\" in *\(healthy\)*|*unhealthy*) break;; esac; sleep 5;
  done; echo \"app: \$s\"; docker compose exec -T app python manage.py check_health"

printf '\nDeployed.\n'
