"""The monthly checklist: payments that should happen, files to import.

Expected payments (ExpectedPayment): rent before the 16th, a subscription,
the salary. For a month, a payment is

- PAID when a movement on its account, in that calendar month, goes the
  right way (out / in), has the amount within the tolerance (10% by default)
  and, when set, the words in the bank text and the category;
- DIFFERENT when the words or the category match but the amount does not
  (the rent went up?);
- UPCOMING before its day;
- WAITING after its day when the account's statements are not imported up
  to that day yet: the payment may be there, the app cannot know;
- LATE after its day with the statements imported: red on the Overview;
- TICKED when marked done by hand (ChecklistTick): paid in cash, from
  another account... The app's own match wins when there is one.

A movement found for a payment that is not it (another payment of the same
amount, a refund...) can be set aside (*Not this one*,
ExpectedPayment.not_matches): the payment no longer sees it and looks for
another one; Undo gives the month's set-aside movements back.

From / until months let a payment change (a new house, a new rent day): end
the old one, add the new one.

Files to import: every account with *Statement to import* set (Accounts ›
account) should be imported up to the end of the last finished month,
quarter or year. "Imported up to" is the end of the last statement confirmed
(its period), or the last imported movement. *Nothing to import* ticks an
account up to the date due (an account not used for months, like Hype):
it counts as imported up to there, and Undo takes it back.
"""

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Max, Q

from .models import Account, ChecklistTick, ExpectedPayment, ImportBatch, Transaction

PAID, DIFFERENT, UPCOMING, WAITING, LATE = "paid", "different", "upcoming", "waiting", "late"
TICKED = "ticked"
OK, MISSING = "ok", "missing"


def month_start(d):
    return d.replace(day=1)


