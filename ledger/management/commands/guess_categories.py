"""AI category suggestions for movements without a category (guess.py).

    python manage.py guess_categories --limit 60      (cron, every 2 hours)

Newest first. Stops for today when the AI's daily allowance for background
work is used (voice entry keeps the rest).
"""

from django.core.management.base import BaseCommand

from ledger import ai, guess
from ledger.models import Transaction


class Command(BaseCommand):
    help = "Ask the AI for a category for movements without one (shown on Review)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, limit, **o):
        if not ai.enabled():
            self.stdout.write("No AI configured (AI_PROVIDER / AI_API_KEY).")
            return
        todo = list(guess.waiting(Transaction.objects.all())
                    .select_related("created_by").order_by("-date", "-id")[:limit])
        if not todo:
            self.stdout.write("Nothing to suggest.")
            return
        try:
            n = guess.make(todo, background=True)
        except ai.RateLimited as e:
            self.stdout.write(f"Stopped by the AI limit ({e}); the next run continues.")
            return
        self.stdout.write(f"{len(todo)} movements read, {n} suggestions stored.")
