"""Estimate of the taxes to pay (Net worth › Taxes).

Work income, Italian "regime forfettario" (cash basis: what was received in
the calendar year counts):

    taxable  = income received x coefficient            e.g. 30,000 x 78% = 23,400
    INPS     = taxable x INPS %                          23,400 x 26.07% = 6,100.38
    tax      = (taxable - INPS paid in the year) x substitute tax %

The INPS deducted is the INPS *paid* during the year (cash basis, as the
tax return does): the balance of the year before plus the advances for this
year, both from the earlier years' INPS. The first year pays none, so its
tax is on the whole taxable. Income is money in on the person's own accounts
under their "work income" categories, converted to EUR at each day's rate.

What is paid in a calendar year (as Fiscozen shows it), cash basis with
the "historical" advance payments:

    due in Y = balance of Y-1 + advances for Y
    advances for Y, until their 30 November deadline from Y's own income so
    far (the "previsionale" way: no work, no advances; they grow with each
    payment received), after it from the year before (what the accountant
    asks by default):
        substitute tax: 100% of tax(Y-1); none up to 51.65 €, all in November
                        up to 257.52 €, else 50% by 30 June and 50% by 30 November
                        (the forfettari pay half and half, like the ISA subjects)
        INPS:           80% of INPS(Y-1), 40% by 30 June and 40% by 30 November
    balance of Y-1 = tax(Y-1) + INPS(Y-1) - the advances for Y-1 (from Y-2)
                     (paid by 30 June)

The first year of an activity has no advances, so the next year pays the
whole first year and the advances together. Payments already made are the
money out in the year under the "tax payment categories" (the F24s). The
amounts the accountant gives for a year (TaxYearFigures) replace the
estimate of that year.

Investments are estimated by networth (capital gain tax on the open profit and
the realised gains not yet charged) and the overnight cost of open positions.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db.models import Q

from . import fx
from .models import Account, TaxSettings, TaxYearFigures, Transaction

ZERO = Decimal("0")
CENT = Decimal("0.01")


@dataclass
class WorkTax:
    year: int
    income: Decimal = ZERO          # EUR received
    taxable: Decimal = ZERO
    inps: Decimal = ZERO
    inps_deducted: Decimal = ZERO   # INPS paid during the year, off the tax base
    tax: Decimal = ZERO
    missing: set = field(default_factory=set)   # currencies without a rate
    months: list = field(default_factory=lambda: [ZERO] * 12)   # EUR received per month
    items: list = field(default_factory=list)   # (transaction, EUR) counted, newest first

    @property
    def total(self):
        return self.inps + self.tax


def settings_for(user):
    obj, _new = TaxSettings.objects.get_or_create(user=user)
    return obj


def work_tax(user, year, until=None, force=False):
    """WorkTax of `user` for the income received in `year` (up to `until`),
    or None when their work taxes are switched off (`force`: compute anyway,
    for the Work taxes page before switching on)."""
    conf = settings_for(user)
    if not conf.enabled and not force:
        return None
    result = _income(user, conf, year, until)
    result.inps_deducted = _inps_paid(user, conf, year, until or date.today())
    result.tax = (max(result.taxable - result.inps_deducted, ZERO)
                  * conf.tax_rate_pct / 100).quantize(CENT)
    return result


def progressive(year, today):
    """True while the advances of `year` are still to come (up to the 30
    November deadline): they follow that year's own income so far, the
    "previsionale" way, so a year without work has none. After it they are
    the ones from the year before, as the accountant asks by default."""
    return today <= date(year, 11, 30)


def _first_year(conf, year):
    return bool(conf.start_year) and year <= conf.start_year


def _inps_advance(user, conf, year, today):
    """INPS advances for `year` (80%), from its own income while progressive."""
    if _first_year(conf, year):
        return ZERO
    basis = (_income(user, conf, year, today) if progressive(year, today)
             else _income(user, conf, year - 1))
    return basis.inps * INPS_ADVANCE


def _inps_paid(user, conf, year, today):
    """INPS paid during `year`: balance of the year before (its INPS minus its
    advances) + the advances for this year."""
    before = _income(user, conf, year - 1).inps
    return (max(before - _inps_advance(user, conf, year - 1, today), ZERO)
            + _inps_advance(user, conf, year, today)).quantize(CENT)


def advances_for(user, conf, year, today):
    """(June, November) advances for `year`: none the first year; from the
    year's own income while progressive, else from the year before."""
    if _first_year(conf, year):
        return ZERO, ZERO
    if progressive(year, today):
        basis = work_tax(user, year, until=today, force=True)
    else:
        basis = work_tax(user, year - 1, until=today, force=True)
    return _advances(basis.tax, basis.inps)


