"""Bangkok Bank and KBank statements, after converting the PDF to Excel.

Prefer the PDF parsers (thai_pdf.py): they read the bank's file directly.
This is kept for files that were already converted.

The PDF-to-Excel conversion is messy, so the parser is defensive:
- columns are found by their header text on every sheet (their position
  changes between sheets),
- the balance may be stuck together with the channel ('12,203.32   mPhone'),
- long descriptions continue on rows without a date.
The running balance decides whether a line is money in or out (BalanceWalker).
"""

import re

import openpyxl

from .base import (BalanceWalker, ParsedStatement, ParseError, parse_date, parse_number,
                   parse_time)

OPENING_WORDS = ("b/f", "beginning balance")
TWO_AMOUNTS = re.compile(r"([\d,]+\.\d{2})\s*\n\s*([\d,]+\.\d{2})")


def _bank_totals(wb):
    """The totals the bank prints on the statement, when present:
    (total out, total in, ending balance)."""
    out = into = ending = None
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            for cell in row:
                text = str(cell or "")
                low = text.lower()
                if low.startswith("total withdrawal"):          # KBank
                    out = parse_number(text.split()[-1])
                elif low.startswith("total deposit"):
                    into = parse_number(text.split()[-1])
                elif low.startswith("ending balance"):
                    ending = parse_number(text.split()[-1])
            joined = " ".join(str(c or "") for c in row).lower()
            if "total debit amount" in joined:                   # Bangkok Bank footer
                for cell in row:
                    m = TWO_AMOUNTS.search(str(cell or ""))
                    if m:
                        out, into = parse_number(m.group(1)), parse_number(m.group(2))
    return out, into, ending


def _find_columns(row, spec):
    """Map field name -> column index, using keywords in the header cells."""
    cells = [str(c or "").lower() for c in row]
    found = {}
    for name, keywords in spec.items():
        for i, cell in enumerate(cells):
            if any(k in cell for k in keywords):
                found[name] = i
                break
    return found


def _cell(row, cols, name):
    i = cols.get(name)
    return row[i] if i is not None and i < len(row) else None


def _parse(path, *, bank, spec, date_fmt, read_header=None):
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001  (any unreadable file)
        raise ParseError(f"Cannot read the Excel file: {e}") from e

    st = ParsedStatement(bank=bank, currency="THB", opening_balance=None, closing_balance=None)
    walker = BalanceWalker(st)
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if read_header:
            read_header(st, rows)
        cols = None
        for row in rows:
            if cols is None:
                found = _find_columns(row, spec)
                if {"date", "description", "balance"} <= found.keys():
                    cols = found
                continue
            day = parse_date(_cell(row, cols, "date"), date_fmt)
            if day is None:
                extra = " ".join(str(c).strip() for c in row if c not in (None, ""))
                if len(extra) < 200 and "total" not in extra.lower():
                    walker.continuation(extra)
                continue
            description = str(_cell(row, cols, "description") or "").strip()
            balance = parse_number(_cell(row, cols, "balance"))
            if description.lower() in OPENING_WORDS:
                walker.opening(day, balance)
                continue
            if balance is None:
                continue
            details = str(_cell(row, cols, "details") or "").strip()
            stated = [parse_number(_cell(row, cols, k)) for k in ("withdrawal", "deposit", "amount")]
            walker.movement(day, f"{description} {details}", balance, stated,
                            at=parse_time(_cell(row, cols, "time")))

    out, into, ending = _bank_totals(wb)
    return walker.finish(total_out=out, total_in=into, ending=ending)


BBL_SPEC = {
    "date": ["date"],
    "description": ["particulars"],
    "withdrawal": ["withdrawal"],
    "deposit": ["deposit"],
    "balance": ["balance"],
    "channel": ["via"],
}


def parse_bbl_xlsx(path, password=None):
    """Bangkok Bank statement converted to Excel."""
    return _parse(path, bank="Bangkok Bank", spec=BBL_SPEC, date_fmt="%d/%m/%Y")


KBANK_SPEC = {
    "date": ["date"],
    "time": ["time"],                   # "Time/ Eff.Date": a time, or an effective date
    "description": ["descriptions"],
    "amount": ["withdrawal / deposit"],
    "balance": ["outstanding balance"],
    "channel": ["channel"],
    "details": ["details"],
}
PERIOD_RE = re.compile(r"(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})")


def _kbank_header(st, rows):
    for row in rows:
        label = str(row[0] or "").strip().lower() if row else ""
        value = str(row[1] or "") if len(row) > 1 else ""
        if label == "account number" and not st.account_ref:
            st.account_ref = value.replace("-", "").strip()
        elif label == "period" and not st.period_start:
            m = PERIOD_RE.search(value)
            if m:
                st.period_start = parse_date(m.group(1))
                st.period_end = parse_date(m.group(2))


def parse_kbank_xlsx(path, password=None):
    """KBank (Kasikorn) statement converted to Excel."""
    return _parse(path, bank="KBank", spec=KBANK_SPEC, date_fmt="%d-%m-%y",
                  read_header=_kbank_header)
