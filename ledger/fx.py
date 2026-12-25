"""Currency conversion.

Rule (learned from the Sheets): always use the LAST rate on or before the
date. Weekends, holidays and gaps in the data then fall back to the previous
available day instead of failing.

During a page view (`cached()`, opened by FxCacheMiddleware) each rate and
crypto price series is read from the database once and looked up in memory.
"""

import contextvars
from bisect import bisect_right
from contextlib import contextmanager
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import FxRate, Instrument, Price

CENT = Decimal("0.01")


class RateNotFound(Exception):
    pass


# -- Rates kept in memory for one page view --------------------------------------
# A page can convert thousands of amounts. Inside `cached()` (every request,
# see FxCacheMiddleware) each currency pair's whole history is read once and
# looked up in memory; outside it (night jobs, tests) every call asks the
# database, as before. A saved or deleted rate or price empties the store.

_store = contextvars.ContextVar("fx_store", default=None)


@contextmanager
def cached():
    token = _store.set({})
    try:
        yield
    finally:
        _store.reset(token)


@receiver(post_save, sender=FxRate)
@receiver(post_delete, sender=FxRate)
@receiver(post_save, sender=Price)
@receiver(post_delete, sender=Price)
def _forget(**kwargs):
    store = _store.get()
    if store is not None:
        store.clear()


def _day(on_date):
    return on_date.date() if isinstance(on_date, datetime) else on_date


def _last_on(store, key, load, on_date):
    """The value of the series `key` on or before the date (None before its
    first day). `load()` gives [(date, value)] in date order."""
    if key not in store:
        rows = load()
        store[key] = ([d for d, _v in rows], [v for _d, v in rows])
    dates, values = store[key]
    i = bisect_right(dates, _day(on_date))
    return values[i - 1] if i else None


def _pair_rate(base, quote, on_date):
    store = _store.get()
    if store is None:
        return (FxRate.objects.filter(base=base, quote=quote, date__lte=on_date)
                .order_by("-date").values_list("rate", flat=True).first())
    return _last_on(store, ("fx", base, quote),
                    lambda: list(FxRate.objects.filter(base=base, quote=quote)
                                 .order_by("date").values_list("date", "rate")), on_date)


def rate_on(base, quote, on_date):
    """Units of `quote` for 1 unit of `base` on `on_date`."""
    if base == quote:
        return Decimal("1")
    direct = _pair_rate(base, quote, on_date)
    if direct is not None:
        return direct
    inverse = _pair_rate(quote, base, on_date)
    if inverse is not None:
        return Decimal("1") / inverse
    # Crypto (ETH): its daily price, in the instrument's currency.
    price = _crypto_price(base, on_date)
    if price is not None:
        return price[0] * rate_on(price[1], quote, on_date)
    price = _crypto_price(quote, on_date)
    if price is not None:
        return Decimal("1") / (price[0] * rate_on(price[1], base, on_date))
    # Cross rate through EUR, the base currency of the ECB data.
    if "EUR" not in (base, quote):
        return rate_on(base, "EUR", on_date) * rate_on("EUR", quote, on_date)
    raise RateNotFound(f"No {base}/{quote} rate on or before {on_date}")


def _crypto_price(code, on_date):
    """(price, currency) of the crypto instrument named `code` (ETH) on or
    before the date, or None when `code` is not a crypto with a price."""
    store = _store.get()
    if store is None:
        inst = Instrument.objects.filter(kind=Instrument.CRYPTO, name__iexact=code).first()
    else:
        key = ("crypto", code.upper())
        if key not in store:
            store[key] = Instrument.objects.filter(kind=Instrument.CRYPTO,
                                                   name__iexact=code).first()
        inst = store[key]
    if inst is None or inst.currency.upper() == code.upper():
        return None
    if store is None:
        close = (Price.objects.filter(instrument=inst, date__lte=on_date).order_by("-date")
                 .values_list("close", flat=True).first())
    else:
        close = _last_on(store, ("price", inst.pk),
                         lambda: list(Price.objects.filter(instrument=inst).order_by("date")
                                      .values_list("date", "close")), on_date)
    return None if close is None else (Decimal(close), inst.currency)


def convert(amount, from_ccy, to_ccy, on_date):
    """Convert `amount` and round to cents."""
    return (Decimal(amount) * rate_on(from_ccy, to_ccy, on_date)).quantize(
        CENT, rounding=ROUND_HALF_UP)
