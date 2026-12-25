"""Download the latest daily prices of the investments (run every day by cron).

    python manage.py fetch_prices                # since the last stored price
    python manage.py fetch_prices --since 2025-01-01
"""

from datetime import date

from django.core.management.base import BaseCommand

from ledger import prices


class Command(BaseCommand):
    help = "Download daily prices from Yahoo Finance for the instruments with trades."

    def add_arguments(self, parser):
        parser.add_argument("--since", type=date.fromisoformat, default=None)

    def handle(self, *args, since, **o):
        failed = 0
        for inst in prices.instruments_to_update():
            try:
                n = prices.update(inst, start=since)
            except prices.PriceError as e:
                failed += 1
                self.stderr.write(f"{inst.name}: {e}")
                continue
            self.stdout.write(f"{inst.name} ({inst.price_symbol}): {n} prices")
        if failed:
            self.stderr.write(self.style.WARNING(f"{failed} instruments failed."))
