"""Read the Google Sheets history ("YYYY - Inputs.xlsx" and "YYYY - Inputs Recap.xlsx").

Inputs: one sheet per month (Jan..Dec), header on the second row:
    Expense name | Detail | Fineco Description | Date | Date Execution | Account |
    Type (In/Out) | Amount | Curr | EUR | Primary | Secondary | Count on Bank summary
Empty template rows (only "Curr" filled) are skipped.

Recap ("Expenses Short"): per Primary category, the sum of the counted rows
of each month in EUR (In = +, Out = -), and each account's balance at the end
of each month. Used to check the import (parity).
"""

import datetime
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import openpyxl

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
CENT = Decimal("0.01")
INPUTS_RE = re.compile(r"^(\d{4}) - Inputs\.xlsx$")
RECAP_RE = re.compile(r"^(\d{4}) - Inputs Recap\.xlsx$")
SUMMARY_ROWS = {"Total", "Income", "Expenses", "Total Cumulative", "Tot With trading",
                "Input file", "Validation list", "Prev", "Next"}


def _dec(value, places=CENT):
    return Decimal(str(value)).quantize(places)


def _text(value):
    return "" if value is None else " ".join(str(value).split())


def _date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return None


@dataclass
class SheetRow:
    year: int
    month: int              # the month sheet the row is in
    row: int                # Excel row number, for messages
    name: str
    detail: str
    bank_description: str
    date: datetime.date
    value_date: datetime.date | None
    account: str
    amount: Decimal         # signed, in the row currency (Out = negative)
    currency: str
    eur: Decimal | None     # signed EUR value as computed in the sheet
    primary: str
    secondary: str
    counted: bool           # "Count on Bank summary"

    @property
    def where(self):
        return f"{self.year} {MONTHS[self.month - 1]} row {self.row}"


class SheetError(Exception):
    pass


def read_inputs(path):
    """All movement rows of one "YYYY - Inputs.xlsx" file."""
    path = Path(path)
    m = INPUTS_RE.match(path.name)
    if not m:
        raise SheetError(f"{path.name}: not a 'YYYY - Inputs.xlsx' file")
    year = int(m.group(1))
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows, problems = [], []
    try:
        for month, title in enumerate(MONTHS, start=1):
            if title not in wb.sheetnames:
                continue
            it = wb[title].iter_rows(values_only=True)
            next(it, None)
            next(it, None)
            for n, raw in enumerate(it, start=3):
                r = (tuple(raw) + (None,) * 13)[:13]
                name, detail, bank, d, de, account, kind, amount, ccy, eur, prim, sec, counted = r
                if amount is None and not name and not account and not bank:
                    continue                      # empty template row
                where = f"{year} {title} row {n}"
                date = _date(d)
                if date is None or not isinstance(amount, (int, float)) or not account \
                        or kind not in ("In", "Out"):
                    problems.append(f"{where}: incomplete row skipped ({name or bank})")
                    continue
                sign = 1 if kind == "In" else -1
                rows.append(SheetRow(
                    year=year, month=month, row=n, name=_text(name), detail=_text(detail),
                    bank_description=_text(bank), date=date, value_date=_date(de),
                    account=_text(account), amount=sign * _dec(amount),
                    currency=_text(ccy).upper() or "",
                    eur=None if not isinstance(eur, (int, float)) else sign * _dec(eur),
                    primary=_text(prim), secondary=_text(sec), counted=bool(counted)))
    finally:
        wb.close()
    return rows, problems


@dataclass
class Recap:
    year: int
    categories: dict        # primary -> [12 Decimals]
    balances: dict          # account -> [12 Decimals or None]


def read_recap(path):
    path = Path(path)
    m = RECAP_RE.match(path.name)
    if not m:
        raise SheetError(f"{path.name}: not a 'YYYY - Inputs Recap.xlsx' file")
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        rows = list(wb["Expenses Short"].iter_rows(values_only=True))
    finally:
        wb.close()
    # Columns: Primary | prev Dec | Jan..Dec | next Jan
    categories, balances, in_balances = {}, {}, False
    for r in rows[1:]:
        label = _text(r[0]) if r and r[0] is not None else ""
        if not label:
            continue
        values = [r[2 + i] if len(r) > 2 + i else None for i in range(12)]
        values = [None if not isinstance(v, (int, float)) else _dec(v) for v in values]
        if label == "Tot With trading":
            in_balances = True       # the account balances come after this block
            continue
        if label in SUMMARY_ROWS or label.endswith(("Inputs", "Inputs Recap")):
            continue
        if in_balances:
            balances[label] = values
        else:
            categories[label] = [v or Decimal("0") for v in values]
    return Recap(int(m.group(1)), categories, balances)


def find_files(folder):
    """{year: (inputs path, recap path or None)} in a folder."""
    folder = Path(folder)
    found = {}
    for p in folder.iterdir():
        if (m := INPUTS_RE.match(p.name)):
            found.setdefault(int(m.group(1)), [None, None])[0] = p
        elif (m := RECAP_RE.match(p.name)):
            found.setdefault(int(m.group(1)), [None, None])[1] = p
    return {y: tuple(v) for y, v in sorted(found.items()) if v[0] is not None}
