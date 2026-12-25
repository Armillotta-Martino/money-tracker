"""Hype movement list exported as Excel or CSV ("Lista movimenti … .xlsx/.csv").

Columns: Data operazione, Data contabile, Iban, Tipologia, Nome, Descrizione,
Importo ( € ). Amounts are already signed. The file has no balances, so the
app cannot check continuity by itself: compare the account balance with the
Hype app after importing.

Movements from the last PENDING_DAYS days (before today) without a booking date (Data
contabile) are still pending and can change: they are skipped and will arrive
with the next export. Older movements without it are real (Hype left some card
payments without a booking date) and use the operation date.
"""

import csv
import io
import re
from datetime import date
from decimal import Decimal

import openpyxl

from .base import (ParsedLine, ParsedStatement, ParseError, add_original_amounts,
                   parse_date, parse_number)

PENDING_DAYS = 7
PLAIN_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")

HEADERS = {
    "operation": "data operazione",
    "booking": "data contabile",
    "iban": "iban",
    "type": "tipologia",
    "name": "nome",
    "description": "descrizione",
    "amount": "importo",
}


def parse_xlsx(path, password=None):
    try:
        ws = openpyxl.load_workbook(path, data_only=True, read_only=True).worksheets[0]
    except Exception as e:  # noqa: BLE001
        raise ParseError(f"Cannot read the Excel file: {e}") from e
    return _parse_rows(list(ws.iter_rows(values_only=True)))


def read_csv_rows(fileobj):
    """Rows of a CSV export, comma or semicolon separated, UTF-8 (with or
    without BOM) or Latin-1."""
    raw = fileobj.read()
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raw = raw.decode("latin-1")
    first = raw.splitlines()[0] if raw else ""
    delimiter = ";" if first.count(";") > first.count(",") else ","
    rows = [row for row in csv.reader(io.StringIO(raw), delimiter=delimiter) if row]
    if delimiter == ",":
        # Comma-separated: amounts are plain numbers with a dot ("-1.0", "-17.52"),
        # never a thousands separator, so read them as they are.
        rows = [[Decimal(c) if PLAIN_NUMBER.match(c) else c for c in row] for row in rows]
    return rows


def parse_csv(fileobj, password=None):
    try:
        rows = read_csv_rows(fileobj)
    except (csv.Error, UnicodeError) as e:
        raise ParseError(f"Cannot read the CSV file: {e}") from e
    return _parse_rows(rows)


def _parse_rows(rows):
    if not rows:
        raise ParseError("The file is empty.")
    header = [str(c or "").strip().lower() for c in rows[0]]
    cols = {}
    for key, text in HEADERS.items():
        cols[key] = next((i for i, h in enumerate(header) if h.startswith(text)), None)
    if None in (cols["operation"], cols["booking"], cols["amount"], cols["description"]):
        raise ParseError("This does not look like a Hype movement list.")

    st = ParsedStatement(bank="Hype", currency="EUR", opening_balance=None, closing_balance=None)
    data = [r for r in rows[1:] if any(r) and parse_number(r[cols["amount"]]) is not None]
    today = date.today()
    pending = 0
    for row in data:
        amount = parse_number(row[cols["amount"]])
        operation = parse_date(row[cols["operation"]])
        booked = parse_date(row[cols["booking"]])
        if booked is None:
            # Recent movements without a booking date are still pending and may
            # change. Older ones (Hype left some card payments without it) are real.
            if operation is None or (today - operation).days <= PENDING_DAYS:
                pending += 1
                continue
            booked = operation
        name = str(row[cols["name"]] or "").strip() if cols["name"] is not None else ""
        text = str(row[cols["description"]] or "").strip() or name
        if cols["iban"] is not None and not st.account_ref and row[cols["iban"]]:
            st.account_ref = str(row[cols["iban"]]).replace(" ", "")
        st.lines.append(ParsedLine(date=booked, value_date=parse_date(row[cols["operation"]]),
                                   amount=amount, description=text))

    # The export lists the newest first; the app works oldest first.
    st.lines.sort(key=lambda l: l.date)
    if st.lines:
        st.period_start, st.period_end = st.lines[0].date, st.lines[-1].date
    if pending:
        st.notes.append(f"{pending} pending movement(s) without a booking date were skipped: "
                        "they will be imported with the next export.")
    add_original_amounts(st)
    return st
