"""The currencies the app offers (admin page Currencies)."""

from datetime import date, timedelta
from decimal import Decimal

import requests

from .models import Currency, FxRate

API = "https://api.frankfurter.dev/v1"
FIRST_DAY = date(2018, 1, 1)


def codes():
    """Active currency codes, in the admin's order (EUR first by default)."""
    found = list(Currency.objects.filter(active=True).values_list("code", flat=True))
    return found or ["EUR"]


def choices(extra=None):
    items = codes()
    for code in ([extra] if isinstance(extra, str) else list(extra or [])):
        if code and code not in items:
            items = items + [code]
    return [(c, c) for c in items]


def crypto_codes():
    """Codes of the crypto instruments (ETH, BTC…), for amounts in crypto."""
    from .models import Instrument
    return [n.upper() for n in Instrument.objects.filter(kind=Instrument.CRYPTO)
            .values_list("name", flat=True) if 2 <= len(n) <= 3 and n.isalpha()]


def ecb_currencies():
    """{code: name} of the currencies the daily download covers."""
    resp = requests.get(f"{API}/currencies", timeout=20)
    resp.raise_for_status()
    return resp.json()


def download(quote, since=None, until=None):
    """Store the ECB rates (1 EUR = x quote) of one currency. Returns how many
    new rates were saved. Without `since`, continues after the last stored day
    (or loads the whole history from 2018)."""
    if quote == "EUR":
        return 0
    until = until or date.today()
    if since is None:
        last = FxRate.objects.filter(base="EUR", quote=quote).order_by("-date").first()
        since = last.date + timedelta(days=1) if last else FIRST_DAY
    if since > until:
        return 0
    resp = requests.get(f"{API}/{since.isoformat()}..{until.isoformat()}",
                        params={"base": "EUR", "symbols": quote}, timeout=60)
    resp.raise_for_status()
    created = 0
    for day, rates in resp.json().get("rates", {}).items():
        if quote in rates:
            _, new = FxRate.objects.update_or_create(
                date=date.fromisoformat(day), base="EUR", quote=quote,
                defaults={"rate": Decimal(str(rates[quote]))})
            created += new
    return created


def add_manual_rate(quote, on_date, rate):
    """1 EUR = `rate` `quote` on `on_date` (currencies the ECB does not cover)."""
    FxRate.objects.update_or_create(date=on_date, base="EUR", quote=quote,
                                    defaults={"rate": Decimal(rate)})
