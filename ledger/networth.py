"""Net worth at any date: cash + investments + depreciating assets - tax.

The same rules as the "Net worth" sheet:

- Cash: the balance of every active account, converted at that day's rate.
- CFDs and futures (leveraged): worth margin + profit/loss of the open trades.
    lots   = bought - sold up to the date
    P/L    = (lots x price x multiplier - cost of the open trades) x rate to EUR
             (0 when no lots are held)
    margin = sum over the open trades of quantity x price / exchange rate x margin %
  A trade is open from its date until it is closed (Trade.is_open).
- Stocks / ETFs / crypto: lots x price, converted to EUR.
- Prices: the last close on or before the date (Price stores the price as traded
  that day, so no split adjustment is needed here).
- Depreciating assets: Asset.value(date).
- Capital gain tax (Italian "regime amministrato" at Fineco):
    - max(0, (open P/L - losses still to use) x tax rate)
    - tax of the realised gains of the last two months not yet charged.
All figures are computed in EUR and converted to the display currency at the end.
"""

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q

from . import fx
from .models import (Account, Asset, CapitalGainEntry, FeeRule, Price, Split, TaxRate, Trade,
                     Transaction)

ZERO = Decimal("0")
CENT = Decimal("0.01")
STALE_DAYS = 10


def month_end(year, month):
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


def _end_of_month_before(d, months):
    """EOMONTH(d, -months) of the sheets."""
    y, m = d.year, d.month - months
    while m < 1:
        m += 12
        y -= 1
    return month_end(y, m)


@dataclass
class Position:
    instrument: object
    account: object
    lots: Decimal
    price: Decimal | None
    price_date: date | None
    pl: Decimal = ZERO             # EUR, leveraged only
    margin: Decimal = ZERO         # EUR, leveraged only
    value: Decimal = ZERO          # EUR: margin + P/L, or lots x price
    open_trades: list = field(default_factory=list)
    on_date: date | None = None
    missing_price: bool = False
    # Estimated overnight financing per night (EUR), from the account's rules.
    overnight_day: Decimal = ZERO
    overnight_explain: str = ""

    @property
    def stale(self):
        return self.price_date is not None and self.price_date < self.on_date - timedelta(
            days=STALE_DAYS)

    @property
    def average_price(self):
        """Average opening price of the open trades (instrument currency)."""
        qty = sum((t.quantity for t in self.open_trades), ZERO)
        if not qty:
            return None
        return sum((t.price * t.quantity for t in self.open_trades), ZERO) / qty


@dataclass
class NetWorth:
    on_date: date
    target: str
    accounts: list = field(default_factory=list)    # (account, balance, value EUR)
    positions: list = field(default_factory=list)   # Position
    assets: list = field(default_factory=list)      # (asset, value EUR)
    tax: Decimal = ZERO                             # EUR, negative
    missing: set = field(default_factory=set)       # currencies / instruments without a price
    rate: Decimal = Decimal("1")                    # EUR -> target

    def _t(self, eur):
        return (eur * self.rate).quantize(CENT)

    @property
    def cash_eur(self):
        return sum((v for _a, _b, v in self.accounts if v is not None), ZERO)

    @property
    def investments_eur(self):
        return sum((p.value for p in self.positions), ZERO)

    @property
    def assets_eur(self):
        return sum((v for _a, v in self.assets), ZERO)

    @property
    def overnight_day_eur(self):
        return sum((p.overnight_day for p in self.positions), ZERO)

    @property
    def total_eur(self):
        return self.cash_eur + self.investments_eur + self.assets_eur + self.tax

    # Values in the display currency, for the pages.
    @property
    def cash(self):
        return self._t(self.cash_eur)

    @property
    def investments(self):
        return self._t(self.investments_eur)

    @property
    def assets_total(self):
        return self._t(self.assets_eur)

    @property
    def tax_total(self):
        return self._t(self.tax)

    @property
    def total(self):
        return self._t(self.total_eur)


