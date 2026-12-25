"""Figures for the overview: income and spending of a period, in one currency.

Rules
- Transfers between own accounts (a linked pair, or a transfer category) and
  trading are not income or spending.
- In a spending category, money in (a refund) reduces spending.
- Uncategorised money out counts as spending, money in as income, so nothing
  disappears; the overview shows how many are still uncategorised.
- Each amount is converted at the rate of its own date.
- Money in / money out (the top of the Overview) are the plain totals of the
  same movements, by direction: a refund is money in there, not less
  spending.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from . import fx
from .models import Transaction


class Converter:
    """fx.convert with a cache, for converting many transactions at once."""

    def __init__(self, target):
        self.target = target
        self._rates = {}
        self.missing = set()

    def __call__(self, amount, currency, on_date):
        if currency == self.target:
            return amount
        key = (currency, on_date)
        if key not in self._rates:
            try:
                self._rates[key] = fx.rate_on(currency, self.target, on_date)
            except fx.RateNotFound:
                self._rates[key] = None
                self.missing.add(currency)
        rate = self._rates[key]
        return None if rate is None else (amount * rate).quantize(fx.CENT)


def _flag(category, name):
    if category is None:
        return False
    return getattr(category, name) or (category.parent is not None
                                         and getattr(category.parent, name))


@dataclass
class PeriodSummary:
    income: Decimal = Decimal("0")
    spending: Decimal = Decimal("0")
    uncategorised: int = 0
    money_in: Decimal = Decimal("0")       # every movement in (transfers and trading left out)
    money_out: Decimal = Decimal("0")      # every movement out, positive
    by_category: list = field(default_factory=list)   # [(category, amount)], largest first

    @property
    def net(self):
        return self.income - self.spending


def summarize(user, start, end, target, accounts=None, txs=None):
    """Income and spending of a period. `accounts`: only these (default: every
    account the user can see). `txs`: these movements instead (already
    filtered, e.g. by a tag); start / end may then be None."""
    convert = Converter(target)
    summary = PeriodSummary()
    per_category = defaultdict(Decimal)
    if txs is None:
        txs = Transaction.objects.visible_to(user)
    if accounts is not None:
        txs = txs.filter(account__in=accounts)
    if start is not None:
        txs = txs.filter(date__gte=start)
    if end is not None:
        txs = txs.filter(date__lte=end)
    txs = txs.select_related("account", "category", "category__parent")
    for tx in txs:
        cat = tx.category
        if _is_excluded(cat) or tx.transfer_peer_id:
            continue
        value = convert(tx.amount, tx.account.currency, tx.date)
        if value is None:
            continue
        if value > 0:
            summary.money_in += value
        else:
            summary.money_out -= value
        if cat is None:
            summary.uncategorised += 1
        if cat is not None and _flag(cat, "counts_as_spending"):
            summary.spending -= value
            per_category[cat.parent or cat] -= value
        elif value > 0:
            summary.income += value
        else:
            summary.spending -= value
            if cat is not None:
                per_category[cat.parent or cat] -= value
    summary.by_category = sorted(((c, v) for c, v in per_category.items() if v > 0),
                                 key=lambda cv: cv[1], reverse=True)
    summary.missing_rates = sorted(convert.missing)
    return summary


# ---------------------------------------------------------------------------
# Yearly report by category (the "Inputs Recap" of the Sheets)

def _is_excluded(cat):
    return _flag(cat, "is_internal_transfer") or _flag(cat, "is_trading")


@dataclass
class CategoryLine:
    """Signed monthly totals of one category (negative = money out)."""

    category: object                       # Category, or None = uncategorised
    months: list = field(default_factory=lambda: [Decimal("0")] * 12)
    children: dict = field(default_factory=dict)    # Category -> CategoryLine
    # The same split by direction: money in, and money out (positive). The
    # month panel of Reports uses these, so its categories add up to the
    # month's income and spending; the yearly table shows the net `months`.
    ins: list = field(default_factory=lambda: [Decimal("0")] * 12)
    outs: list = field(default_factory=lambda: [Decimal("0")] * 12)

    def add(self, month, value):
        self.months[month] += value
        if value > 0:
            self.ins[month] += value
        else:
            self.outs[month] -= value

    def average_out(self, n_months):
        """Money out per month on average."""
        return (sum(self.outs, Decimal("0")) / n_months).quantize(fx.CENT) if n_months else Decimal("0")

    @property
    def total(self):
        return sum(self.months, Decimal("0"))

    def average(self, n_months):
        return (self.total / n_months).quantize(fx.CENT) if n_months else Decimal("0")

    @property
    def child_lines(self):
        return sorted(self.children.values(), key=lambda line: line.total)


@dataclass
class YearReport:
    year: int
    target: str
    n_months: int                          # months used for the average
    lines: list                            # CategoryLine, most spent first
    uncategorised: CategoryLine
    income: list                           # money in, per month
    expenses: list                         # money out (positive), per month
    excluded: list                         # transfers + trading, net per month
    missing_rates: list
    uncategorised_count: list = field(default_factory=lambda: [0] * 12)

    @property
    def net(self):
        return [i - e for i, e in zip(self.income, self.expenses)]

    @property
    def total_income(self):
        return sum(self.income, Decimal("0"))

    @property
    def total_expenses(self):
        return sum(self.expenses, Decimal("0"))

    def line_for(self, name_en):
        for line in self.lines:
            if line.category is not None and line.category.name_en == name_en:
                return line
        return None


def report_accounts(user, scope="mine"):
    """Accounts in a report: "mine" = own + shared, "all" = all visible."""
    from django.db.models import Q

    from .models import Account
    qs = Account.objects.visible_to(user)
    if scope != "all":
        qs = qs.filter(Q(owner=user) | Q(visibility=Account.SHARED))
    return qs


def year_by_category(user, year, target, accounts=None, today=None):
    """Like the "Expenses Short" sheet of the Inputs Recap: for every primary
    category and month, money in minus money out, converted to `target` at
    each transaction's date. Transfers between own accounts and trading are
    left out (as "Count on Bank summary" did); uncategorised entries are kept
    in their own line so nothing disappears."""
    from datetime import date

    if accounts is None:
        accounts = report_accounts(user)
    convert = Converter(target)
    lines = {}
    uncategorised = CategoryLine(None)
    income = [Decimal("0")] * 12
    expenses = [Decimal("0")] * 12
    excluded = [Decimal("0")] * 12
    uncategorised_count = [0] * 12
    from .models import Category

    # Only the four values needed (a full object per movement is slow on the
    # Pi); the categories are read once.
    rows = (Transaction.objects
            .filter(account__in=accounts, date__gte=date(year, 1, 1), date__lte=date(year, 12, 31))
            .values_list("date", "amount", "account__currency", "category_id",
                         "transfer_peer_id"))
    categories = {c.pk: c for c in Category.objects.select_related("parent")}
    # Transfers and trading are only shown as a total: a missing rate there
    # (e.g. crypto) must not warn about the report's figures.
    convert_excluded = Converter(target)
    for on_date, amount, currency, category_id, peer in rows:
        m = on_date.month - 1
        cat = categories.get(category_id)
        if _is_excluded(cat) or peer:
            value = convert_excluded(amount, currency, on_date)
            if value is not None:
                excluded[m] += value
            continue
        value = convert(amount, currency, on_date)
        if value is None:
            continue
        if value > 0:
            income[m] += value
        else:
            expenses[m] -= value
        if cat is None:
            uncategorised.add(m, value)
            uncategorised_count[m] += 1
            continue
        primary = cat.parent or cat
        line = lines.setdefault(primary.pk, CategoryLine(primary))
        line.add(m, value)
        if cat.parent is not None:
            line.children.setdefault(cat.pk, CategoryLine(cat)).add(m, value)

    today = today or date.today()
    n_months = 12 if year < today.year else (today.month if year == today.year else 0)
    return YearReport(
        year=year, target=target, n_months=n_months,
        lines=sorted(lines.values(), key=lambda line: (line.total, line.category.name_en)),
        uncategorised=uncategorised, income=income, expenses=expenses, excluded=excluded,
        missing_rates=sorted(convert.missing), uncategorised_count=uncategorised_count)


def month_movements(accounts, year, month, target, category=None):
    """The movements behind one month of the yearly report: (income, expenses),
    each a list of (transaction, value in `target`), biggest first. Transfers
    and trading are left out, as in year_by_category. `category`: a primary
    or sub category id, "none" for the uncategorised, None for all."""
    from calendar import monthrange
    from datetime import date

    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    txs = (Transaction.objects
           .filter(account__in=accounts, date__gte=start, date__lte=end)
           .select_related("account", "category", "category__parent", "spent_by",
                           "transfer_peer__account"))
    if category == "none":
        txs = txs.filter(category__isnull=True)
    elif category is not None:
        from django.db.models import Q
        txs = txs.filter(Q(category_id=category) | Q(category__parent_id=category))
    convert = Converter(target)
    income, expenses = [], []
    for tx in txs:
        if _is_excluded(tx.category) or tx.transfer_peer_id:
            continue
        value = convert(tx.amount, tx.account.currency, tx.date)
        if value is None or not value:
            continue
        (income if value > 0 else expenses).append((tx, abs(value)))
    income.sort(key=lambda tv: -tv[1])
    expenses.sort(key=lambda tv: -tv[1])
    return income, expenses
