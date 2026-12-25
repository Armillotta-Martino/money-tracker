"""Translate the whole app into a language the admin added (Languages page).

    python manage.py build_language de          (run by scripts/sync_languages.sh)
    python manage.py build_language --pending   (every language still waiting)
"""

from django.core.management.base import BaseCommand, CommandError

from ledger import languages, translate


class Command(BaseCommand):
    help = "Build the texts of an added language with the translator."

    def add_arguments(self, parser):
        parser.add_argument("code", nargs="?")
        parser.add_argument("--pending", action="store_true")
        parser.add_argument("--list", action="store_true",
                            help="Print the languages the translator should load")

    def handle(self, *args, code=None, pending=False, list=False, **o):
        if list:
            self.stdout.write(",".join(languages.translator_languages()))
            return
        if not translate.enabled():
            raise CommandError("No translator configured (AI_API_KEY or TRANSLATE_URL).")
        codes = ([i["code"] for i in languages.added() if i.get("status") != "ready"]
                 if pending else [code])
        if not codes or codes == [None]:
            self.stdout.write("Nothing to build.")
            return
        for c in codes:
            if not languages.translator_ready(c):
                self.stdout.write(f"{c}: the translator is still loading it; try again later.")
                continue
            languages.set_status(c, "building")
            languages.build(c, log=self.stdout.write)