def month_end(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def add_months(d, n):
    m = d.year * 12 + d.month - 1 + n
    return date(m // 12, m % 12 + 1, 1)


def imported_until(account):
    """The last day the account's imported statements cover (None: never)."""
    batch = (ImportBatch.objects.filter(account=account, status=ImportBatch.CONFIRMED)
             .aggregate(d=Max("period_end"))["d"])
    moved = (Transaction.objects.filter(account=account, import_batch__isnull=False)
             .aggregate(d=Max("date"))["d"])
    found = [d for d in (batch, moved) if d]
    return max(found) if found else None


# ---------------------------------------------------------------------------
# Expected payments

def visible_payments(user):
    """Expected payments on the accounts the user can see."""
    return (ExpectedPayment.objects.filter(account__in=Account.objects.visible_to(user))
            .select_related("account", "category").prefetch_related("ticks", "not_matches"))


def can_edit(user, payment):
    return user.is_staff or Account.objects.usable_by(user).filter(pk=payment.account_id).exists()


def can_tick_account(user, account):
    return user.is_staff or Account.objects.usable_by(user).filter(pk=account.pk).exists()


def tick_payment(user, payment, month):
    ChecklistTick.objects.get_or_create(payment=payment, month=month_start(month),
                                        defaults={"ticked_by": user})


def untick_payment(payment, month):
    ChecklistTick.objects.filter(payment=payment, month=month_start(month)).delete()


def set_aside(payment, movement):
    """*Not this one*: the payment stops matching `movement`."""
    payment.not_matches.add(movement)


def take_back(payment, month):
    """Undo *Not this one* for the movements of `month`."""
    month = month_start(month)
    payment.not_matches.remove(*[t for t in payment.not_matches.all()
                                 if month <= t.date <= month_end(month)])


def tick_account(user, account, until):
    ChecklistTick.objects.get_or_create(account=account, month=until,
                                        defaults={"ticked_by": user})


def untick_account(account):
    """Take back the latest *Nothing to import*."""
    last = ChecklistTick.objects.filter(account=account).order_by("-month").first()
    if last:
        last.delete()


def ticked_until(account):
    return (ChecklistTick.objects.filter(account=account).aggregate(d=Max("month"))["d"])


def active_in(payment, month):
    return (month_start(payment.start) <= month
            and (payment.end is None or month_start(payment.end) >= month))


def due_date(payment, month):
    return month.replace(day=min(payment.due_day, calendar.monthrange(month.year, month.month)[1]))


def _candidates(payment, month):
    sign = Q(amount__lt=0) if payment.direction == ExpectedPayment.OUT else Q(amount__gt=0)
    qs = Transaction.objects.filter(sign, account=payment.account,
                                    date__gte=month, date__lte=month_end(month))
    if payment.match_text:
        words = payment.match_text.strip()
        qs = qs.filter(Q(bank_description__icontains=words) | Q(description__icontains=words))
    if payment.category_id:
        qs = qs.filter(Q(category_id=payment.category_id)
                       | Q(category__parent_id=payment.category_id))
    aside = {t.pk for t in payment.not_matches.all()}
    return [t for t in qs.order_by("date", "id") if t.pk not in aside]


def _within(payment, amount):
    margin = payment.amount * Decimal(payment.tolerance) / 100
    return payment.amount - margin <= abs(amount) <= payment.amount + margin


@dataclass
class PaymentStatus:
    payment: object
    month: date
    due: date
    state: str
    movement: object = None          # the matching movement (or the different one)
    imported_until: object = None
    tick: object = None              # ChecklistTick, when marked done by hand
    set_aside: list = field(default_factory=list)   # movements said to be not it

    @property
    def needs_attention(self):
        return self.state in (LATE, DIFFERENT)

    @property
    def done(self):
        return self.state in (PAID, TICKED)


def payment_status(payment, month, today, until=None):
    """How `payment` stands in `month` (first day of it), seen on `today`."""
    s = _status(payment, month, today, until)
    s.set_aside = sorted((t for t in payment.not_matches.all()
                          if month <= t.date <= month_end(month)), key=lambda t: t.date)
    return s


def _status(payment, month, today, until):
    due = due_date(payment, month)
    found = _candidates(payment, month)
    paid = next((t for t in found if _within(payment, t.amount)), None)
    if paid:
        return PaymentStatus(payment, month, due, PAID, paid)
    tick = next((t for t in payment.ticks.all() if t.month == month), None)
    if tick:
        return PaymentStatus(payment, month, due, TICKED, tick=tick)
    if found and (payment.match_text or payment.category_id):
        return PaymentStatus(payment, month, due, DIFFERENT, found[0])
    if today <= due:
        return PaymentStatus(payment, month, due, UPCOMING)
    until = until if until is not None else imported_until(payment.account)
    if until is None or until < min(due, today):
        return PaymentStatus(payment, month, due, WAITING, imported_until=until)
    return PaymentStatus(payment, month, due, LATE, imported_until=until)


def payments(user, month, today):
    """The expected payments of `month` the user can see, by due day."""
    until = {}
    out = []
    for p in visible_payments(user):
        if not active_in(p, month):
            continue
        if p.account_id not in until:
            until[p.account_id] = imported_until(p.account)
        out.append(payment_status(p, month, today, until[p.account_id]))
    for s in out:
        s.editable = can_edit(user, s.payment)
    return sorted(out, key=lambda s: (s.due, s.payment.name))


# ---------------------------------------------------------------------------
# Files to import

def period_due(every, today):
    """Last day that should be imported by `today`: end of the last finished
    month, quarter or year."""
    if every == Account.MONTH:
        return month_start(today) - timedelta(days=1)
    if every == Account.QUARTER:
        first = date(today.year, (today.month - 1) // 3 * 3 + 1, 1)
        return first - timedelta(days=1)
    if every == Account.YEAR:
        return date(today.year - 1, 12, 31)
    return None


@dataclass
class FileStatus:
    account: object
    state: str
    due: date
    imported_until: object
    file_label: str = ""             # the kind of file imported last time
    last_import: object = None       # when it was imported
    months: list = field(default_factory=list)   # missing months (first days)
    ticked_until: object = None      # *Nothing to import* up to this day
    editable: bool = False           # the user may tick it

    @property
    def needs_attention(self):
        return self.state == MISSING


def files(user, today):
    """The accounts whose statements the user imports, and what is missing."""
    from .importers import PARSER_LABELS
    out = []
    accounts = (Account.objects.visible_to(user).filter(is_active=True)
                .exclude(statement_every=""))
    for acc in accounts:
        due = period_due(acc.statement_every, today)
        imported = imported_until(acc)
        ticked = ticked_until(acc)
        if not ticked or (imported and ticked <= imported):
            ticked = None                 # a tick before the last import: not needed
        until = ticked or imported        # covered up to
        last = (ImportBatch.objects.filter(account=acc, status=ImportBatch.CONFIRMED)
                .order_by("-confirmed_at", "-created_at").first())
        state = OK if until is not None and until >= due else MISSING
        months = []
        if state == MISSING:
            m = add_months(month_start(until), 1) if until and until == month_end(until) else (
                month_start(until) if until else month_start(due))
            while m <= due and len(months) < 24:
                months.append(m)
                m = add_months(m, 1)
        out.append(FileStatus(
            account=acc, state=state, due=due, imported_until=imported,
            file_label=PARSER_LABELS.get(last.parser, last.parser) if last else "",
            last_import=(last.confirmed_at or last.created_at) if last else None,
            months=months, ticked_until=ticked, editable=can_tick_account(user, acc)))
    return sorted(out, key=lambda f: (f.state != MISSING, f.account.sort_order, f.account.name))