def _income(user, conf, year, until=None):
    """WorkTax with income, taxable and INPS (no tax yet)."""
    cats = list(conf.work_categories.values_list("pk", flat=True))
    result = WorkTax(year=year)
    if not cats or (conf.start_year and year < conf.start_year):
        return result                   # before the activity: an employee's salary
    end = min(until or date(year, 12, 31), date(year, 12, 31))
    txs = (Transaction.objects
           .filter(account__in=Account.objects.filter(owner=user), amount__gt=0,
                   date__gte=date(year, 1, 1), date__lte=end)
           .filter(Q(category_id__in=cats) | Q(category__parent_id__in=cats))
           .select_related("account", "category", "category__parent")
           .order_by("-date", "-id"))
    for tx in txs:
        try:
            eur = fx.convert(tx.amount, tx.account.currency, "EUR", tx.date)
        except fx.RateNotFound:
            result.missing.add(tx.account.currency)
            continue
        result.income += eur
        result.months[tx.date.month - 1] += eur
        result.items.append((tx, eur))
    result.income = result.income.quantize(CENT)
    result.taxable = (result.income * conf.coefficient_pct / 100).quantize(CENT)
    result.inps = (result.taxable * conf.inps_pct / 100).quantize(CENT)
    return result


# ---------------------------------------------------------------------------
# What has to be paid in a calendar year

TAX_ADVANCE_MIN = Decimal("51.65")      # up to this: no advance
TAX_ADVANCE_ONE = Decimal("257.52")     # up to this: one advance in November
INPS_ADVANCE = Decimal("0.80")


def _advances(tax, inps):
    """(June, November) advances for a year, from the year before's tax and INPS."""
    june = nov = ZERO
    if tax > TAX_ADVANCE_ONE:
        june = nov = tax / 2
    elif tax > TAX_ADVANCE_MIN:
        nov = tax
    inps_adv = inps * INPS_ADVANCE
    june += inps_adv / 2
    nov += inps_adv / 2
    return june.quantize(CENT), nov.quantize(CENT)


@dataclass
class YearDue:
    year: int
    basis: WorkTax                  # the year before, whose income sets the figures
    balance: Decimal = ZERO         # balance of the year before (by 30 June)
    advance_june: Decimal = ZERO
    advance_nov: Decimal = ZERO
    paid: Decimal = ZERO            # F24s paid in the year (money out, positive)
    payments: list = field(default_factory=list)   # those movements, newest first
    estimated_basis: bool = False   # the year before is not over: income so far
    progressive: bool = False       # advances from this year's own income so far
    usual_june: Decimal = ZERO      # the advances from the year before, as the
    usual_nov: Decimal = ZERO       # accountant asks them by default
    from_accountant: bool = False   # the amounts were typed in (TaxYearFigures)
    figures: object = None

    @property
    def june(self):
        return self.balance + self.advance_june

    @property
    def total(self):
        return self.balance + self.advance_june + self.advance_nov

    @property
    def left(self):
        return max(self.total - self.paid, ZERO)

    @property
    def usual_total(self):
        """The total with the usual advances (from the year before)."""
        return self.balance + self.usual_june + self.usual_nov

    @property
    def usual_left(self):
        return max(self.usual_total - self.paid, ZERO)


def due_in(user, year, today=None, force=False):
    """YearDue: the work taxes to pay during `year` (balance of the year
    before + advances for this one), and what was paid so far. None when the
    person's work taxes are off (`force`: anyway)."""
    conf = settings_for(user)
    if not conf.enabled and not force:
        return None
    today = today or date.today()
    before = work_tax(user, year - 1, until=today, force=True)
    result = YearDue(year=year, basis=before, estimated_basis=today < date(year, 1, 1))
    typed = {f.year: f for f in TaxYearFigures.objects.filter(user=user, year__in=[year - 1, year])}
    last = typed.get(year - 1)
    if last and last.advance_june is not None and last.advance_nov is not None:
        paid_before = last.advance_june + last.advance_nov     # what was really asked
    else:
        paid_before = sum(advances_for(user, conf, year - 1, today))
    result.balance = max(before.total - paid_before, ZERO)
    result.advance_june, result.advance_nov = advances_for(user, conf, year, today)
    result.progressive = progressive(year, today) and not _first_year(conf, year)
    if not _first_year(conf, year):
        result.usual_june, result.usual_nov = _advances(before.tax, before.inps)
    mine = typed.get(year)
    if mine:
        result.figures = mine
        for name in ("balance", "advance_june", "advance_nov"):
            if getattr(mine, name) is not None:
                setattr(result, name, getattr(mine, name))
                result.from_accountant = True
    cats = list(conf.payment_categories.values_list("pk", flat=True))
    if cats:
        end = min(today, date(year, 12, 31))
        txs = (Transaction.objects
               .filter(account__in=Account.objects.filter(owner=user), amount__lt=0,
                       date__gte=date(year, 1, 1), date__lte=end)
               .filter(Q(category_id__in=cats) | Q(category__parent_id__in=cats))
               .select_related("account").order_by("-date", "-id"))
        for tx in txs:
            try:
                eur = -fx.convert(tx.amount, tx.account.currency, "EUR", tx.date)
            except fx.RateNotFound:
                continue
            result.paid += eur
            result.payments.append((tx, eur))
    result.paid = result.paid.quantize(CENT)
    return result
