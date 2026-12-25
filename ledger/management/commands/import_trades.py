"""Import the Fineco "Lista titoli" export (same as Net worth › Trades › Import).

    python manage.py import_trades "Lista Titoli.xlsx" --owner alex --account Fineco
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from ledger import trade_import
from ledger.importers.base import ParseError
from ledger.models import Account


class Command(BaseCommand):
    help = "Import trades from the Fineco securities list (Excel)."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--owner", default="alex")
        parser.add_argument("--account", default="Fineco")

    def handle(self, *args, file, owner, account, **o):
        try:
            user = get_user_model().objects.get(username=owner)
            acc = Account.objects.get(owner=user, name__iexact=account)
        except (get_user_model().DoesNotExist, Account.DoesNotExist) as e:
            raise CommandError(str(e))
        try:
            with open(file, "rb") as f:
                r = trade_import.import_file(f, user, acc)
        except (OSError, ParseError) as e:
            raise CommandError(str(e))
        self.stdout.write(f"New trades: {r.created} · already there: {r.skipped} · "
                          f"open trades closed: {r.closed}")
        if r.mismatches:
            for d, name, expected, held in r.mismatches:
                self.stdout.write(self.style.WARNING(
                    f"{d} {name}: Fineco shows {expected} lots, the app {held}"))
        elif r.checked:
            self.stdout.write(self.style.SUCCESS(
                f"Positions checked against {r.checked} dividend rows: all match."))
