"""Trade Republic transaction export (CSV, "Transaction export … .csv").

Columns: datetime, date, account_type, category, type, asset_class, name,
symbol, shares, price, amount, fee, tax, currency, original_amount,
original_currency, fx_rate, description, transaction_id, counterparty_name,
counterparty_iban, payment_reference, mcc_code.

Every row is one change of the cash account: the money that moves is
amount + fee + tax (e.g. interest 3,60 with tax −0,93 moves 2,67). Rows
with nothing moving (zero) are skipped. The file has no balances and no
IBAN of the Trade Republic account itself.
"""

import csv
import io
from decimal import Decimal, InvalidOperation

from .base import ParsedLine, ParsedStatement, ParseError, parse_date

REQUIRED = {"date", "type", "amount", "currency", "description"}

TYPE_LABELS = {
    "INTEREST_PAYMENT": "Interest",
    "TRANSFER_INBOUND": "Incoming transfer",
    "TRANSFER_INSTANT_INBOUND": "Incoming transfer",
    "TRANSFER_OUTBOUND": "Outgoing transfer",
    "TRANSFER_INSTANT_OUTBOUND": "Outgoing transfer",
}


def _dec(value):
    value = (value or "").strip()
    if not value:
        return Decimal("0")
    try:
        return Decimal(value)
    except InvalidOperation as e:
        raise ParseError(f"Unreadable amount {value!r} in the Trade Republic file.") from e


def looks_like(text):
    head = text.lower()
    return '"datetime","date","account_type"' in head or (
        "account_type" in head and "transaction_id" in head and "counterparty_iban" in head)


def parse_csv(fileobj, password=None):
    raw = fileobj.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw))
    if not reader.fieldnames or not REQUIRED <= {f.strip() for f in reader.fieldnames}:
        raise ParseError("This does not look like a Trade Republic export.")

    st = ParsedStatement(bank="Trade Republic", currency="EUR",
                         opening_balance=None, closing_balance=None)
    currencies = set()
    for row in reader:
        day = parse_date(row.get("date", ""), "%Y-%m-%d")
        if day is None:
            continue
        amount = (_dec(row.get("amount")) + _dec(row.get("fee")) + _dec(row.get("tax"))
                  ).quantize(Decimal("0.01"))
        if amount == 0:
            continue
        currencies.add(row.get("currency", "EUR").strip() or "EUR")
        text = (row.get("description") or "").strip()
        if not text:
            text = " ".join(x for x in (TYPE_LABELS.get(row.get("type", ""), row.get("type", "")),
                                         row.get("name", "")) if x).strip()
        line = ParsedLine(date=day, amount=amount, description=text)
        orig, ccy = row.get("original_amount", "").strip(), row.get("original_currency", "").strip()
        if orig and ccy:
            line.original_amount = _dec(orig).quantize(Decimal("0.01"))
            line.original_currency = ccy.upper()
        st.lines.append(line)

    if len(currencies) > 1:
        raise ParseError(f"The export mixes currencies ({', '.join(sorted(currencies))}).")
    if currencies:
        st.currency = currencies.pop()
    st.lines.sort(key=lambda l: l.date)
    if st.lines:
        st.period_start, st.period_end = st.lines[0].date, st.lines[-1].date
    return st
