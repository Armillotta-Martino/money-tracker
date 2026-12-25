"""Download daily ECB exchange rates (base EUR) from Frankfurter and store them.

Run once a day (cron). Each active currency continues after its last stored
day; a currency added later gets its whole history (from 2018) the first time.
"""

from datetime import date

from django.core.management.base import BaseCommand

from ledger import currencies
from ledger.models import Currency


class Command(BaseCommand):
    help = "Download EUR exchange rates for the active currencies with ECB rates."

    def add_arguments(self, parser):
        parser.add_argument("--since", type=date.fromisoformat,
                            help="First date to download (YYYY-MM-DD) for every currency.")

    def handle(self, *args, since=None, **options):
        total = 0
        for cur in Currency.objects.filter(active=True, ecb=True).exclude(code="EUR"):
            n = currencies.download(cur.code, since=since)
            total += n
            if n:
                self.stdout.write(f"{cur.code}: {n} new rates")
        self.stdout.write(self.style.SUCCESS(
            f"Stored {total} new rates." if total else "Already up to date."))
        # Interest rates used to estimate CFD overnight financing.
        from ledger.overnight import download_all
        download_all(log=self.stdout.write)
