"""Import the Google Sheets history and check it against the Recaps.

    python manage.py import_sheets "path/to/Inputs" --owner alex
    python manage.py import_sheets "path/to/Inputs" --owner alex --dry-run

The folder holds "YYYY - Inputs.xlsx" (the movements) and
"YYYY - Inputs Recap.xlsx" (used only for the check). Safe to run again.
Fetch the exchange rates first (fetch_fx --since 2018-01-01): Thai baht rows
are converted to EUR for the check.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db

from ledger import history


class DryRun(Exception):
    pass


class Command(BaseCommand):
    help = "Import the Google Sheets history (YYYY - Inputs.xlsx) and check it."

    def add_arguments(self, parser):
        parser.add_argument("folder")
        parser.add_argument("--owner", default="alex",
                            help="User who owns the accounts (default: alex)")
        parser.add_argument("--dry-run", action="store_true",
                            help="Show what would happen, change nothing")
        parser.add_argument("--max-differences", type=int, default=40)

    def handle(self, *args, folder, owner, dry_run, max_differences, **o):
        try:
            user = get_user_model().objects.get(username=owner)
        except get_user_model().DoesNotExist:
            raise CommandError(f"No user '{owner}'. Run create_household first.")
        rows, problems, recaps = history.read_folder(folder)
        if not rows:
            raise CommandError(f"No 'YYYY - Inputs.xlsx' files in {folder}")
        years = sorted({r.year for r in rows})
        self.stdout.write(f"Read {len(rows)} rows, {years[0]}–{years[-1]}.")

        try:
            with db.atomic():
                result = history.import_rows(rows, user)
                diffs = history.check(user, recaps, {r.account for r in rows})
                if dry_run:
                    raise DryRun
        except DryRun:
            self.stdout.write(self.style.WARNING("Dry run: nothing was saved."))

        w = self.stdout.write
        w(f"New: {result.created} · joined to movements already in the app: "
          f"{result.joined} · already imported: {result.skipped}")
        for label, items in (("Accounts created", result.accounts_created),
                             ("Opening balance moved", result.openings_changed),
                             ("Categories created", result.categories_created)):
            for item in items:
                w(f"{label}: {item}")
        for p in problems + result.problems:
            w(self.style.WARNING(p))

        if not diffs:
            w(self.style.SUCCESS("Check: every category and balance matches the Recaps."))
        else:
            w(self.style.WARNING(f"Check: {len(diffs)} differences with the Recaps:"))
            for d in diffs[:max_differences]:
                w(f"  {d}")
            if len(diffs) > max_differences:
                w(f"  … and {len(diffs) - max_differences} more")
