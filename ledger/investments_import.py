"""Import the investments side of the Google Sheets and check net worth.

Reads (from the "Financial tracking" folder):
- Investments.xlsx: "Investments" (Fineco trades), "Crypto", "Stocks Informations",
  "Stocks Splits", "Zainetto" (capital gain report), "Tax rates"
- Net worth.xlsx: the month-end prices of every year sheet ("Finance Prices"),
  the crypto values (to know the ETH price), and "NW (EUR)" for the check
- Depreciating assets/Depreciating assets.xlsx

Only the "Compravendita CFD / future" rows are trades. The zero-quantity rows
(dividends, corporate adjustments) only move cash, and that cash is already in
the Fineco movements of the history import.
"""

import datetime as dt
import warnings
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import openpyxl

# The Net worth sheet has a few cells formatted as dates that are not dates.
warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")
from django.db import transaction as db

from .history import ACCOUNTS
from .importers.sheets import MONTHS
from .models import (Account, Asset, CapitalGainEntry, Instrument, Price, Split, TaxRate,
                     Trade)
from .networth import Valuer, month_end

# Sheet symbol -> Yahoo Finance symbol for the daily price download.
PRICE_SYMBOLS = {".INX": "^GSPC", "ETH": "ETH-EUR"}


def _d(value):
    return Decimal(str(value))


def _date(value):
    return value.date() if isinstance(value, dt.datetime) else None


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _ids(value):
    if value in (None, ""):
        return []
    return [int(float(x)) for x in str(value).replace(";", ",").split(",") if x.strip()]


def _snap_multiplier(value):
    """1, 0.1, 0.01... (the contract size); 1 when unclear."""
    for m in (Decimal("1"), Decimal("0.1"), Decimal("0.01"), Decimal("0.001"), Decimal("10"),
              Decimal("100")):
        if abs(value - m) <= m * Decimal("0.02"):
            return m
    return Decimal("1")


@dataclass
class Result:
    instruments: int = 0
    trades: int = 0
    prices: int = 0
    splits: int = 0
    gains: int = 0
    assets: int = 0
    problems: list = field(default_factory=list)


def _account(owner, sheet_name):
    app_name, kind, currency = ACCOUNTS.get(sheet_name.lower(), (sheet_name, Account.BANK, "EUR"))
    acc = Account.objects.filter(owner=owner, name__iexact=app_name).first()
    if acc is None:
        acc = Account.objects.create(name=app_name, kind=kind, currency=currency, owner=owner,
                                     is_active=kind != Account.CRYPTO)
    return acc


def _instrument(name, defaults, cache, result=None):
    if name not in cache:
        inst, created = Instrument.objects.get_or_create(name=name, defaults=defaults)
        cache[name] = inst
        if result is not None:
            result.instruments += created
    return cache[name]


