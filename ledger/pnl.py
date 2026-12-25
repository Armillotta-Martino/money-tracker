"""Profit and loss of the investments.

- Realised P/L: every closing trade is matched with the oldest open trades of
  the same instrument (first in, first out). P/L in the instrument currency =
  quantity x price difference x multiplier, converted to EUR at the exchange
  rate of the closing trade. When the broker's movements have the
  "Margine di variazione derivati <NAME>" of that day, the closings of the day
  take its amount instead: the euros really credited, at the broker's own
  rate (a few cents or euros away from the rate of the trade).
  The total of an instrument that is fully closed is the same whatever the
  matching; FIFO only decides in which year a gain falls.
- Dividends, fees (CFD overnight financing, commissions) and the capital gain
  tax come from the movements and the broker's capital gain report, so they
  are what was really paid or received. Those that name an instrument go with
  the closing that ends its position, in that year (as Fineco's P&L):
  realised + dividends + fees of a year = Fineco's P&L. Stamp duty on the
  dossier is not in Fineco's P&L: it counts with the taxes.
- Fineco "taxable" (zainetto) is shown next to the realised P/L as a check.
- Open P/L: the profit or loss of the positions still open (net worth page).
"""

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q

from . import networth, reports
from .models import CapitalGainEntry, Trade, Transaction

ZERO = Decimal("0")
CENT = Decimal("0.01")

# Categories (English name of the secondary, of the primary) per P&L column.
DIVIDENDS = [("Dividends", "Trading")]
FEES = [("Charges", "Trading")]
STAMP_DUTY = [("Dossier", "Banks")]
VARIATION_MARGIN = "MARGINE DI VARIAZIONE DERIVATI "  # + instrument name


@dataclass
class Realised:
    instrument: object
    open_date: date
    close_date: date
    side: str                 # side of the opening trade
    quantity: Decimal
    open_price: Decimal
    close_price: Decimal
    pl_eur: Decimal
    pl: Decimal = ZERO        # in the display currency (rate of the closing day)
    costs: Decimal = ZERO     # overnight costs and dividends of the position, as Fineco

    @property
    def net(self):
        return self.pl + self.costs


@dataclass
class YearRow:
    year: int
    realised: Decimal = ZERO
    dividends: Decimal = ZERO
    fees: Decimal = ZERO
    tax: Decimal = ZERO          # negative = paid
    taxable: Decimal = ZERO      # Fineco zainetto
    trades: int = 0

    @property
    def before_tax(self):
        """Realised + dividends + fees: Fineco's P&L of the year."""
        return self.realised + self.dividends + self.fees

    @property
    def net(self):
        return self.before_tax + self.tax


@dataclass
class InstrumentRow:
    instrument: object
    realised: Decimal = ZERO
    costs: Decimal = ZERO       # its fees (overnight, commissions) and dividends
    open_pl: Decimal = ZERO
    trades: int = 0
    first: date | None = None
    last: date | None = None

    @property
    def total(self):
        return self.realised + self.costs + self.open_pl


@dataclass
class Summary:
    years: list = field(default_factory=list)
    instruments: list = field(default_factory=list)
    realised: list = field(default_factory=list)     # Realised, newest first
    open_pl: Decimal = ZERO
    holding_cost_day: Decimal = ZERO
    target: str = "EUR"
    missing_rates: list = field(default_factory=list)

    @property
    def total(self):
        t = YearRow(0)
        for y in self.years:
            t.realised += y.realised
            t.dividends += y.dividends
            t.fees += y.fees
            t.tax += y.tax
            t.taxable += y.taxable
            t.trades += y.trades
        return t


def realised_trades(trades):
    """FIFO matching of one instrument's trades (one account). -> [Realised]"""
    out = []
    lots = []                       # [trade, remaining quantity, price], in today's units
    splits = sorted(trades[0].instrument.splits.values_list("date", "ratio")) if trades else []
    applied = 0
    for t in trades:
        if t.instrument.is_leveraged and not t.price:
            continue                            # corporate adjustments
        # A split between opening and closing: open lots now count ratio x
        # the shares at price / ratio (as the broker adjusts them).
        while applied < len(splits) and splits[applied][0] <= t.date:
            ratio = splits[applied][1]
            for lot in lots:
                lot[1] *= ratio
                lot[2] /= ratio
            applied += 1
        qty = t.quantity
        while qty and lots and lots[0][0].side != t.side:
            opening, remaining, open_price = lots[0]
            take = min(qty, remaining)
            sign = 1 if opening.side == Trade.BUY else -1
            pl_ccy = sign * (t.price - open_price) * take * t.instrument.multiplier
            fx = t.fx_rate or Decimal("1")
            out.append(Realised(t.instrument, opening.date, t.date, opening.side, take,
                                open_price, t.price, (pl_ccy / fx).quantize(CENT)))
            qty -= take
            if take == remaining:
                lots.pop(0)
            else:
                lots[0][1] = remaining - take
        if qty:
            lots.append([t, qty, t.price])
    return out


