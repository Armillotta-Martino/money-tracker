"""Budgets: a monthly limit per category.

A budget is for a general category (all its specific ones) or one specific
category, in one currency, for the household or for one person:

- household: every movement of that category on the accounts the viewer can
  see (their own, the shared ones and the other person's personal ones);
- a person: the movements that are theirs (spent by them, or on their account
  with nobody else set), plus half of the shared ones.

Spending is counted like everywhere else (reports.summarize): money out of
the category minus refunds, converted at each movement's date; transfers
between own accounts and trading never count.

With *carry over*, what was left in the earlier months (since the budget's
start) is added to this month's limit, and what was overspent is taken off.

On the Overview each budget is a bar: green, amber when the spending runs
ahead of the month (more spent than the days gone allow), red over the limit.
"""

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Q

from . import reports
from .models import Budget, Transaction

OK, AHEAD, OVER = "ok", "ahead", "over"
# Amber only when ahead of the pace by more than this share of the limit, so a
# coffee on the 1st does not turn the bar amber.
TOLERANCE = Decimal("0.05")


def visible(user):
    """Budgets the user sees: the household ones and their own; the admin
    sees everybody's."""
    qs = Budget.objects.select_related("category", "category__parent", "person")
    return qs if user.is_staff else qs.filter(Q(person__isnull=True) | Q(person=user))


def can_edit(user, budget):
    return user.is_staff or budget.person_id in (None, user.id)


def _categories(budget):
    cat = budget.category
    return Q(category=cat) | Q(category__parent=cat)


def _month_start(d):
    return d.replace(day=1)


def _next_month(d):
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def spent_by_month(budget, user, start, end, convert=None):
    """{first day of month: spent} between start and end, in the budget's
    currency. Missing exchange rates leave a movement out (convert.missing)."""
    convert = convert or reports.Converter(budget.currency)
    txs = (Transaction.objects.visible_to(user)
           .filter(_categories(budget), date__gte=start, date__lte=end,
                   transfer_peer__isnull=True)
           .select_related("account", "category", "category__parent"))
    if budget.person_id:
        mine = Q(spent_by=budget.person) | Q(spent_by__isnull=True, account__owner=budget.person)
        txs = txs.filter(Q(shared_expense=True) | (Q(shared_expense=False) & mine))
    out = {}
    for tx in txs:
        if reports._is_excluded(tx.category):
            continue
        value = convert(tx.amount, tx.account.currency, tx.date)
        if value is None:
            continue
        if budget.person_id and tx.shared_expense:
            value = (value / 2).quantize(Decimal("0.01"))
        key = _month_start(tx.date)
        out[key] = out.get(key, Decimal("0")) - value
    return out


@dataclass
class Status:
    budget: object
    spent: Decimal
    limit: Decimal            # this month's limit, with what was carried over
    carried: Decimal          # + left from earlier months, − overspent
    pace: int                 # % of the month gone
    level: str                # OK, AHEAD or OVER
    missing_rates: list

    @property
    def left(self):
        return self.limit - self.spent

    @property
    def over(self):
        return self.spent - self.limit

    @property
    def percent(self):
        """Spent as % of the limit, for the bar (0–100)."""
        if self.limit <= 0:
            return 100 if self.spent > 0 else 0
        return max(0, min(100, int(self.spent * 100 / self.limit)))


def status(budget, user, today):
    """How the budget stands in the month of `today`."""
    month = _month_start(today)
    first = min(_month_start(budget.start), month) if budget.carry_over else month
    convert = reports.Converter(budget.currency)
    spent = spent_by_month(budget, user, first, today, convert)
    carried = Decimal("0")
    if budget.carry_over:
        m = _month_start(budget.start)
        while m < month:
            carried += budget.amount - spent.get(m, Decimal("0"))
            m = _next_month(m)
    limit = budget.amount + carried
    now = spent.get(month, Decimal("0"))
    days = calendar.monthrange(today.year, today.month)[1]
    gone = Decimal(today.day) / days
    if now > limit:
        level = OVER
    elif limit > 0 and now > limit * (gone + TOLERANCE):
        level = AHEAD
    else:
        level = OK
    return Status(budget=budget, spent=now, limit=limit, carried=carried,
                  pace=int(gone * 100), level=level, missing_rates=sorted(convert.missing))


def statuses(user, today):
    """Every budget the user sees, with how it stands this month: the ones in
    trouble first."""
    order = {OVER: 0, AHEAD: 1, OK: 2}
    found = [status(b, user, today) for b in visible(user) if b.start <= today]
    for s in found:
        s.editable = can_edit(user, s.budget)
    return sorted(found, key=lambda s: (order[s.level], -s.percent))