@db.atomic
def import_folder(folder, owner):
    folder = Path(folder)
    result = Result()
    inv = openpyxl.load_workbook(folder / "Investments.xlsx", data_only=True, read_only=True)
    try:
        sheets = {name: list(inv[name].iter_rows(values_only=True)) for name in
                  ("Investments", "Crypto", "Stocks Informations", "Stocks Splits",
                   "Zainetto", "Tax rates")}
    finally:
        inv.close()

    info = {}
    for r in sheets["Stocks Informations"][1:]:
        if r and r[0]:
            info[str(r[0]).strip()] = (str(r[1] or "").strip(), r[2])

    # -- trades
    rows = [r for r in sheets["Investments"][1:] if r and r[0] and isinstance(r[1], dt.datetime)]
    trade_rows = [r for r in rows if _num(r[7]) and r[7] and _num(r[9]) and r[9]]
    by_title = defaultdict(list)
    for r in trade_rows:
        by_title[str(r[4]).strip()].append(r)
    cache = {}
    for title, items in by_title.items():
        symbol, margin = info.get(title, ("", None))
        ratios = sorted(_d(r[11]) * _d(r[10] or 1) / (_d(r[7]) * _d(r[9])) for r in items)
        kind = Instrument.FUTURE if "future" in str(items[0][3]).lower() else Instrument.CFD
        inst = _instrument(title, {
            "symbol": symbol, "kind": kind, "currency": str(items[0][8]).upper(),
            "multiplier": _snap_multiplier(ratios[len(ratios) // 2]),
            "default_margin": _d(margin) if _num(margin) else None,
            "price_symbol": PRICE_SYMBOLS.get(symbol, symbol)}, cache, result)
        for r in items:
            key = f"sheets-inv:{int(r[0])}"
            if Trade.objects.filter(source=key).exists():
                continue
            Trade.objects.create(
                account=_account(owner, str(r[17] or "Fineco")), instrument=inst,
                date=r[1].date(), value_date=_date(r[2]),
                side=Trade.BUY if r[6] == "Buy" else Trade.SELL,
                quantity=_d(r[7]), price=_d(r[9]), fx_rate=_d(r[10] or 1),
                counter_value_eur=_d(r[11] or 0).quantize(Decimal("0.01")),
                margin_pct=_d(r[14]) if _num(r[14]) else None,
                closed_on=_date(r[13]), paired=bool(r[15]),
                note=str(r[16] or "")[:200], source=key, created_by=owner)
            result.trades += 1

    # -- crypto (bought with money moved from Hype; valued at lots x price)
    for r in sheets["Crypto"][1:]:
        if not (r and r[0] and isinstance(r[1], dt.datetime) and _num(r[7])):
            continue
        title = str(r[4]).strip()
        inst = _instrument(title, {"symbol": title, "kind": Instrument.CRYPTO, "currency": "EUR",
                                   "price_symbol": PRICE_SYMBOLS.get(title, f"{title}-EUR")},
                           cache)
        key = f"sheets-crypto:{int(r[0])}"
        if not Trade.objects.filter(source=key).exists():
            Trade.objects.create(
                account=_account(owner, str(r[17] or title)), instrument=inst,
                date=r[1].date(), value_date=_date(r[2]),
                side=Trade.BUY if r[6] == "Buy" else Trade.SELL, quantity=_d(r[7]),
                price=_d(r[9]) if _num(r[9]) else Decimal("0"),
                counter_value_eur=_d(r[11]) if _num(r[11]) else Decimal("0"),
                paired=True, source=key, created_by=owner)
            result.trades += 1

    # -- splits
    for r in sheets["Stocks Splits"][1:]:
        if r and r[0] and isinstance(r[1], dt.datetime) and str(r[0]).strip() in cache:
            _, new = Split.objects.get_or_create(instrument=cache[str(r[0]).strip()],
                                                 date=r[1].date(), defaults={"ratio": _d(r[2])})
            result.splits += new

    # -- capital gain report and tax rates
    fineco = _account(owner, "Fineco")
    for i, r in enumerate(sheets["Zainetto"][1:]):
        if not (r and isinstance(r[0], dt.datetime) and _num(r[2])):
            continue
        key = f"sheets-zainetto:{r[0].date()}:{i}"
        if not CapitalGainEntry.objects.filter(source=key).exists():
            CapitalGainEntry.objects.create(
                account=fineco, date=r[0].date(), taxable=_d(r[2]).quantize(Decimal("0.01")),
                losses_used=_d(r[3] or 0).quantize(Decimal("0.01")),
                tax=_d(r[4] or 0).quantize(Decimal("0.01")),
                losses_left=_d(r[5] or 0).quantize(Decimal("0.01")), source=key)
            result.gains += 1
    for r in sheets["Tax rates"][1:]:
        if r and isinstance(r[0], dt.datetime) and _num(r[2]):
            TaxRate.objects.get_or_create(valid_from=r[0].date(), country=str(r[1]),
                                          defaults={"rate": _d(r[2])})

    # -- prices and the net worth values to check against
    expected = _read_net_worth(folder / "Net worth.xlsx", cache, result)

    # -- depreciating assets
    result.assets = _import_assets(folder / "Depreciating assets" / "Depreciating assets.xlsx",
                                   owner)
    return result, expected


def _split_factor(splits, after):
    f = Decimal("1")
    for d, ratio in splits:
        if d > after:
            f *= ratio
    return f


def _read_net_worth(path, instruments, result):
    """Store the month-end prices; return {(year, month): sheet net worth}."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    expected = {}
    today = dt.date.today()
    try:
        years = [int(n) for n in wb.sheetnames if n.isdigit()]
        for year in sorted(years):
            rows = list(wb[str(year)].iter_rows(values_only=True))
            # Older sheets have no symbol column: find where "Jan" is.
            header = next(r for r in rows if r and "Jan" in r)
            jan = list(header).index("Jan")
            section, data = None, defaultdict(dict)
            for r in rows:
                label = str(r[0]).strip() if r and r[0] is not None else ""
                if label in ("Stocks / ETF", "Margins", "Crypto", "Cash - Liquidity", "Taxes",
                             "Finance", "Finance Prices", "Cash Flow", "Depreciating assets"):
                    section = label
                    continue
                if label == "NW (EUR)":
                    for m in range(12):
                        if _num(r[jan + m]):
                            expected[(year, m + 1)] = _d(r[jan + m]).quantize(Decimal("0.01"))
                    continue
                if section and label:
                    data[section][label] = r
            for title, r in data["Finance Prices"].items():
                inst = instruments.get(title)
                if inst is None:
                    continue
                splits = list(inst.splits.values_list("date", "ratio"))
                for m in range(12):
                    d = month_end(year, m + 1)
                    if d >= today or not _num(r[jan + m]) or not r[jan + m]:
                        continue
                    # The sheet prices are adjusted for every split up to today:
                    # store the price as it was traded that day.
                    close = (_d(r[jan + m]) * _split_factor(splits, d)).quantize(Decimal("0.000001"))
                    _, new = Price.objects.update_or_create(instrument=inst, date=d,
                                                            defaults={"close": close})
                    result.prices += new
            for title, r in data["Crypto"].items():
                inst = instruments.get(title)
                if inst is None:
                    continue
                for m in range(12):
                    d = month_end(year, m + 1)
                    if d >= today or not _num(r[jan + m]) or not r[jan + m]:
                        continue
                    held = sum((t.sign * t.quantity for t in inst.trades.filter(date__lte=d)),
                               Decimal("0"))
                    if held:
                        close = (_d(r[jan + m]) / held).quantize(Decimal("0.000001"))
                        _, new = Price.objects.update_or_create(instrument=inst, date=d,
                                                                defaults={"close": close})
                        result.prices += new
    finally:
        wb.close()
    return expected


def _import_assets(path, owner):
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    created = 0
    try:
        for r in list(wb.worksheets[0].iter_rows(values_only=True))[1:]:
            if not (r and r[0] and isinstance(r[3], dt.datetime) and _num(r[4])):
                continue
            _, new = Asset.objects.get_or_create(
                owner=owner, name=str(r[0]).strip(),
                defaults=dict(purchase_date=r[3].date(), price=_d(r[4]),
                              yearly_rate=(_d(r[1]) * 100).quantize(Decimal("0.01")),
                              first_year_rate=(_d(r[2]) * 100).quantize(Decimal("0.01"))))
            created += new
    finally:
        wb.close()
    return created


@dataclass
class Difference:
    year: int
    month: int
    sheet: Decimal
    app: Decimal

    @property
    def diff(self):
        return self.app - self.sheet

    def __str__(self):
        return (f"{self.year}-{self.month:02d}: Sheets {self.sheet} · app {self.app} · "
                f"diff {self.diff}")


def check(owner, expected, tolerance=Decimal("0.01")):
    """Compare the app's net worth (EUR, owner's accounts) with the sheet."""
    valuer = Valuer(owner, scope="mine", target="EUR")
    diffs = []
    today = dt.date.today()
    for (year, month), sheet in sorted(expected.items()):
        d = min(month_end(year, month), today)
        app = valuer.at(d).total_eur.quantize(Decimal("0.01"))
        if abs(app - sheet) > tolerance:
            diffs.append(Difference(year, month, sheet, app))
    return diffs