def _category_q(pairs):
    q = Q()
    for name, parent in pairs:
        q |= Q(category__name_en=name, category__parent__name_en=parent)
    return q


def _business_day_before(day):
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _take_credited(closed, account_id, credited):
    """The closings of an instrument on a day take the euros the broker
    credited for them, shared by quantity (the last one takes the cents)."""
    days = defaultdict(list)
    for r in closed:
        if r.instrument.kind != "cfd":      # a future's margin is settled daily
            continue
        days[(account_id, r.instrument.name.upper(), r.close_date)].append(r)
    for k, rs in days.items():
        if k not in credited:
            continue
        diff = credited[k] - sum(r.pl_eur for r in rs)
        qty = sum(r.quantity for r in rs)
        left = diff
        for r in rs[:-1]:
            part = (diff * r.quantity / qty).quantize(CENT) if qty else ZERO
            r.pl_eur += part
            left -= part
        rs[-1].pl_eur += left


def summarize(user, scope="mine", today=None, target="EUR", instrument_year=None):
    """Everything in `target`, each amount at the exchange rate of its day.
    `instrument_year`: the By instrument table counts only that year (trades,
    closings, fees and dividends of the year; open positions only for the
    current one), to compare with the broker's yearly P&L."""
    today = today or date.today()

    def counted(day):
        return instrument_year is None or day.year == instrument_year
    convert = reports.Converter(target)

    def to_target(eur, on_date):
        value = convert(eur, "EUR", on_date)
        return ZERO if value is None else value
    accounts = reports.report_accounts(user, scope)
    trades = (Trade.objects.filter(account__in=accounts)
              .select_related("instrument", "account").order_by("date", "id"))
    by_key = defaultdict(list)
    for t in trades:
        by_key[(t.account_id, t.instrument_id)].append(t)

    # The euros the broker credited for the closings of a day, per instrument.
    trade_accounts = accounts.filter(trades__isnull=False).distinct()
    moves = Transaction.objects.filter(account__in=trade_accounts).select_related("account")
    credited = defaultdict(Decimal)
    for tx in moves.filter(bank_description__istartswith=VARIATION_MARGIN.strip()):
        name = tx.bank_description.upper()[len(VARIATION_MARGIN):].strip()
        if tx.account.currency == "EUR" and name:
            credited[(tx.account_id, name, tx.date)] += tx.amount

    years = {}

    def year(y):
        return years.setdefault(y, YearRow(y))
    instruments = {}
    realised_all = []
    for key, items in by_key.items():
        inst = items[0].instrument
        row = instruments.setdefault(inst.pk, InstrumentRow(inst))
        for t in items:
            if t.price or not inst.is_leveraged:
                if counted(t.date):
                    row.trades += 1
                row.first = min(row.first, t.date) if row.first else t.date
                row.last = max(row.last, t.date) if row.last else t.date
                year(t.date.year).trades += 1
        closed = realised_trades(items)
        _take_credited(closed, key[0], credited)
        for r in closed:
            r.pl = to_target(r.pl_eur, r.close_date)
            if counted(r.close_date):
                row.realised += r.pl
            year(r.close_date.year).realised += r.pl
            realised_all.append(r)

    # Dividends and fees: the real movements of the accounts with trades.
    # One that names an instrument ("Oneri su derivati TESLA", "Div.su 20,000
    # MICROSOFT") belongs to the position open on its day: it goes with the
    # closing that ends it, in the year of that closing, as Fineco's P&L
    # counts it; while the position is still open, with the open P/L. The
    # others stay in the year they were paid.
    closings = defaultdict(list)
    for r in sorted(realised_all, key=lambda r: (r.close_date, r.open_date)):
        closings[r.instrument.name.upper()].append(r)
    close_dates = {k: [r.close_date for r in v] for k, v in closings.items()}
    names = sorted(((row.instrument.name.upper(), row) for row in instruments.values()
                    if row.instrument.name), key=lambda n: -len(n[0]))
    pending = ZERO
    for column, pairs in (("dividends", DIVIDENDS), ("fees", FEES)):
        for tx in moves.filter(_category_q(pairs)):
            value = convert(tx.amount, tx.account.currency, tx.date)
            if value is None:
                continue
            text = f" {(tx.bank_description or '').upper()} "
            match = next(((name, row) for name, row in names if f" {name} " in text), None)
            if match is None:
                row = year(tx.date.year)
                setattr(row, column, getattr(row, column) + value)
                continue
            name, inst_row = match
            # A dividend adjustment is booked the business day after the
            # dividend: it belongs to the position open on that day before.
            day = _business_day_before(tx.date) if column == "dividends" else tx.date
            i = bisect_left(close_dates.get(name, []), day)
            if i < len(close_dates.get(name, [])):
                closing = closings[name][i]
                closing.costs += value
                row = year(closing.close_date.year)
                setattr(row, column, getattr(row, column) + value)
                if counted(closing.close_date):
                    inst_row.costs += value
            else:
                pending += value                 # a position still open
                if instrument_year in (None, today.year):
                    inst_row.open_pl += value

    for tx in moves.filter(_category_q(STAMP_DUTY)):
        value = convert(tx.amount, tx.account.currency, tx.date)
        if value is not None:
            year(tx.date.year).tax += value
    for g in CapitalGainEntry.objects.filter(account__in=trade_accounts):
        year(g.date.year).tax -= to_target(g.tax, g.date)
        year(g.date.year).taxable += to_target(g.taxable, g.date)

    # Open positions today.
    worth = networth.Valuer(user, scope=scope, target="EUR").at(today)
    open_pl = pending
    for p in worth.positions:
        if p.instrument.is_leveraged:
            pl = to_target(p.pl, today)
            open_pl += pl
            if instrument_year in (None, today.year):
                instruments.setdefault(p.instrument.pk, InstrumentRow(p.instrument)).open_pl += pl

    shown = [r for r in instruments.values()
             if instrument_year is None or r.trades or r.realised or r.costs or r.open_pl]
    summary = Summary(
        years=[years[y] for y in sorted(years)],
        instruments=sorted(shown, key=lambda r: -r.total),
        realised=sorted(realised_all, key=lambda r: (r.close_date, r.open_date), reverse=True),
        open_pl=open_pl,
        holding_cost_day=to_target(sum((p.overnight_day for p in worth.positions), ZERO), today),
        target=target, missing_rates=sorted(convert.missing))
    return summary