class Valuer:
    """Loads everything once, then values any date quickly (for the monthly chart)."""

    def __init__(self, user, scope="mine", target="EUR", accounts=None):
        from .reports import report_accounts

        self.target = target
        accounts = list(accounts if accounts is not None else report_accounts(user, scope))
        self.cash_accounts = [a for a in accounts if a.is_active]
        ids = [a.pk for a in accounts]

        # Cumulative balances per account.
        self._moves = defaultdict(list)
        for acc_id, d, amount in (Transaction.objects.filter(account_id__in=ids)
                                  .order_by("date").values_list("account_id", "date", "amount")):
            self._moves[acc_id].append((d, amount))
        self._cum = {}
        for acc_id, moves in self._moves.items():
            total, dates, sums = ZERO, [], []
            for d, amount in moves:
                total += amount
                dates.append(d)
                sums.append(total)
            self._cum[acc_id] = (dates, sums)

        self.trades = defaultdict(list)
        for t in (Trade.objects.filter(account_id__in=ids)
                  .select_related("instrument", "account").order_by("date", "id")):
            self.trades[t.instrument].append(t)
        self._prices = {}
        for inst in self.trades:
            rows = list(Price.objects.filter(instrument=inst).order_by("date")
                        .values_list("date", "close"))
            self._prices[inst.pk] = ([d for d, _c in rows], [c for _d, c in rows])

        if user is not None:
            assets = Asset.objects.visible_to(user)
            if scope != "all":
                assets = assets.filter(Q(owner=user) | Q(visibility=Account.SHARED))
        else:
            assets = Asset.objects.all()
        self.assets = list(assets)
        self.tax_rates = list(TaxRate.objects.order_by("valid_from"))
        self.gains = list(CapitalGainEntry.objects.filter(account_id__in=ids).order_by("date", "id"))
        self.fees = {f.account_id: f for f in FeeRule.objects.filter(account_id__in=ids)}
        from .models import OvernightRule
        from .overnight import Rates
        self.overnight_rules = {}
        for r in OvernightRule.objects.filter(account_id__in=ids):
            self.overnight_rules.setdefault(r.account_id, []).append(r)
        self.reference_rates = Rates()
        self._rates = {}

    # -- helpers
    def _rate(self, ccy, to, on_date):
        if ccy == to:
            return Decimal("1")
        key = (ccy, to, on_date)
        if key not in self._rates:
            try:
                self._rates[key] = fx.rate_on(ccy, to, on_date)
            except fx.RateNotFound:
                self._rates[key] = None
        return self._rates[key]

    def balance(self, account, on_date):
        dates, sums = self._cum.get(account.pk, ([], []))
        i = bisect.bisect_right(dates, on_date)
        moved = sums[i - 1] if i else ZERO
        return (account.opening_balance + moved).quantize(account.quantum)

    def price(self, instrument, on_date):
        dates, closes = self._prices.get(instrument.pk, ([], []))
        i = bisect.bisect_right(dates, on_date)
        if not i:
            return None, None
        return closes[i - 1], dates[i - 1]

    # -- valuation
    def position(self, instrument, trades, on_date):
        # CFD rows without a price are corporate adjustments, not trades. Crypto
        # moved in from another wallet may have no price: it still counts.
        counted = [t for t in trades if t.price or not instrument.is_leveraged]
        lots = sum((t.sign * t.quantity for t in counted if t.date <= on_date), ZERO)
        open_trades = [t for t in counted if t.is_open(on_date)]
        price, price_date = self.price(instrument, on_date)
        pos = Position(instrument, trades[0].account, lots, price, price_date,
                       open_trades=open_trades, on_date=on_date)
        if not lots and not open_trades:
            return pos
        to_eur = self._rate(instrument.currency, "EUR", on_date)
        if instrument.is_leveraged:
            pos.margin = sum((t.margin_eur for t in open_trades), ZERO).quantize(CENT)
            if lots:
                if price is None or to_eur is None:
                    pos.missing_price = True
                    return pos
                cost = sum((t.cost_in_currency for t in open_trades), ZERO)
                pos.pl = ((lots * price * instrument.multiplier - cost) * to_eur).quantize(CENT)
                rules = self.overnight_rules.get(pos.account.pk)
                if rules:
                    from .overnight import estimate
                    fee = self.fees.get(pos.account.pk)
                    est = estimate(rules, fee.overnight_net_of_margin if fee else True,
                                   instrument, lots, price, to_eur, pos.margin,
                                   self.reference_rates, on_date)
                    if est:
                        pos.overnight_day, pos.overnight_explain = est.per_night, est.explain
            pos.value = pos.margin + pos.pl
        elif lots:
            if price is None or to_eur is None:
                pos.missing_price = True
                return pos
            pos.value = (lots * price * instrument.multiplier * to_eur).quantize(CENT)
        return pos

    def tax(self, positions, on_date):
        open_pl = sum((p.pl for p in positions if p.instrument.is_leveraged), ZERO)
        losses_left = ZERO
        for g in self.gains:
            if g.date <= on_date:
                losses_left = g.losses_left
        rate = ZERO
        for r in self.tax_rates:
            if r.valid_from <= on_date:
                rate = r.rate
        since = _end_of_month_before(on_date, 2)
        not_charged = sum((g.tax for g in self.gains if since < g.date <= on_date), ZERO)
        return (-max(ZERO, (open_pl - losses_left) * rate / 100) - not_charged).quantize(CENT)

    def at(self, on_date):
        nw = NetWorth(on_date=on_date, target=self.target)
        for acc in self.cash_accounts:
            if acc.opening_date > on_date and not self._cum.get(acc.pk):
                continue
            bal = self.balance(acc, on_date)
            rate = self._rate(acc.currency, "EUR", on_date)
            if rate is None:
                if bal:
                    nw.missing.add(acc.currency)
                nw.accounts.append((acc, bal, None))
            else:
                nw.accounts.append((acc, bal, (bal * rate).quantize(CENT)))
        for inst, trades in self.trades.items():
            pos = self.position(inst, trades, on_date)
            if pos.missing_price:
                nw.missing.add(inst.name)
            if pos.lots or pos.open_trades:
                nw.positions.append(pos)
        nw.positions.sort(key=lambda p: p.instrument.name)
        for asset in self.assets:
            v = asset.value(on_date)
            if v:
                rate = self._rate(asset.currency, "EUR", on_date)
                nw.assets.append((asset, (v * rate).quantize(CENT) if rate else ZERO))
        nw.tax = self.tax(nw.positions, on_date)
        rate = self._rate("EUR", self.target, on_date)
        if rate is None:
            nw.missing.add(self.target)
            rate = Decimal("1")
        nw.rate = rate
        return nw

    def monthly(self, start, end):
        """[(month end, NetWorth)] from `start` to `end` (the last one = `end`)."""
        out = []
        y, m = start.year, start.month
        while True:
            d = min(month_end(y, m), end)
            out.append((d, self.at(d)))
            if d >= end:
                break
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out


def first_date(user, scope="mine"):
    from .reports import report_accounts
    accounts = report_accounts(user, scope)
    d = Transaction.objects.filter(account__in=accounts).order_by("date") \
        .values_list("date", flat=True).first()
    return d
