"""Import trades, prices, splits, capital gain report and depreciating assets
from the Google Sheets, then compare the net worth month by month.

    python manage.py import_investments "path/to/Financial tracking" --owner alex

Run import_sheets first (the bank movements). Safe to run again.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db

from ledger import investments_import


class DryRun(Exception):
    pass


class Command(BaseCommand):
    help = "Import investments and assets from the Sheets and check the net worth."

    def add_arguments(self, parser):
        parser.add_argument("folder", help="The 'Financial tracking' folder")
        parser.add_argument("--owner", default="alex")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--max-differences", type=int, default=40)

    def handle(self, *args, folder, owner, dry_run, max_differences, **o):
        try:
            user = get_user_model().objects.get(username=owner)
        except get_user_model().DoesNotExist:
            raise CommandError(f"No user '{owner}'.")
        try:
            with db.atomic():
                result, expected = investments_import.import_folder(folder, user)
                diffs = investments_import.check(user, expected)
                if dry_run:
                    raise DryRun
        except DryRun:
            self.stdout.write(self.style.WARNING("Dry run: nothing was saved."))
        w = self.stdout.write
        w(f"Instruments: {result.instruments} · trades: {result.trades} · prices: "
          f"{result.prices} · splits: {result.splits} · capital gain lines: {result.gains} · "
          f"assets: {result.assets}")
        for p in result.problems:
            w(self.style.WARNING(p))
        if not diffs:
            w(self.style.SUCCESS(f"Check: net worth matches the sheet in all "
                                 f"{len(expected)} months."))
        else:
            w(self.style.WARNING(f"Check: {len(diffs)} of {len(expected)} months differ:"))
            for d in diffs[:max_differences]:
                w(f"  {d}")
            if len(diffs) > max_differences:
                w(f"  … and {len(diffs) - max_differences} more")
