"""Fineco movements list exported as Excel ("movements_YYYYMMDD.xlsx").

The sheet "Movimenti" starts with a few lines about the account:

    Conto Corrente: 1234567
    Periodo Dal: 02/09/2026 Al: 01/12/2026
    Saldo Finale: 2.236,15

then the columns Data_Operazione, Data_Valuta, Entrate, Uscite, Descrizione,
Descrizione_Completa, Stato, Moneymap. Amounts are signed (Uscite negative).
Data_Operazione is the booking date (the date the PDF statement shows too);
Data_Valuta is when the card was used. Only "Contabilizzato" rows are real:
"Autorizzato" card payments are still pending and are skipped (they come
with the next export). The final balance counts the booked rows only, so the
opening balance is the final balance minus the booked movements.
"""

import re
from datetime import date, datetime
from decimal import Decimal

import openpyxl

from .base import ParsedLine, ParsedStatement, ParseError, add_original_amounts, parse_it_number

HEADERS = {"operation": "data_operazione", "value": "data_valuta", "in": "entrate",
           "out": "uscite", "short": "descrizione", "full": "descrizione_completa",
           "status": "stato"}
ACCOUNT_RE = re.compile(r"^\s*Conto Corrente:\s*(\d[\d ]*)", re.I)
PERIOD_RE = re.compile(r"Periodo Dal:\s*(\d{2}/\d{2}/\d{4})\s*Al:\s*(\d{2}/\d{2}/\d{4})", re.I)
FINAL_RE = re.compile(r"Saldo Finale:\s*(-?[\d.]+,\d{2})", re.I)


def looks_like(text):
    text = text.lower()
    return "data_operazione" in text and "descrizione_completa" in text


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.strptime(value.strip(), "%d/%m/%Y").date()
        except ValueError:
            return None
    return None


def _amount(value):
    if value in (None, "", "-"):
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    try:
        return parse_it_number(str(value))
    except Exception:  # noqa: BLE001
        raise ParseError(f"Unreadable amount {value!r} in the Fineco file.") from None


def parse_xlsx(fileobj, password=None):
    try:
        ws = openpyxl.load_workbook(fileobj, data_only=True, read_only=True).worksheets[0]
    except Exception as e:  # noqa: BLE001
        raise ParseError(f"Cannot read the Excel file: {e}") from e
    rows = [r for r in ws.iter_rows(values_only=True)]

    st = ParsedStatement(bank="Fineco", currency="EUR", opening_balance=None, closing_balance=None)
    head = None
    for i, row in enumerate(rows):
        first = str(row[0] or "") if row else ""
        if m := ACCOUNT_RE.search(first):
            st.account_ref = m.group(1).replace(" ", "")
        if m := PERIOD_RE.search(first):
            st.period_start, st.period_end = _day(m.group(1)), _day(m.group(2))
        if m := FINAL_RE.search(first):
            st.closing_balance = parse_it_number(m.group(1))
        cells = [str(c or "").strip().lower() for c in row or ()]
        if HEADERS["operation"] in cells and HEADERS["full"] in cells:
            head = i
            break
    if head is None:
        raise ParseError("This does not look like a Fineco movements list.")
    cells = [str(c or "").strip().lower() for c in rows[head]]
    col = {k: cells.index(v) for k, v in HEADERS.items() if v in cells}
    if not {"operation", "in", "out"} <= set(col):
        raise ParseError("The Fineco movements list misses some columns.")

    pending = 0
    for row in rows[head + 1:]:
        if not row or not any(row):
            continue
        status = str(row[col["status"]] or "").strip().lower() if "status" in col else ""
        booked = _day(row[col["operation"]])
        if (status and status != "contabilizzato") or booked is None:
            pending += 1
            continue
        amount = _amount(row[col["in"]]) or _amount(row[col["out"]])
        if amount is None:
            continue
        if row[col["out"]] not in (None, "", "-") and amount > 0:
            amount = -amount                         # Uscite written without the sign
        full = str(row[col["full"]] or "").strip() if "full" in col else ""
        short = str(row[col["short"]] or "").strip() if "short" in col else ""
        st.lines.append(ParsedLine(date=booked, value_date=_day(row[col["value"]]) if "value" in col else None,
                                   amount=amount, description=" ".join((full or short).split())))

    st.lines.sort(key=lambda l: (l.date, l.value_date or l.date))
    if st.closing_balance is not None:
        st.opening_balance = st.closing_balance - st.total
    if st.lines and not st.period_start:
        st.period_start, st.period_end = st.lines[0].date, st.lines[-1].date
    if pending:
        st.notes.append(f"{pending} card payment(s) not booked yet (\"Autorizzato\") were skipped: "
                        "they will be in the next export.")
    add_original_amounts(st)
    return st
