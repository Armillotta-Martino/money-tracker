"""Self-check of the app (see ledger/health.py).

    python manage.py check_health            (cron every morning; deploy.sh after an update)
    python manage.py check_health --no-pages (only data checks, a few seconds)

Exit status 1 when there is a problem, so scripts can stop on it.
"""

from django.core.management.base import BaseCommand, CommandError

from ledger import health


class Command(BaseCommand):
    help = "Check the database, backups, downloads, translations, disk and every page."

    def add_arguments(self, parser):
        parser.add_argument("--no-pages", action="store_true",
                            help="Skip opening every page as every user")

    def handle(self, *args, no_pages=False, **o):
        from django.utils import translation
        report = health.run(pages=not no_pages)
        # The log is in English (opening the pages as each user switched the
        # language to theirs). The Overview shows it in the reader's language.
        translation.activate("en")
        problems = 0
        for r in report["results"]:
            text = health.describe(r["code"], r["values"])
            self.stdout.write(f"{r['status']:8} {r['code']:22} {text if r['status'] != 'ok' else ''}")
            problems += r["status"] == health.PROBLEM
        if problems:
            raise CommandError(f"{problems} problem(s) found.")
        self.stdout.write(self.style.SUCCESS("Self-check done."))