# -- Capital losses (minusvalenze) -------------------------------------------------------
#
# In Italy a capital loss (minusvalenza) can be set against later capital gains
# until 31 December of the fourth year after the one it was made in; gains
# covered this way pay no tax. The broker's capital gain report (zainetto,
# CapitalGainEntry) says, for each operation, the gain or loss ("taxable"),
# the losses used against it and the losses left. Here the losses are kept as
# lots (one per loss), used oldest first, so each one shows when it expires.

DEFAULT_TAX_RATE = Decimal("26")


@dataclass
class LossLot:
    made_on: date
    amount: Decimal
    used: Decimal = ZERO
    expired: Decimal = ZERO

    @property
    def expires_on(self):
        return date(self.made_on.year + 4, 12, 31)

    @property
    def left(self):
        return self.amount - self.used - self.expired


@dataclass
class LossYear:
    year: int
    made: Decimal = ZERO         # new losses
    used: Decimal = ZERO         # set against gains
    expired: Decimal = ZERO
    tax_saved: Decimal = ZERO    # used x tax rate
    gains: Decimal = ZERO        # gains of the year
    tax_paid: Decimal = ZERO


@dataclass
class Losses:
    lots: list                   # still open (left > 0), oldest first
    years: list
    available: Decimal
    broker_left: Decimal | None  # the broker's own figure, as a check
    expiring: list               # lots that expire by the end of next year
    tax_rate: Decimal
    today: date

    @property
    def tax_value(self):
        """Tax saved on future gains if every available loss is used."""
        return (self.available * self.tax_rate / 100).quantize(CENT)

    @property
    def total(self):
        t = LossYear(0)
        for y in self.years:
            for f in ("made", "used", "expired", "tax_saved", "gains", "tax_paid"):
                setattr(t, f, getattr(t, f) + getattr(y, f))
        return t


def _tax_rate(on_date):
    from .models import TaxRate
    rate = TaxRate.objects.filter(valid_from__lte=on_date).order_by("-valid_from").first()
    return rate.rate if rate else DEFAULT_TAX_RATE


def losses(user, scope="mine", today=None):
    """Capital losses still to use, with their expiry, and year by year what
    was made, used (= gains not taxed), expired and the tax saved."""
    today = today or date.today()
    accounts = reports.report_accounts(user, scope)
    entries = list(CapitalGainEntry.objects.filter(account__in=accounts).order_by("date", "id"))
    lots, years = [], {}

    def year(y):
        return years.setdefault(y, LossYear(y))

    def expire(on_date):
        for lot in lots:
            if lot.left > 0 and lot.expires_on < on_date:
                year(lot.expires_on.year).expired += lot.left
                lot.expired += lot.left

    for g in entries:
        expire(g.date)
        row = year(g.date.year)
        if g.taxable < 0:
            lots.append(LossLot(g.date, -g.taxable))
            row.made += -g.taxable
        elif g.taxable > 0:
            row.gains += g.taxable
        row.tax_paid += g.tax
        need = g.losses_used
        if need > 0:
            row.used += need
            row.tax_saved += (need * _tax_rate(g.date) / 100).quantize(CENT)
            for lot in lots:                         # oldest first
                if need <= 0:
                    break
                take = min(lot.left, need)
                if take > 0:
                    lot.used += take
                    need -= take
    expire(today)
    open_lots = [lot for lot in lots if lot.left > 0]
    available = sum((lot.left for lot in open_lots), ZERO)
    horizon = date(today.year + 1, 12, 31)
    return Losses(
        lots=open_lots,
        years=[years[y] for y in sorted(years)],
        available=available,
        broker_left=entries[-1].losses_left if entries else None,
        expiring=[lot for lot in open_lots if lot.expires_on <= horizon],
        tax_rate=_tax_rate(today), today=today)
