"""Fineco "Movimenti Dossier Titoli" export (Ordini e contabili › Lista titoli).

Header row: Operazione | Data valuta | Descrizione | Titolo | Isin | Segno |
Quantita | Divisa | Prezzo | Cambio | Controvalore | Commissioni amministrato

- "Compravendita ..." rows are trades: Segno A = buy (acquisto), V = sell (vendita).
  Controvalore is in EUR; Cambio = units of the currency for 1 EUR.
- "Dividendo" rows only move cash (already in the bank statement). Their
  Quantita is the number of lots held that day: used to check the positions.
Rows are newest first in the file; they are returned oldest first.
"""

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from .base import ParseError

HEADER = ["Operazione", "Data valuta", "Descrizione", "Titolo"]


@dataclass
class TitoliRow:
    date: dt.date
    value_date: dt.date | None
    description: str
    title: str
    isin: str
    side: str            # "buy", "sell" or "" for dividends
    quantity: Decimal
    currency: str
    price: Decimal
    fx_rate: Decimal
    counter_value_eur: Decimal

    @property
    def is_trade(self):
        return self.description.lower().startswith("compravendita") and self.side != ""

    @property
    def kind(self):
        d = self.description.lower()
        return "future" if "future" in d else "cfd" if "cfd" in d else "stock"


def _date(value):
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.datetime.strptime(str(value).strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _dec(value):
    if value in (None, ""):
        return Decimal("0")
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    return Decimal(str(value).replace(".", "").replace(",", "."))


def _rows(fileobj):
    name = getattr(fileobj, "name", "") or ""
    data = fileobj.read() if hasattr(fileobj, "read") else open(fileobj, "rb").read()
    if data[:4] == b"PK\x03\x04":
        import io

        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        try:
            return [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
        finally:
            wb.close()
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        try:
            import xlrd
        except ImportError as e:
            raise ParseError("Open the .xls file in Excel and save it as .xlsx.") from e
        book = xlrd.open_workbook(file_contents=data)
        sheet = book.sheet_by_index(0)
        return [sheet.row_values(i) for i in range(sheet.nrows)]
    raise ParseError(f"{name or 'The file'} is not an Excel file.")


def parse(fileobj):
    rows = _rows(fileobj)
    start = None
    for i, r in enumerate(rows):
        if [str(c).strip() if c is not None else "" for c in r[:4]] == HEADER:
            start = i + 1
            break
    if start is None:
        raise ParseError("This is not the Fineco 'Movimenti Dossier Titoli' list.")
    account_ref = ""
    for r in rows[:start]:
        if r and str(r[0] or "").startswith("Dossier n.:"):
            account_ref = str(r[0]).split(":", 1)[1].strip()
    out = []
    for r in rows[start:]:
        r = (list(r) + [None] * 12)[:12]
        d = _date(r[0])
        if d is None or not r[3]:
            continue
        sign = str(r[5] or "").strip().upper()
        out.append(TitoliRow(
            date=d, value_date=_date(r[1]), description=str(r[2] or "").strip(),
            title=str(r[3]).strip(), isin=str(r[4] or "").strip(),
            side={"A": "buy", "V": "sell"}.get(sign, ""),
            quantity=_dec(r[6]), currency=str(r[7] or "EUR").strip().upper(),
            price=_dec(r[8]), fx_rate=_dec(r[9]) or Decimal("1"),
            counter_value_eur=_dec(r[10])))
    out.reverse()
    return account_ref, out
