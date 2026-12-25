"""Pair new trades automatically (first in, first out).

The history from the Sheets keeps the pairing you made by hand. Every trade
added afterwards is paired here: a trade in the opposite direction closes the
oldest open trades of the same instrument in the same account. When it closes
only part of a trade, that trade is split in two (closed part + still open
part), so "open until closed_on" stays true for every row.
"""

from decimal import Decimal

from django.db import transaction as db

from .models import Trade


@db.atomic
def unpair(instrument, account, since):
    """Undo the pairing from `since` on, before a trade of that day or later is
    changed or deleted: openings closed on or after `since` are open again,
    and so are the closing trades of those days. Pairings closed before
    `since` stay as they are, and so do the lone buys the Sheets marked as
    paired. Rows split by an earlier pairing stay split (two lots of the same
    day pair exactly like one)."""
    qs = Trade.objects.filter(instrument=instrument, account=account)
    days = set(qs.filter(closed_on__gte=since).values_list("closed_on", flat=True))
    qs.filter(closed_on__gte=since).update(paired=False, closed_on=None)
    qs.filter(paired=True, closed_on__isnull=True, date__in=days).update(paired=False)


def _open_unpaired(instrument, account):
    return list(Trade.objects.filter(instrument=instrument, account=account, paired=False)
                .exclude(quantity=0).order_by("date", "id"))


@db.atomic
def pair(instrument, account):
    """Pair every unpaired trade of this instrument/account. Returns the number
    of trades that were closed."""
    closed = 0
    lots = []       # open unpaired trades, oldest first: [trade, remaining quantity]
    for trade in _open_unpaired(instrument, account):
        if instrument.is_leveraged and not trade.price:
            continue
        qty = trade.quantity
        while qty and lots and lots[0][0].side != trade.side:
            opening, remaining = lots[0]
            take = min(qty, remaining)
            if take < remaining:
                # Split the opening trade: the closed part becomes its own row.
                part = take / opening.quantity
                Trade.objects.create(
                    account=opening.account, instrument=opening.instrument, date=opening.date,
                    value_date=opening.value_date, side=opening.side, quantity=take,
                    price=opening.price, fx_rate=opening.fx_rate,
                    counter_value_eur=(opening.counter_value_eur * part).quantize(Decimal("0.01")),
                    margin_pct=opening.margin_pct, closed_on=trade.date, paired=True,
                    note=opening.note, source=f"{opening.source}:split" if opening.source else "",
                    created_by=opening.created_by)
                opening.counter_value_eur -= (opening.counter_value_eur * part).quantize(
                    Decimal("0.01"))
                opening.quantity = remaining - take
                opening.save(update_fields=["quantity", "counter_value_eur"])
                lots[0][1] = remaining - take
            else:
                opening.closed_on = trade.date
                opening.paired = True
                opening.save(update_fields=["closed_on", "paired"])
                lots.pop(0)
            closed += 1
            qty -= take
        if qty < trade.quantity:
            # The closing trade (or its closing part) is never open itself.
            if qty:
                part = qty / trade.quantity
                rest = Trade.objects.create(
                    account=trade.account, instrument=trade.instrument, date=trade.date,
                    value_date=trade.value_date, side=trade.side, quantity=qty,
                    price=trade.price, fx_rate=trade.fx_rate,
                    counter_value_eur=(trade.counter_value_eur * part).quantize(Decimal("0.01")),
                    margin_pct=trade.margin_pct, note=trade.note, created_by=trade.created_by)
                trade.counter_value_eur -= rest.counter_value_eur
                trade.quantity -= qty
                lots.append([rest, qty])
            trade.paired = True
            trade.save(update_fields=["paired", "quantity", "counter_value_eur"])
        else:
            lots.append([trade, trade.quantity])
    return closed
