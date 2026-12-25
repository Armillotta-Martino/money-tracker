"""Running balance of an account after each movement (Review page).

For every movement shown: the account balance right after it, counting
movements in date order (and, on the same day, in the order they were
entered), from the account's opening balance. Two figures:

    total      every movement
    confirmed  only the movements with the confirmed mark (the rows already
               checked against the bank), so it can be compared with a
               statement while reviewing

In the account's own currency.
"""

from collections import defaultdict
from decimal import Decimal

from .models import Account, Transaction


def running(rows):
    """{transaction id: (total, confirmed)} for the movements in `rows`."""
    rows = list(rows)
    if not rows:
        return {}
    wanted = defaultdict(set)
    last = {}
    for t in rows:
        wanted[t.account_id].add(t.pk)
        last[t.account_id] = max(last.get(t.account_id, t.date), t.date)
    openings = dict(Account.objects.filter(pk__in=wanted).values_list("pk", "opening_balance"))
    result = {}
    for account_id, ids in wanted.items():
        total = confirmed = openings.get(account_id) or Decimal("0")
        movements = (Transaction.objects.filter(account_id=account_id, date__lte=last[account_id])
                     .order_by("date", "id").values_list("id", "amount", "confirmed"))
        for pk, amount, is_confirmed in movements.iterator(chunk_size=2000):
            total += amount
            if is_confirmed:
                confirmed += amount
            if pk in ids:
                result[pk] = (total, confirmed)
    return result
