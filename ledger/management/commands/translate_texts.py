"""Translate movement descriptions, notes and bank texts not translated yet
(descriptions and notes first: the bank's own text is extra).

    python manage.py translate_texts --limit 300      (cron, every 15 minutes)

Uses the AI of .env (ledger/ai.py) or else LibreTranslate (TRANSLATE_URL).
Each distinct text is translated once for every language in use; with the
AI, older LibreTranslate translations are made again. At the per-minute limit
(Groq free tier) the run waits a minute and goes on, for at most --minutes;
at the daily limit it stops (the next run continues).
"""

import time

from django.core.management.base import BaseCommand

from ledger import ai, translate
from ledger.models import Transaction


class Command(BaseCommand):
    help = ("Translate descriptions, notes and bank texts into every language in use "
            "(missing ones only).")

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=300, help="Texts per run")
        parser.add_argument("--minutes", type=float, default=10,
                            help="Longest run when waiting for the AI's rate limit")

    def handle(self, *args, limit, minutes=10, **o):
        if not translate.enabled():
            self.stdout.write("No translator configured (AI_PROVIDER/AI_API_KEY or TRANSLATE_URL).")
            return
        texts, seen, banks = [], set(), []
        rows = (Transaction.objects.order_by("-date")
                .values_list("description", "bank_description", "note"))
        for desc, bank, note in rows.iterator():
            for text in (desc or bank, note):
                text = (text or "").strip()
                if text and text not in seen:
                    seen.add(text)
                    texts.append(text)
            bank = (bank or "").strip()
            if desc and bank and bank != desc.strip():
                banks.append(bank)
        for text in banks:                                # after all the others
            if text not in seen:
                seen.add(text)
                texts.append(text)
        todo = set()
        for start in range(0, len(texts), 500):
            for items in translate.missing(texts[start:start + 500]).values():
                todo.update(items)
        todo = [t for t in texts if t in todo][:limit]     # newest first
        if not todo:
            self.stdout.write("Everything is translated.")
            return
        if ai.enabled():
            added = 0
            deadline = time.monotonic() + minutes * 60
            start = 0
            while start < len(todo):
                try:
                    added += translate.ensure_many(todo[start:start + translate.BATCH],
                                                   background=True)
                    start += translate.BATCH
                except ai.Reserved:
                    self.stdout.write("Stopping for today: the rest of the AI is kept "
                                      "for voice entry.")
                    break
                except ai.RateLimited as e:
                    if e.daily or time.monotonic() + 60 > deadline:
                        which = "of the day" if e.daily else "of the minute"
                        self.stdout.write(f"AI rate limit {which} reached: "
                                          "continuing on the next run.")
                        break
                    time.sleep(60)                 # the per-minute limit: wait and go on
                except ai.AIError as e:
                    self.stderr.write(f"AI translation failed: {e}")
                    break
            self.stdout.write(f"{len(todo)} texts checked, {added} translations added "
                              f"({ai.engine()}).")
            return
        added = 0
        for text in todo:
            n = translate.ensure(text)
            if n == 0:
                self.stderr.write("Translator not answering: stopping for now.")
                break
            added += n
        self.stdout.write(f"{len(todo)} texts checked, {added} translations added.")
