"""Import trades from the Fineco securities list and pair them (FIFO).

Re-importing the same file, or a file that overlaps an earlier one, adds
nothing twice: a trade already in the app (same instrument, day, side,
quantity and price) is skipped. Afterwards the dividend rows, which carry the
number of lots held that day, are compared with the app's positions.
"""

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction as db

from . import trading
from .importers import fineco_titoli
from .models import Account, Instrument, Trade


@dataclass
class Result:
    created: int = 0
    skipped: int = 0
    closed: int = 0
    instruments_created: list = field(default_factory=list)
    checked: int = 0
    mismatches: list = field(default_factory=list)   # (date, instrument, file lots, app lots)


def _key(row, n):
    return (f"fineco-titoli:{row.date.isoformat()}:{row.title}:{row.side}:"
            f"{row.quantity.normalize()}:{row.price.normalize()}:{n}")


@db.atomic
def import_file(fileobj, user, account):
    account_ref, rows = fineco_titoli.parse(fileobj)
    if account_ref and account.bank_ref and account_ref not in account.bank_ref:
        raise fineco_titoli.ParseError(
            f"This list is for dossier {account_ref}, not for {account.name}.")
    result = Result()
    seen = Counter()
    touched = set()
    for row in rows:
        if not row.is_trade or not row.quantity:
            continue
        inst = Instrument.objects.filter(name=row.title).first()
        if inst is None:
            inst = Instrument.objects.create(name=row.title, kind=row.kind,
                                             currency=row.currency)
            result.instruments_created.append(row.title)
        ident = (row.date, row.title, row.side, row.quantity, row.price)
        seen[ident] += 1
        same = Trade.objects.filter(instrument=inst, account=account, date=row.date,
                                    side=row.side, quantity=row.quantity, price=row.price)
        if same.count() >= seen[ident]:
            result.skipped += 1
            continue
        Trade.objects.create(
            account=account, instrument=inst, date=row.date, value_date=row.value_date,
            side=row.side, quantity=row.quantity, price=row.price, fx_rate=row.fx_rate,
            counter_value_eur=row.counter_value_eur.quantize(Decimal("0.01")),
            margin_pct=inst.default_margin if inst.is_leveraged else None,
            source=_key(row, seen[ident]), created_by=user)
        result.created += 1
        touched.add(inst)
    for inst in touched:
        result.closed += trading.pair(inst, account)

    # Dividend rows tell how many lots were held at the start of that day
    # (before that day's trades).
    for row in rows:
        if row.description.lower().startswith("dividend") and row.quantity:
            inst = Instrument.objects.filter(name=row.title).first()
            if inst is None:
                continue
            held = sum((t.sign * t.quantity for t in
                        Trade.objects.filter(instrument=inst, account=account, date__lt=row.date)
                        if t.price), 0)
            result.checked += 1
            if abs(held) != row.quantity:
                result.mismatches.append((row.date, inst.name, row.quantity, held))
    return result


def broker_accounts(user):
    return Account.objects.usable_by(user).filter(is_active=True)
