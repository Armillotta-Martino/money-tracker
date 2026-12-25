"""Daily closing prices from Yahoo Finance (no account or key needed).

Yahoo returns prices adjusted for every split up to today. The app stores the
price as it was traded that day (Price docstring), so each close is
multiplied by the splits that happened after its date. Splits Yahoo reports
are added to the Split table first.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import requests

from .models import Instrument, Price, Split

URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
HEADERS = {"User-Agent": "Mozilla/5.0 (self-hosted personal finance app)"}


class PriceError(Exception):
    pass


def _day(ts, offset):
    return datetime.fromtimestamp(ts + offset, tz=timezone.utc).date()


def download(symbol, start, end, session=None):
    """[(date, adjusted close)] and [(date, ratio)] splits, from Yahoo."""
    http = session or requests
    params = {
        "period1": int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp()),
        "period2": int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp())
        + 86400,
        "interval": "1d", "events": "split",
    }
    try:
        resp = http.get(URL.format(symbol=symbol), params=params, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        chart = resp.json()["chart"]
    except (requests.RequestException, ValueError, KeyError) as e:
        raise PriceError(f"{symbol}: {e}") from e
    if chart.get("error") or not chart.get("result"):
        raise PriceError(f"{symbol}: {chart.get('error') or 'no data'}")
    res = chart["result"][0]
    offset = res.get("meta", {}).get("gmtoffset", 0) or 0
    closes = res.get("indicators", {}).get("quote", [{}])[0].get("close") or []
    rows = [(_day(ts, offset), Decimal(str(c))) for ts, c in zip(res.get("timestamp") or [], closes)
            if c is not None]
    splits = [(_day(int(s["date"]), offset), Decimal(str(s["numerator"])) / Decimal(str(s["denominator"])))
              for s in (res.get("events", {}).get("splits") or {}).values()]
    return rows, splits


def update(instrument, start=None, end=None, session=None):
    """Download and store the prices of one instrument. Returns how many were saved."""
    if not instrument.price_symbol:
        return 0
    end = end or date.today()
    if start is None:
        last = instrument.prices.order_by("-date").values_list("date", flat=True).first()
        first_trade = instrument.trades.order_by("date").values_list("date", flat=True).first()
        start = (last - timedelta(days=7)) if last else (first_trade or end - timedelta(days=30))
    rows, splits = download(instrument.price_symbol, start, end, session=session)
    for d, ratio in splits:
        Split.objects.get_or_create(instrument=instrument, date=d, defaults={"ratio": ratio})
    known = list(instrument.splits.values_list("date", "ratio"))
    saved = 0
    for d, adjusted in rows:
        factor = Decimal("1")
        for split_date, ratio in known:
            if split_date > d:
                factor *= ratio
        Price.objects.update_or_create(
            instrument=instrument, date=d,
            defaults={"close": (adjusted * factor).quantize(Decimal("0.000001"))})
        saved += 1
    return saved


def instruments_to_update():
    """Instruments that have trades and a download symbol."""
    return Instrument.objects.exclude(price_symbol="").filter(trades__isnull=False).distinct()
