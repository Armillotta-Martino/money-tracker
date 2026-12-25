"""Nightly backup of the SQLite database.

Uses SQLite's own backup API, which makes a consistent copy even while the
app is running. Keeps the last BACKUP_KEEP_DAYS copies.
"""

import sqlite3
from datetime import datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Copy the database to BACKUP_DIR and delete copies older than BACKUP_KEEP_DAYS."

    def handle(self, *args, **options):
        backup_dir = settings.BACKUP_DIR
        backup_dir.mkdir(parents=True, exist_ok=True)
        target = backup_dir / f"db-{datetime.now():%Y-%m-%d_%H%M}.sqlite3"

        src = sqlite3.connect(settings.DATABASES["default"]["NAME"])
        dst = sqlite3.connect(target)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()

        # Quick sanity check: the copy must open and pass SQLite's own check.
        check = sqlite3.connect(target)
        ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        check.close()
        if not ok:
            target.unlink(missing_ok=True)
            raise SystemExit(f"Backup failed the integrity check: {target}")

        cutoff = datetime.now() - timedelta(days=settings.BACKUP_KEEP_DAYS)
        removed = 0
        for old in backup_dir.glob("db-*.sqlite3"):
            if datetime.fromtimestamp(old.stat().st_mtime) < cutoff:
                old.unlink()
                removed += 1
        self.stdout.write(self.style.SUCCESS(f"Backup written: {target} (removed {removed} old)."))
