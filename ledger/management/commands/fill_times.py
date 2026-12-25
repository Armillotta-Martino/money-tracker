"""Add the time of day to movements imported before times were kept.

Reads again the statement files stored with each confirmed import (KBank,
Krungsri, SCB print the time) and gives the time to the movements of the
same lines (same fingerprint) that have none. Nothing else changes. A file
protected by a password (never stored) is skipped: open that import on the
Import page and use "Add the times" with the password.

    python manage.py fill_times            # do it
    python manage.py fill_times --dry-run  # only count
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from ledger.importing import TIMED_PARSERS, ImportRejected, NeedsPassword, add_times
from ledger.models import ImportBatch


class Command(BaseCommand):
    help = "Add the time of day to imported movements, from the stored statement files."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count, change nothing.")

    def handle(self, *args, dry_run=False, **options):
        filled = read = locked = unreadable = 0
        batches = (ImportBatch.objects.filter(status=ImportBatch.CONFIRMED, parser__in=TIMED_PARSERS)
                   .select_related("account").order_by("pk"))
        for batch in batches:
            with transaction.atomic():
                try:
                    n = add_times(batch)
                except NeedsPassword:
                    locked += 1
                    continue
                except ImportRejected:
                    unreadable += 1
                    continue
                if dry_run:
                    transaction.set_rollback(True)
            read += 1
            filled += n
        verb = "would get" if dry_run else "got"
        self.stdout.write(f"{read} files read, {filled} movements {verb} their time; "
                          f"{locked} files need a password, {unreadable} could not be read.")
