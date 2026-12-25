"""Overnight financing of CFDs and futures held open (estimate).

A broker charges, for every night a position is open,
    value x (yearly %) / 360
where value is the position value (Fineco: net of the margin paid) and the
yearly % comes from an OvernightRule of the account:
    reference + x%      e.g. long index not in EUR: TOM Next USD + 2.50%
    x% - reference      e.g. short index:           2.50% - Euribor 1M
    x%                  e.g. short shares:          2.50% flat
A positive % is paid, a negative one received.

Reference rates (ReferenceRate): Euribor 1M for EUR (ECB, monthly average)
and SOFR for USD (New York Fed, daily) are downloaded by fetch_fx; Fineco
uses the "mid TOM Next" rate, which is not public: the overnight rate of the
currency is the closest free figure, so estimates can differ by a few
hundredths of a percent. Other currencies: typed on the Fees page.

The real charges still arrive as bank movements (Trading > Charges); these
estimates only say what the open positions cost while they are held.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import requests

from .models import Instrument, OvernightRule, ReferenceRate

ZERO = Decimal("0")
CENT = Decimal("0.01")

# Fineco CFD overnight charges (www.finecobank.com, CFD conditions).
# (instrument type, side, currency, formula, % a year)
R = OvernightRule
FINECO_RULES = [
    (Instrument.FOREX, R.LONG, R.ANY, R.PLUS, "2.95"),
    (Instrument.FOREX, R.SHORT, R.ANY, R.MINUS, "2.95"),
    (Instrument.INDEX, R.LONG, R.ANY, R.PLUS, "2.50"),
    (Instrument.INDEX, R.SHORT, R.ANY, R.MINUS, "2.50"),
    (Instrument.SHARE, R.LONG, R.ANY, R.PLUS, "2.50"),
    (Instrument.SHARE, R.SHORT, R.ANY, R.NONE, "2.50"),
    (Instrument.COMMODITY, R.LONG, R.ANY, R.PLUS, "2.50"),
    (Instrument.COMMODITY, R.SHORT, R.ANY, R.MINUS, "2.50"),
    (Instrument.BOND, R.LONG, R.ANY, R.PLUS, "2.50"),
    (Instrument.BOND, R.SHORT, R.ANY, R.MINUS, "2.50"),
]
REFERENCE_NAMES = {"EUR": "Euribor 1M", "USD": "SOFR"}


def load_fineco(account):
    """Replace the overnight rules of `account` with Fineco's."""
    from .models import FeeRule
    account.overnight_rules.all().delete()
    OvernightRule.objects.bulk_create(
        OvernightRule(account=account, asset_class=c, side=s, currency_scope=sc,
                      reference=ref, addon_pct=Decimal(pct))
        for c, s, sc, ref, pct in FINECO_RULES)
    fee, _ = FeeRule.objects.get_or_create(account=account)
    fee.overnight_net_of_margin = True
    fee.save(update_fields=["overnight_net_of_margin"])


@dataclass
class Estimate:
    per_night: Decimal          # EUR, positive = cost
    yearly_pct: Decimal
    reference_pct: Decimal | None
    explain: str                # e.g. "SOFR 3.95% + 2.50% = 6.45%"


class Rates:
    """Latest reference rate on or before a date, per currency (cached)."""

    def __init__(self):
        self._rows = {}

    def on(self, currency, on_date):
        if currency not in self._rows:
            self._rows[currency] = list(ReferenceRate.objects.filter(currency=currency)
                                        .order_by("-date").values_list("date", "rate_pct"))
        for d, rate in self._rows[currency]:
            if d <= on_date:
                return rate
        return None


def best_rule(rules, asset_class, side, currency):
    found = [r for r in rules if r.matches(asset_class, side, currency)]
    return max(found, key=lambda r: r.specificity) if found else None


def estimate(rules, net_of_margin, instrument, lots, price, to_eur, margin_eur, rates, on_date):
    """Estimate for one open position, or None when no rule applies."""
    side = OvernightRule.LONG if lots > 0 else OvernightRule.SHORT
    rule = best_rule(rules, instrument.asset_class, side, instrument.currency)
    if rule is None:
        return None
    ref = None
    if rule.reference != OvernightRule.NONE:
        ref = rates.on(instrument.currency, on_date)
        if ref is None:
            return Estimate(ZERO, ZERO, None,
                            f"{rule.describe()} · no reference rate for {instrument.currency}")
    sign = {OvernightRule.PLUS: 1, OvernightRule.MINUS: -1}.get(rule.reference, 0)
    pct = rule.addon_pct + sign * (ref or ZERO)
    value = abs(lots) * price * instrument.multiplier * to_eur
    if net_of_margin:
        value = max(value - margin_eur, ZERO)
    per_night = (value * pct / 100 / 360).quantize(CENT)
    name = REFERENCE_NAMES.get(instrument.currency, f"{instrument.currency} rate")
    if rule.reference == OvernightRule.PLUS:
        explain = f"{name} {ref:.2f}% + {rule.addon_pct:.2f}% = {pct:.2f}%"
    elif rule.reference == OvernightRule.MINUS:
        explain = f"{rule.addon_pct:.2f}% − {name} {ref:.2f}% = {pct:.2f}%"
    else:
        explain = f"{pct:.2f}%"
    return Estimate(per_night, pct, ref, explain)


# -- Reference rates download (called by fetch_fx) ---------------------------------

ECB_EURIBOR = ("https://data-api.ecb.europa.eu/service/data/FM/"
               "M.U2.EUR.RT.MM.EURIBOR1MD_.HSTA?format=jsondata&lastNObservations={n}")
NYFED_SOFR = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/{n}.json"


def download_euribor(n=24):
    data = requests.get(ECB_EURIBOR.format(n=n), timeout=30).json()
    series = next(iter(data["dataSets"][0]["series"].values()))["observations"]
    periods = data["structure"]["dimensions"]["observation"][0]["values"]
    saved = 0
    for idx, values in series.items():
        year, month = map(int, periods[int(idx)]["id"].split("-"))
        _, new = ReferenceRate.objects.update_or_create(
            currency="EUR", date=date(year, month, 1),
            defaults={"rate_pct": Decimal(str(values[0])).quantize(Decimal("0.0001")),
                      "source": "ECB Euribor 1M"})
        saved += new
    return saved


def download_sofr(n=60):
    data = requests.get(NYFED_SOFR.format(n=n), timeout=30).json()
    saved = 0
    for row in data.get("refRates", []):
        _, new = ReferenceRate.objects.update_or_create(
            currency="USD", date=date.fromisoformat(row["effectiveDate"]),
            defaults={"rate_pct": Decimal(str(row["percentRate"])), "source": "NY Fed SOFR"})
        saved += new
    return saved


def download_all(log=print):
    for name, func in (("Euribor 1M", download_euribor), ("SOFR", download_sofr)):
        try:
            log(f"{name}: {func()} new rates")
        except (requests.RequestException, ValueError, KeyError, IndexError) as e:
            log(f"{name}: download failed ({e})")
